"""Tests for Web UI bilingual i18n key parity, placeholder alignment, and sanitization."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "src" / "hub" / "web"
I18N_JS = WEB_DIR / "i18n.js"
INDEX_HTML = WEB_DIR / "index.html"

PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def load_messages() -> dict[str, dict[str, str]]:
    src = I18N_JS.read_text(encoding="utf-8")
    m = re.search(r"/\*\s*MESSAGES_JSON_START\s*\*/\s*(\{[\s\S]*?\})\s*/\*\s*MESSAGES_JSON_END\s*\*/", src)
    assert m is not None, "MESSAGES JSON block markers missing in src/hub/web/i18n.js"
    return json.loads(m.group(1))


class TestWebI18nAndSanitization(unittest.TestCase):
    def test_locale_key_and_placeholder_parity(self) -> None:
        messages = load_messages()
        self.assertEqual(set(messages.keys()), {"zh-CN", "en"})

        zh = messages["zh-CN"]
        en = messages["en"]

        zh_keys = set(zh.keys())
        en_keys = set(en.keys())
        self.assertEqual(zh_keys - en_keys, set(), f"Missing keys in en: {sorted(zh_keys - en_keys)}")
        self.assertEqual(en_keys - zh_keys, set(), f"Missing keys in zh-CN: {sorted(en_keys - zh_keys)}")
        self.assertGreater(len(en_keys), 80)

        for key in sorted(en_keys):
            self.assertTrue(isinstance(zh[key], str) and zh[key].strip(), f"Empty zh-CN value for {key}")
            self.assertTrue(isinstance(en[key], str) and en[key].strip(), f"Empty en value for {key}")
            zh_ph = set(PLACEHOLDER_RE.findall(zh[key]))
            en_ph = set(PLACEHOLDER_RE.findall(en[key]))
            self.assertEqual(zh_ph, en_ph, f"Placeholder mismatch for {key}: zh={zh_ph} en={en_ph}")
            if key != "topbar.langToZhTitle":
                self.assertIsNone(CJK_RE.search(en[key]), f"Unexpected CJK characters in en[{key!r}]: {en[key]!r}")

    def test_all_html_and_js_i18n_keys_exist(self) -> None:
        messages = load_messages()
        valid_keys = set(messages["en"].keys())
        html = INDEX_HTML.read_text(encoding="utf-8")

        attr_keys = set(re.findall(r'data-i18n(?:-[a-z]+)*="([^"]+)"', html))
        call_keys = set(re.findall(r"""\bt\(\s*['"]([a-zA-Z0-9_.]+)['"]""", html))
        err_keys = set(re.findall(r"""showAuth\(\s*[^)]*['"](auth\.[a-zA-Z0-9_]+)['"]""", html))
        referenced = attr_keys | call_keys | err_keys

        self.assertGreater(len(referenced), 50)
        missing = sorted(referenced - valid_keys)
        self.assertEqual(missing, [], f"Undefined i18n keys referenced in index.html: {missing}")

        # Verify single-button language & theme toggles exist
        self.assertIn('id="langToggleBtn"', html)
        self.assertIn('id="themeToggleBtn"', html)
        self.assertIn('<script src="/i18n.js"></script>', html)

    def test_no_hardcoded_private_endpoints_in_web_or_deploy(self) -> None:
        forbidden_patterns = [
            re.compile(r"\b(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+):1112\b"),
            re.compile(r"(?:tcp|udp)://\d+\.\d+\.\d+\.\d+:11010"),
            re.compile(r"/home/(?!demo\b|user\b)[a-zA-Z0-9_-]+"),
        ]
        files = [
            INDEX_HTML,
            I18N_JS,
            ROOT / "scripts" / "manage.py",
            ROOT / "deploy" / "memory-hub.service",
            ROOT / "deploy" / "memory-hub-agent.service",
            ROOT / "deploy" / "memory-hub-backup.service",
            ROOT / "deploy" / "easytier-lab.toml.template",
        ]
        for fpath in files:
            content = fpath.read_text(encoding="utf-8")
            for pat in forbidden_patterns:
                m = pat.search(content)
                if m is not None:
                    self.fail(f"Forbidden hardcoded endpoint/path {m.group(0)!r} found in {fpath}")

    def test_i18n_resolution_priority_with_node(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = f"""
const i18n = require({json.dumps(str(I18N_JS))});
const assert = require('assert');
// Priority: ?lang= > localStorage > navigator.language
assert.strictEqual(i18n.resolveLocale({{ search: '?lang=en', stored: 'zh-CN', navigatorLang: 'zh-CN' }}), 'en');
assert.strictEqual(i18n.resolveLocale({{ search: '?lang=zh-CN', stored: 'en', navigatorLang: 'en-US' }}), 'zh-CN');
assert.strictEqual(i18n.resolveLocale({{ search: '?lang=zh', stored: 'en', navigatorLang: 'en-US' }}), 'zh-CN');
assert.strictEqual(i18n.resolveLocale({{ search: '', stored: 'zh-CN', navigatorLang: 'en-US' }}), 'zh-CN');
assert.strictEqual(i18n.resolveLocale({{ search: '', stored: 'en', navigatorLang: 'zh-CN' }}), 'en');
assert.strictEqual(i18n.resolveLocale({{ search: '', stored: null, navigatorLang: 'zh-CN' }}), 'zh-CN');
assert.strictEqual(i18n.resolveLocale({{ search: '', stored: null, navigatorLang: 'en-US' }}), 'en');
assert.strictEqual(i18n.resolveLocale({{ search: '', stored: null, navigatorLang: 'fr-FR' }}), 'en');
assert.strictEqual(i18n.t('digest.docBadge', {{ n: 3 }}, 'en'), '3 docs');
assert.strictEqual(i18n.t('digest.docBadge', {{ n: 3 }}, 'zh-CN'), '3 文档');
assert.strictEqual(i18n.formatDayHeading('2026-12-22', 'en'), 'Tue, Dec 22, 2026');
assert.strictEqual(i18n.formatDayHeading('2026-12-22', 'zh-CN'), '2026年12月22日 星期二');
console.log('NODE_I18N_OK');
"""
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
        self.assertIn("NODE_I18N_OK", proc.stdout)

    def test_cli_entrypoints_help_out_of_the_box(self) -> None:
        for script_rel in (
            "src/hub/server.py",
            "src/agent/run.py",
            "src/cli/query.py",
            "scripts/manage.py",
        ):
            proc = subprocess.run(
                [sys.executable, str(ROOT / script_rel), "--help"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"{script_rel} --help failed: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
