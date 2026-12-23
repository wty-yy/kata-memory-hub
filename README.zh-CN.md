<div align="center">
  <h1>Kata Memory Hub</h1>
  <p><strong>零依赖 Python 3 私有跨设备 AI 对话记忆归档中心，内置 SQLite WAL/FTS5 全文检索、端侧脱敏与流量护栏</strong></p>
  <p><a href="README.md">🌎 English</a>&nbsp;&nbsp;·&nbsp;&nbsp;<strong>🇨🇳 中文</strong></p>
  <p>
    <a href="https://github.com/wty-yy/kata-portal"><img src="https://img.shields.io/badge/Kata_AI_Tool_Stack-kata--portal-2563EB?style=flat-square&logo=stackblitz&logoColor=white" alt="Kata AI Tool Stack"></a>
    <img src="https://img.shields.io/badge/OS-Linux%20%7C%20macOS-334155?style=flat-square&logo=linux&logoColor=white" alt="支持系统：Linux | macOS">
    <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-16A34A?style=flat-square" alt="MIT 许可证"></a>
  </p>
</div>

该仓库属于 **Kata AI Tool Stack**，提供零第三方依赖的 Python 3.10+ 对话归档服务端、增量采集客户端与 CLI 检索工具，用于将工作站与共享 GPU 节点上的 AI 编程对话（`Antigravity CLI`、`Codex CLI`、`Claude Code`）蒸馏汇聚至单个可全文检索的 SQLite WAL/FTS5 数据库，并附带中英双语响应式网页控制台。

## 界面预览

<table>
  <tr>
    <th width="76%">桌面端</th>
    <th width="24%">移动端</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/desktop-zh.png" alt="桌面端控制台预览（中文）" height="420"></td>
    <td align="center"><img src="docs/assets/mobile-zh.png" alt="移动端控制台预览（中文）" height="420"></td>
  </tr>
</table>

## 核心特性

- **零依赖 Python 标准库技术栈**：服务端（`src/hub/`）与采集端（`src/agent/`）全部基于 Python 3 标准库及内置 SQLite WAL 与 FTS5 trigram 全文检索，无需 `pip` 依赖、虚拟环境或 Node.js。
- **高还原度结构化蒸馏与端侧脱敏**：解析 `Antigravity CLI`（含 `brain/<cid>/*.md` 文档）、`Codex CLI` 与 `Claude Code` 对话记录，自动剥离 Base64 内联图片与 `compacted` 历史重复拷贝，保留紧凑工具调用摘要与报错尾，过滤心跳噪声，并在上传前脱敏 API Key、私钥与 Bearer Token。
- **字节偏移增量同步与幂等入库**：按文件 `(inode, byte_offset)` 原子记录读取游标，仅将新增完整 JSONL 行按 gzip 批量上传，服务端按 `(device_id, source, conversation_id, turn_key)` 幂等去重。
- **双向流量账本与存储熔断护栏**：同时计量入方向与出方向的压缩传输字节及原文字节，内置每日入方向上限、每月出方向预警与硬熔断（`HTTP 429` 附带 `Retry-After`）以及 SQLite 磁盘硬上限（`HTTP 507`）。
- **最小权限隔离与中英双语响应式界面**：区分 `write_only` 只写上传 Token（读接口一律返回 `HTTP 403`）与 `admin` 管理 Token，支持可选 `MEMORY_HUB_TRUSTED_READ_IPS` 可信内网免密只读；内置网页控制台提供年度贡献热力图、趋势曲线、每日明细、FTS5 全文检索、同步审计、单键 `EN` / `中文` 切换（`?lang=`、`localStorage`、浏览器自动识别）与亮暗主题切换。

## 快速开始

运行环境需要 Python `>= 3.10` 且启用 SQLite FTS5 扩展（常见 Linux/macOS 标准 Python 构建均已自带）。

```bash
# 克隆仓库
git clone https://github.com/wty-yy/kata-memory-hub.git
cd kata-memory-hub

# 1. 生成管理员设备 Token 与采集端 .env 配置（chmod 600）
python3 scripts/manage.py add-device --device workstation --name "Dev-Workstation" --role admin --hub-url http://127.0.0.1:1112

# 2. 在 127.0.0.1:1112 启动 Hub 服务端
MEMORY_HUB_TRUSTED_READ_IPS=127.0.0.1 python3 src/hub/server.py --host 127.0.0.1 --port 1112

# 3. 试扫描本机近 1 天对话体积（dry-run 不上传也不写游标）
python3 src/agent/run.py --dry-run --lookback-days 1

# 4. 执行一次真实增量同步
python3 src/agent/run.py --once --env config/workstation-agent.env --lookback-days 1

# 5. 通过 CLI 查询今日摘要、全文检索与流量账本（或浏览器访问 http://127.0.0.1:1112）
TOKEN="$(grep '^MEMORY_HUB_TOKEN=' config/workstation-agent.env | cut -d= -f2)"
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" digest
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" search "FTS5"
python3 src/cli/query.py --hub-url http://127.0.0.1:1112 --token "$TOKEN" traffic
```

