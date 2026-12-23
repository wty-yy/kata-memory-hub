"""End-to-end tests for Memory Hub HTTP server, FTS5 trigram search, token scope isolation, and CDT budgets."""

from __future__ import annotations

import gzip
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent.client import post_json_gzip, run_sync_once
from hub.db import MemoryHubDB
from hub.server import MemoryHubHTTPServer, TokenStore


class TestHubEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["MEMORY_HUB_QUIET"] = "1"
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.cfg_dir = self.root / "config"
        self.rel_dir = self.root / "client-release"
        self.web_dir = SRC_DIR / "hub" / "web"
        self.cfg_dir.mkdir(parents=True)

        self.admin_token = "mh_adm_test_admin_token_123456"
        self.worker_token = "mh_w_test_worker_write_only_123456"
        (self.cfg_dir / "tokens.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "tokens": [
                        {"device_id": "workstation", "display_name": "Dev-Workstation", "role": "admin", "token": self.admin_token},
                        {"device_id": "gpu-node-01", "display_name": "GPU Node 01", "role": "write_only", "token": self.worker_token},
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.db = MemoryHubDB(
            self.data_dir / "memory_hub.sqlite",
            daily_ingress_limit_bytes=50 * 1024 * 1024,
            monthly_egress_warn_bytes=10 * 1024 * 1024,
            monthly_egress_limit_bytes=20 * 1024 * 1024,
            max_db_bytes=100 * 1024 * 1024,
        )
        self.srv = MemoryHubHTTPServer(
            ("127.0.0.1", 0),
            db=self.db,
            tokens=TokenStore(self.cfg_dir / "tokens.json"),
            web_dir=self.web_dir,
            release_dir=self.rel_dir,
        )
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.db.close()
        self._tmp.cleanup()

    def _get(self, path: str, token: str = "") -> tuple[int, dict]:
        headers = {"Accept-Encoding": "gzip"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"{self.base_url}{path}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                return resp.status, json.loads(body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                return exc.code, json.loads(body.decode("utf-8"))
            except Exception:
                return exc.code, {"raw": body.decode("utf-8", errors="replace")}

    def test_static_web_assets_and_etag(self) -> None:
        for path, expected_ct in (
            ("/", "text/html"),
            ("/i18n.js", "application/javascript"),
            ("/figtree.woff2", "font/woff2"),
        ):
            req = urllib.request.Request(f"{self.base_url}{path}", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn(expected_ct, resp.headers.get("Content-Type", ""))
                etag = resp.headers.get("ETag", "")
                self.assertTrue(etag.startswith('W/"'))

            req_304 = urllib.request.Request(f"{self.base_url}{path}", headers={"If-None-Match": etag})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_304, timeout=10)
            self.assertEqual(ctx.exception.code, 304)

    def test_write_only_isolation_idempotency_fts_and_backup(self) -> None:
        payload = {
            "device": {"display_name": "GPU Node 01", "platform": "linux-x86_64", "hostname": "gpu-node-01"},
            "conversations": [
                {
                    "source": "agy_cli",
                    "conversation_id": "conv-rl-01",
                    "title": "Quadruped PPO 强化学习训练",
                    "workspace": "/work/rl-policy-lab",
                    "first_ts": "2026-12-21T02:00:00Z",
                    "last_ts": "2026-12-21T02:10:00Z",
                }
            ],
            "turns": [
                {
                    "source": "agy_cli",
                    "conversation_id": "conv-rl-01",
                    "turn_key": "b0:u",
                    "seq": 1,
                    "role": "user",
                    "created_at": "2026-12-21T02:00:00Z",
                    "content": "帮我检查分布式训练集群和 PPO 的收敛曲线",
                    "tools": [],
                },
                {
                    "source": "agy_cli",
                    "conversation_id": "conv-rl-01",
                    "turn_key": "b120:a",
                    "seq": 2,
                    "role": "assistant",
                    "created_at": "2026-12-21T02:05:00Z",
                    "content": "已完成检查，reward 稳定在 24.5。",
                    "tools": [{"name": "run_command", "target": "CommandLine=tensorboard"}],
                },
            ],
            "artifacts": [
                {
                    "source": "agy_cli",
                    "conversation_id": "conv-rl-01",
                    "name": "summary.md",
                    "content": "# Training Summary\nReward converged.",
                }
            ],
        }
        st, resp, _, _ = post_json_gzip(f"{self.base_url}/api/v1/ingest", self.worker_token, payload)
        self.assertEqual(st, 200)
        self.assertEqual(resp["device_id"], "gpu-node-01")
        self.assertEqual(resp["turns_inserted"], 2)
        self.assertEqual(resp["artifacts_upserted"], 1)

        st2, resp2, _, _ = post_json_gzip(f"{self.base_url}/api/v1/ingest", self.worker_token, payload)
        self.assertEqual(st2, 200)
        self.assertEqual(resp2["turns_inserted"], 0)
        self.assertEqual(resp2["turns_skipped"], 2)
        self.assertEqual(resp2["artifacts_upserted"], 0)

        for protected in ("/api/v1/digest?date=2026-12-21", "/api/v1/search?q=PPO", "/api/v1/devices", "/api/v1/traffic", "/api/v1/conversations/conv-rl-01"):
            code, _ = self._get(protected, token=self.worker_token)
            self.assertEqual(code, 403, f"expected 403 for write_only on {protected}")

        code, _ = self._get("/api/v1/digest?date=2026-12-21")
        self.assertEqual(code, 401)

        code, dig = self._get("/api/v1/digest?date=2026-12-21", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(dig["conversation_count"], 1)
        self.assertEqual(dig["turn_count"], 2)

        code, hits = self._get("/api/v1/search?q=%E5%88%86%E5%B8%83%E5%BC%8F%E8%AE%AD%E7%BB%83", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(hits["count"], 1)
        self.assertEqual(hits["hits"][0]["device_id"], "gpu-node-01")

        code, short_hits = self._get("/api/v1/search?q=24", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(short_hits["count"], 1)

        code, detail = self._get("/api/v1/conversations/conv-rl-01", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(len(detail["turns"]), 2)
        self.assertEqual(len(detail["artifacts"]), 1)

        code, traffic = self._get("/api/v1/traffic", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertGreater(traffic["ingress"]["today_wire_bytes"], 0)
        self.assertGreater(traffic["egress"]["today_wire_bytes"], 0)

        bak = self.db.backup_to(self.root / "backups" / "test.sqlite")
        self.assertTrue(bak.is_file())

    def test_ingress_and_egress_429_circuit_breakers(self) -> None:
        self.db.daily_ingress_limit_bytes = 50
        st, resp, _, _ = post_json_gzip(
            f"{self.base_url}/api/v1/ingest",
            self.worker_token,
            {"conversations": [], "turns": [{"source": "codex", "conversation_id": "c1", "role": "user", "content": "hello world" * 20}]},
        )
        self.assertEqual(st, 429)
        self.assertEqual(resp["error"], "daily_ingress_limit")

        self.db.record_traffic(device_id="workstation", direction="egress", endpoint="/api/v1/digest", wire_bytes=200, raw_bytes=400)
        self.db.monthly_egress_limit_bytes = 100
        code, err = self._get("/api/v1/digest?date=2026-12-21", token=self.admin_token)
        self.assertEqual(code, 429)
        self.assertEqual(err["error"], "monthly_egress_limit")

        code_t, traffic = self._get("/api/v1/traffic", token=self.admin_token)
        self.assertEqual(code_t, 200)
        self.assertTrue(traffic["egress"]["cdt_hard_blocked"])

    def test_agent_full_sync_against_live_server(self) -> None:
        fake_home = self.root / "fake_home"
        logs = fake_home / ".gemini" / "antigravity-cli" / "brain" / "c-live" / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text(
            json.dumps({"type": "USER_INPUT", "created_at": "2026-12-21T08:00:00Z", "content": "测试端到端增量上传"}) + "\n",
            encoding="utf-8",
        )
        state = self.root / "agent_state"
        r1 = run_sync_once(
            hub_url=self.base_url,
            token=self.admin_token,
            device_name="Dev-Workstation",
            home=fake_home,
            state_dir=state,
            sources={"agy_cli"},
            lookback_days=0,
        )
        self.assertEqual(r1["turns_inserted"], 1)

        r2 = run_sync_once(
            hub_url=self.base_url,
            token=self.admin_token,
            device_name="Dev-Workstation",
            home=fake_home,
            state_dir=state,
            sources={"agy_cli"},
            lookback_days=0,
        )
        self.assertTrue(r2.get("heartbeat"))
        self.assertEqual(r2["batches"], 0)

    def test_daily_stats_and_trusted_read_ips_security(self) -> None:
        payload = {
            "device": {"display_name": "GPU Node 01"},
            "conversations": [{"source": "codex", "conversation_id": "c-stat", "title": "Stats test", "first_ts": "2026-12-21T08:00:00Z", "last_ts": "2026-12-21T08:01:00Z"}],
            "turns": [{"source": "codex", "conversation_id": "c-stat", "turn_key": "k1", "seq": 1, "role": "user", "created_at": "2026-12-21T08:00:00Z", "content": "测试每日统计"}],
        }
        st, _, _, _ = post_json_gzip(f"{self.base_url}/api/v1/ingest", self.worker_token, payload)
        self.assertEqual(st, 200)

        code, health = self._get("/api/v1/health")
        self.assertEqual(code, 200)
        self.assertFalse(health["trusted_read"])
        code, _ = self._get("/api/v1/stats/daily?days=7")
        self.assertEqual(code, 401)

        code, stats = self._get("/api/v1/stats/daily?days=7", token=self.admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(len(stats["days"]), 7)
        self.assertEqual(stats["totals"]["turns"], 1)
        self.assertTrue(any(s["source"] == "codex" for s in stats["by_source"]))

        self.srv.trusted_read_ips = frozenset({"127.0.0.1"})
        code, health2 = self._get("/api/v1/health")
        self.assertTrue(health2["trusted_read"])

        code, stats2 = self._get("/api/v1/stats/daily?days=7")
        self.assertEqual(code, 200)
        self.assertEqual(stats2["totals"]["turns"], 1)

        code, _ = self._get("/api/v1/stats/daily?days=7", token=self.worker_token)
        self.assertEqual(code, 403)

        st_no_auth, _, _, _ = post_json_gzip(f"{self.base_url}/api/v1/ingest", "", payload)
        self.assertEqual(st_no_auth, 401)


if __name__ == "__main__":
    unittest.main()
