"""SQLite WAL + FTS5 trigram storage, traffic ledger, and budget enforcement for Memory Hub."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

CST = dt.timezone(dt.timedelta(hours=8))

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 10000;

CREATE TABLE IF NOT EXISTS devices (
    device_id      TEXT PRIMARY KEY,
    display_name   TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'write_only',
    platform       TEXT NOT NULL DEFAULT '',
    hostname       TEXT NOT NULL DEFAULT '',
    agent_version  TEXT NOT NULL DEFAULT '',
    last_seen_at   TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    device_id        TEXT NOT NULL,
    source           TEXT NOT NULL,
    conversation_id  TEXT NOT NULL,
    title            TEXT NOT NULL DEFAULT '',
    workspace        TEXT NOT NULL DEFAULT '',
    first_ts         TEXT NOT NULL DEFAULT '',
    last_ts          TEXT NOT NULL DEFAULT '',
    turn_count       INTEGER NOT NULL DEFAULT 0,
    is_noise         INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (device_id, source, conversation_id)
);

CREATE INDEX IF NOT EXISTS idx_conversations_last_ts
    ON conversations (last_ts DESC);
CREATE INDEX IF NOT EXISTS idx_conversations_device_last
    ON conversations (device_id, last_ts DESC);

CREATE TABLE IF NOT EXISTS turns (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id        TEXT NOT NULL,
    source           TEXT NOT NULL,
    conversation_id  TEXT NOT NULL,
    turn_key         TEXT NOT NULL,
    seq              INTEGER NOT NULL DEFAULT 0,
    role             TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    day_cst          TEXT NOT NULL,
    content          TEXT NOT NULL DEFAULT '',
    tools_json       TEXT NOT NULL DEFAULT '[]',
    media_json       TEXT NOT NULL DEFAULT '[]',
    raw_bytes        INTEGER NOT NULL DEFAULT 0,
    ingested_at      TEXT NOT NULL,
    UNIQUE (device_id, source, conversation_id, turn_key)
);

CREATE INDEX IF NOT EXISTS idx_turns_day_cst
    ON turns (day_cst, created_at);
CREATE INDEX IF NOT EXISTS idx_turns_convo_seq
    ON turns (device_id, source, conversation_id, seq, id);
CREATE INDEX IF NOT EXISTS idx_turns_created_at
    ON turns (created_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
    content,
    tools_json,
    content='turns',
    content_rowid='id',
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS turns_ai AFTER INSERT ON turns BEGIN
    INSERT INTO turns_fts(rowid, content, tools_json)
    VALUES (new.id, new.content, new.tools_json);
END;

CREATE TRIGGER IF NOT EXISTS turns_ad AFTER DELETE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, content, tools_json)
    VALUES ('delete', old.id, old.content, old.tools_json);
END;

CREATE TRIGGER IF NOT EXISTS turns_au AFTER UPDATE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, content, tools_json)
    VALUES ('delete', old.id, old.content, old.tools_json);
    INSERT INTO turns_fts(rowid, content, tools_json)
    VALUES (new.id, new.content, new.tools_json);
END;

CREATE TABLE IF NOT EXISTS artifacts (
    device_id        TEXT NOT NULL,
    source           TEXT NOT NULL,
    conversation_id  TEXT NOT NULL,
    name             TEXT NOT NULL,
    sha256           TEXT NOT NULL,
    content          TEXT NOT NULL,
    byte_size        INTEGER NOT NULL DEFAULT 0,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (device_id, source, conversation_id, name)
);

CREATE INDEX IF NOT EXISTS idx_artifacts_updated
    ON artifacts (updated_at DESC);

CREATE TABLE IF NOT EXISTS traffic_daily (
    day_cst      TEXT NOT NULL,
    month_cst    TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    direction    TEXT NOT NULL, -- 'ingress' or 'egress'
    endpoint     TEXT NOT NULL,
    req_count    INTEGER NOT NULL DEFAULT 0,
    wire_bytes   INTEGER NOT NULL DEFAULT 0,
    raw_bytes    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day_cst, device_id, direction, endpoint)
);

CREATE INDEX IF NOT EXISTS idx_traffic_month_dir
    ON traffic_daily (month_cst, direction);

CREATE TABLE IF NOT EXISTS sync_batches (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at        TEXT NOT NULL,
    device_id          TEXT NOT NULL,
    wire_bytes         INTEGER NOT NULL DEFAULT 0,
    raw_bytes          INTEGER NOT NULL DEFAULT 0,
    turns_inserted     INTEGER NOT NULL DEFAULT 0,
    turns_skipped      INTEGER NOT NULL DEFAULT 0,
    artifacts_upserted INTEGER NOT NULL DEFAULT 0,
    status             TEXT NOT NULL DEFAULT 'ok',
    error              TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_sync_batches_time
    ON sync_batches (received_at DESC);
"""


def now_utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cst_day_and_month(ts_iso: str | None = None) -> tuple[str, str]:
    if ts_iso:
        try:
            d = dt.datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            local = d.astimezone(CST)
            return local.strftime("%Y-%m-%d"), local.strftime("%Y-%m")
        except Exception:
            pass
    local = dt.datetime.now(CST)
    return local.strftime("%Y-%m-%d"), local.strftime("%Y-%m")


