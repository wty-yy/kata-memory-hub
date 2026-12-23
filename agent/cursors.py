"""Atomic byte-offset cursor persistence for zero-reupload incremental scanning."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class CursorStore:
    """Tracks per-file (inode, byte_offset, seq, metadata) and artifact sha256 hashes."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.files: dict[str, dict[str, Any]] = {}
        self.artifacts: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data.get("files"), dict):
                self.files = data["files"]
            if isinstance(data.get("artifacts"), dict):
                self.artifacts = data["artifacts"]
        except Exception:
            self.files = {}
            self.artifacts = {}

    def get_file(self, realpath: str, st: os.stat_result) -> tuple[int, int, dict[str, Any]]:
        """Return (byte_offset, next_seq, meta) for a file, resetting if rotated/truncated."""
        rec = self.files.get(realpath)
        if not rec:
            return 0, 1, {}
        saved_inode = rec.get("inode")
        saved_offset = int(rec.get("offset", 0))
        if saved_inode != st.st_ino or st.st_size < saved_offset:
            return 0, 1, {}
        return saved_offset, int(rec.get("next_seq", 1)), dict(rec.get("meta") or {})

    def set_file(self, realpath: str, st: os.stat_result, offset: int, next_seq: int, meta: dict[str, Any]) -> None:
        self.files[realpath] = {
            "inode": st.st_ino,
            "size": st.st_size,
            "mtime": st.st_mtime,
            "offset": offset,
            "next_seq": next_seq,
            "meta": meta,
        }

    def artifact_unchanged(self, key: str, sha256: str) -> bool:
        return self.artifacts.get(key) == sha256

    def mark_artifact(self, key: str, sha256: str) -> None:
        self.artifacts[key] = sha256

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"schema_version": 1, "files": self.files, "artifacts": self.artifacts},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        fd, tmp_name = tempfile.mkstemp(prefix=".cursors.", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
