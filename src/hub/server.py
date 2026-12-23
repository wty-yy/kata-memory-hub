#!/usr/bin/env python3
"""Memory Hub HTTP Server (Python 3 stdlib, zero external dependencies).

Features:
- Least-privilege Bearer token auth (`write_only` vs `admin`).
- Gzip request decompression (with decompression-bomb cap) + gzip response compression.
- Dual CDT traffic metering (daily ingress limit + monthly egress hard circuit-breaker).
- Hard SQLite disk quota check (507 before disk can fill up).
- Client release bundle endpoint with SHA-256 verification and ETag caching.
- Built-in private Web UI served from `hub/web/index.html` and `hub/web/i18n.js`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import signal
import sys
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from hub import __version__
    from hub.db import (
        MemoryHubDB,
        cst_day_and_month,
        now_utc_iso,
        seconds_until_next_cst_midnight,
        seconds_until_next_cst_month,
    )
else:
    from . import __version__
    from .db import (
        MemoryHubDB,
        cst_day_and_month,
        now_utc_iso,
        seconds_until_next_cst_midnight,
        seconds_until_next_cst_month,
    )

DEFAULT_MAX_WIRE_BYTES = 2 * 1024 * 1024       # 2 MiB compressed upload cap
DEFAULT_MAX_RAW_BYTES = 12 * 1024 * 1024       # 12 MiB decompressed upload cap (anti-zip-bomb)
GZIP_RESPONSE_MIN_BYTES = 1024
CLIENT_FILE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*\.py$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class TokenRecord:
    device_id: str
    display_name: str
    role: str  # "admin" | "write_only"
    token: str


class TokenStore:
    """Loads per-device tokens from config/tokens.json (chmod 600)."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self._records: list[TokenRecord] = []
        self._mtime: float = -1.0
        self.reload()

    def reload(self) -> None:
        try:
            st = self.config_path.stat()
        except FileNotFoundError:
            self._records = []
            self._mtime = -1.0
            return
        if st.st_mtime == self._mtime:
            return
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        records: list[TokenRecord] = []
        for entry in data.get("tokens", []):
            tok = str(entry.get("token") or "").strip()
            dev = str(entry.get("device_id") or "").strip()
            role = str(entry.get("role") or "write_only").strip()
            name = str(entry.get("display_name") or dev).strip()
            if tok and dev and role in ("admin", "write_only"):
                records.append(TokenRecord(device_id=dev, display_name=name, role=role, token=tok))
        self._records = records
        self._mtime = st.st_mtime

    def authenticate(self, raw_token: str) -> TokenRecord | None:
        if not raw_token:
            return None
        self.reload()
        matched: TokenRecord | None = None
        for rec in self._records:
            if hmac.compare_digest(rec.token, raw_token):
                matched = rec
        return matched


def load_client_release(release_dir: Path) -> dict[str, Any] | None:
    manifest_path = release_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") != 1:
            return None
        files_meta = manifest.get("files")
        if not isinstance(files_meta, dict) or not files_meta:
            return None
        files_out: dict[str, dict[str, Any]] = {}
        hash_parts: list[str] = []
        for name in sorted(files_meta.keys()):
            if not CLIENT_FILE_RE.match(name):
                return None
            meta = files_meta[name]
            fpath = release_dir / name
            if not fpath.is_file():
                return None
            raw = fpath.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if sha != meta.get("sha256") or not SHA256_RE.match(sha):
                return None
            files_out[name] = {
                "sha256": sha,
                "size": len(raw),
                "content": raw.decode("utf-8"),
            }
            hash_parts.append(f"{name}:{sha}\n")
        canonical = hashlib.sha256("".join(hash_parts).encode("utf-8")).hexdigest()[:16]
        if canonical != manifest.get("version"):
            return None
        return {
            "schema_version": 1,
            "version": canonical,
            "updated_at": manifest.get("updated_at", ""),
            "files": files_out,
        }
    except Exception:
        return None


