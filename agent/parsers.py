"""Structured distillers for Antigravity CLI, Codex, and Claude Code transcripts.

Design goals:
- Strip base64 images (leaving lightweight `[image:...]` placeholders + media metadata).
- Skip Codex `compacted` history copies, encrypted reasoning, and giant successful tool outputs.
- Preserve high-fidelity context: user turns, assistant responses, compact tool-call summaries,
  failure tails, and Antigravity Markdown artifacts (`brain/<cid>/*.md`).
- Redact accidental secrets/tokens/private keys on the client BEFORE anything leaves the host.
- Filter known automated monitor / heartbeat noise prompts.
"""

from __future__ import annotations

import datetime as dt
import glob
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from .cursors import CursorStore

MAX_TURN_CHARS = 12_000
MAX_ERROR_TAIL_CHARS = 600
MAX_TOOL_TARGET_CHARS = 180
MAX_ARTIFACT_BYTES = 256 * 1024

NOISE_PREFIXES = (
    "重要：所有现场数据已全部内联",
    "你是一个只读训练状态分析引擎",
    "你正在作为目标训练监工",
    "Reply with exactly: PONG",
    "Reply with the single word OK",
    "Reply with exactly: OK",
)

CODEX_BOILERPLATE_PREFIXES = (
    "# AGENTS.md",
    "<INSTRUCTIONS>",
    "<environment_context>",
    "<permissions instructions>",
    "<collaboration_mode>",
    "<app-context>",
    "<turn_aborted>",
    "<skill>",
)

CLAUDE_BOILERPLATE_PREFIXES = (
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<command-name>",
)

B64_IMAGE_RE = re.compile(r"data:image/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=]{100,})")
MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
ERROR_SIGNAL_RE = re.compile(
    r"(Command exited with code [1-9]\d*|Traceback \(most recent call last\)|Encountered error in tool execution|FATAL:|panic:|ModuleNotFoundError:|SyntaxError:|PermissionError:|ConnectionRefusedError:)",
    re.IGNORECASE,
)

# Client-side secret redaction rules (applied to all text & tool targets before upload)
REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED:PRIVATE_KEY]",
    ),
    (re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:GH_PAT]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED:GOOGLE_KEY]"),
    (re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]{20,}"), r"\1[REDACTED:BEARER]"),
    (re.compile(r"(/sub/)[A-Za-z0-9_-]{16,}(/)"), r"\1[REDACTED:SUB_TOKEN]\2"),
    (
        re.compile(
            r"(\b(?:TOKEN_MONITOR_SECRET|MEMORY_HUB_TOKEN|network_secret|group_secret|api_key|access_token|secret_key|password|passwd)\s*[=:]\s*[\"']?)([^\s\"',;}{]{6,})([\"']?)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:SECRET]\3",
    ),
    (
        re.compile(r"((?:密码|口令|秘钥|密钥)\s*[：:为是]?\s*)([A-Za-z0-9!@#$%^&*_./+-]{6,})"),
        r"\1[REDACTED:PASSWORD]",
    ),
]


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    out = text
    for pat, repl in REDACTION_PATTERNS:
        out = pat.sub(repl, out)
    return out


def strip_b64_images(text: str) -> tuple[str, list[dict[str, Any]]]:
    media: list[dict[str, Any]] = []

    def _repl(m: re.Match[str]) -> str:
        ext = m.group(1).lower()
        b64 = m.group(2)
        approx = int(len(b64) * 0.75)
        sha = hashlib.sha256(b64[:2048].encode("ascii", errors="ignore")).hexdigest()[:12]
        media.append({"kind": "inline_image", "ext": ext, "approx_bytes": approx, "sig": sha})
        return f"[image:{ext} ~{max(1, approx // 1024)}KB]"

    cleaned = B64_IMAGE_RE.sub(_repl, text)
    return cleaned, media


def extract_md_image_refs(text: str) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for alt, target in MD_IMAGE_RE.findall(text):
        refs.append({"kind": "md_image", "alt": alt[:80], "path": target[:240]})
    return refs


