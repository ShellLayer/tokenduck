"""Account actions and palette regressions use synthetic quota data only."""

import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import quota_colors as colors
import tokenduck as app
from test_codex_recovery import login
from test_tokenduck import bare_bar, User32


class AccountActions(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        sandbox = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": sandbox, "APPDATA": sandbox,
                                                 "CODEX_HOME": sandbox, "ZCODE_HOME": sandbox, "PATH": ""}))
        self.enterContext(patch.object(app, "AUTH_PATH", str(Path(sandbox) / "auth.json")))
        self.enterContext(patch.object(app, "DATA_DIR", sandbox))
        self.enterContext(patch.object(app, "CACHE_PATH", str(Path(sandbox) / "cache.json")))
        self.enterContext(patch.object(app, "_urlopen", side_effect=AssertionError("Unexpected network request")))
        self.enterContext(patch.object(app, "subprocess"))
        app.subprocess.TimeoutExpired = subprocess.TimeoutExpired
        self.cli = app.subprocess.Popen
        self.cli.side_effect = AssertionError("Unexpected process launch in an offline test")
        self.enterContext(patch.object(app, "messagebox"))
        self.enterContext(patch.object(app.shutil, "which", return_value=str(Path(sandbox) / "fixture.exe")))
        self.callbacks = queue.Queue()
        self.bar._post_ui = self.callbacks.put
        self.bar._save_cache = Mock()
        self.bar._data_updated = Mock()

    def finish(self):
        while self.bar._account_busy:
            self.callbacks.get(timeout=3)()
        self.assertFalse(self.bar._account_busy)

    def test_verify_deduplicates_clicks_and_only_fetches_selected_service(self):
        response = {"windows": [{"tag": "5h", "used_percent": 9}]}
        with patch.object(app, "fetch_zcode_quota", return_value=response) as glm, \
             patch.object(app, "fetch_usage") as codex, patch.object(app, "fetch_kimi_quota") as kimi:
            self.bar.verify_account("zcode")
            self.bar.verify_account("zcode")
            self.finish()
        self.assertEqual(self.bar.zcode_data, response)
        glm.assert_called_once_with()
        codex.assert_not_called()
        kimi.assert_not_called()
        self.bar._data_updated.assert_called_once_with()

    def test_login_only_verifies_codex_after_official_cli_succeeds(self):
        old = self.bar.data
        timeout = Mock()
        timeout.wait.side_effect = [subprocess.TimeoutExpired("fixture", 600), 1]
        self.cli.side_effect = [Mock(wait=Mock(return_value=1)), timeout, Mock(wait=Mock(return_value=0))]
        with patch.object(app, "fetch_usage", side_effect=RuntimeError("offline")) as fetch:
            for expected in ("未完成", "超时"):
                self.bar.connect_codex()
                self.finish()
                self.assertIn(expected, self.bar._account_notices["codex"])
                self.assertIs(self.bar.data, old)
                fetch.assert_not_called()
            self.bar.connect_codex()
            self.finish()
        fetch.assert_called_once_with()
        self.assertIsNone(self.bar.data)
        self.assertNotIn("codex", self.bar.last_success)
        self.assertEqual(self.bar.error, "offline")
        timeout.kill.assert_called_once()
        self.assertEqual(self.cli.call_args.args[0][-1], "login")

    def test_existing_login_is_preserved_when_verifying_or_declining_relogin(self):
        Path(app.AUTH_PATH).write_text("fixture", encoding="utf8")
        app.messagebox.askokcancel.return_value = False
        self.bar.connect_codex()
        self.cli.assert_not_called()
        self.assertIn("重新登录", app.messagebox.askokcancel.call_args.args[1])
        self.assertEqual(app.messagebox.askokcancel.call_args.kwargs["default"], "cancel")
        self.assertEqual(Path(app.AUTH_PATH).read_text(), "fixture")
        Path(app.AUTH_PATH).unlink()
        app.messagebox.askokcancel.return_value = False
        self.bar.connect_codex()
        self.cli.assert_not_called()
        self.assertFalse(self.bar._account_busy)

    def test_confirmed_relogin_starts_one_official_command_and_rechecks_usage(self):
        Path(app.AUTH_PATH).write_text("fixture", encoding="utf8")
        app.messagebox.askokcancel.return_value = True
        self.cli.side_effect = [Mock(wait=Mock(return_value=0))]
        with patch.object(self.bar, "_check_one") as verify:
            self.bar.connect_codex()
            self.bar.connect_codex()
            self.finish()
        self.cli.assert_called_once()
        self.assertEqual(self.cli.call_args.args[0][-1], "login")
        verify.assert_called_once_with("codex", new_login=True)

    def test_bill_link_is_independent_of_official_cli(self):
        with patch.object(app.os, "startfile", create=True) as launch:
            self.bar.open_codex_billing()
            launch.assert_called_once_with("https://chatgpt.com/#settings/Billing")
        self.cli.assert_not_called()

    def test_billing_error_after_closing_accounts_uses_live_parent(self):
        self.bar._account_window = Mock()
        self.bar._account_window.winfo_exists.return_value = False
        with patch.object(app.os, "startfile", create=True, side_effect=OSError()):
            self.bar.open_codex_billing()
        self.assertIs(app.messagebox.showerror.call_args.kwargs["parent"], self.bar.root)
        self.cli.assert_not_called()

    def test_cancel_only_stops_this_pending_login_and_reenables_verification(self):
        done = threading.Event()
        waiting = threading.Event()

        def wait(timeout):
            waiting.set()
            return done.wait(3) and 1

        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = wait
        process.terminate.side_effect = done.set
        self.cli.side_effect = [process]
        old = self.bar.data
        with patch.object(app, "fetch_usage") as fetch:
            self.bar.connect_codex()
            self.assertTrue(waiting.wait(2))
            self.bar._cancel_codex_login()
            self.bar._cancel_codex_login()
            self.finish()
            process.terminate.assert_called_once()
            self.assertIsNone(self.bar._codex_login)
            self.assertIs(self.bar.data, old)
            self.assertIn("取消", self.bar._account_notices["codex"])
            fetch.assert_not_called()
            fetch.return_value = old
            self.bar.verify_account("codex")
            self.finish()
            fetch.assert_called_once()

    def test_failed_relogin_preserves_only_matching_account_readings(self):
        path = Path(app.AUTH_PATH)
        self.bar._save_cache = app.TokenDuck._save_cache.__get__(self.bar)
        old = self.bar.data
        for replacement, expected in ((login(2), True), (login(2, user="other-user"), False),
                                       (login(2, account="other-account"), False), (None, False)):
            with self.subTest(same_identity=expected):
                path.write_text(json.dumps(login()), encoding="utf8")
                self.bar._accept_quota("codex", old)
                self.bar._save_cache()

                def wait(timeout):
                    if replacement is None:
                        path.unlink()
                    else:
                        path.write_text(json.dumps(replacement), encoding="utf8")
                    return 1

                self.cli.side_effect = [Mock(wait=Mock(side_effect=wait))]
                self.bar.connect_codex()
                self.finish()
                self.assertIn("未完成", self.bar._account_notices["codex"])
                self.assertEqual(self.bar.data is old, expected)
                self.assertEqual(self.bar.error is None, expected)
                cached = app.load_usage_cache()
                self.assertEqual("data" in cached["codex"], expected)
                self.assertTrue(all("data" in cached[p] for p in ("kimi", "zcode")))
                self.assertNotIn("fixture-", Path(app.CACHE_PATH).read_text(encoding="utf8"))

    def test_cancel_after_official_login_disappears_marks_account_unavailable(self):
        path = Path(app.AUTH_PATH)
        path.write_text(json.dumps(login()), encoding="utf8")
        waiting, terminated = threading.Event(), threading.Event()

        def wait(timeout):
            path.unlink()
            waiting.set()
            return terminated.wait(3) and 1

        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = wait
        process.terminate.side_effect = terminated.set
        self.cli.side_effect = [process]
        self.bar.connect_codex()
        self.assertTrue(waiting.wait(2))
        self.bar._cancel_codex_login()
        self.finish()
        self.assertIsNone(self.bar.data)
        self.assertNotIn("codex", self.bar.last_success)
        self.assertIn("取消", self.bar._account_notices["codex"])
        self.assertEqual(self.bar.last_issues["codex"]["kind"], "auth")
        self.bar._save_cache.assert_called_once_with(required=True)

    def test_unreadable_login_during_cancel_keeps_reading_marked_as_stale(self):
        old = self.bar.data
        with patch.object(app, "_read_codex_login", side_effect=app.TemporaryQuotaError("busy")):
            self.bar._check_interrupted_codex_login(("test-account", "test-user"))
        self.assertIs(self.bar.data, old)
        self.assertEqual(self.bar.error, "busy")
        self.assertEqual(self.bar.last_issues["codex"]["kind"], "temporary")

    def test_switched_login_during_successful_read_discards_outdated_reply(self):
        fresh = {"plan_type": "plus", "rate_limit": {"primary_window": {"used_percent": 42}}}
        original, other = login()["tokens"], login(account="another-account")["tokens"]
        with patch.object(app, "_read_codex_login", side_effect=[original, other]), \
             patch.object(app, "_read_quota_json", return_value=fresh) as fetch:
            self.bar._check_one("codex")
        fetch.assert_called_once()
        self.assertIsNone(self.bar.data)
        self.assertIn("切换", self.bar.error)
        self.assertEqual(self.bar.last_issues["codex"]["kind"], "temporary")
        self.assertNotIn("codex", self.bar.last_success)
        self.assertIsNotNone(self.bar.kimi_data)
        self.assertIsNotNone(self.bar.zcode_data)

    def test_browser_permission_is_committed_after_success_and_preserves_other_settings(self):
        complete = threading.Event()
        def connect(_allow, *, commit):
            self.assertTrue(complete.wait(2))
            data = {"windows": [{"tag": "w", "used_percent": 2}]}
            commit(data, lambda: None)
            return data
        with patch.object(app, "connect_kimi_account", side_effect=connect), patch.object(app, "save_config") as save:
            self.bar.rebind_kimi(True)
            save.assert_not_called()
            self.bar.cfg["palette"] = "coast"
            complete.set()
            self.finish()
        self.assertTrue(self.bar.cfg["allow_browser_import"])
        self.assertEqual(save.call_args.args[0]["palette"], "coast")

    def test_failed_key_candidate_preserves_current_account(self):
        old = self.bar.zcode_data
        with patch.object(app, "_fetch_zcode_monitor", return_value=(None, None, None, None)), \
             patch.object(app.ACCOUNT_STORE, "update") as write, self.assertRaises(RuntimeError):
            self.bar._change_key("zcode", "fixture", "zai", False)
        self.assertIs(self.bar.zcode_data, old)
        write.assert_not_called()

    def test_unspecified_glm_site_sends_nothing(self):
        with patch.object(app, "_fetch_zcode_monitor") as fetch, self.assertRaisesRegex(RuntimeError, "站点"):
            self.bar._change_key("zcode", "fixture", "", False)
        fetch.assert_not_called()

    def test_removing_key_and_failed_fallback_clears_old_account_quota(self):
        with patch.object(app.ACCOUNT_STORE, "update") as write, \
             patch.object(app, "fetch_kimi_quota", side_effect=RuntimeError("login required")):
            self.bar._change_key("kimi", "", "bigmodel", True)
        write.assert_called_once_with({"kimi_auth_mode": "web"}, remove=("kimi_api_key",))
        self.assertNotIn("kimi", self.bar.last_success)
        self.assertIsNone(self.bar.kimi_data)
        self.assertEqual(self.bar.kimi_error, "login required")

    def test_failed_glm_manual_key_cannot_fall_back_to_desktop_account(self):
        with patch.object(app, "_fetch_zcode_monitor", return_value=(None, None, None, None)), \
             patch.object(app.ACCOUNT_STORE, "get", return_value={"key": "fixture", "site": "zai"}), \
             patch("builtins.open") as desktop, self.assertRaisesRegex(RuntimeError, "套餐 key"):
            app.fetch_zcode_quota()
        desktop.assert_not_called()

    def test_source_labels_only_return_public_descriptions(self):
        with tempfile.TemporaryDirectory() as folder:
            store = app.CredentialStore(str(Path(folder) / "accounts.dat"))
            store.update({"kimi_account_id": "fixture-person", "kimi_web": {"_来源": "独立会话",
                          "access_token": "fixture-secret"}, "zcode_key": {"site": "zai", "key": "fixture-key"}})
            labels = store.connection_labels()
            self.assertRegex(labels["kimi"], r"独立会话 · 账号 [0-9a-f]{6}$")
            self.assertEqual(labels["zcode"], "Z.ai 套餐 key")
            self.assertNotIn("fixture", str(labels))
            store.update({"kimi_api_key": "fixture-legacy"})
            self.assertEqual(store.connection_labels()["kimi"], "Kimi Code key")

    def test_onboarding_is_for_manual_starts_without_previous_usage(self):
        self.assertTrue(app.open_accounts_at_start([], {}))
        self.assertFalse(app.open_accounts_at_start(["--background"], {}))
        self.assertFalse(app.open_accounts_at_start([], {"kimi": 123}))
        self.assertTrue(app.open_accounts_at_start(["--accounts"], {"kimi": 123}))


