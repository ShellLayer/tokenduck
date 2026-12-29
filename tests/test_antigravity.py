"""Only synthetic responses and mocked subprocesses. Never start the real CLI."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import antigravity as agy
from subscription_menu import subscription_menu_rows
import tokenduck as app
from test_tokenduck import bare_bar


def bucket(group, period, fraction, reset=None):
    return {"id": f"{group}-{period}", "window": period, "remaining_fraction": fraction,
            "reset_time": reset, "description": "PRIVATE"}


def envelope():
    return {"status": "SUCCESS", "num_turns": 0, "response": "PRIVATE", "conversation_id": "PRIVATE",
            "command": {"name": "usage", "data": {"groups": [
                {"name": "Claude and GPT models", "buckets": [
                    bucket("3p", "weekly", 1), bucket("3p", "5h", 1)]},
                {"name": "Gemini Models", "buckets": [
                    bucket("gemini", "weekly", .75, "2099-01-03T17:43:55Z"),
                    bucket("gemini", "5h", .625, "2098-12-29T18:51:14.125+00:00")]}]}}}


def completed(out=b"", err=b"", status=0):
    return subprocess.CompletedProcess([], status, out, err)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder), "GEMINI_API_KEY": "PRIVATE",
                                                "AGY_API_KEY": "PRIVATE", "HTTP_PROXY": "PRIVATE"}))
        self.path = self.folder / "agy" / "bin" / "agy.exe"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"fake binary")
        self.run = self.enterContext(patch.object(agy.subprocess, "run", side_effect=AssertionError("must mock")))
        self.enterContext(patch.object(agy.subprocess, "Popen", side_effect=AssertionError("unexpected launch")))
        agy._check_install.cache_clear()
        self.addCleanup(agy._check_install.cache_clear)
        self.verified = completed(b"verified\r\n")
        self.help = completed(err=b"Usage of agy.exe:\r\n  usage           Show account quota usage\r\n")
        self.success = completed(json.dumps(envelope()).encode())

    def test_fixed_signed_cli_only_no_project_or_credentials(self):
        self.run.side_effect = [self.verified, self.help, self.success, self.success]
        for _ in range(2):
            result = agy.fetch_antigravity()
            self.assertNotIn("PRIVATE", str(result))
        calls = self.run.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertIn("Get-AuthenticodeSignature", calls[0].args[0][-1])
        self.assertIn("Google LLC", calls[0].args[0][-1])
        self.assertEqual(calls[1].args[0], [str(self.path), "--help"])
        for call in calls[2:]:
            self.assertEqual(call.args[0], [str(self.path), "usage", "--json"])
            self.assertFalse(call.kwargs["shell"])
            self.assertEqual(call.kwargs["cwd"], str(self.path.parent))
            self.assertNotIn("PRIVATE", str(call.kwargs["env"]))
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
            self.assertTrue(call.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)
            self.assertLessEqual(call.kwargs["timeout"], 30)

    def test_missing_and_untrusted_install_never_run(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder/"empty"), "PATH": str(self.path.parent)}):
            with self.assertRaisesRegex(RuntimeError, "未找到"):
                agy.fetch_antigravity()
        self.run.assert_not_called()
        for value in (completed(b"verified", status=1), completed(b"UNKNOWN")):
            self.run.side_effect = [value]
            with self.assertRaisesRegex(RuntimeError, "签名"):
                agy.fetch_antigravity()
        self.assertTrue(all(c.args[0][0] != str(self.path) for c in self.run.call_args_list))

    def test_unsupported_subcommand_cannot_be_interpreted_as_a_prompt(self):
        self.run.side_effect = [self.verified, completed(b"Usage of agy.exe:\n  --json-schema")]
        with self.assertRaisesRegex(RuntimeError, "更新"):
            agy.fetch_antigravity()
        self.assertEqual(self.run.call_count, 2)

    def test_replaced_executable_requires_a_new_signature(self):
        self.run.side_effect = [self.verified, self.help, self.success, completed(b"rejected")]
        agy.fetch_antigravity()
        self.path.write_bytes(b"changed in-place")
        with self.assertRaisesRegex(RuntimeError, "签名"):
            agy.fetch_antigravity()
        self.assertEqual(self.run.call_count, 4)

    def test_cli_error_output_never_leaks_into_ui(self):
        self.run.side_effect = [self.verified, self.help, completed(err=b"not logged in PRIVATE", status=1),
                               completed(err=b"PRIVATE 429", status=1),
                               completed(err=b"network timeout PRIVATE", status=1),
                               subprocess.TimeoutExpired("PRIVATE", 25), completed(b"PRIVATE invalid json")]
        for expected in (app.QuotaAuthError, app.QuotaRateLimitError, app.TemporaryQuotaError,
                         app.TemporaryQuotaError, RuntimeError):
            with self.assertRaises(expected) as raised:
                agy.fetch_antigravity()
            self.assertNotIn("PRIVATE", str(raised.exception))


class QuotaTests(unittest.TestCase):
    def test_reversed_groups_and_periods_preserve_exact_ratios(self):
        result = agy.parse_usage(envelope())
        primary = result["windows"]
        self.assertEqual([w["tag"] for w in primary], ["5h", "w"])
        self.assertEqual([w["used_percent"] for w in primary], [37.5, 25])
        self.assertEqual(primary[0]["reset_at"] % 1, .125)
        self.assertGreater(primary[1]["reset_at"], primary[0]["reset_at"])
        self.assertEqual([w["used_percent"] for w in result["other_windows"]], [0, 0])
        self.assertIsNone(result["other_windows"][0]["reset_at"])

    def test_bad_or_absent_values_never_imply_full_or_change_group(self):
        for ratio in (None, "0", True, [], float("nan"), float("inf"), -.01, 1.01):
            raw = envelope()
            raw["command"]["data"]["groups"][1]["buckets"] = [bucket("gemini", "weekly", ratio)]
            with self.assertRaises(RuntimeError):
                agy.parse_usage(raw)
        raw = envelope()
        raw["command"]["data"]["groups"][1]["buckets"] = [
            bucket("unknown", "weekly", 1), bucket("gemini", "monthly", .6),
            bucket("gemini", "5h", 0, "bad"), None]
        self.assertEqual(agy.parse_usage(raw)["windows"], [{"tag": "5h", "used_percent": 100, "reset_at": None}])
        raw["command"]["name"] = "other"
        with self.assertRaises(RuntimeError):
            agy.parse_usage(raw)

    def test_auth_errors_are_safe_and_not_inferred_from_arbitrary_model_text(self):
        with self.assertRaises(app.QuotaAuthError) as raised:
            agy.parse_usage({"status": "ERROR", "error": "sign in PRIVATE"})
        self.assertNotIn("PRIVATE", str(raised.exception))
        self.assertNotIn("PRIVATE", str(agy.parse_usage(envelope())))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.bar = bar = bare_bar()
        self.fetch = self.enterContext(patch.object(agy, "fetch_antigravity", return_value=agy.parse_usage(envelope())))
        self.cli = self.enterContext(patch.object(app, "subprocess"))
        self.cli.Popen.side_effect = AssertionError("unexpected launch")
        self.store = self.enterContext(patch.object(app, "ACCOUNT_STORE"))
        self.enterContext(patch.object(app, "_urlopen", side_effect=AssertionError("no live network")))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(app, "DATA_DIR", folder))
        self.enterContext(patch.object(app, "CACHE_PATH", str(Path(folder)/"cache.json")))
        bar._post_ui = Mock()
        bar._account_window = None
        bar._recovery_notice = Mock()
        bar.anchor = lambda: bar._layout_rows(48)
        bar.agy_data = None

    def test_explicit_opt_in_and_no_credential_import_or_disk_cache(self):
        b = self.bar
        b._check_one("agy")
        self.fetch.assert_not_called()
        b.cfg.update(enabled_providers=["agy"], notify_recovery=True, smart_refresh=True, interval_minutes=1)
        b._load_account_sources()
        b.fetch_once()
        self.fetch.assert_called_once_with()
        self.assertEqual(b._poll_seconds("agy", 0), 900)
        self.assertNotIn("agy", b._availability)
        self.assertNotIn("agy", json.loads(Path(app.CACHE_PATH).read_text(encoding="utf-8")))
        self.assertNotIn("agy", app._public_cache_entries({"agy": {"data": b.agy_data, "saved_at": time.time()}}))
        self.assertFalse(self.store.mock_calls)
        self.assertFalse(self.cli.mock_calls)
        b._apply_monitoring(dict(b.cfg, enabled_providers=["codex"]))
        b._check_one("agy")
        self.fetch.assert_called_once()
        self.assertIsNone(b.agy_data)

    def test_four_rows_and_secondary_group_details(self):
        b = self.bar
        b.data["rate_limit"]["primary_window"]["limit_window_seconds"] = 604800
        b.render()
        width = b.width
        b.cfg["enabled_providers"] = list(app.PROVIDERS)
        b._check_one("agy")
        for mode, expected in (("used", ["37.50%", "25%"]), ("remaining", ["62.50%", "75%"])):
            b.cfg["quota_display"] = mode
            b.render()
            items = b.canvas.items
            self.assertEqual([items[f"label{i}"]["coords"][1] for i in range(4)], [6, 18, 30, 42])
            self.assertEqual(items["pct0-1"]["state"], "hidden")
            self.assertEqual(items["bg0-0"]["coords"][2], b.width-3)
            self.assertEqual([items[f"pct3-{i}"]["text"] for i in (0, 1)], expected)
            self.assertTrue(all(items[f"cd3-{i}"]["state"] == "normal" for i in (0, 1)))
            rows = str(subscription_menu_rows(b.subscription_sections()))
            self.assertIn("Antigravity", rows)
            self.assertIn("Claude / GPT", rows)
            self.assertNotIn("PRIVATE", rows)
            self.assertEqual(b.width, width)

    def test_network_failure_preserves_reading_and_login_rejection_clears_it(self):
        b = self.bar
        b.cfg["enabled_providers"] = ["agy"]
        b._check_one("agy")
        old = b.agy_data
        self.fetch.side_effect = app.TemporaryQuotaError("offline")
        b._check_one("agy")
        self.assertIs(old, b.agy_data)
        self.assertGreaterEqual(b._network_retries["agy"][1], 60)
        self.fetch.side_effect = app.QuotaAuthError("login")
        b._check_one("agy")
        self.assertIsNone(b.agy_data)
        b.fetch_once()
        self.assertEqual(self.fetch.call_count, 3)
        self.fetch.side_effect = None
        b._check_one("agy")
        self.assertIsNone(b.agy_error)
        self.assertNotIn("agy", b._auth_paused)

    def test_no_rapid_cli_replay_on_expired_reset(self):
        b = self.bar
        b.cfg["enabled_providers"] = ["agy"]
        data = {"windows": [{"tag": "5h", "used_percent": 25, "reset_at": 110}]}
        with patch.object(app.time, "time", return_value=100):
            b._accept_quota("agy", data)
        self.assertEqual(b._check_resets(110, collect=True), ["agy"])
        with patch.object(app.time, "time", return_value=111):
            b._accept_quota("agy", data)
        self.assertEqual(b._check_resets(116, collect=True), [])

    def test_inflight_cli_request_absorbs_duplicate_refreshes(self):
        b = self.bar
        b.cfg["enabled_providers"] = ["agy"]
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            assert release.wait(4)
            return agy.parse_usage(envelope())

        self.fetch.side_effect = slow
        workers = b._schedule_refresh()
        try:
            self.assertTrue(started.wait(3))
            for _ in range(15):
                b.refresh_now()
        finally:
            release.set()
            for worker in workers:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.fetch.assert_called_once()
        self.assertIsNotNone(b.agy_data)


if __name__ == "__main__":
    unittest.main()
