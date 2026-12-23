#!/usr/bin/env python3
"""Deployment, device token provisioning, agent installation, release builder, and backup manager."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import secrets
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from hub.db import MemoryHubDB

MANAGED_AGENT_FILES = ["__init__.py", "cursors.py", "parsers.py", "client.py", "run.py"]


def _write_secure(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _load_tokens(path: Path) -> dict:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema_version": 1, "tokens": []}


def cmd_add_device(args: argparse.Namespace) -> int:
    tokens_path = Path(args.config_dir) / "tokens.json"
    data = _load_tokens(tokens_path)
    prefix = "mh_adm_" if args.role == "admin" else "mh_w_"
    existing = next((t for t in data["tokens"] if t["device_id"] == args.device), None)
    if existing and not args.rotate:
        tok = existing["token"]
        existing["display_name"] = args.name or existing["display_name"]
        existing["role"] = args.role
    else:
        tok = prefix + secrets.token_urlsafe(32)
        if existing:
            existing["token"] = tok
            existing["display_name"] = args.name or existing["display_name"]
            existing["role"] = args.role
        else:
            data["tokens"].append(
                {
                    "device_id": args.device,
                    "display_name": args.name or args.device,
                    "role": args.role,
                    "token": tok,
                }
            )

    _write_secure(tokens_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    env_path = Path(args.config_dir) / f"{args.device}-agent.env"
    env_lines = [
        f"MEMORY_HUB_URL={args.hub_url}",
        f"MEMORY_HUB_TOKEN={tok}",
        f'MEMORY_HUB_DEVICE_NAME="{args.name or args.device}"',
        "MEMORY_HUB_SOURCES=agy_cli,codex,claude",
        "MEMORY_HUB_LOOKBACK_DAYS=14",
        "MEMORY_HUB_INTERVAL_SECONDS=1800",
        "MEMORY_HUB_AUTO_UPDATE=0",
    ]
    _write_secure(env_path, "\n".join(env_lines) + "\n")
    print(f"Updated {tokens_path} (chmod 600)")
    print(f"Wrote agent env: {env_path} (chmod 600, role={args.role})")
    return 0


def cmd_install_agent(args: argparse.Namespace) -> int:
    dest = Path(args.dest).expanduser().resolve()
    agent_code_dest = dest / "src" / "agent"
    agent_code_dest.mkdir(parents=True, exist_ok=True)
    src_init = dest / "src" / "__init__.py"
    if not src_init.exists():
        src_init.write_text('"""Kata Memory Hub source package."""\n', encoding="utf-8")
    for fname in MANAGED_AGENT_FILES:
        shutil.copy2(SRC_DIR / "agent" / fname, agent_code_dest / fname)
    os.chmod(agent_code_dest / "run.py", 0o755)

    if args.env_file:
        src_env = Path(args.env_file).expanduser().resolve()
        dst_env = dest / "agent" / ".env"
        dst_env.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_env, dst_env)
        os.chmod(dst_env, 0o600)

    if args.systemd_user:
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit_text = (ROOT / "deploy" / "memory-hub-agent.service").read_text(encoding="utf-8")
        unit_text = unit_text.replace("__AGENT_ROOT__", str(dest))
        unit_path = unit_dir / "memory-hub-agent.service"
        unit_path.write_text(unit_text, encoding="utf-8")
        print(f"Installed systemd user unit: {unit_path}")
        print("Next: systemctl --user daemon-reload && systemctl --user enable --now memory-hub-agent")

    print(f"Installed Memory Hub agent into {dest}")
    return 0


def cmd_build_release(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files_meta: dict[str, dict] = {}
    hash_parts: list[str] = []
    for fname in sorted(MANAGED_AGENT_FILES):
        src = SRC_DIR / "agent" / fname
        raw = src.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        (out_dir / fname).write_bytes(raw)
        files_meta[fname] = {"sha256": sha, "size": len(raw)}
        hash_parts.append(f"{fname}:{sha}\n")
    version = hashlib.sha256("".join(hash_parts).encode("utf-8")).hexdigest()[:16]
    manifest = {
        "schema_version": 1,
        "version": version,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": files_meta,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Built client release {version} in {out_dir}")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    db = MemoryHubDB(Path(args.data_dir) / "memory_hub.sqlite")
    try:
        stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d_%H%M%S")
        backup_dir = Path(args.backup_dir)
        dest = db.backup_to(backup_dir / f"memory_hub_{stamp}.sqlite")
        print(f"Backup verified OK: {dest} ({dest.stat().st_size} bytes)")
        # Retain latest N backups
        all_baks = sorted(backup_dir.glob("memory_hub_*.sqlite"), reverse=True)
        for old in all_baks[args.keep:]:
            old.unlink(missing_ok=True)
            print(f"Pruned old backup: {old.name}")
    finally:
        db.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Memory Hub deployment & maintenance manager")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add-device", help="Provision or update a device token and .env file")
    p_add.add_argument("--device", required=True, help="Stable device ID (e.g., workstation, gpu-node-01)")
    p_add.add_argument("--name", default="", help="Human-friendly display name")
    p_add.add_argument("--role", choices=("admin", "write_only"), default="write_only")
    p_add.add_argument("--hub-url", default=os.environ.get("MEMORY_HUB_URL", "http://127.0.0.1:1112"))
    p_add.add_argument("--config-dir", default=str(ROOT / "config"))
    p_add.add_argument("--rotate", action="store_true", help="Rotate existing token")

    p_inst = sub.add_parser("install-agent", help="Install lightweight agent into a target directory")
    p_inst.add_argument("--dest", required=True, help="Target directory (e.g., ~/memory-hub-agent)")
    p_inst.add_argument("--env-file", default="", help="Path to generated <device>-agent.env")
    p_inst.add_argument("--systemd-user", action="store_true", help="Install ~/.config/systemd/user/memory-hub-agent.service")

    p_rel = sub.add_parser("build-release", help="Build SHA-256 verified client-release bundle")
    p_rel.add_argument("--out-dir", default=str(ROOT / "client-release"))

    p_bak = sub.add_parser("backup", help="Run verified online SQLite backup")
    p_bak.add_argument("--data-dir", default=str(ROOT / "data"))
    p_bak.add_argument("--backup-dir", default=str(ROOT / "backups"))
    p_bak.add_argument("--keep", type=int, default=30)

    args = parser.parse_args(argv)
    return {
        "add-device": cmd_add_device,
        "install-agent": cmd_install_agent,
        "build-release": cmd_build_release,
        "backup": cmd_backup,
    }[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