def seconds_until_next_cst_midnight() -> int:
    now = dt.datetime.now(CST)
    nxt = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((nxt - now).total_seconds()))


def seconds_until_next_cst_month() -> int:
    now = dt.datetime.now(CST)
    if now.month == 12:
        nxt = now.replace(year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        nxt = now.replace(month=now.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((nxt - now).total_seconds()))


class MemoryHubDB:
    """Thread-safe SQLite store with WAL, FTS5 trigram search, and CDT traffic metering."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        daily_ingress_limit_bytes: int = 500 * 1024 * 1024,
        monthly_egress_warn_bytes: int = 5 * 1024 * 1024 * 1024,
        monthly_egress_limit_bytes: int = 10 * 1024 * 1024 * 1024,
        max_db_bytes: int = 10 * 1024 * 1024 * 1024,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.daily_ingress_limit_bytes = int(daily_ingress_limit_bytes)
        self.monthly_egress_warn_bytes = int(monthly_egress_warn_bytes)
        self.monthly_egress_limit_bytes = int(monthly_egress_limit_bytes)
        self.max_db_bytes = int(max_db_bytes)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def db_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return total

    def check_disk_budget(self) -> tuple[bool, int]:
        sz = self.db_size_bytes()
        return (sz < self.max_db_bytes, sz)

    def check_ingress_budget(self, incoming_wire_bytes: int) -> tuple[bool, int, int]:
        day, _ = cst_day_and_month()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(wire_bytes), 0) AS used FROM traffic_daily "
                "WHERE day_cst = ? AND direction = 'ingress'",
                (day,),
            ).fetchone()
            used = int(row["used"])
        allowed = (used + max(0, incoming_wire_bytes)) <= self.daily_ingress_limit_bytes
        return allowed, used, self.daily_ingress_limit_bytes

    def check_egress_budget(self) -> tuple[bool, int, int]:
        _, month = cst_day_and_month()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(wire_bytes), 0) AS used FROM traffic_daily "
                "WHERE month_cst = ? AND direction = 'egress'",
                (month,),
            ).fetchone()
            used = int(row["used"])
        allowed = used < self.monthly_egress_limit_bytes
        return allowed, used, self.monthly_egress_limit_bytes

    def record_traffic(
        self,
        *,
        device_id: str,
        direction: str,
        endpoint: str,
        wire_bytes: int,
        raw_bytes: int,
    ) -> None:
        day, month = cst_day_and_month()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO traffic_daily (day_cst, month_cst, device_id, direction, endpoint, req_count, wire_bytes, raw_bytes)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(day_cst, device_id, direction, endpoint) DO UPDATE SET
                    req_count  = req_count + 1,
                    wire_bytes = wire_bytes + excluded.wire_bytes,
                    raw_bytes  = raw_bytes + excluded.raw_bytes
                """,
                (day, month, device_id or "anonymous", direction, endpoint, max(0, wire_bytes), max(0, raw_bytes)),
            )

    def upsert_device(
        self,
        *,
        device_id: str,
        display_name: str = "",
        role: str = "write_only",
        platform: str = "",
        hostname: str = "",
        agent_version: str = "",
    ) -> None:
        now = now_utc_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (device_id, display_name, role, platform, hostname, agent_version, last_seen_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    display_name  = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE devices.display_name END,
                    role          = CASE WHEN excluded.role != '' THEN excluded.role ELSE devices.role END,
                    platform      = CASE WHEN excluded.platform != '' THEN excluded.platform ELSE devices.platform END,
                    hostname      = CASE WHEN excluded.hostname != '' THEN excluded.hostname ELSE devices.hostname END,
                    agent_version = CASE WHEN excluded.agent_version != '' THEN excluded.agent_version ELSE devices.agent_version END,
                    last_seen_at  = excluded.last_seen_at
                """,
                (device_id, display_name or device_id, role, platform, hostname, agent_version, now, now),
            )

    def ingest_batch(
        self,
        *,
        device_id: str,
        device_meta: dict[str, Any],
        conversations: list[dict[str, Any]],
        turns: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
        wire_bytes: int,
        raw_bytes: int,
        token_role: str = "write_only",
    ) -> dict[str, int]:
        now = now_utc_iso()
        turns_inserted = 0
        turns_skipped = 0
        artifacts_upserted = 0
        touched_convos: set[tuple[str, str, str]] = set()

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    """
                    INSERT INTO devices (device_id, display_name, role, platform, hostname, agent_version, last_seen_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(device_id) DO UPDATE SET
                        display_name  = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE devices.display_name END,
                        role          = excluded.role,
                        platform      = CASE WHEN excluded.platform != '' THEN excluded.platform ELSE devices.platform END,
                        hostname      = CASE WHEN excluded.hostname != '' THEN excluded.hostname ELSE devices.hostname END,
                        agent_version = CASE WHEN excluded.agent_version != '' THEN excluded.agent_version ELSE devices.agent_version END,
                        last_seen_at  = excluded.last_seen_at
                    """,
                    (
                        device_id,
                        str(device_meta.get("display_name") or device_id)[:120],
                        token_role,
                        str(device_meta.get("platform") or "")[:64],
                        str(device_meta.get("hostname") or "")[:120],
                        str(device_meta.get("agent_version") or "")[:64],
                        now,
                        now,
                    ),
                )

                for c in conversations:
                    source = str(c.get("source") or "unknown")[:32]
                    cid = str(c.get("conversation_id") or "")[:160]
                    if not cid:
                        continue
                    title = str(c.get("title") or "")[:300]
                    workspace = str(c.get("workspace") or "")[:500]
                    first_ts = str(c.get("first_ts") or "")[:40]
                    last_ts = str(c.get("last_ts") or "")[:40]
                    is_noise = 1 if c.get("is_noise") else 0
                    self._conn.execute(
                        """
                        INSERT INTO conversations (device_id, source, conversation_id, title, workspace, first_ts, last_ts, turn_count, is_noise, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        ON CONFLICT(device_id, source, conversation_id) DO UPDATE SET
                            title      = CASE WHEN excluded.title != '' THEN excluded.title ELSE conversations.title END,
                            workspace  = CASE WHEN excluded.workspace != '' THEN excluded.workspace ELSE conversations.workspace END,
                            first_ts   = CASE
                                WHEN conversations.first_ts = '' THEN excluded.first_ts
                                WHEN excluded.first_ts != '' AND excluded.first_ts < conversations.first_ts THEN excluded.first_ts
                                ELSE conversations.first_ts END,
                            last_ts    = CASE
                                WHEN excluded.last_ts > conversations.last_ts THEN excluded.last_ts
                                ELSE conversations.last_ts END,
                            is_noise   = MAX(conversations.is_noise, excluded.is_noise),
                            updated_at = excluded.updated_at
                        """,
                        (device_id, source, cid, title, workspace, first_ts, last_ts, is_noise, now),
                    )
                    touched_convos.add((device_id, source, cid))

                for t in turns:
                    source = str(t.get("source") or "unknown")[:32]
                    cid = str(t.get("conversation_id") or "")[:160]
                    role = str(t.get("role") or "unknown")[:32]
                    created_at = str(t.get("created_at") or now)[:40]
                    content = str(t.get("content") or "")
                    tools = t.get("tools")
                    media = t.get("media")
                    tools_json = json.dumps(tools if isinstance(tools, list) else [], ensure_ascii=False)
                    media_json = json.dumps(media if isinstance(media, list) else [], ensure_ascii=False)
                    seq = int(t.get("seq") or 0)
                    turn_key = str(t.get("turn_key") or "").strip()
                    if not turn_key:
                        h = hashlib.sha256(
                            f"{seq}|{role}|{created_at}|{content}|{tools_json}".encode("utf-8", errors="replace")
                        ).hexdigest()[:32]
                        turn_key = h
                    if not cid:
                        continue
                    day_cst, _ = cst_day_and_month(created_at)
                    raw_b = len(content.encode("utf-8")) + len(tools_json.encode("utf-8")) + len(media_json.encode("utf-8"))

                    # Ensure parent conversation row exists even if metadata wasn't sent separately.
                    self._conn.execute(
                        """
                        INSERT INTO conversations (device_id, source, conversation_id, title, workspace, first_ts, last_ts, turn_count, is_noise, updated_at)
                        VALUES (?, ?, ?, '', '', ?, ?, 0, 0, ?)
                        ON CONFLICT(device_id, source, conversation_id) DO UPDATE SET
                            first_ts   = CASE
                                WHEN conversations.first_ts = '' OR excluded.first_ts < conversations.first_ts THEN excluded.first_ts
                                ELSE conversations.first_ts END,
                            last_ts    = CASE
                                WHEN excluded.last_ts > conversations.last_ts THEN excluded.last_ts
                                ELSE conversations.last_ts END,
                            updated_at = excluded.updated_at
                        """,
                        (device_id, source, cid, created_at, created_at, now),
                    )
                    touched_convos.add((device_id, source, cid))

                    cur = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO turns
                            (device_id, source, conversation_id, turn_key, seq, role, created_at, day_cst, content, tools_json, media_json, raw_bytes, ingested_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (device_id, source, cid, turn_key, seq, role, created_at, day_cst, content, tools_json, media_json, raw_b, now),
                    )
                    if cur.rowcount == 1:
                        turns_inserted += 1
                    else:
                        turns_skipped += 1

                for dev_id, src, cid in touched_convos:
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET turn_count = (
                            SELECT COUNT(*) FROM turns
                            WHERE device_id = ? AND source = ? AND conversation_id = ?
                        )
                        WHERE device_id = ? AND source = ? AND conversation_id = ?
                        """,
                        (dev_id, src, cid, dev_id, src, cid),
                    )

                for a in artifacts:
                    source = str(a.get("source") or "agy_cli")[:32]
                    cid = str(a.get("conversation_id") or "")[:160]
                    name = str(a.get("name") or "")[:160]
                    content = str(a.get("content") or "")
                    if not cid or not name:
                        continue
                    sha = str(a.get("sha256") or hashlib.sha256(content.encode("utf-8")).hexdigest())[:64]
                    byte_size = len(content.encode("utf-8"))
                    cur = self._conn.execute(
                        """
                        INSERT INTO artifacts (device_id, source, conversation_id, name, sha256, content, byte_size, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(device_id, source, conversation_id, name) DO UPDATE SET
                            sha256     = excluded.sha256,
                            content    = excluded.content,
                            byte_size  = excluded.byte_size,
                            updated_at = excluded.updated_at
                        WHERE artifacts.sha256 != excluded.sha256
                        """,
                        (device_id, source, cid, name, sha, content, byte_size, now),
                    )
                    if cur.rowcount == 1:
                        artifacts_upserted += 1

                self._conn.execute(
                    """
                    INSERT INTO sync_batches (received_at, device_id, wire_bytes, raw_bytes, turns_inserted, turns_skipped, artifacts_upserted, status, error)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', '')
                    """,
                    (now, device_id, wire_bytes, raw_bytes, turns_inserted, turns_skipped, artifacts_upserted),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        return {
            "turns_inserted": turns_inserted,
            "turns_skipped": turns_skipped,
            "artifacts_upserted": artifacts_upserted,
            "conversations_touched": len(touched_convos),
        }

    def list_devices(self) -> list[dict[str, Any]]:
        day, month = cst_day_and_month()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT d.*,
                    (SELECT COUNT(*) FROM conversations c WHERE c.device_id = d.device_id AND c.is_noise = 0) AS conversation_count,
                    (SELECT COUNT(*) FROM turns t WHERE t.device_id = d.device_id) AS turn_count,
                    (SELECT COALESCE(SUM(wire_bytes), 0) FROM traffic_daily td WHERE td.device_id = d.device_id AND td.day_cst = ? AND td.direction = 'ingress') AS ingress_today_bytes,
                    (SELECT COALESCE(SUM(wire_bytes), 0) FROM traffic_daily td WHERE td.device_id = d.device_id AND td.month_cst = ? AND td.direction = 'ingress') AS ingress_month_bytes
                FROM devices d
                ORDER BY d.last_seen_at DESC
                """,
                (day, month),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_digest(
        self,
        *,
        day_cst: str,
        device_id: str = "",
        source: str = "",
        include_noise: bool = False,
        max_turns_per_convo: int = 20,
    ) -> dict[str, Any]:
        params: list[Any] = [day_cst]
        where = ["t.day_cst = ?"]
        if device_id:
            where.append("t.device_id = ?")
            params.append(device_id)
        if source:
            where.append("t.source = ?")
            params.append(source)
        if not include_noise:
            where.append("COALESCE(c.is_noise, 0) = 0")

        sql = f"""
            SELECT
                t.id, t.device_id, t.source, t.conversation_id, t.seq, t.role,
                t.created_at, t.content, t.tools_json, t.media_json,
                COALESCE(c.title, '') AS title,
                COALESCE(c.workspace, '') AS workspace,
                COALESCE(d.display_name, t.device_id) AS device_name
            FROM turns t
            LEFT JOIN conversations c
              ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
            LEFT JOIN devices d ON d.device_id = t.device_id
            WHERE {' AND '.join(where)}
            ORDER BY t.created_at ASC, t.seq ASC, t.id ASC
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            convo_map: dict[tuple[str, str, str], dict[str, Any]] = {}
            for r in rows:
                key = (r["device_id"], r["source"], r["conversation_id"])
                if key not in convo_map:
                    convo_map[key] = {
                        "device_id": r["device_id"],
                        "device_name": r["device_name"],
                        "source": r["source"],
                        "conversation_id": r["conversation_id"],
                        "title": r["title"],
                        "workspace": r["workspace"],
                        "first_ts": r["created_at"],
                        "last_ts": r["created_at"],
                        "user_turns": 0,
                        "assistant_turns": 0,
                        "tool_turns": 0,
                        "turns": [],
                        "artifacts": [],
                    }
                entry = convo_map[key]
                entry["last_ts"] = max(entry["last_ts"], r["created_at"])
                if r["role"] == "user":
                    entry["user_turns"] += 1
                elif r["role"] == "assistant":
                    entry["assistant_turns"] += 1
                else:
                    entry["tool_turns"] += 1
                entry["turns"].append(
                    {
                        "seq": r["seq"],
                        "role": r["role"],
                        "created_at": r["created_at"],
                        "content": r["content"],
                        "tools": json.loads(r["tools_json"] or "[]"),
                        "media": json.loads(r["media_json"] or "[]"),
                    }
                )

            # Attach artifact names for matched conversations.
            for (dev_id, src, cid), entry in convo_map.items():
                arows = self._conn.execute(
                    "SELECT name, byte_size, updated_at FROM artifacts WHERE device_id = ? AND source = ? AND conversation_id = ?",
                    (dev_id, src, cid),
                ).fetchall()
                entry["artifacts"] = [dict(a) for a in arows]
                if max_turns_per_convo > 0 and len(entry["turns"]) > max_turns_per_convo:
                    entry["turns_omitted"] = len(entry["turns"]) - max_turns_per_convo
                    # Keep first 3 turns for context + tail turns for latest outcome
                    head = entry["turns"][:3]
                    tail = entry["turns"][-(max_turns_per_convo - 3):]
                    entry["turns"] = head + tail

        conversations = sorted(convo_map.values(), key=lambda x: x["last_ts"], reverse=True)
        return {
            "date": day_cst,
            "conversation_count": len(conversations),
            "turn_count": len(rows),
            "conversations": conversations,
        }

    def list_conversations(
        self,
        *,
        device_id: str = "",
        source: str = "",
        day_cst: str = "",
        include_noise: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        where = ["1=1"]
        params: list[Any] = []
        if device_id:
            where.append("c.device_id = ?")
            params.append(device_id)
        if source:
            where.append("c.source = ?")
            params.append(source)
        if not include_noise:
            where.append("c.is_noise = 0")
        if day_cst:
            where.append(
                "EXISTS (SELECT 1 FROM turns t WHERE t.device_id = c.device_id AND t.source = c.source AND t.conversation_id = c.conversation_id AND t.day_cst = ?)"
            )
            params.append(day_cst)
        sql = f"""
            SELECT c.*, COALESCE(d.display_name, c.device_id) AS device_name,
                   (SELECT COUNT(*) FROM artifacts a WHERE a.device_id = c.device_id AND a.source = c.source AND a.conversation_id = c.conversation_id) AS artifact_count
            FROM conversations c
            LEFT JOIN devices d ON d.device_id = c.device_id
            WHERE {' AND '.join(where)}
            ORDER BY c.last_ts DESC
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(
        self,
        *,
        conversation_id: str,
        device_id: str = "",
        source: str = "",
        limit: int = 500,
    ) -> dict[str, Any] | None:
        where = ["c.conversation_id = ?"]
        params: list[Any] = [conversation_id]
        if device_id:
            where.append("c.device_id = ?")
            params.append(device_id)
        if source:
            where.append("c.source = ?")
            params.append(source)
        with self._lock:
            crow = self._conn.execute(
                f"""
                SELECT c.*, COALESCE(d.display_name, c.device_id) AS device_name
                FROM conversations c
                LEFT JOIN devices d ON d.device_id = c.device_id
                WHERE {' AND '.join(where)}
                ORDER BY c.last_ts DESC LIMIT 1
                """,
                params,
            ).fetchone()
            if not crow:
                return None
            trows = self._conn.execute(
                """
                SELECT seq, role, created_at, day_cst, content, tools_json, media_json
                FROM turns
                WHERE device_id = ? AND source = ? AND conversation_id = ?
                ORDER BY seq ASC, id ASC
                LIMIT ?
                """,
                (crow["device_id"], crow["source"], crow["conversation_id"], max(1, min(2000, limit))),
            ).fetchall()
            arows = self._conn.execute(
                """
                SELECT name, sha256, byte_size, updated_at, content
                FROM artifacts
                WHERE device_id = ? AND source = ? AND conversation_id = ?
                ORDER BY name ASC
                """,
                (crow["device_id"], crow["source"], crow["conversation_id"]),
            ).fetchall()

        result = dict(crow)
        result["turns"] = [
            {
                "seq": r["seq"],
                "role": r["role"],
                "created_at": r["created_at"],
                "day_cst": r["day_cst"],
                "content": r["content"],
                "tools": json.loads(r["tools_json"] or "[]"),
                "media": json.loads(r["media_json"] or "[]"),
            }
            for r in trows
        ]
        result["artifacts"] = [dict(a) for a in arows]
        return result

    def search(
        self,
        *,
        query: str,
        device_id: str = "",
        source: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        limit = max(1, min(100, int(limit)))
        extra_where: list[str] = ["COALESCE(c.is_noise, 0) = 0"]
        extra_params: list[Any] = []
        if device_id:
            extra_where.append("t.device_id = ?")
            extra_params.append(device_id)
        if source:
            extra_where.append("t.source = ?")
            extra_params.append(source)
        if date_from:
            extra_where.append("t.day_cst >= ?")
            extra_params.append(date_from)
        if date_to:
            extra_where.append("t.day_cst <= ?")
            extra_params.append(date_to)

        with self._lock:
            # FTS5 trigram requires >=3 chars; fall back to LIKE for 1-2 char queries.
            if len(q) >= 3:
                escaped = '"' + q.replace('"', '""') + '"'
                sql = f"""
                    SELECT
                        t.id, t.device_id, COALESCE(d.display_name, t.device_id) AS device_name,
                        t.source, t.conversation_id, COALESCE(c.title, '') AS title,
                        COALESCE(c.workspace, '') AS workspace,
                        t.seq, t.role, t.created_at, t.day_cst,
                        snippet(turns_fts, 0, '[', ']', '...', 32) AS snippet,
                        substr(t.content, 1, 500) AS preview
                    FROM turns_fts
                    JOIN turns t ON t.id = turns_fts.rowid
                    LEFT JOIN conversations c
                      ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                    LEFT JOIN devices d ON d.device_id = t.device_id
                    WHERE turns_fts MATCH ? AND {' AND '.join(extra_where)}
                    ORDER BY t.created_at DESC
                    LIMIT ?
                """
                rows = self._conn.execute(sql, [escaped, *extra_params, limit]).fetchall()
            else:
                like = f"%{q}%"
                sql = f"""
                    SELECT
                        t.id, t.device_id, COALESCE(d.display_name, t.device_id) AS device_name,
                        t.source, t.conversation_id, COALESCE(c.title, '') AS title,
                        COALESCE(c.workspace, '') AS workspace,
                        t.seq, t.role, t.created_at, t.day_cst,
                        substr(t.content, 1, 300) AS snippet,
                        substr(t.content, 1, 500) AS preview
                    FROM turns t
                    LEFT JOIN conversations c
                      ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                    LEFT JOIN devices d ON d.device_id = t.device_id
                    WHERE (t.content LIKE ? OR t.tools_json LIKE ?) AND {' AND '.join(extra_where)}
                    ORDER BY t.created_at DESC
                    LIMIT ?
                """
                rows = self._conn.execute(sql, [like, like, *extra_params, limit]).fetchall()
        return [dict(r) for r in rows]

    def get_traffic_summary(self) -> dict[str, Any]:
        day, month = cst_day_and_month()
        with self._lock:
            def _sum(where: str, params: tuple[Any, ...]) -> tuple[int, int, int]:
                r = self._conn.execute(
                    f"SELECT COALESCE(SUM(req_count),0), COALESCE(SUM(wire_bytes),0), COALESCE(SUM(raw_bytes),0) "
                    f"FROM traffic_daily WHERE {where}",
                    params,
                ).fetchone()
                return int(r[0]), int(r[1]), int(r[2])

            in_day_req, in_day_wire, in_day_raw = _sum("day_cst = ? AND direction = 'ingress'", (day,))
            in_mon_req, in_mon_wire, in_mon_raw = _sum("month_cst = ? AND direction = 'ingress'", (month,))
            eg_day_req, eg_day_wire, eg_day_raw = _sum("day_cst = ? AND direction = 'egress'", (day,))
            eg_mon_req, eg_mon_wire, eg_mon_raw = _sum("month_cst = ? AND direction = 'egress'", (month,))

            by_device_rows = self._conn.execute(
                """
                SELECT device_id, direction,
                       SUM(CASE WHEN day_cst = ? THEN wire_bytes ELSE 0 END) AS today_wire_bytes,
                       SUM(wire_bytes) AS month_wire_bytes,
                       SUM(raw_bytes) AS month_raw_bytes,
                       SUM(req_count) AS month_requests
                FROM traffic_daily
                WHERE month_cst = ?
                GROUP BY device_id, direction
                ORDER BY month_wire_bytes DESC
                """,
                (day, month),
            ).fetchall()

            recent_batches = self._conn.execute(
                "SELECT * FROM sync_batches ORDER BY id DESC LIMIT 20"
            ).fetchall()

            totals = self._conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM devices) AS devices,
                    (SELECT COUNT(*) FROM conversations WHERE is_noise = 0) AS conversations,
                    (SELECT COUNT(*) FROM turns) AS turns,
                    (SELECT COUNT(*) FROM artifacts) AS artifacts
                """
            ).fetchone()

        db_bytes = self.db_size_bytes()
        return {
            "day_cst": day,
            "month_cst": month,
            "storage": {
                "db_bytes": db_bytes,
                "max_db_bytes": self.max_db_bytes,
                "usage_pct": round(db_bytes / max(1, self.max_db_bytes) * 100, 3),
                "totals": dict(totals),
            },
            "ingress": {
                "today_requests": in_day_req,
                "today_wire_bytes": in_day_wire,
                "today_raw_bytes": in_day_raw,
                "month_requests": in_mon_req,
                "month_wire_bytes": in_mon_wire,
                "month_raw_bytes": in_mon_raw,
                "daily_limit_bytes": self.daily_ingress_limit_bytes,
            },
            "egress": {
                "today_requests": eg_day_req,
                "today_wire_bytes": eg_day_wire,
                "today_raw_bytes": eg_day_raw,
                "month_requests": eg_mon_req,
                "month_wire_bytes": eg_mon_wire,
                "month_raw_bytes": eg_mon_raw,
                "monthly_warn_bytes": self.monthly_egress_warn_bytes,
                "monthly_limit_bytes": self.monthly_egress_limit_bytes,
                "cdt_warn_triggered": eg_mon_wire >= self.monthly_egress_warn_bytes,
                "cdt_hard_blocked": eg_mon_wire >= self.monthly_egress_limit_bytes,
            },
            "by_device": [dict(r) for r in by_device_rows],
            "recent_batches": [dict(r) for r in recent_batches],
        }

    def get_daily_stats(
        self,
        *,
        days: int = 30,
        device_id: str = "",
        source: str = "",
    ) -> dict[str, Any]:
        days = max(1, min(365, int(days)))
        today_dt = dt.datetime.now(CST).date()
        start_dt = today_dt - dt.timedelta(days=days - 1)
        day_keys = [(start_dt + dt.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
        start_day = day_keys[0]
        end_day = day_keys[-1]

        day_map: dict[str, dict[str, Any]] = {
            d: {
                "day_cst": d,
                "conversations": 0,
                "turns": 0,
                "user_turns": 0,
                "assistant_turns": 0,
                "tool_error_turns": 0,
                "artifacts": 0,
                "ingress_wire_bytes": 0,
                "egress_wire_bytes": 0,
            }
            for d in day_keys
        }

        turn_where = ["t.day_cst >= ?", "t.day_cst <= ?", "COALESCE(c.is_noise, 0) = 0"]
        turn_params: list[Any] = [start_day, end_day]
        if device_id:
            turn_where.append("t.device_id = ?")
            turn_params.append(device_id)
        if source:
            turn_where.append("t.source = ?")
            turn_params.append(source)
        turn_where_sql = " AND ".join(turn_where)

        start_utc_iso = (start_dt - dt.timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
        art_where = ["a.updated_at >= ?", "COALESCE(c.is_noise, 0) = 0"]
        art_params: list[Any] = [start_utc_iso]
        if device_id:
            art_where.append("a.device_id = ?")
            art_params.append(device_id)
        if source:
            art_where.append("a.source = ?")
            art_params.append(source)

        tr_where = ["td.day_cst >= ?", "td.day_cst <= ?"]
        tr_params: list[Any] = [start_day, end_day]
        if device_id:
            tr_where.append("td.device_id = ?")
            tr_params.append(device_id)
        tr_where_sql = " AND ".join(tr_where)

        with self._lock:
            daily_turn_rows = self._conn.execute(
                f"""
                SELECT
                    t.day_cst,
                    COUNT(DISTINCT (t.device_id || char(31) || t.source || char(31) || t.conversation_id)) AS conversations,
                    COUNT(*) AS turns,
                    SUM(CASE WHEN t.role = 'user' THEN 1 ELSE 0 END) AS user_turns,
                    SUM(CASE WHEN t.role = 'assistant' THEN 1 ELSE 0 END) AS assistant_turns,
                    SUM(CASE WHEN t.role = 'tool_error' THEN 1 ELSE 0 END) AS tool_error_turns
                FROM turns t
                LEFT JOIN conversations c
                  ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                WHERE {turn_where_sql}
                GROUP BY t.day_cst
                """,
                turn_params,
            ).fetchall()

            for r in daily_turn_rows:
                entry = day_map.get(r["day_cst"])
                if entry is not None:
                    entry["conversations"] = int(r["conversations"] or 0)
                    entry["turns"] = int(r["turns"] or 0)
                    entry["user_turns"] = int(r["user_turns"] or 0)
                    entry["assistant_turns"] = int(r["assistant_turns"] or 0)
                    entry["tool_error_turns"] = int(r["tool_error_turns"] or 0)

            art_rows = self._conn.execute(
                f"""
                SELECT a.updated_at
                FROM artifacts a
                LEFT JOIN conversations c
                  ON c.device_id = a.device_id AND c.source = a.source AND c.conversation_id = a.conversation_id
                WHERE {' AND '.join(art_where)}
                """,
                art_params,
            ).fetchall()
            for r in art_rows:
                art_day, _ = cst_day_and_month(r["updated_at"])
                entry = day_map.get(art_day)
                if entry is not None:
                    entry["artifacts"] += 1

            daily_traffic_rows = self._conn.execute(
                f"""
                SELECT
                    td.day_cst,
                    SUM(CASE WHEN td.direction = 'ingress' THEN td.wire_bytes ELSE 0 END) AS ingress_wire_bytes,
                    SUM(CASE WHEN td.direction = 'egress' THEN td.wire_bytes ELSE 0 END) AS egress_wire_bytes
                FROM traffic_daily td
                WHERE {tr_where_sql}
                GROUP BY td.day_cst
                """,
                tr_params,
            ).fetchall()
            for r in daily_traffic_rows:
                entry = day_map.get(r["day_cst"])
                if entry is not None:
                    entry["ingress_wire_bytes"] = int(r["ingress_wire_bytes"] or 0)
                    entry["egress_wire_bytes"] = int(r["egress_wire_bytes"] or 0)

            dev_turn_rows = self._conn.execute(
                f"""
                SELECT
                    t.device_id,
                    COALESCE(d.display_name, t.device_id) AS display_name,
                    COUNT(DISTINCT (t.source || char(31) || t.conversation_id)) AS conversations,
                    COUNT(*) AS turns
                FROM turns t
                LEFT JOIN conversations c
                  ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                LEFT JOIN devices d ON d.device_id = t.device_id
                WHERE {turn_where_sql}
                GROUP BY t.device_id
                """,
                turn_params,
            ).fetchall()

            dev_ingress_rows = self._conn.execute(
                f"""
                SELECT
                    td.device_id,
                    COALESCE(d.display_name, td.device_id) AS display_name,
                    COALESCE(SUM(td.wire_bytes), 0) AS ingress_wire_bytes
                FROM traffic_daily td
                LEFT JOIN devices d ON d.device_id = td.device_id
                WHERE {tr_where_sql} AND td.direction = 'ingress'
                GROUP BY td.device_id
                """,
                tr_params,
            ).fetchall()

            dev_map: dict[str, dict[str, Any]] = {}
            for r in dev_turn_rows:
                dev_map[r["device_id"]] = {
                    "device_id": r["device_id"],
                    "display_name": r["display_name"],
                    "conversations": int(r["conversations"] or 0),
                    "turns": int(r["turns"] or 0),
                    "ingress_wire_bytes": 0,
                }
            for r in dev_ingress_rows:
                dev_id = r["device_id"]
                ing_b = int(r["ingress_wire_bytes"] or 0)
                if dev_id in dev_map:
                    dev_map[dev_id]["ingress_wire_bytes"] = ing_b
                elif not source and ing_b > 0 and dev_id != "anonymous":
                    dev_map[dev_id] = {
                        "device_id": dev_id,
                        "display_name": r["display_name"],
                        "conversations": 0,
                        "turns": 0,
                        "ingress_wire_bytes": ing_b,
                    }

            by_device = sorted(
                dev_map.values(),
                key=lambda x: (-x["turns"], -x["ingress_wire_bytes"], x["device_id"]),
            )

            source_rows = self._conn.execute(
                f"""
                SELECT
                    t.source,
                    COUNT(DISTINCT (t.device_id || char(31) || t.conversation_id)) AS conversations,
                    COUNT(*) AS turns
                FROM turns t
                LEFT JOIN conversations c
                  ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                WHERE {turn_where_sql}
                GROUP BY t.source
                ORDER BY turns DESC, t.source ASC
                """,
                turn_params,
            ).fetchall()
            by_source = [
                {
                    "source": r["source"],
                    "conversations": int(r["conversations"] or 0),
                    "turns": int(r["turns"] or 0),
                }
                for r in source_rows
            ]

            today_turn_where = ["t.day_cst = ?", "COALESCE(c.is_noise, 0) = 0"]
            today_turn_params: list[Any] = [end_day]
            if device_id:
                today_turn_where.append("t.device_id = ?")
                today_turn_params.append(device_id)
            if source:
                today_turn_where.append("t.source = ?")
                today_turn_params.append(source)

            active_dev_rows = self._conn.execute(
                f"""
                SELECT DISTINCT t.device_id
                FROM turns t
                LEFT JOIN conversations c
                  ON c.device_id = t.device_id AND c.source = t.source AND c.conversation_id = t.conversation_id
                WHERE {' AND '.join(today_turn_where)}
                """,
                today_turn_params,
            ).fetchall()
            active_dev_set = {r["device_id"] for r in active_dev_rows}

            if not source:
                tr_today_where = ["day_cst = ?", "direction = 'ingress'", "device_id != 'anonymous'"]
                tr_today_params: list[Any] = [end_day]
                if device_id:
                    tr_today_where.append("device_id = ?")
                    tr_today_params.append(device_id)
                for r in self._conn.execute(
                    f"SELECT DISTINCT device_id FROM traffic_daily WHERE {' AND '.join(tr_today_where)}",
                    tr_today_params,
                ).fetchall():
                    active_dev_set.add(r["device_id"])

            totals_row = self._conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM devices) AS devices,
                    (SELECT COUNT(*) FROM conversations WHERE is_noise = 0) AS conversations,
                    (SELECT COUNT(*) FROM turns) AS turns,
                    (SELECT COUNT(*) FROM artifacts) AS artifacts
                """
            ).fetchone()

        db_bytes = self.db_size_bytes()
        today_entry = day_map[end_day]
        return {
            "range_days": days,
            "start_day_cst": start_day,
            "end_day_cst": end_day,
            "days": [day_map[d] for d in day_keys],
            "by_device": by_device,
            "by_source": by_source,
            "today": {
                "day_cst": end_day,
                "conversations": today_entry["conversations"],
                "turns": today_entry["turns"],
                "artifacts": today_entry["artifacts"],
                "ingress_wire_bytes": today_entry["ingress_wire_bytes"],
                "egress_wire_bytes": today_entry["egress_wire_bytes"],
                "active_devices": len(active_dev_set),
            },
            "totals": {
                "devices": int(totals_row["devices"]),
                "conversations": int(totals_row["conversations"]),
                "turns": int(totals_row["turns"]),
                "artifacts": int(totals_row["artifacts"]),
                "db_bytes": db_bytes,
                "max_db_bytes": self.max_db_bytes,
            },
        }

    def backup_to(self, dest_path: str | Path) -> Path:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        with self._lock:
            dst_conn = sqlite3.connect(str(tmp))
            try:
                self._conn.backup(dst_conn)
                chk = dst_conn.execute("PRAGMA integrity_check").fetchone()
                if not chk or chk[0] != "ok":
                    raise RuntimeError(f"backup integrity check failed: {chk}")
            finally:
                dst_conn.close()
        os.replace(tmp, dest)
        os.chmod(dest, 0o600)
        return dest