def truncate_text(text: str, limit: int = MAX_TURN_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = max(200, limit // 2 - 40)
    omitted = len(text) - (2 * half)
    return f"{text[:half]}\n...[truncated {omitted} chars]...\n{text[-half:]}"


def is_noise_text(text: str) -> bool:
    head = text.strip()[:260]
    return any(n in head for n in NOISE_PREFIXES)


def clean_agy_user_text(raw: str) -> str:
    s = str(raw or "").strip()
    if s.startswith("<USER_REQUEST>"):
        s = s[len("<USER_REQUEST>"):].strip()
    if "</USER_REQUEST>" in s:
        s = s.split("</USER_REQUEST>", 1)[0].strip()
    marker = "<<<BEGIN_USER_REQUEST>>>"
    if marker in s:
        part = s.split(marker, 1)[1]
        if "<<<END_USER_REQUEST>>>" in part:
            part = part.split("<<<END_USER_REQUEST>>>", 1)[0]
        s = "[Feishu] " + part.strip()
    return s


def summarize_tool_call(name: str, args: Any) -> dict[str, str]:
    target = ""
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
            if isinstance(parsed, dict):
                args = parsed
            else:
                target = args.strip()
        except Exception:
            target = args.strip()
    if isinstance(args, dict):
        for key in (
            "Path",
            "path",
            "CommandLine",
            "command",
            "cmd",
            "query",
            "ToolName",
            "Url",
            "url",
            "conversation_id",
            "target_or_alias",
            "Role",
            "Prompt",
        ):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                target = f"{key}={val.strip()}"
                break
        if not target and args:
            keys = ",".join(list(args.keys())[:4])
            target = f"keys={keys}"
    target = " ".join(redact_secrets(target).split())
    if len(target) > MAX_TOOL_TARGET_CHARS:
        target = target[: MAX_TOOL_TARGET_CHARS - 3] + "..."
    return {"name": str(name or "tool")[:80], "target": target}


def extract_error_tail(text: str) -> str:
    if not text or not ERROR_SIGNAL_RE.search(text):
        return ""
    cleaned, _ = strip_b64_images(text)
    cleaned = redact_secrets(cleaned.strip())
    if len(cleaned) > MAX_ERROR_TAIL_CHARS:
        cleaned = "..." + cleaned[-MAX_ERROR_TAIL_CHARS:]
    return cleaned


def read_incremental_lines(path: Path, offset: int) -> tuple[list[tuple[int, str]], int]:
    """Read only complete newline-terminated lines from byte `offset`.

    Returns `([(line_start_offset, line_text), ...], new_offset)`.
    """
    lines: list[tuple[int, str]] = []
    cur = offset
    with path.open("rb") as fh:
        fh.seek(offset)
        while True:
            line_start = fh.tell()
            raw = fh.readline()
            if not raw:
                break
            if not raw.endswith(b"\n"):
                # Incomplete trailing write in progress; wait for next scan.
                break
            cur = fh.tell()
            lines.append((line_start, raw.decode("utf-8", errors="replace")))
    return lines, cur


def _iso_from_mtime(mtime: float) -> str:
    return dt.datetime.fromtimestamp(mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _within_lookback(mtime: float, lookback_days: int, now_ts: float) -> bool:
    if lookback_days <= 0:
        return True
    return (now_ts - mtime) <= (lookback_days * 86400)


def collect_agy_cli(
    home: Path,
    cursors: CursorStore,
    *,
    lookback_days: int,
    now_ts: float,
    extra_roots: list[Path] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, os.stat_result, int, int, dict[str, Any]]], list[tuple[str, str]]]:
    """Collect incremental Antigravity CLI turns and brain/*.md artifacts."""
    roots = [home / ".gemini" / "antigravity-cli"]
    if extra_roots:
        roots.extend(extra_roots)

    seen_realpaths: set[str] = set()
    conversations: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    cursor_updates: list[tuple[str, os.stat_result, int, int, dict[str, Any]]] = []
    artifact_updates: list[tuple[str, str]] = []

    for base in roots:
        if not base.is_dir():
            continue
        meta_map: dict[str, Any] = {}
        meta_path = base / "cache" / "conversation_metadata.json"
        if meta_path.is_file():
            try:
                meta_map = json.loads(meta_path.read_text(encoding="utf-8")).get("conversations", {}) or {}
            except Exception:
                meta_map = {}

        pattern = str(base / "brain" / "*" / ".system_generated" / "logs" / "transcript.jsonl")
        for fstr in sorted(glob.glob(pattern)):
            fpath = Path(fstr)
            try:
                rp = os.path.realpath(fpath)
                if rp in seen_realpaths:
                    continue
                seen_realpaths.add(rp)
                st = os.stat(rp)
            except OSError:
                continue

            if not _within_lookback(st.st_mtime, lookback_days, now_ts):
                continue

            cid = fpath.parent.parent.parent.name
            info = meta_map.get(cid, {}) or {}
            if info.get("is_internal"):
                continue
            summary = info.get("summary", {}) or {}
            title = str(summary.get("Title") or "")[:300]
            ws_list = summary.get("WorkspaceURIs") or []
            workspace = ", ".join(str(x) for x in ws_list if x)[:500] if isinstance(ws_list, list) else str(ws_list)[:500]
            preview_noise = is_noise_text(str(summary.get("Preview") or ""))

            offset, next_seq, cmeta = cursors.get_file(rp, st)
            is_noise = bool(cmeta.get("is_noise") or preview_noise)

            if st.st_size > offset:
                new_lines, new_offset = read_incremental_lines(Path(rp), offset)
            else:
                new_lines, new_offset = [], offset

            file_turns: list[dict[str, Any]] = []
            first_ts = str(cmeta.get("first_ts") or "")
            last_ts = str(cmeta.get("last_ts") or "")

            for line_start, line in new_lines:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = str(obj.get("created_at") or _iso_from_mtime(st.st_mtime))
                if not first_ts or ts < first_ts:
                    first_ts = ts
                if ts > last_ts:
                    last_ts = ts
                typ = obj.get("type", "")

                if typ == "USER_INPUT":
                    txt = clean_agy_user_text(obj.get("content", ""))
                    if not cmeta.get("saw_user"):
                        cmeta["saw_user"] = True
                        if is_noise_text(txt):
                            is_noise = True
                    txt, media = strip_b64_images(txt)
                    txt = truncate_text(redact_secrets(txt))
                    media.extend(extract_md_image_refs(txt))
                    if txt or media:
                        file_turns.append(
                            {
                                "source": "agy_cli",
                                "conversation_id": cid,
                                "turn_key": f"b{line_start}:u",
                                "seq": next_seq,
                                "role": "user",
                                "created_at": ts,
                                "content": txt,
                                "tools": [],
                                "media": media,
                            }
                        )
                        next_seq += 1

                elif typ == "PLANNER_RESPONSE":
                    resp = obj.get("response") or obj.get("content") or obj.get("text") or ""
                    raw_tcs = obj.get("tool_calls") or []
                    tools: list[dict[str, str]] = []
                    if isinstance(raw_tcs, list):
                        for tc in raw_tcs:
                            if isinstance(tc, dict) and tc.get("name"):
                                tools.append(summarize_tool_call(tc.get("name", ""), tc.get("arguments") or tc.get("args")))
                    txt, media = strip_b64_images(str(resp).strip())
                    txt = truncate_text(redact_secrets(txt))
                    media.extend(extract_md_image_refs(txt))
                    if txt or tools or media:
                        file_turns.append(
                            {
                                "source": "agy_cli",
                                "conversation_id": cid,
                                "turn_key": f"b{line_start}:a",
                                "seq": next_seq,
                                "role": "assistant",
                                "created_at": ts,
                                "content": txt,
                                "tools": tools,
                                "media": media,
                            }
                        )
                        next_seq += 1

                elif typ == "GENERIC":
                    err_tail = extract_error_tail(str(obj.get("content") or ""))
                    if err_tail:
                        file_turns.append(
                            {
                                "source": "agy_cli",
                                "conversation_id": cid,
                                "turn_key": f"b{line_start}:e",
                                "seq": next_seq,
                                "role": "tool_error",
                                "created_at": ts,
                                "content": err_tail,
                                "tools": [],
                                "media": [],
                            }
                        )
                        next_seq += 1

            # Sync top-level Markdown artifacts (`brain/<cid>/*.md`) if conversation isn't noise
            brain_dir = fpath.parent.parent.parent
            if not is_noise and brain_dir.is_dir():
                for md in sorted(brain_dir.glob("*.md")):
                    try:
                        mst = md.stat()
                        if not md.is_file() or mst.st_size == 0 or mst.st_size > MAX_ARTIFACT_BYTES:
                            continue
                        content = redact_secrets(md.read_text(encoding="utf-8", errors="replace"))
                        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
                        akey = f"agy_cli:{cid}:{md.name}"
                        if not cursors.artifact_unchanged(akey, sha):
                            artifacts.append(
                                {
                                    "source": "agy_cli",
                                    "conversation_id": cid,
                                    "name": md.name,
                                    "sha256": sha,
                                    "content": content,
                                }
                            )
                            artifact_updates.append((akey, sha))
                    except OSError:
                        continue

            if new_offset != offset or file_turns:
                cmeta["is_noise"] = is_noise
                cmeta["first_ts"] = first_ts
                cmeta["last_ts"] = last_ts
                if not is_noise and file_turns:
                    conversations.append(
                        {
                            "source": "agy_cli",
                            "conversation_id": cid,
                            "title": redact_secrets(title),
                            "workspace": workspace,
                            "first_ts": first_ts,
                            "last_ts": last_ts,
                            "is_noise": False,
                        }
                    )
                    turns.extend(file_turns)
                elif is_noise and file_turns:
                    # Advance cursor without uploading noise turns.
                    pass
                cursor_updates.append((rp, st, new_offset, next_seq, cmeta))

    return conversations, turns, artifacts, cursor_updates, artifact_updates


def _extract_codex_message_parts(content: Any) -> tuple[str, list[dict[str, Any]]]:
    texts: list[str] = []
    media: list[dict[str, Any]] = []
    if isinstance(content, str):
        t, m = strip_b64_images(content)
        if t.strip():
            texts.append(t.strip())
        media.extend(m)
    elif isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            itype = item.get("type", "")
            if itype in ("input_text", "output_text", "text"):
                raw_t = str(item.get("text") or "")
                t, m = strip_b64_images(raw_t)
                if t.strip():
                    texts.append(t.strip())
                media.extend(m)
            elif itype in ("input_image", "image"):
                url = str(item.get("image_url") or item.get("url") or "")
                if url.startswith("data:image/"):
                    t, m = strip_b64_images(url)
                    texts.append(t)
                    media.extend(m)
                else:
                    media.append({"kind": "input_image", "path": url[:240]})
                    texts.append("[image]")
    return "\n".join(texts).strip(), media


def collect_codex(
    home: Path,
    cursors: CursorStore,
    *,
    lookback_days: int,
    now_ts: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, os.stat_result, int, int, dict[str, Any]]]]:
    """Collect incremental Codex CLI turns, stripping base64 images, compacted copies, and encrypted reasoning."""
    base = home / ".codex" / "sessions"
    if not base.is_dir():
        return [], [], []

    conversations: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    cursor_updates: list[tuple[str, os.stat_result, int, int, dict[str, Any]]] = []

    for fstr in sorted(glob.glob(str(base / "**" / "*.jsonl"), recursive=True)):
        fpath = Path(fstr)
        try:
            rp = os.path.realpath(fpath)
            st = os.stat(rp)
        except OSError:
            continue

        if not _within_lookback(st.st_mtime, lookback_days, now_ts):
            continue

        offset, next_seq, cmeta = cursors.get_file(rp, st)
        if st.st_size <= offset:
            continue

        new_lines, new_offset = read_incremental_lines(Path(rp), offset)
        cid = str(cmeta.get("cid") or fpath.stem)[:160]
        workspace = str(cmeta.get("workspace") or "")
        title = str(cmeta.get("title") or "")
        first_ts = str(cmeta.get("first_ts") or "")
        last_ts = str(cmeta.get("last_ts") or "")
        is_noise = bool(cmeta.get("is_noise") or False)
        file_turns: list[dict[str, Any]] = []
        pending_tools: list[dict[str, str]] = []

        for line_start, line in new_lines:
            # Fast-path skip huge compacted / encrypted lines without full JSON decode overhead if compacted
            if '"type":"compacted"' in line[:80] or '"type": "compacted"' in line[:80]:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue

            ts = str(obj.get("timestamp") or _iso_from_mtime(st.st_mtime))
            if not first_ts or ts < first_ts:
                first_ts = ts
            if ts > last_ts:
                last_ts = ts

            typ = obj.get("type", "")
            payload = obj.get("payload")
            if typ == "session_meta" and isinstance(payload, dict):
                sid = payload.get("session_id") or payload.get("id")
                if isinstance(sid, str) and sid.strip():
                    cid = sid.strip()[:160]
                cwd = payload.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    workspace = cwd.strip()[:500]
                continue

            if typ != "response_item" or not isinstance(payload, dict):
                continue

            ptype = payload.get("type", "")
            if ptype == "reasoning":
                continue

            if ptype in ("function_call", "custom_tool_call"):
                tname = payload.get("name") or "tool"
                targs = payload.get("arguments") if ptype == "function_call" else payload.get("input")
                pending_tools.append(summarize_tool_call(tname, targs))
                continue

            if ptype in ("function_call_output", "custom_tool_call_output"):
                out_raw = payload.get("output")
                out_str = out_raw if isinstance(out_raw, str) else json.dumps(out_raw, ensure_ascii=False)
                err_tail = extract_error_tail(out_str)
                if err_tail:
                    file_turns.append(
                        {
                            "source": "codex",
                            "conversation_id": cid,
                            "turn_key": f"b{line_start}:e",
                            "seq": next_seq,
                            "role": "tool_error",
                            "created_at": ts,
                            "content": err_tail,
                            "tools": [],
                            "media": [],
                        }
                    )
                    next_seq += 1
                continue

            if ptype == "message":
                role = str(payload.get("role") or "")
                if role not in ("user", "assistant"):
                    continue
                txt, media = _extract_codex_message_parts(payload.get("content"))
                if role == "user":
                    stripped = txt.lstrip()
                    if any(stripped.startswith(p) for p in CODEX_BOILERPLATE_PREFIXES):
                        continue
                    if not title and txt:
                        title = " ".join(txt.split())[:120]
                    if not cmeta.get("saw_user"):
                        cmeta["saw_user"] = True
                        if is_noise_text(txt):
                            is_noise = True
                txt = truncate_text(redact_secrets(txt))
                media.extend(extract_md_image_refs(txt))
                tools = pending_tools if role == "assistant" else []
                if role == "assistant":
                    pending_tools = []
                if txt or tools or media:
                    file_turns.append(
                        {
                            "source": "codex",
                            "conversation_id": cid,
                            "turn_key": f"b{line_start}:{role[0]}",
                            "seq": next_seq,
                            "role": role,
                            "created_at": ts,
                            "content": txt,
                            "tools": tools,
                            "media": media,
                        }
                    )
                    next_seq += 1

        if pending_tools:
            file_turns.append(
                {
                    "source": "codex",
                    "conversation_id": cid,
                    "turn_key": f"b{new_offset}:t",
                    "seq": next_seq,
                    "role": "assistant",
                    "created_at": last_ts or _iso_from_mtime(st.st_mtime),
                    "content": "",
                    "tools": pending_tools,
                    "media": [],
                }
            )
            next_seq += 1

        cmeta.update(
            {
                "cid": cid,
                "workspace": workspace,
                "title": title,
                "first_ts": first_ts,
                "last_ts": last_ts,
                "is_noise": is_noise,
            }
        )
        if not is_noise and file_turns:
            conversations.append(
                {
                    "source": "codex",
                    "conversation_id": cid,
                    "title": redact_secrets(title),
                    "workspace": workspace,
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "is_noise": False,
                }
            )
            turns.extend(file_turns)
        if new_offset != offset:
            cursor_updates.append((rp, st, new_offset, next_seq, cmeta))

    return conversations, turns, cursor_updates


