<div align="center">
  <h1>Kata Memory Hub</h1>
  <p><strong>Zero-dependency Python 3 private multi-device AI conversation archive with SQLite WAL/FTS5 trigram search, client-side redaction, and traffic guardrails</strong></p>
  <p><strong>🌎 English</strong>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="README.zh-CN.md">🇨🇳 中文</a></p>
  <p>
    <a href="https://github.com/wty-yy/kata-portal"><img src="https://img.shields.io/badge/Kata_AI_Tool_Stack-kata--portal-2563EB?style=flat-square&logo=stackblitz&logoColor=white" alt="Kata AI Tool Stack"></a>
    <img src="https://img.shields.io/badge/OS-Linux%20%7C%20macOS-334155?style=flat-square&logo=linux&logoColor=white" alt="OS: Linux | macOS">
    <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-16A34A?style=flat-square" alt="License: MIT"></a>
  </p>
</div>

Part of the **Kata AI Tool Stack**, this repository provides a zero-dependency Python 3.10+ conversation hub, incremental collector agent, and CLI query tool that aggregate distilled AI coding sessions (`Antigravity CLI`, `Codex CLI`, `Claude Code`) across workstations and shared GPU nodes into a single searchable SQLite WAL/FTS5 database with a bilingual responsive web console.

## Preview

<table>
  <tr>
    <th width="76%">Desktop</th>
    <th width="24%">Mobile</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/desktop-en.png" alt="Desktop console preview (English)" height="420"></td>
    <td align="center"><img src="docs/assets/mobile-en.png" alt="Mobile console preview (English)" height="420"></td>
  </tr>
</table>

## Features

- **Zero-dependency Python stdlib stack**: Both the Hub server (`src/hub/`) and collector agent (`src/agent/`) run on Python 3 standard library plus built-in SQLite WAL and FTS5 trigram full-text search without `pip` packages, virtual environments, or Node.js.
- **High-fidelity distillation & client-side redaction**: Parses `Antigravity CLI` (including `brain/<cid>/*.md` artifacts), `Codex CLI`, and `Claude Code` transcripts, strips inline base64 images and compacted duplicates, retains compact tool-call summaries and error tails, filters heartbeat noise, and redacts API keys, private keys, and Bearer tokens before upload.
- **Incremental byte-offset sync & idempotency**: Tracks per-file `(inode, byte_offset)` cursors atomically, uploads only newly appended complete JSONL lines in gzip batches, and deduplicates on `(device_id, source, conversation_id, turn_key)` server-side.
- **Traffic ledger & storage guardrails**: Meters compressed wire bytes and uncompressed raw bytes for ingress and egress, enforcing daily ingress caps, monthly egress warnings and hard circuit breakers (`HTTP 429` with `Retry-After`), and SQLite disk quotas (`HTTP 507`).
- **Least-privilege isolation & bilingual responsive Web UI**: Separates `write_only` upload tokens (`HTTP 403` on all reads) from `admin` tokens and optional `MEMORY_HUB_TRUSTED_READ_IPS` LAN reads; the built-in web console offers a 1-year contribution heatmap, trend charts, daily digests, FTS5 search, audit logs, single-button `EN` / `中文` switching (`?lang=`, `localStorage`, browser auto-detect), and light/dark theme toggle.

## Quick Start

Requires Python `>= 3.10` with SQLite FTS5 enabled (included in standard Linux/macOS Python builds).

```bash
# Clone the repository
git clone https://github.com/wty-yy/kata-memory-hub.git
cd kata-memory-hub

# 1. Provision an admin device token and agent .env (chmod 600)
python3 scripts/manage.py add-device --device workstation --name "Dev-Workstation" --role admin --hub-url http://127.0.0.1:1112

# 2. Start the Hub server on 127.0.0.1:1112
MEMORY_HUB_TRUSTED_READ_IPS=127.0.0.1 python3 src/hub/server.py --host 127.0.0.1 --port 1112

# 3. Preview local collection volume (dry-run without uploading or writing cursors)
python3 src/agent/run.py --dry-run --lookback-days 1

# 4. Run a single incremental sync pass
python3 src/agent/run.py --once --env config/workstation-agent.env --lookback-days 1

# 5. Query daily digest, FTS5 search, and traffic ledger via CLI (or open http://127.0.0.1:1112)
TOKEN="$(grep '^MEMORY_HUB_TOKEN=' config/workstation-agent.env | cut -d= -f2)"
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" digest
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" search "FTS5"
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" traffic
```

