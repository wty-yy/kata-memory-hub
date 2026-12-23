"""Batch gzip uploader, heartbeat, and SHA-256 verified self-updater for Memory Hub agent."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import platform
import py_compile
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import AGENT_VERSION
from .cursors import CursorStore
from .parsers import collect_all

MAX_BATCH_RAW_BYTES = 1_500_000  # Keep each uncompressed batch ~1.5 MB -> ~300 KB gzip


def load_dotenv(env_path: Path) -> dict[str, str]:
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        loaded[k] = v
        os.environ.setdefault(k, v)
    return loaded


def post_json_gzip(
    url: str,
    token: str,
    payload: dict[str, Any],
    *,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], int, int]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    req = urllib.request.Request(
        url,
        data=compressed,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "Content-Encoding": "gzip",
            "Accept-Encoding": "gzip",
            "User-Agent": f"memory-hub-agent/{AGENT_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                body = gzip.decompress(body)
            return resp.status, json.loads(body.decode("utf-8")), len(compressed), len(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read()
        try:
            if exc.headers.get("Content-Encoding", "").lower() == "gzip":
                err_body = gzip.decompress(err_body)
            parsed = json.loads(err_body.decode("utf-8"))
        except Exception:
            parsed = {"error": err_body.decode("utf-8", errors="replace")}
        return exc.code, parsed, len(compressed), len(raw)


def chunk_batches(
    conversations: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
    max_raw_bytes: int = MAX_BATCH_RAW_BYTES,
) -> list[dict[str, Any]]:
    """Split turns and artifacts into bounded upload batches so every POST stays small."""
    convo_index = {(c["source"], c["conversation_id"]): c for c in conversations}
    batches: list[dict[str, Any]] = []

    cur_turns: list[dict[str, Any]] = []
    cur_arts: list[dict[str, Any]] = []
    cur_convos: dict[tuple[str, str], dict[str, Any]] = {}
    cur_size = 0

    def _flush() -> None:
        nonlocal cur_turns, cur_arts, cur_convos, cur_size
        if not (cur_turns or cur_arts):
            return
        batches.append(
            {
                "conversations": list(cur_convos.values()),
                "turns": cur_turns,
                "artifacts": cur_arts,
            }
        )
        cur_turns = []
        cur_arts = []
        cur_convos = {}
        cur_size = 0

    for t in turns:
        est = len(json.dumps(t, ensure_ascii=False).encode("utf-8"))
        if cur_turns and (cur_size + est) > max_raw_bytes:
            _flush()
        key = (t["source"], t["conversation_id"])
        if key in convo_index:
            cur_convos[key] = convo_index[key]
        cur_turns.append(t)
        cur_size += est

    for a in artifacts:
        est = len(json.dumps(a, ensure_ascii=False).encode("utf-8"))
        if (cur_turns or cur_arts) and (cur_size + est) > max_raw_bytes:
            _flush()
        key = (a["source"], a["conversation_id"])
        if key in convo_index:
            cur_convos[key] = convo_index[key]
        cur_arts.append(a)
        cur_size += est

    _flush()
    return batches


def maybe_self_update(
    *,
    hub_url: str,
    token: str,
    agent_dir: Path,
    advertised_version: str,
    state_dir: Path,
) -> bool:
    """Download, verify SHA-256 & syntax, and atomically update managed agent/*.py files."""
    if not advertised_version or os.environ.get("MEMORY_HUB_AUTO_UPDATE", "0") != "1":
        return False
    ver_file = state_dir / "client_release_version.txt"
    current = ver_file.read_text(encoding="utf-8").strip() if ver_file.is_file() else ""
    if current == advertised_version:
        return False

    req = urllib.request.Request(
        f"{hub_url.rstrip('/')}/api/v1/client-release",
        headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            rel = json.loads(raw.decode("utf-8"))
    except Exception:
        return False

    files = rel.get("files")
    if not isinstance(files, dict) or not files:
        return False

    # Verify canonical version & compile-check every file in a temp dir before touching live files.
    with tempfile.TemporaryDirectory(prefix="memory_hub_update_") as tmp:
        tmp_dir = Path(tmp)
        hash_parts: list[str] = []
        staged: list[tuple[str, bytes]] = []
        for name in sorted(files.keys()):
            if "/" in name or "\\" in name or not name.endswith(".py"):
                return False
            meta = files[name]
            content = str(meta.get("content") or "").encode("utf-8")
            sha = hashlib.sha256(content).hexdigest()
            if sha != meta.get("sha256"):
                return False
            hash_parts.append(f"{name}:{sha}\n")
            tmp_file = tmp_dir / name
            tmp_file.write_bytes(content)
            try:
                py_compile.compile(str(tmp_file), doraise=True)
            except Exception:
                return False
            staged.append((name, content))

        canonical = hashlib.sha256("".join(hash_parts).encode("utf-8")).hexdigest()[:16]
        if canonical != advertised_version:
            return False

        for name, content in staged:
            dest = agent_dir / name
            tmp_dest = agent_dir / f".{name}.tmp.{os.getpid()}"
            tmp_dest.write_bytes(content)
            os.replace(tmp_dest, dest)

    state_dir.mkdir(parents=True, exist_ok=True)
    ver_file.write_text(advertised_version, encoding="utf-8")
    return True


def run_sync_once(
    *,
    hub_url: str,
    token: str,
    device_name: str,
    home: Path,
    state_dir: Path,
    sources: set[str],
    lookback_days: int = 14,
    dry_run: bool = False,
    agent_dir: Path | None = None,
) -> dict[str, Any]:
    cursors = CursorStore(state_dir / "cursors.json")
    collected = collect_all(home=home, cursors=cursors, sources=sources, lookback_days=lookback_days)
    batches = chunk_batches(collected["conversations"], collected["turns"], collected["artifacts"])

    device_meta = {
        "display_name": device_name,
        "platform": f"{platform.system().lower()}-{platform.machine()}",
        "hostname": socket.gethostname(),
        "agent_version": AGENT_VERSION,
    }

    if dry_run:
        total_raw = sum(len(json.dumps(b, ensure_ascii=False).encode("utf-8")) for b in batches)
        total_gz = sum(len(gzip.compress(json.dumps(b, ensure_ascii=False).encode("utf-8"), 6)) for b in batches)
        return {
            "dry_run": True,
            "conversations": len(collected["conversations"]),
            "turns": len(collected["turns"]),
            "artifacts": len(collected["artifacts"]),
            "batches": len(batches),
            "raw_bytes": total_raw,
            "gzip_bytes": total_gz,
        }

    total_wire = 0
    total_raw = 0
    total_inserted = 0
    total_skipped = 0
    total_artifacts = 0
    advertised_version = ""

    if not batches:
        status, resp, wire_b, raw_b = post_json_gzip(
            f"{hub_url.rstrip('/')}/api/v1/heartbeat", token, device_meta
        )
        if status != 200:
            raise RuntimeError(f"heartbeat failed HTTP {status}: {resp}")
        advertised_version = str(resp.get("client_release_version") or "")
        # Still persist cursor updates for skipped noise files so we don't re-read them.
        if collected["cursor_updates"]:
            for rp, st, off, nseq, meta in collected["cursor_updates"]:
                cursors.set_file(rp, st, off, nseq, meta)
            cursors.save()
        return {
            "heartbeat": True,
            "batches": 0,
            "wire_bytes": wire_b,
            "raw_bytes": raw_b,
            "turns_inserted": 0,
            "turns_skipped": 0,
            "artifacts_upserted": 0,
        }

    for batch in batches:
        payload = {"device": device_meta, **batch}
        status, resp, wire_b, raw_b = post_json_gzip(
            f"{hub_url.rstrip('/')}/api/v1/ingest", token, payload
        )
        if status != 200:
            raise RuntimeError(f"ingest failed HTTP {status}: {resp}")
        total_wire += wire_b
        total_raw += raw_b
        total_inserted += int(resp.get("turns_inserted", 0))
        total_skipped += int(resp.get("turns_skipped", 0))
        total_artifacts += int(resp.get("artifacts_upserted", 0))
        advertised_version = str(resp.get("client_release_version") or advertised_version)

    # Commit cursors ONLY after all batches succeeded!
    for rp, st, off, nseq, meta in collected["cursor_updates"]:
        cursors.set_file(rp, st, off, nseq, meta)
    for akey, sha in collected["artifact_updates"]:
        cursors.mark_artifact(akey, sha)
    cursors.save()

    updated = False
    if agent_dir and advertised_version:
        updated = maybe_self_update(
            hub_url=hub_url,
            token=token,
            agent_dir=agent_dir,
            advertised_version=advertised_version,
            state_dir=state_dir,
        )

    return {
        "batches": len(batches),
        "wire_bytes": total_wire,
        "raw_bytes": total_raw,
        "turns_inserted": total_inserted,
        "turns_skipped": total_skipped,
        "artifacts_upserted": total_artifacts,
        "self_updated": updated,
    }


def run_daemon(
    *,
    hub_url: str,
    token: str,
    device_name: str,
    home: Path,
    state_dir: Path,
    sources: set[str],
    lookback_days: int,
    interval_seconds: int,
    agent_dir: Path,
) -> int:
    interval = max(30, int(interval_seconds))
    sys.stderr.write(
        f"[memory-hub-agent] started (hub={hub_url}, device={device_name}, interval={interval}s, sources={sorted(sources)})\n"
    )
    while True:
        try:
            res = run_sync_once(
                hub_url=hub_url,
                token=token,
                device_name=device_name,
                home=home,
                state_dir=state_dir,
                sources=sources,
                lookback_days=lookback_days,
                dry_run=False,
                agent_dir=agent_dir,
            )
            sys.stderr.write(f"[memory-hub-agent] sync ok: {json.dumps(res, ensure_ascii=False)}\n")
            if res.get("self_updated"):
                sys.stderr.write("[memory-hub-agent] self-update applied; exiting for systemd restart\n")
                return 0
        except Exception as exc:
            sys.stderr.write(f"[memory-hub-agent] sync error: {exc}\n")
        time.sleep(interval)