def collect_claude(
    home: Path,
    cursors: CursorStore,
    *,
    lookback_days: int,
    now_ts: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[str, os.stat_result, int, int, dict[str, Any]]]]:
    """Collect incremental Claude Code turns."""
    base = home / ".claude" / "projects"
    if not base.is_dir():
        return [], [], []

    conversations: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    cursor_updates: list[tuple[str, os.stat_result, int, int, dict[str, Any]]] = []

    for fstr in sorted(glob.glob(str(base / "**" / "*.jsonl"), recursive=True)):
        fpath = Path(fstr)
        try:
            rp = os.path.realpath(fpath)
            st = os.stat(rp)
        except OSError:
            continue

        if not _within_lookback(st.st_mtime, lookback_days, now_ts):
            continue

        offset, next_seq, cmeta = cursors.get_file(rp, st)
        if st.st_size <= offset:
            continue

        new_lines, new_offset = read_incremental_lines(Path(rp), offset)
        cid = str(cmeta.get("cid") or fpath.stem)[:160]
        workspace = str(cmeta.get("workspace") or fpath.parent.name)[:500]
        title = str(cmeta.get("title") or "")
        first_ts = str(cmeta.get("first_ts") or "")
        last_ts = str(cmeta.get("last_ts") or "")
        file_turns: list[dict[str, Any]] = []

        for line_start, line in new_lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("isSidechain"):
                continue

            ts = str(obj.get("timestamp") or _iso_from_mtime(st.st_mtime))
            if not first_ts or ts < first_ts:
                first_ts = ts
            if ts > last_ts:
                last_ts = ts
            if obj.get("cwd"):
                workspace = str(obj["cwd"])[:500]

            typ = obj.get("type", "")
            if typ == "summary" and obj.get("summary"):
                title = str(obj["summary"])[:300]
                continue
            if typ not in ("user", "assistant"):
                continue

            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            texts: list[str] = []
            tools: list[dict[str, str]] = []
            media: list[dict[str, Any]] = []

            if isinstance(content, str):
                if any(content.lstrip().startswith(p) for p in CLAUDE_BOILERPLATE_PREFIXES):
                    continue
                t, m = strip_b64_images(content)
                if t.strip():
                    texts.append(t.strip())
                media.extend(m)
            elif isinstance(content, list):
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    bt = blk.get("type", "")
                    if bt == "text":
                        raw_t = str(blk.get("text") or "")
                        if any(raw_t.lstrip().startswith(p) for p in CLAUDE_BOILERPLATE_PREFIXES):
                            continue
                        t, m = strip_b64_images(raw_t)
                        if t.strip():
                            texts.append(t.strip())
                        media.extend(m)
                    elif bt == "image":
                        media.append({"kind": "claude_image"})
                        texts.append("[image]")
                    elif bt == "tool_use":
                        tools.append(summarize_tool_call(blk.get("name", ""), blk.get("input")))
                    elif bt == "tool_result" and blk.get("is_error"):
                        err = extract_error_tail(str(blk.get("content") or ""))
                        if err:
                            file_turns.append(
                                {
                                    "source": "claude",
                                    "conversation_id": cid,
                                    "turn_key": f"b{line_start}:e",
                                    "seq": next_seq,
                                    "role": "tool_error",
                                    "created_at": ts,
                                    "content": err,
                                    "tools": [],
                                    "media": [],
                                }
                            )
                            next_seq += 1

            joined = truncate_text(redact_secrets("\n".join(texts).strip()))
            if typ == "user" and not title and joined:
                title = " ".join(joined.split())[:120]
            if joined or tools or media:
                file_turns.append(
                    {
                        "source": "claude",
                        "conversation_id": cid,
                        "turn_key": f"b{line_start}:{typ[0]}",
                        "seq": next_seq,
                        "role": typ,
                        "created_at": ts,
                        "content": joined,
                        "tools": tools,
                        "media": media,
                    }
                )
                next_seq += 1

        cmeta.update({"cid": cid, "workspace": workspace, "title": title, "first_ts": first_ts, "last_ts": last_ts})
        if file_turns:
            conversations.append(
                {
                    "source": "claude",
                    "conversation_id": cid,
                    "title": redact_secrets(title),
                    "workspace": workspace,
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "is_noise": False,
                }
            )
            turns.extend(file_turns)
        if new_offset != offset:
            cursor_updates.append((rp, st, new_offset, next_seq, cmeta))

    return conversations, turns, cursor_updates