For background deployment on Linux hosts, copy the templates in `deploy/` (`memory-hub.service`, `memory-hub-agent.service`, `memory-hub-backup.timer`, and `easytier-lab.toml.template`) and install the user-level collector with `python3 scripts/manage.py install-agent --dest <dir> --env-file <env> --systemd-user`.

## Configuration

Runtime secrets, SQLite databases, backups, and cursor state are git-ignored; copy and edit the example templates under `config/` ([tokens.example.json](config/tokens.example.json), [hub.env.example](config/hub.env.example), [agent.env.example](config/agent.env.example), [cli.env.example](config/cli.env.example)).

| Variable | Default | Description |
| --- | --- | --- |
| `MEMORY_HUB_HOST` | `127.0.0.1` | HTTP bind address for `src/hub/server.py` |
| `MEMORY_HUB_PORT` | `1112` | HTTP port for the Web UI and `/api/v1/*` endpoints |
| `MEMORY_HUB_TRUSTED_READ_IPS` | `""` | Optional comma-separated IPv4 list allowed token-free read-only `GET` queries |
| `MEMORY_HUB_DATA_DIR` | `./data` | SQLite WAL database directory (`memory_hub.sqlite`) |
| `MEMORY_HUB_CONFIG_DIR` | `./config` | Directory containing `tokens.json` (`chmod 600`) |
| `MEMORY_HUB_DAILY_INGRESS_MB` | `500` | Daily compressed ingress limit in MiB before `HTTP 429` |
| `MEMORY_HUB_EGRESS_WARN_GB` | `5.0` | Monthly compressed egress soft-warning threshold in GiB |
| `MEMORY_HUB_EGRESS_LIMIT_GB` | `10.0` | Monthly compressed egress hard circuit-breaker limit in GiB |
| `MEMORY_HUB_MAX_DB_GB` | `10.0` | Maximum SQLite database size in GiB before `HTTP 507` |
| `MEMORY_HUB_SOURCES` | `agy_cli,codex,claude` | Comma-separated transcript sources enabled in `src/agent/run.py` |
| `MEMORY_HUB_INTERVAL_SECONDS` | `1800` | Sync interval in seconds for `src/agent/run.py --daemon` |

## Layout & Key Endpoints

- `src/hub/server.py` & `src/hub/db.py`: Stdlib `ThreadingHTTPServer`, Bearer token RBAC, gzip compression, traffic/storage budgets, and SQLite WAL + FTS5 trigram store.
- `src/hub/web/`: Build-free static frontend (`index.html`, `i18n.js`, `figtree.woff2`) with activity heatmap, High-DPI trend chart, daily digest, full-text search, audit tables, and detail drawer.
- `src/agent/`: Incremental multi-tool collector (`run.py`, `client.py`, `parsers.py`, `cursors.py`) with gzip batching, secret redaction, and optional SHA-256 verified self-update.
- `src/cli/query.py`: CLI client for `digest`, `search`, `show`, `devices`, `traffic`, and `export-md`.
- `scripts/manage.py` & `deploy/`: Device provisioning/backup script (`scripts/manage.py`), declarative `systemd` service/timer units, and non-root EasyTier mesh upload template (`deploy/easytier-lab.toml.template`).

Key endpoints include `GET /api/v1/health`, `POST /api/v1/ingest`, `POST /api/v1/heartbeat`, `GET /api/v1/client-release`, `GET /api/v1/stats/daily`, `GET /api/v1/digest`, `GET /api/v1/conversations`, `GET /api/v1/conversations/:id`, `GET /api/v1/search`, `GET /api/v1/devices`, and `GET /api/v1/traffic`.

---

Part of the **Kata AI Tool Stack** — see the unified portal [kata-portal](https://github.com/wty-yy/kata-portal) for the full suite.