def read_bounded_body(rfile: Any, content_length: int, max_wire: int, is_gzip: bool, max_raw: int) -> tuple[bytes, int]:
    """Read request body strictly bounded on both wire and decompressed size."""
    if content_length < 0 or content_length > max_wire:
        raise ValueError(f"payload_too_large: wire limit {max_wire} bytes")
    wire = rfile.read(content_length) if content_length > 0 else b""
    wire_len = len(wire)
    if wire_len > max_wire:
        raise ValueError(f"payload_too_large: wire limit {max_wire} bytes")
    if not is_gzip:
        if wire_len > max_raw:
            raise ValueError(f"payload_too_large: raw limit {max_raw} bytes")
        return wire, wire_len

    # Stream-decompress with strict cap to prevent gzip bombs.
    import io
    chunks: list[bytes] = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(wire), mode="rb") as gz:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_raw:
                raise ValueError(f"decompressed_too_large: raw limit {max_raw} bytes")
            chunks.append(chunk)
    return b"".join(chunks), wire_len


def parse_trusted_ips(raw: Iterable[str] | str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    items = raw.split(",") if isinstance(raw, str) else raw
    cleaned: set[str] = set()
    for item in items:
        ip = str(item).strip()
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        if ip:
            cleaned.add(ip)
    return frozenset(cleaned)


class MemoryHubHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db: MemoryHubDB,
        tokens: TokenStore,
        *,
        web_dir: Path,
        release_dir: Path,
        trusted_read_ips: Iterable[str] | str | None = None,
        max_wire_bytes: int = DEFAULT_MAX_WIRE_BYTES,
        max_raw_bytes: int = DEFAULT_MAX_RAW_BYTES,
    ) -> None:
        super().__init__(server_address, MemoryHubHandler)
        self.db = db
        self.tokens = tokens
        self.web_dir = web_dir
        self.release_dir = release_dir
        self.trusted_read_ips = parse_trusted_ips(trusted_read_ips)
        self.max_wire_bytes = max_wire_bytes
        self.max_raw_bytes = max_raw_bytes


