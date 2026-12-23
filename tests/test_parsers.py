"""Unit tests for multi-tool incremental parsers, secret redaction, image stripping, and noise filtering."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent.cursors import CursorStore
from agent.parsers import collect_all, redact_secrets, strip_b64_images


class TestParsersAndRedaction(unittest.TestCase):
    def test_secret_redaction_covers_keys_tokens_and_sub_urls(self) -> None:
        raw = (
            "OPENAI=sk-proj-1234567890abcdefghijklmnop "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc "
            "https://cdn.example.com:2087/sub/syntheticSubToken1234567890abcdef/clash.yaml "
            'network_secret = "super-secret-value-123" '
            "帮我配置服务器，密码Abc123456Xy，然后重启 "
            "-----BEGIN OPENSSH PRIVATE KEY-----\nabc123\n-----END OPENSSH PRIVATE KEY-----"
        )
        red = redact_secrets(raw)
        self.assertNotIn("sk-proj-1234567890", red)
        self.assertNotIn("eyJhbGciOiJIUzI1Ni", red)
        self.assertNotIn("syntheticSubToken1234567890abcdef", red)
        self.assertNotIn("super-secret-value-123", red)
        self.assertNotIn("Abc123456Xy", red)
        self.assertNotIn("abc123", red)
        self.assertIn("[REDACTED:API_KEY]", red)
        self.assertIn("[REDACTED:BEARER]", red)
        self.assertIn("[REDACTED:SUB_TOKEN]", red)
        self.assertIn("[REDACTED:SECRET]", red)
        self.assertIn("[REDACTED:PASSWORD]", red)
        self.assertIn("[REDACTED:PRIVATE_KEY]", red)

    def test_strip_base64_image_leaves_compact_placeholder(self) -> None:
        fake_b64 = "A" * 4000
        cleaned, media = strip_b64_images(f"Check screenshot: data:image/png;base64,{fake_b64} done")
        self.assertNotIn(fake_b64, cleaned)
        self.assertIn("[image:png ~", cleaned)
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["ext"], "png")
        self.assertGreater(media[0]["approx_bytes"], 2000)

    def test_agy_codex_claude_incremental_and_noise_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # 1. Antigravity CLI normal + noise + artifact
            agy_base = home / ".gemini" / "antigravity-cli"
            (agy_base / "cache").mkdir(parents=True)
            (agy_base / "cache" / "conversation_metadata.json").write_text(
                json.dumps(
                    {
                        "conversations": {
                            "cid-ok": {
                                "is_internal": False,
                                "summary": {"Title": "Deploy Memory Hub", "WorkspaceURIs": ["/home/demo/memory_hub"]},
                            },
                            "cid-noise": {
                                "is_internal": False,
                                "summary": {"Title": "PONG check", "Preview": "Reply with exactly: PONG"},
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            ok_logs = agy_base / "brain" / "cid-ok" / ".system_generated" / "logs"
            ok_logs.mkdir(parents=True)
            tpath = ok_logs / "transcript.jsonl"
            tpath.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "type": "USER_INPUT",
                                "created_at": "2026-12-21T10:00:00Z",
                                "content": "<<<BEGIN_USER_REQUEST>>>部署聊天中心，token是 sk-proj-abcdefghijklmnopqrstuvwxyz1234<<<END_USER_REQUEST>>>",
                            }
                        ),
                        json.dumps(
                            {
                                "type": "PLANNER_RESPONSE",
                                "created_at": "2026-12-21T10:00:05Z",
                                "response": "已完成部署，详情见 ![图](/tmp/a.png)",
                                "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "systemctl restart memory-hub"}}],
                            }
                        ),
                        json.dumps(
                            {
                                "type": "GENERIC",
                                "created_at": "2026-12-21T10:00:06Z",
                                "content": "huge normal file dump " + ("x" * 5000),
                            }
                        ),
                        json.dumps(
                            {
                                "type": "GENERIC",
                                "created_at": "2026-12-21T10:00:07Z",
                                "content": "Command exited with code 1\nModuleNotFoundError: No module named foo",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            (agy_base / "brain" / "cid-ok" / "plan.md").write_text("# Plan\nDeploy cleanly.\n", encoding="utf-8")

            noise_logs = agy_base / "brain" / "cid-noise" / ".system_generated" / "logs"
            noise_logs.mkdir(parents=True)
            (noise_logs / "transcript.jsonl").write_text(
                json.dumps({"type": "USER_INPUT", "created_at": "2026-12-21T10:01:00Z", "content": "Reply with exactly: PONG"}) + "\n",
                encoding="utf-8",
            )

            # 2. Codex with boilerplate + compacted + base64 image + encrypted_reasoning
            codex_dir = home / ".codex" / "sessions" / "2026" / "12"
            codex_dir.mkdir(parents=True)
            cpath = codex_dir / "rollout-test.jsonl"
            big_img = "data:image/jpeg;base64," + ("B" * 3000)
            cpath.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "session_meta", "timestamp": "2026-12-21T11:00:00Z", "payload": {"session_id": "codex-1", "cwd": "/work/proj"}}),
                        json.dumps({"type": "response_item", "timestamp": "2026-12-21T11:00:01Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md boilerplate"}]}}),
                        json.dumps({"type": "compacted", "timestamp": "2026-12-21T11:00:02Z", "payload": {"replacement_history": [big_img]}}),
                        json.dumps({"type": "response_item", "timestamp": "2026-12-21T11:00:03Z", "payload": {"type": "reasoning", "encrypted_content": "ZZZ" * 500}}),
                        json.dumps({"type": "response_item", "timestamp": "2026-12-21T11:00:04Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "修复训练脚本"}, {"type": "input_image", "image_url": big_img}]}}),
                        json.dumps({"type": "response_item", "timestamp": "2026-12-21T11:00:05Z", "payload": {"type": "function_call", "name": "edit_file", "arguments": '{"path": "train.py"}'}}),
                        json.dumps({"type": "response_item", "timestamp": "2026-12-21T11:00:06Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "已修复学习率调度。"}]}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            # 3. Claude Code
            cl_dir = home / ".claude" / "projects" / "demo"
            cl_dir.mkdir(parents=True)
            (cl_dir / "sess1.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"type": "user", "timestamp": "2026-12-21T12:00:00Z", "cwd": "/work/cl", "message": {"role": "user", "content": "<local-command-caveat>skip me"}}),
                        json.dumps({"type": "user", "timestamp": "2026-12-21T12:00:01Z", "cwd": "/work/cl", "message": {"role": "user", "content": "排查 CUDA OOM"}}),
                        json.dumps({"type": "assistant", "timestamp": "2026-12-21T12:00:05Z", "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "secret thought"}, {"type": "text", "text": "建议减小 batch_size"}, {"type": "tool_use", "name": "Read", "input": {"path": "cfg.yaml"}}]}}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            cursors = CursorStore(home / "cursors.json")
            res1 = collect_all(home=home, cursors=cursors, sources={"agy_cli", "codex", "claude"}, lookback_days=0)

            for rp, st, off, nseq, meta in res1["cursor_updates"]:
                cursors.set_file(rp, st, off, nseq, meta)
            for ak, sha in res1["artifact_updates"]:
                cursors.mark_artifact(ak, sha)
            cursors.save()

            cids = {(c["source"], c["conversation_id"]) for c in res1["conversations"]}
            self.assertEqual(cids, {("agy_cli", "cid-ok"), ("codex", "codex-1"), ("claude", "sess1")})
            self.assertEqual(len(res1["artifacts"]), 1)
            self.assertEqual(res1["artifacts"][0]["name"], "plan.md")

            agy_turns = [t for t in res1["turns"] if t["source"] == "agy_cli"]
            self.assertEqual([t["role"] for t in agy_turns], ["user", "assistant", "tool_error"])
            self.assertIn("[Feishu]", agy_turns[0]["content"])
            self.assertIn("[REDACTED:API_KEY]", agy_turns[0]["content"])
            self.assertEqual(agy_turns[1]["tools"][0]["name"], "run_command")
            self.assertIn("ModuleNotFoundError", agy_turns[2]["content"])

            codex_turns = [t for t in res1["turns"] if t["source"] == "codex"]
            self.assertEqual(len(codex_turns), 2)
            self.assertNotIn("BBBBBBBB", codex_turns[0]["content"])
            self.assertIn("[image:jpeg", codex_turns[0]["content"])
            self.assertEqual(codex_turns[1]["tools"][0]["name"], "edit_file")

            cl_turns = [t for t in res1["turns"] if t["source"] == "claude"]
            self.assertEqual(len(cl_turns), 2)
            self.assertNotIn("secret thought", cl_turns[1]["content"])

            cursors2 = CursorStore(home / "cursors.json")
            res2 = collect_all(home=home, cursors=cursors2, sources={"agy_cli", "codex", "claude"}, lookback_days=0)
            self.assertEqual(len(res2["turns"]), 0)
            self.assertEqual(len(res2["artifacts"]), 0)

            with tpath.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "created_at": "2026-12-21T10:05:00Z", "content": "继续下一步"}) + "\n")
            res3 = collect_all(home=home, cursors=cursors2, sources={"agy_cli", "codex", "claude"}, lookback_days=0)
            self.assertEqual(len(res3["turns"]), 1)
            self.assertEqual(res3["turns"][0]["content"], "继续下一步")
            self.assertEqual(res3["turns"][0]["seq"], 4)


if __name__ == "__main__":
    unittest.main()