class Colors(unittest.TestCase):
    def test_tinted_alert_text_is_readable_on_both_halves(self):
        for bg in ("#edf1f5", "#20242a"):
            track = colors.blend(bg, colors.contrast_text_color(bg), .07)
            for scheme in colors.SCHEMES:
                for key in ("critical", "warning"):
                    ink = colors.quota_palette(bg, scheme)[key]
                    fill = colors.blend(bg, ink, colors.TINT_STRENGTH)
                    text = colors.fill_text_color(ink, fill, track)
                    for base in (fill, track):
                        lo, hi = sorted(map(colors._luminance, (text, base)))
                        self.assertGreaterEqual((hi + .05)/(lo + .05), 4.5)

    def test_all_presets_reach_the_native_drawing_model_and_preserve_alerts(self):
        bar = bare_bar()
        bar.cfg["enabled_providers"] = list(app.PROVIDERS)
        for bg in ("#1c1c1c", "#f2f2f2"):
            bar.bg = bg
            seen = set()
            for key in colors.SCHEMES:
                bar.cfg["palette"] = key
                palette = colors.quota_palette(bg, key)
                with patch.object(app.ctypes, "windll", Mock(user32=User32())):
                    bar.render()
                actual = tuple(bar.canvas.items[f"fg{i}-0"]["fill"] for i in range(len(app.PROVIDERS)))
                self.assertEqual(actual, palette["providers"])
                seen.add(actual)
                self.assertEqual(bar._remain_color(25, 1, palette), palette["warning"])
                self.assertEqual(bar._remain_color(10, 1, palette), colors.quota_palette(bg)["critical"])
            self.assertEqual(len(seen), len(colors.SCHEMES))

    def test_custom_colors_adapt_without_modifying_the_saved_choice(self):
        chosen = ["#ffffff", "#1c1c1c", "#346faa"]
        for bg in ("#ffffff", "#1c1c1c", "#777777"):
            for ink in colors.quota_palette(bg, "custom", chosen)["providers"]:
                lo, hi = sorted((colors._luminance(bg), colors._luminance(ink)))
                self.assertGreaterEqual((hi + 0.05) / (lo + 0.05), 3)
        self.assertEqual(colors.quota_palette("#ffffff", "custom", chosen)["providers"][1], chosen[1])
        self.assertEqual(chosen[0], "#ffffff")

    def test_legacy_invalid_and_saved_custom_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(app, "DATA_DIR", directory):
            path = Path(directory) / "config.json"
            with patch.object(app, "CONFIG_PATH", str(path)):
                for raw in ({}, {"palette": ["coast"]}, {"palette": "custom", "custom_colors": ["red"]}):
                    path.write_text(json.dumps(raw), encoding="utf8")
                    self.assertEqual(app.load_config()["palette"], "classic")
                inks = ["#eacafa", "#094d83", "#95cbaf"]
                app.save_config(dict(app.DEFAULT_CONFIG, palette="custom", custom_colors=inks))
                self.assertEqual(app.load_config()["custom_colors"], inks)
                self.assertEqual(app.load_config()["palette"], "custom")


if __name__ == "__main__":
    unittest.main()
