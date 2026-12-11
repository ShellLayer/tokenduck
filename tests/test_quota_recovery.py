"""Quota transport retries and privacy of the last connection issue."""

import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

import tokenduck as app
from test_tokenduck import bare_bar


class ReadRetryTests(unittest.TestCase):
    url = "https://example.invalid/quota"

    def test_transient_get_retries_once_with_remaining_budget(self):
        with patch.object(app, "_urlopen", side_effect=[URLError(TimeoutError()), io.BytesIO(b'{"ok":true}')]) as read, \
             patch.object(app.time, "sleep"), patch.object(app.time, "monotonic", side_effect=[100, 103, 104]):
            self.assertEqual(app._read_quota_json(Request(self.url), 15), {"ok": True})
        self.assertEqual([call.kwargs["timeout"] for call in read.call_args_list], [15, 11])

    def test_server_cooldown_auth_errors_posts_and_spent_budget_are_not_retried(self):
        for method, code, headers, budget in (("GET", 429, {}, 15), ("GET", 401, {}, 15), ("GET", 403, {}, 15),
                                              ("GET", 503, {"Retry-After": "10"}, 15), ("POST", 503, {}, 15),
                                              ("GET", 502, {}, .2)):
            error = HTTPError(self.url, code, "", headers, None)
            self.addCleanup(error.close)
            with self.subTest(code=code, method=method, budget=budget), \
                 patch.object(app, "_urlopen", side_effect=error) as read, self.assertRaises(HTTPError):
                app._read_quota_json(Request(self.url, method=method), budget)
            self.assertEqual(read.call_count, 1)

    def test_second_failure_escapes_and_json_errors_are_not_replayed(self):
        with patch.object(app, "_urlopen", side_effect=ConnectionResetError()) as read, \
             patch.object(app.time, "sleep"), self.assertRaises(ConnectionResetError):
            app._read_quota_json(Request(self.url), 15)
        self.assertEqual(read.call_count, 2)
        with patch.object(app, "_urlopen", return_value=io.BytesIO(b"bad")) as read, self.assertRaises(ValueError):
            app._read_quota_json(Request(self.url), 15)
        self.assertEqual(read.call_count, 1)


class AccountHistoryTests(unittest.TestCase):
    def test_error_badge_and_successful_recovery_keep_distinct_status(self):
        for cls, label in ((app.TemporaryQuotaError, "暂时不可用"), (app.QuotaAuthError, "需验证账号"),
                           (app.QuotaRateLimitError, "请求受限"), (RuntimeError, "读取失败")):
            with self.subTest(label=label):
                bar = bare_bar()
                bar._account_window = Mock()
                bar._account_status_vars = {p: Mock() for p in app._ACCOUNT_FIELDS}
                bar._account_badges = {p: Mock() for p in app._ACCOUNT_FIELDS}
                bar._account_buttons = {p: (Mock(), Mock()) for p in app._ACCOUNT_FIELDS}
                bar._account_notice_text = Mock()
                bar._account_notices["codex"] = "上次切换失败"
                data, saved = bar.data, bar.last_success["codex"]
                with patch.object(app, "fetch_usage", side_effect=cls("test failure")):
                    bar._fetch_provider("codex")
                bar._update_account_status()
                bar._account_badges["codex"].set.assert_called_with(label)
                self.assertIs(bar.data, data)
                self.assertEqual(bar.last_success["codex"], saved)
                bar._accept_quota("codex", data)
                bar._update_account_status()
                bar._account_badges["codex"].set.assert_called_with("已连接")
                self.assertIn("上次异常", bar._account_status_vars["codex"].set.call_args.args[0])
                self.assertIn("上次切换失败", bar._account_notice_text.set.call_args.args[0])
                bar._forget_quota("codex")
                self.assertNotIn("codex", bar.last_issues)

    def test_cache_validates_and_only_retains_public_category_and_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "cache.json")
            stamp = time.time()
            with patch.object(app, "DATA_DIR", folder), patch.object(app, "CACHE_PATH", str(path)):
                app.save_usage_cache({
                    "codex": {"last_issue": {"kind": "temporary", "at": stamp, "raw": "fixture-private"}},
                    "kimi": {"last_issue": {"kind": ["fixture-private"], "at": stamp}},
                    "zcode": {"last_issue": {"kind": "auth", "at": 1e28}}})
                expected = {"codex": {"last_issue": {"kind": "temporary", "at": stamp}}}
                self.assertEqual(json.loads(path.read_text()), expected)
                self.assertEqual(app.load_usage_cache(), expected)