class MemoryHubHandler(BaseHTTPRequestHandler):
    server: MemoryHubHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("MEMORY_HUB_QUIET") == "1":
            return
        sys.stderr.write(f"[{now_utc_iso()}] {self.address_string()} {format % args}\n")

    def _peer_ip(self) -> str:
        ip = str(self.client_address[0]) if self.client_address else ""
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        return ip

    def _has_auth_header(self) -> bool:
        return ("Authorization" in self.headers) or ("X-Memory-Hub-Token" in self.headers)

    def _extract_token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return self.headers.get("X-Memory-Hub-Token", "").strip()

    def _send_bytes(
        self,
        status: int,
        raw_body: bytes,
        content_type: str,
        *,
        endpoint: str,
        device_id: str = "anonymous",
        cache_control: str = "no-store",
        extra_headers: dict[str, str] | None = None,
        count_egress: bool = True,
    ) -> None:
        accept_enc = self.headers.get("Accept-Encoding", "")
        use_gzip = ("gzip" in accept_enc) and len(raw_body) >= GZIP_RESPONSE_MIN_BYTES
        wire_body = gzip.compress(raw_body, compresslevel=5) if use_gzip else raw_body

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(wire_body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(wire_body)

        if count_egress and len(wire_body) > 0:
            self.server.db.record_traffic(
                device_id=device_id,
                direction="egress",
                endpoint=endpoint,
                wire_bytes=len(wire_body),
                raw_bytes=len(raw_body),
            )

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        endpoint: str,
        device_id: str = "anonymous",
        extra_headers: dict[str, str] | None = None,
        count_egress: bool = True,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(
            status,
            raw,
            "application/json; charset=utf-8",
            endpoint=endpoint,
            device_id=device_id,
            extra_headers=extra_headers,
            count_egress=count_egress,
        )

    def _serve_static(
        self,
        file_path: Path,
        content_type: str,
        *,
        endpoint: str,
        not_found_error: str,
        cache_control: str = "private, max-age=60",
    ) -> None:
        if not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": not_found_error}, endpoint=endpoint, count_egress=False)
            return
        raw = file_path.read_bytes()
        etag = f'W/"{hashlib.sha256(raw).hexdigest()[:16]}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            return
        self._send_bytes(
            HTTPStatus.OK,
            raw,
            content_type,
            endpoint=endpoint,
            cache_control=cache_control,
            extra_headers={"ETag": etag},
            count_egress=True,
        )

    def _require_auth(self, *, admin_only: bool, endpoint: str) -> TokenRecord | None:
        if self._has_auth_header():
            rec = self.server.tokens.authenticate(self._extract_token())
            if rec is None:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "unauthorized", "message": "Valid Bearer token required"},
                    endpoint=endpoint,
                    count_egress=False,
                )
                return None
            if admin_only and rec.role != "admin":
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "forbidden", "message": "This token has write_only scope"},
                    endpoint=endpoint,
                    device_id=rec.device_id,
                    count_egress=False,
                )
                return None
            return rec

        peer_ip = self._peer_ip()
        if admin_only and self.command == "GET" and peer_ip in self.server.trusted_read_ips:
            return TokenRecord(
                device_id=f"trusted:{peer_ip}",
                display_name=f"Trusted ({peer_ip})",
                role="admin",
                token="",
            )

        self._send_json(
            HTTPStatus.UNAUTHORIZED,
            {"error": "unauthorized", "message": "Valid Bearer token required"},
            endpoint=endpoint,
            count_egress=False,
        )
        return None

    def _check_egress_or_429(self, *, endpoint: str, device_id: str) -> bool:
        ok, used, limit = self.server.db.check_egress_budget()
        if not ok:
            retry_after = seconds_until_next_cst_month()
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {
                    "error": "monthly_egress_limit",
                    "used_bytes": used,
                    "limit_bytes": limit,
                    "retry_after_seconds": retry_after,
                },
                endpoint=endpoint,
                device_id=device_id,
                extra_headers={"Retry-After": str(retry_after)},
                count_egress=False,
            )
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        def q1(key: str, default: str = "") -> str:
            vals = qs.get(key)
            return vals[0] if vals else default

        if path == "/" or path == "/index.html":
            self._serve_static(
                self.server.web_dir / "index.html",
                "text/html; charset=utf-8",
                endpoint="/",
                not_found_error="ui_not_found",
                cache_control="private, max-age=60",
            )
            return

        if path == "/i18n.js":
            self._serve_static(
                self.server.web_dir / "i18n.js",
                "application/javascript; charset=utf-8",
                endpoint=path,
                not_found_error="i18n_not_found",
                cache_control="private, max-age=60",
            )
            return

        if path == "/figtree.woff2":
            self._serve_static(
                self.server.web_dir / "figtree.woff2",
                "font/woff2",
                endpoint=path,
                not_found_error="font_not_found",
                cache_control="public, max-age=31536000, immutable",
            )
            return

        if path == "/api/v1/health":
            ok_disk, db_bytes = self.server.db.check_disk_budget()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok" if ok_disk else "disk_full",
                    "version": __version__,
                    "time": now_utc_iso(),
                    "db_bytes": db_bytes,
                    "trusted_read": self._peer_ip() in self.server.trusted_read_ips,
                },
                endpoint="/api/v1/health",
                count_egress=False,
            )
            return

        if path == "/api/v1/stats/daily":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec or not self._check_egress_or_429(endpoint=path, device_id=rec.device_id):
                return
            try:
                days = int(q1("days", "30"))
            except ValueError:
                days = 30
            data = self.server.db.get_daily_stats(
                days=days,
                device_id=q1("device"),
                source=q1("source"),
            )
            self._send_json(HTTPStatus.OK, data, endpoint=path, device_id=rec.device_id)
            return

        if path == "/api/v1/client-release":
            rec = self._require_auth(admin_only=False, endpoint=path)
            if not rec:
                return
            rel = load_client_release(self.server.release_dir)
            if not rel:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "no_release"}, endpoint=path, device_id=rec.device_id)
                return
            etag = f'W/"{rel["version"]}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self._send_json(
                HTTPStatus.OK,
                rel,
                endpoint=path,
                device_id=rec.device_id,
                extra_headers={"ETag": etag},
            )
            return

        if path == "/api/v1/traffic":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec:
                return
            summary = self.server.db.get_traffic_summary()
            # Traffic inspection is always exempt from egress block so operators can diagnose.
            self._send_json(HTTPStatus.OK, summary, endpoint=path, device_id=rec.device_id, count_egress=False)
            return

        if path == "/api/v1/devices":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec or not self._check_egress_or_429(endpoint=path, device_id=rec.device_id):
                return
            self._send_json(HTTPStatus.OK, {"devices": self.server.db.list_devices()}, endpoint=path, device_id=rec.device_id)
            return

        if path == "/api/v1/digest":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec or not self._check_egress_or_429(endpoint=path, device_id=rec.device_id):
                return
            day = q1("date") or cst_day_and_month()[0]
            try:
                max_turns = int(q1("max_turns", "20"))
            except ValueError:
                max_turns = 20
            data = self.server.db.get_digest(
                day_cst=day,
                device_id=q1("device"),
                source=q1("source"),
                include_noise=(q1("include_noise") == "1"),
                max_turns_per_convo=max_turns,
            )
            self._send_json(HTTPStatus.OK, data, endpoint=path, device_id=rec.device_id)
            return

        if path == "/api/v1/conversations":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec or not self._check_egress_or_429(endpoint=path, device_id=rec.device_id):
                return
            try:
                limit = int(q1("limit", "50"))
                offset = int(q1("offset", "0"))
            except ValueError:
                limit, offset = 50, 0
            items = self.server.db.list_conversations(
                device_id=q1("device"),
                source=q1("source"),
                day_cst=q1("date"),
                include_noise=(q1("include_noise") == "1"),
                limit=limit,
                offset=offset,
            )
            self._send_json(HTTPStatus.OK, {"conversations": items}, endpoint=path, device_id=rec.device_id)
            return

        if path.startswith("/api/v1/conversations/"):
            rec = self._require_auth(admin_only=True, endpoint="/api/v1/conversations/:id")
            if not rec or not self._check_egress_or_429(endpoint="/api/v1/conversations/:id", device_id=rec.device_id):
                return
            cid = urllib.parse.unquote(path[len("/api/v1/conversations/"):]).strip("/")
            try:
                limit = int(q1("limit", "500"))
            except ValueError:
                limit = 500
            convo = self.server.db.get_conversation(
                conversation_id=cid,
                device_id=q1("device"),
                source=q1("source"),
                limit=limit,
            )
            if not convo:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, endpoint="/api/v1/conversations/:id", device_id=rec.device_id)
                return
            self._send_json(HTTPStatus.OK, convo, endpoint="/api/v1/conversations/:id", device_id=rec.device_id)
            return

        if path == "/api/v1/search":
            rec = self._require_auth(admin_only=True, endpoint=path)
            if not rec or not self._check_egress_or_429(endpoint=path, device_id=rec.device_id):
                return
            q = q1("q")
            try:
                limit = int(q1("limit", "30"))
            except ValueError:
                limit = 30
            hits = self.server.db.search(
                query=q,
                device_id=q1("device"),
                source=q1("source"),
                date_from=q1("from"),
                date_to=q1("to"),
                limit=limit,
            )
            self._send_json(HTTPStatus.OK, {"query": q, "count": len(hits), "hits": hits}, endpoint=path, device_id=rec.device_id)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, endpoint=path, count_egress=False)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path not in ("/api/v1/ingest", "/api/v1/heartbeat"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, endpoint=path, count_egress=False)
            return

        rec = self._require_auth(admin_only=False, endpoint=path)
        if not rec:
            return

        try:
            content_len = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_content_length"}, endpoint=path, device_id=rec.device_id, count_egress=False)
            return

        if content_len > self.server.max_wire_bytes:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "payload_too_large", "max_wire_bytes": self.server.max_wire_bytes},
                endpoint=path,
                device_id=rec.device_id,
                count_egress=False,
            )
            return

        if path == "/api/v1/ingest":
            ok_disk, db_bytes = self.server.db.check_disk_budget()
            if not ok_disk:
                self._send_json(
                    HTTPStatus.INSUFFICIENT_STORAGE,
                    {"error": "disk_quota_exceeded", "db_bytes": db_bytes, "max_db_bytes": self.server.db.max_db_bytes},
                    endpoint=path,
                    device_id=rec.device_id,
                    count_egress=False,
                )
                return

            ok_in, used_in, limit_in = self.server.db.check_ingress_budget(content_len)
            if not ok_in:
                retry_after = seconds_until_next_cst_midnight()
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {
                        "error": "daily_ingress_limit",
                        "used_bytes": used_in,
                        "limit_bytes": limit_in,
                        "retry_after_seconds": retry_after,
                    },
                    endpoint=path,
                    device_id=rec.device_id,
                    extra_headers={"Retry-After": str(retry_after)},
                    count_egress=False,
                )
                return

        is_gzip = self.headers.get("Content-Encoding", "").lower().strip() == "gzip"
        try:
            raw_bytes_buf, wire_len = read_bounded_body(
                self.rfile, content_len, self.server.max_wire_bytes, is_gzip, self.server.max_raw_bytes
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)}, endpoint=path, device_id=rec.device_id, count_egress=False)
            return
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"bad_body: {exc}"}, endpoint=path, device_id=rec.device_id, count_egress=False)
            return

        self.server.db.record_traffic(
            device_id=rec.device_id,
            direction="ingress",
            endpoint=path,
            wire_bytes=wire_len,
            raw_bytes=len(raw_bytes_buf),
        )

        try:
            body = json.loads(raw_bytes_buf.decode("utf-8")) if raw_bytes_buf else {}
            if not isinstance(body, dict):
                raise ValueError("JSON root must be an object")
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"invalid_json: {exc}"}, endpoint=path, device_id=rec.device_id)
            return

        if path == "/api/v1/heartbeat":
            self.server.db.upsert_device(
                device_id=rec.device_id,
                display_name=str(body.get("display_name") or rec.display_name),
                role=rec.role,
                platform=str(body.get("platform") or ""),
                hostname=str(body.get("hostname") or ""),
                agent_version=str(body.get("agent_version") or ""),
            )
            rel = load_client_release(self.server.release_dir)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "device_id": rec.device_id,
                    "server_version": __version__,
                    "client_release_version": rel["version"] if rel else "",
                },
                endpoint=path,
                device_id=rec.device_id,
            )
            return

        # Enforce token's bound device_id so a device can never impersonate another device.
        device_meta = body.get("device") if isinstance(body.get("device"), dict) else {}
        if not device_meta.get("display_name"):
            device_meta = {**device_meta, "display_name": rec.display_name}
        conversations = body.get("conversations") if isinstance(body.get("conversations"), list) else []
        turns = body.get("turns") if isinstance(body.get("turns"), list) else []
        artifacts = body.get("artifacts") if isinstance(body.get("artifacts"), list) else []

        stats = self.server.db.ingest_batch(
            device_id=rec.device_id,
            device_meta=device_meta,
            conversations=conversations,
            turns=turns,
            artifacts=artifacts,
            wire_bytes=wire_len,
            raw_bytes=len(raw_bytes_buf),
            token_role=rec.role,
        )
        rel = load_client_release(self.server.release_dir)
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "device_id": rec.device_id,
                "wire_bytes": wire_len,
                "raw_bytes": len(raw_bytes_buf),
                "client_release_version": rel["version"] if rel else "",
                **stats,
            },
            endpoint=path,
            device_id=rec.device_id,
        )


