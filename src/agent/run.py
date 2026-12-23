#!/usr/bin/env python3
"""Entrypoint for Memory Hub multi-device incremental collector agent."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path

# Support running as `python3 src/agent/run.py`, `PYTHONPATH=src python3 -m agent.run`, or `python3 -m src.agent.run`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.client import load_dotenv, run_daemon, run_sync_once
else:
    from .client import load_dotenv, run_daemon, run_sync_once


def main(argv: list[str] | None = None) -> int:
    agent_dir = Path(__file__).resolve().parent
    pkg_parent = agent_dir.parent
    repo_root = pkg_parent.parent if pkg_parent.name == "src" else pkg_parent
    runtime_agent_dir = (repo_root / "agent") if pkg_parent.name == "src" else agent_dir
    parser = argparse.ArgumentParser(description="Memory Hub incremental agent")
    parser.add_argument("--env", default=str(runtime_agent_dir / ".env"), help="Path to .env file")
    parser.add_argument("--once", action="store_true", help="Run a single sync pass and exit")
    parser.add_argument("--dry-run", action="store_true", help="Scan & measure batch size without uploading or saving cursors")
    parser.add_argument("--daemon", action="store_true", help="Run continuously on interval")
    parser.add_argument("--hub-url", default="", help="Override MEMORY_HUB_URL")
    parser.add_argument("--token", default="", help="Override MEMORY_HUB_TOKEN")
    parser.add_argument("--device-name", default="", help="Override MEMORY_HUB_DEVICE_NAME")
    parser.add_argument("--home", default="", help="Override user home directory to scan (useful under secondary agy profiles)")
    parser.add_argument("--state-dir", default="", help="Override cursor state directory")
    parser.add_argument("--sources", default="", help="Comma-separated sources (agy_cli,codex,claude)")
    parser.add_argument("--lookback-days", type=int, default=-1, help="Only scan files modified within N days (0=all)")
    parser.add_argument("--interval", type=int, default=-1, help="Sync interval seconds in daemon mode")
    args = parser.parse_args(argv)

    load_dotenv(Path(args.env))

    hub_url = args.hub_url or os.environ.get("MEMORY_HUB_URL", "http://127.0.0.1:1112")
    token = args.token or os.environ.get("MEMORY_HUB_TOKEN", "")
    device_name = args.device_name or os.environ.get("MEMORY_HUB_DEVICE_NAME", socket.gethostname())
    home = Path(args.home or os.environ.get("MEMORY_HUB_SCAN_HOME") or os.path.expanduser("~"))
    state_dir = Path(args.state_dir or os.environ.get("MEMORY_HUB_STATE_DIR") or (runtime_agent_dir / "state"))
    src_str = args.sources or os.environ.get("MEMORY_HUB_SOURCES", "agy_cli,codex,claude")
    sources = {s.strip() for s in src_str.split(",") if s.strip()}
    lookback_days = args.lookback_days if args.lookback_days >= 0 else int(os.environ.get("MEMORY_HUB_LOOKBACK_DAYS", "14"))
    interval = args.interval if args.interval > 0 else int(os.environ.get("MEMORY_HUB_INTERVAL_SECONDS", "1800"))

    if not args.dry_run and not token:
        sys.stderr.write("ERROR: MEMORY_HUB_TOKEN is required (set in .env or --token)\n")
        return 2

    if args.daemon:
        return run_daemon(
            hub_url=hub_url,
            token=token,
            device_name=device_name,
            home=home,
            state_dir=state_dir,
            sources=sources,
            lookback_days=lookback_days,
            interval_seconds=interval,
            agent_dir=agent_dir,
        )

    res = run_sync_once(
        hub_url=hub_url,
        token=token,
        device_name=device_name,
        home=home,
        state_dir=state_dir,
        sources=sources,
        lookback_days=lookback_days,
        dry_run=args.dry_run,
        agent_dir=agent_dir,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