如需在 Linux 主机后台常驻运行，可参考 `deploy/` 中的服务模板（`memory-hub.service`、`memory-hub-agent.service`、`memory-hub-backup.timer` 与 `easytier-lab.toml.template`），或使用 `python3 scripts/manage.py install-agent --dest <dir> --env-file <env> --systemd-user` 安装用户级采集服务。

## 配置

运行期密钥、SQLite 数据库、备份与游标状态均已加入 `.gitignore`；请复制并编辑 `config/` 下的示例模板（[tokens.example.json](config/tokens.example.json)、[hub.env.example](config/hub.env.example)、[agent.env.example](config/agent.env.example)、[cli.env.example](config/cli.env.example)）。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MEMORY_HUB_HOST` | `127.0.0.1` | `src/hub/server.py` HTTP 监听地址 |
| `MEMORY_HUB_PORT` | `1112` | 网页控制台与 `/api/v1/*` 接口端口 |
| `MEMORY_HUB_TRUSTED_READ_IPS` | `""` | 可选，逗号分隔的 IPv4 白名单，允许免 Token 执行只读 `GET` 查询 |
| `MEMORY_HUB_DATA_DIR` | `./data` | SQLite WAL 数据库存放目录（`memory_hub.sqlite`） |
| `MEMORY_HUB_CONFIG_DIR` | `./config` | 存放 `tokens.json`（`chmod 600`）的配置目录 |
| `MEMORY_HUB_DAILY_INGRESS_MB` | `500` | 每日压缩入方向上限（MiB），超限返回 `HTTP 429` |
| `MEMORY_HUB_EGRESS_WARN_GB` | `5.0` | 每月压缩出方向软告警阈值（GiB） |
| `MEMORY_HUB_EGRESS_LIMIT_GB` | `10.0` | 每月压缩出方向硬熔断上限（GiB） |
| `MEMORY_HUB_MAX_DB_GB` | `10.0` | SQLite 数据库最大体积（GiB），超限返回 `HTTP 507` |
| `MEMORY_HUB_SOURCES` | `agy_cli,codex,claude` | `src/agent/run.py` 启用的逗号分隔采集来源 |
| `MEMORY_HUB_INTERVAL_SECONDS` | `1800` | `src/agent/run.py --daemon` 同步周期（秒） |

## 目录与主要接口

- `src/hub/server.py` 与 `src/hub/db.py`：标准库 `ThreadingHTTPServer`、Bearer Token 权限控制、gzip 压缩、流量/磁盘护栏及 SQLite WAL + FTS5 trigram 存储层。
- `src/hub/web/`：无构建静态前端（`index.html`、`i18n.js`、`figtree.woff2`），包含年度活跃热力图、高分趋势图、单日明细、全文检索、审计台账与对话详情抽屉。
- `src/agent/`：多工具增量采集端（`run.py`、`client.py`、`parsers.py`、`cursors.py`），支持 gzip 分批上传、端侧脱敏与可选 SHA-256 校验自更新。
- `src/cli/query.py`：命令行检索工具，支持 `digest`、`search`、`show`、`devices`、`traffic` 与 `export-md`。
- `scripts/manage.py` 与 `deploy/`：设备签发与备份脚本（`scripts/manage.py`）、声明式 `systemd` 服务/定时器单元以及无 root EasyTier 私有内网上传模板（`deploy/easytier-lab.toml.template`）。

核心接口包括 `GET /api/v1/health`、`POST /api/v1/ingest`、`POST /api/v1/heartbeat`、`GET /api/v1/client-release`、`GET /api/v1/stats/daily`、`GET /api/v1/digest`、`GET /api/v1/conversations`、`GET /api/v1/conversations/:id`、`GET /api/v1/search`、`GET /api/v1/devices` 以及 `GET /api/v1/traffic`。

---

属于 **Kata AI Tool Stack** — 完整工具栈与统一主面板见 [kata-portal](https://github.com/wty-yy/kata-portal)。