def build_server(
    *,
    host: str,
    port: int,
    data_dir: Path,
    config_dir: Path,
    release_dir: Path,
    web_dir: Path,
    trusted_read_ips: Iterable[str] | str | None = None,
    daily_ingress_limit_mb: int = 500,
    monthly_egress_warn_gb: float = 5.0,
    monthly_egress_limit_gb: float = 10.0,
    max_db_gb: float = 10.0,
) -> MemoryHubHTTPServer:
    db = MemoryHubDB(
        data_dir / "memory_hub.sqlite",
        daily_ingress_limit_bytes=int(daily_ingress_limit_mb * 1024 * 1024),
        monthly_egress_warn_bytes=int(monthly_egress_warn_gb * 1024 * 1024 * 1024),
        monthly_egress_limit_bytes=int(monthly_egress_limit_gb * 1024 * 1024 * 1024),
        max_db_bytes=int(max_db_gb * 1024 * 1024 * 1024),
    )
    tokens = TokenStore(config_dir / "tokens.json")
    return MemoryHubHTTPServer(
        (host, port),
        db=db,
        tokens=tokens,
        web_dir=web_dir,
        release_dir=release_dir,
        trusted_read_ips=trusted_read_ips,
    )


def main(argv: list[str] | None = None) -> int:
    hub_dir = Path(__file__).resolve().parent
    pkg_parent = hub_dir.parent
    root = pkg_parent.parent if pkg_parent.name == "src" else pkg_parent
    parser = argparse.ArgumentParser(description="Run Memory Hub server.")
    parser.add_argument("--host", default=os.environ.get("MEMORY_HUB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MEMORY_HUB_PORT", "1112")))
    parser.add_argument(
        "--trusted-read-ips",
        default=os.environ.get("MEMORY_HUB_TRUSTED_READ_IPS", ""),
        help="Comma-separated IPv4 list allowed token-free read-only GET admin queries when no auth header is sent.",
    )
    parser.add_argument("--data-dir", default=os.environ.get("MEMORY_HUB_DATA_DIR", str(root / "data")))
    parser.add_argument("--config-dir", default=os.environ.get("MEMORY_HUB_CONFIG_DIR", str(root / "config")))
    parser.add_argument("--release-dir", default=os.environ.get("MEMORY_HUB_RELEASE_DIR", str(root / "client-release")))
    parser.add_argument("--daily-ingress-mb", type=int, default=int(os.environ.get("MEMORY_HUB_DAILY_INGRESS_MB", "500")))
    parser.add_argument("--monthly-egress-warn-gb", type=float, default=float(os.environ.get("MEMORY_HUB_EGRESS_WARN_GB", "5.0")))
    parser.add_argument("--monthly-egress-limit-gb", type=float, default=float(os.environ.get("MEMORY_HUB_EGRESS_LIMIT_GB", "10.0")))
    parser.add_argument("--max-db-gb", type=float, default=float(os.environ.get("MEMORY_HUB_MAX_DB_GB", "10.0")))
    args = parser.parse_args(argv)

    srv = build_server(
        host=args.host,
        port=args.port,
        data_dir=Path(args.data_dir),
        config_dir=Path(args.config_dir),
        release_dir=Path(args.release_dir),
        web_dir=hub_dir / "web",
        trusted_read_ips=args.trusted_read_ips,
        daily_ingress_limit_mb=args.daily_ingress_mb,
        monthly_egress_warn_gb=args.monthly_egress_warn_gb,
        monthly_egress_limit_gb=args.monthly_egress_limit_gb,
        max_db_gb=args.max_db_gb,
    )

    def _shutdown(_signum: int, _frame: Any) -> None:
        # Calling srv.shutdown() directly on the serve_forever() thread deadlocks;
        # dispatch it on a short helper thread so serve_forever() exits cleanly.
        import threading
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stderr.write(f"[memory-hub] listening on http://{args.host}:{args.port} (db={Path(args.data_dir) / 'memory_hub.sqlite'})\n")
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        srv.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
