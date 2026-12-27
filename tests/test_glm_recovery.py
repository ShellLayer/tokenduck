"""GLM quota failures should keep the selected source and distinguish access from availability."""

import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import tokenduck as app
from quota_errors import issue_kind


class GlmRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(app, "_zcode_plan_cache", app._ZCodePlanCache()))
        self.desktop_login = Path(directory.name, "session.json")
        self.desktop_login.write_text(json.dumps({"zcodejwttoken": "fixture",
                                                "oauth:bigmodel:access_token": "fixture"}), encoding="utf-8")
        self.enterContext(patch.object(app, "ZCODE_CRED_PATH", str(self.desktop_login)))
        self.enterContext(patch.object(app, "ZCODE_CFG_PATH", str(Path(directory.name, "config.json"))))
        self.store = self.enterContext(patch.object(app, "ACCOUNT_STORE"))
        self.store.get.return_value = None
        self.key = self.enterContext(patch.object(app, "_zcode_api_key",
                                                  return_value=("fixture", "https://open.bigmodel.cn")))
        self.decrypt = self.enterContext(patch.object(app, "_zcode_decrypt", return_value="fixture"))

    def test_transient_monitor_failure_is_retried_on_same_source(self):
        unavailable = urllib.error.HTTPError("https://open.bigmodel.cn", 503, "unavailable", {}, None)
        self.addCleanup(unavailable.close)
        monitor = {"code": 200, "data": {"limits": [{"unit": 3, "number": 5, "percentage": 25}]}}
        with patch.object(app, "_urlopen", side_effect=[
                unavailable, io.StringIO(json.dumps(monitor)), TimeoutError()]) as requests, \
             patch.object(app.time, "sleep"):
            result = app.fetch_zcode_quota()
        self.assertEqual([call.args[0].full_url for call in requests.call_args_list],
                         ["https://open.bigmodel.cn" + path for path in
                          (app.ZCODE_MONITOR_PATH, app.ZCODE_MONITOR_PATH, app.ZCODE_SUB_PATH)])
        self.assertEqual(result["windows"][0]["used_percent"], 25)
        self.decrypt.assert_not_called()

    def test_each_read_fetches_quota_but_plan_query_is_bounded_and_scoped(self):
        def quota(pct, level="pro"):
            return {"level": level, "limits": [{"unit": 3, "number": 5, "percentage": pct}]}

        def subscription(name):
            return io.StringIO(json.dumps({"data": [{"status": "VALID", "productName": name,
                                                     "valid": "2099-11-13 10:00:00"}]}))

        with patch.object(app, "_read_zcode_quota", side_effect=[quota(1), quota(2), quota(3), quota(4),
                                                                quota(5, "max")]) as monitor, \
             patch.object(app, "_urlopen", side_effect=[subscription("A"), TimeoutError(),
                                                       subscription("B"), subscription("C")]) as plans:
            first = app.fetch_zcode_quota()
            second = app.fetch_zcode_quota()
            self.assertEqual(plans.call_count, 1)
            self.assertEqual((first["plan_name"], second["plan_name"]), ("A", "A"))
            self.assertEqual(second["windows"][0]["used_percent"], 2)
            self.key.return_value = ("different", "https://open.bigmodel.cn")
            other = app.fetch_zcode_quota()
            self.assertIsNone(other["plan_name"])
            self.assertIsNone(other["until"])
            self.key.return_value = ("different", "https://api.z.ai")
            self.assertEqual(app.fetch_zcode_quota()["plan_name"], "B")
            self.assertEqual(app.fetch_zcode_quota()["plan_name"], "C")
        self.assertEqual(monitor.call_count, 5)
        self.assertTrue(all(0 < call.kwargs["timeout"] <= 3 for call in plans.call_args_list))
        self.assertNotIn("different", repr(vars(app._zcode_plan_cache)))

    def test_plan_expiry_or_cooldown_rechecks_only_when_due(self):
        cache = app._zcode_plan_cache
        error = urllib.error.HTTPError("https://example.invalid", 429, "", {"Retry-After": "600"}, None)
        self.addCleanup(error.close)
        valid = io.StringIO('{"data":[{"status":"VALID","productName":"A","valid":"2030-04-05"}]}')
        with patch.object(app.time, "time", return_value=1000) as now, \
             patch.object(app.time, "monotonic", return_value=100) as mono, \
             patch.object(app, "_urlopen", side_effect=[valid, error, io.StringIO('{"data":[]}')]) as read:
            def get():
                return cache.get("https://example.invalid", "test", "pro", {}, 10)
            name, end = get()
            self.assertEqual(name, "A")
            now.return_value = end
            self.assertEqual(get(), (None, None))
            mono.return_value = 699
            self.assertEqual(get(), (None, None))
            self.assertEqual(read.call_count, 2)
            mono.return_value = 700
            self.assertEqual(get(), (None, None))
            self.assertEqual(read.call_count, 3)

    def test_monitor_failure_does_not_replace_short_windows_with_monthly_fallback(self):
        for code, kind in ((401, "auth"), (403, "read"), (408, "temporary"), (429, "rate"), (503, "temporary")):
            failure = urllib.error.HTTPError("https://open.bigmodel.cn", code, "fixture", {}, None)
            self.addCleanup(failure.close)
            with self.subTest(code=code), patch.object(app, "_read_quota_json", side_effect=failure) as read:
                with self.assertRaises(RuntimeError) as error:
                    app.fetch_zcode_quota()
                self.assertEqual(issue_kind(error.exception), kind)
                self.assertIn(str(code), str(error.exception))
                self.assertIn("套餐 key", str(error.exception))
                read.assert_called_once()
        self.decrypt.assert_not_called()

    def test_explicit_glm_counts_survive_a_one_unit_discrepancy(self):
        data = {"code": 200, "data": {"limits": [{"unit": 6, "number": 1, "percentage": 1,
                "usage": 20000, "currentValue": 215, "remaining": 19784}]}}
        with patch.object(app, "_read_quota_json", return_value=data), \
             patch.object(app, "_urlopen", side_effect=TimeoutError()):
            weekly = app.fetch_zcode_quota()["windows"][0]
        self.assertEqual((weekly["amount_used"], weekly["amount_left"], weekly["amount"]), (215, 19784, 20000))
        display = app._display_windows("zcode", {"windows": [weekly]})[0]
        self.assertEqual(display["amount_used"], 216)
        self.assertEqual(display["amount_used"] + display["amount_left"], display["amount"])
        self.assertEqual(display["used_percent"], 1.08)
        self.assertEqual(weekly["amount_used"], 215)

    def test_error_envelope_hides_message_and_keeps_rate_limit(self):
        response = {"code": "429", "msg": "private-fixture"}
        with patch.object(app, "_read_quota_json", return_value=response), self.assertRaises(RuntimeError) as error:
            app.fetch_zcode_quota()
        self.assertEqual(issue_kind(error.exception), "rate")
        self.assertNotIn("private-fixture", str(error.exception))
        self.decrypt.assert_not_called()

    def test_bad_monitor_json_is_a_read_error_even_without_monthly_login(self):
        self.desktop_login.unlink()
        with patch.object(app, "_read_quota_json", side_effect=ValueError("fixture-private")), \
             self.assertRaises(RuntimeError) as error:
            app.fetch_zcode_quota()
        self.assertEqual(issue_kind(error.exception), "read")
        self.assertIn("格式", str(error.exception))
        self.assertNotIn("登录", str(error.exception))

    def test_missing_monitor_endpoint_falls_back_only_for_desktop(self):
        failure = urllib.error.HTTPError("https://open.bigmodel.cn", 404, "absent", {}, None)
        self.addCleanup(failure.close)
        monthly = {"code": 0, "data": {"total_usage": {"used": 0, "limit": 1000}}}
        with patch.object(app, "_read_quota_json", side_effect=[failure, monthly]) as read:
            result = app.fetch_zcode_quota()
        self.assertEqual(result["windows"][0]["tag"], "月")
        self.assertEqual(read.call_args.args[0].full_url, app.ZCODE_USAGE_URL)
        self.store.get.return_value = {"key": "fixture", "site": "bigmodel"}
        with patch.object(app, "_read_quota_json", side_effect=failure) as read, self.assertRaises(RuntimeError) as error:
            app.fetch_zcode_quota()
        read.assert_called_once()
        self.assertIn("404", str(error.exception))

    def test_legacy_monthly_network_failure_does_not_request_login(self):
        self.key.return_value = None, None
        with patch.object(app, "_read_quota_json", side_effect=urllib.error.URLError("offline")), \
             self.assertRaises(RuntimeError) as error:
            app.fetch_zcode_quota()
        self.assertEqual(issue_kind(error.exception), "temporary")
        self.assertIn("月度", str(error.exception))

    def test_incomplete_local_write_is_distinct_from_missing_login_fields(self):
        self.key.return_value = None, None
        for content, kind in (('{"state":', "temporary"), ("{}", "auth")):
            self.desktop_login.write_text(content, encoding="utf-8")
            with self.subTest(kind=kind), patch.object(app, "_read_quota_json") as read, \
                 self.assertRaises(RuntimeError) as error:
                app.fetch_zcode_quota()
            self.assertEqual(issue_kind(error.exception), kind)
            read.assert_not_called()

    def test_absent_login_is_distinct_from_valid_key_with_no_quota_windows(self):
        self.desktop_login.unlink()
        with patch.object(app, "_read_quota_json", return_value={"code": 0, "data": {"limits": []}}), \
             self.assertRaises(RuntimeError) as error:
            app.fetch_zcode_quota()
        self.assertEqual(issue_kind(error.exception), "read")
        self.assertIn("未返回可显示的额度", str(error.exception))
        self.key.return_value = None, None
        with self.assertRaises(RuntimeError) as missing:
            app.fetch_zcode_quota()
        self.assertEqual(issue_kind(missing.exception), "auth")


if __name__ == "__main__":
    unittest.main()