def collect_all(
    *,
    home: Path,
    cursors: CursorStore,
    sources: set[str],
    lookback_days: int = 14,
    extra_agy_roots: list[Path] | None = None,
) -> dict[str, Any]:
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    conversations: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    cursor_updates: list[tuple[str, os.stat_result, int, int, dict[str, Any]]] = []
    artifact_updates: list[tuple[str, str]] = []

    if "agy_cli" in sources:
        c, t, a, cu, au = collect_agy_cli(
            home, cursors, lookback_days=lookback_days, now_ts=now_ts, extra_roots=extra_agy_roots
        )
        conversations.extend(c)
        turns.extend(t)
        artifacts.extend(a)
        cursor_updates.extend(cu)
        artifact_updates.extend(au)

    if "codex" in sources:
        c, t, cu = collect_codex(home, cursors, lookback_days=lookback_days, now_ts=now_ts)
        conversations.extend(c)
        turns.extend(t)
        cursor_updates.extend(cu)

    if "claude" in sources:
        c, t, cu = collect_claude(home, cursors, lookback_days=lookback_days, now_ts=now_ts)
        conversations.extend(c)
        turns.extend(t)
        cursor_updates.extend(cu)

    return {
        "conversations": conversations,
        "turns": turns,
        "artifacts": artifacts,
        "cursor_updates": cursor_updates,
        "artifact_updates": artifact_updates,
    }
