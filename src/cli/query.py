#!/usr/bin/env python3
"""Transparent CLI query tool for Memory Hub (daily digest, FTS5 search, traffic, and Markdown export)."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CST = dt.timezone(dt.timedelta(hours=8))


def _load_env() -> None:
    cli_dir = Path(__file__).resolve().parent
    pkg_parent = cli_dir.parent
    root = pkg_parent.parent if pkg_parent.name == "src" else pkg_parent
    for candidate in (root / "cli" / ".env", root / "agent" / ".env"):
        if not candidate.is_file():
            continue
        for raw in candidate.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            os.environ.setdefault(k.strip(), v)


def api_get(hub_url: str, token: str, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    qs = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v})
    url = f"{hub_url.rstrip('/')}{path}" + (f"?{qs}" if qs else "")
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code}: {body}")


def fmt_bytes(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1000 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1000.0
    return f"{n} B"


def fmt_local_hm(ts_iso: str) -> str:
    try:
        d = dt.datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(CST).strftime("%m-%d %H:%M")
    except Exception:
        return ts_iso[:16]


def render_diary_digest(data: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# Memory Hub Digest — {data['date']} (conversations={data['conversation_count']}, turns={data['turn_count']})",
        "",
    ]
    by_device: dict[str, list[dict[str, Any]]] = {}
    for c in data.get("conversations", []):
        by_device.setdefault(f"{c['device_name']} ({c['device_id']})", []).append(c)

    if not by_device:
        lines.append("(No matching conversations on target date)")
        return "\n".join(lines)

    for dev_label, convos in by_device.items():
        lines.append(f"==================== {dev_label} ====================")
        for idx, c in enumerate(convos, 1):
            ws = c.get("workspace") or "-"
            title = c.get("title") or "(untitled)"
            lines.append(
                f"\n--- [{idx}] [{c['source']}] {c['conversation_id']} | title={title!r} | ws={ws} "
                f"| U={c['user_turns']} A={c['assistant_turns']} | last={fmt_local_hm(c['last_ts'])} ---"
            )
            if c.get("artifacts"):
                anames = ", ".join(a["name"] for a in c["artifacts"])
                lines.append(f"  Artifacts: {anames}")
            for t in c.get("turns", []):
                tag = {"user": "U", "assistant": "A", "tool_error": "ERR"}.get(t["role"], t["role"].upper())
                body = " ".join((t.get("content") or "").split())
                if len(body) > 360:
                    body = body[:360] + "..."
                tools = t.get("tools") or []
                tool_str = ""
                if tools:
                    tnames = ", ".join(x.get("name", "") for x in tools[:5])
                    if len(tools) > 5:
                        tnames += f" (+{len(tools) - 5})"
                    tool_str = f" [tools: {tnames}]"
                lines.append(f"  {tag} [{fmt_local_hm(t['created_at'])}]: {body}{tool_str}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    _load_env()
    parser = argparse.ArgumentParser(description="Query Memory Hub")
    parser.add_argument("--hub-url", default=os.environ.get("MEMORY_HUB_URL", "http://127.0.0.1:1112"))
    parser.add_argument("--token", default=os.environ.get("MEMORY_HUB_ADMIN_TOKEN") or os.environ.get("MEMORY_HUB_TOKEN", ""))

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dig = sub.add_parser("digest", help="Daily conversation digest across all devices")
    p_dig.add_argument("--date", default=dt.datetime.now(CST).strftime("%Y-%m-%d"))
    p_dig.add_argument("--device", default="")
    p_dig.add_argument("--source", default="")
    p_dig.add_argument("--max-turns", type=int, default=20)
    p_dig.add_argument("--format", choices=("diary", "json"), default="diary")

    p_sea = sub.add_parser("search", help="Full-text search across all synced conversations")
    p_sea.add_argument("query")
    p_sea.add_argument("--device", default="")
    p_sea.add_argument("--source", default="")
    p_sea.add_argument("--from", dest="date_from", default="")
    p_sea.add_argument("--to", dest="date_to", default="")
    p_sea.add_argument("--limit", type=int, default=20)
    p_sea.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Show a full conversation and its artifacts")
    p_show.add_argument("conversation_id")
    p_show.add_argument("--device", default="")
    p_show.add_argument("--source", default="")
    p_show.add_argument("--json", action="store_true")

    sub.add_parser("devices", help="List connected devices and upload counts")
    sub.add_parser("traffic", help="Show CDT ingress/egress traffic ledger and DB usage")

    p_exp = sub.add_parser("export-md", help="Export a day's conversations to transparent Markdown files")
    p_exp.add_argument("--date", default=dt.datetime.now(CST).strftime("%Y-%m-%d"))
    p_exp.add_argument("--out", required=True, help="Output directory")

    args = parser.parse_args(argv)
    if not args.token:
        raise SystemExit("ERROR: admin token required (--token or MEMORY_HUB_ADMIN_TOKEN / MEMORY_HUB_TOKEN)")

    if args.cmd == "digest":
        data = api_get(
            args.hub_url,
            args.token,
            "/api/v1/digest",
            {
                "date": args.date,
                "device": args.device,
                "source": args.source,
                "max_turns": str(args.max_turns),
            },
        )
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(render_diary_digest(data))
        return 0

    if args.cmd == "search":
        data = api_get(
            args.hub_url,
            args.token,
            "/api/v1/search",
            {
                "q": args.query,
                "device": args.device,
                "source": args.source,
                "from": args.date_from,
                "to": args.date_to,
                "limit": str(args.limit),
            },
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        print(f"Search {args.query!r}: {data['count']} hits")
        for i, h in enumerate(data.get("hits", []), 1):
            print(
                f"{i:2d}. [{h['day_cst']} {fmt_local_hm(h['created_at'])}] "
                f"{h['device_name']}/{h['source']} {h['conversation_id'][:12]} ({h['role']}) | {h['title']}"
            )
            snip = " ".join((h.get("snippet") or h.get("preview") or "").split())
            print(f"    {snip[:240]}")
        return 0

    if args.cmd == "show":
        data = api_get(
            args.hub_url,
            args.token,
            f"/api/v1/conversations/{urllib.parse.quote(args.conversation_id, safe='')}",
            {"device": args.device, "source": args.source},
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        print(f"# {data.get('title') or data['conversation_id']}")
        print(f"Device: {data['device_name']} ({data['device_id']}) | Source: {data['source']} | Workspace: {data.get('workspace') or '-'}")
        print(f"Range: {data.get('first_ts')} .. {data.get('last_ts')} | Turns: {len(data.get('turns', []))}\n")
        for t in data.get("turns", []):
            print(f"### [{t['role'].upper()}] {fmt_local_hm(t['created_at'])}")
            if t.get("content"):
                print(t["content"])
            if t.get("tools"):
                for tc in t["tools"]:
                    print(f"- tool `{tc.get('name')}` {tc.get('target', '')}")
            print()
        if data.get("artifacts"):
            print("## Artifacts")
            for a in data["artifacts"]:
                print(f"- `{a['name']}` ({fmt_bytes(a['byte_size'])})")
        return 0

    if args.cmd == "devices":
        data = api_get(args.hub_url, args.token, "/api/v1/devices")
        for d in data.get("devices", []):
            print(
                f"{d['device_id']:18s} | {d['display_name']:16s} | role={d['role']:10s} "
                f"| convos={d['conversation_count']:4d} turns={d['turn_count']:6d} "
                f"| in_today={fmt_bytes(d['ingress_today_bytes']):>9s} in_mon={fmt_bytes(d['ingress_month_bytes']):>9s} "
                f"| seen={d['last_seen_at']}"
            )
        return 0

    if args.cmd == "traffic":
        data = api_get(args.hub_url, args.token, "/api/v1/traffic")
        st = data["storage"]
        ing = data["ingress"]
        eg = data["egress"]
        print(f"Date: {data['day_cst']} (Month: {data['month_cst']})")
        print(
            f"Storage: {fmt_bytes(st['db_bytes'])} / {fmt_bytes(st['max_db_bytes'])} ({st['usage_pct']}%) "
            f"| devices={st['totals']['devices']} convos={st['totals']['conversations']} turns={st['totals']['turns']} artifacts={st['totals']['artifacts']}"
        )
        print(
            f"Ingress (upload): today={fmt_bytes(ing['today_wire_bytes'])} (raw {fmt_bytes(ing['today_raw_bytes'])}) "
            f"| month={fmt_bytes(ing['month_wire_bytes'])} | daily_cap={fmt_bytes(ing['daily_limit_bytes'])}"
        )
        print(
            f"Egress  (CDT)   : today={fmt_bytes(eg['today_wire_bytes'])} (raw {fmt_bytes(eg['today_raw_bytes'])}) "
            f"| month={fmt_bytes(eg['month_wire_bytes'])} / hard_cap={fmt_bytes(eg['monthly_limit_bytes'])} "
            f"| warn={eg['cdt_warn_triggered']} blocked={eg['cdt_hard_blocked']}"
        )
        return 0

    if args.cmd == "export-md":
        data = api_get(args.hub_url, args.token, "/api/v1/digest", {"date": args.date, "max_turns": "500"})
        out_dir = Path(args.out) / args.date
        out_dir.mkdir(parents=True, exist_ok=True)
        for c in data.get("conversations", []):
            safe_cid = c["conversation_id"].replace("/", "_")[:48]
            fname = f"{c['device_id']}_{c['source']}_{safe_cid}.md"
            lines = [
                f"# {c.get('title') or c['conversation_id']}",
                "",
                f"- Device: `{c['device_name']}` (`{c['device_id']}`)",
                f"- Source: `{c['source']}`",
                f"- Workspace: `{c.get('workspace') or '-'}`",
                f"- Window: `{c['first_ts']}` .. `{c['last_ts']}`",
                "",
            ]
            for t in c.get("turns", []):
                lines.append(f"## {t['role'].upper()} ({fmt_local_hm(t['created_at'])})")
                if t.get("content"):
                    lines.append(t["content"])
                if t.get("tools"):
                    for tc in t["tools"]:
                        lines.append(f"- `{tc.get('name')}` {tc.get('target', '')}")
                lines.append("")
            (out_dir / fname).write_text("\n".join(lines), encoding="utf-8")
        print(f"Exported {len(data.get('conversations', []))} Markdown files to {out_dir}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
