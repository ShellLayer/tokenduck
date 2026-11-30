"""Account actions and palette regressions use synthetic quota data only."""

import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import quota_colors as colors
import tokenduck as app
from test_tokenduck import bare_bar, User32


class AccountActions(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.callbacks = queue.Queue()
        self.bar._post_ui = self.callbacks.put
        self.bar._save_cache = Mock()
        self.bar._data_updated = Mock()

    def finish(self):
        self.callbacks.get(timeout=3)()
        self.assertFalse(self.bar._account_busy)

    def test_verify_deduplicates_clicks_and_only_fetches_selected_service(self):
        response = {"windows": [{"tag": "5h", "used_percent": 9}]}
        with patch.object(app, "fetch_zcode_quota", return_value=response) as glm, \
             patch.object(app, "fetch_usage") as codex, patch.object(app, "fetch_kimi_quota") as kimi:
            self.bar.verify_account("zcode")
            self.bar.verify_account("zcode")
            self.finish()
        self.assertIs(self.bar.zcode_data, response)
        glm.assert_called_once_with()
        codex.assert_not_called()
        kimi.assert_not_called()
        self.bar._data_updated.assert_called_once_with()

    def test_login_only_verifies_codex_after_official_cli_succeeds(self):
        old = self.bar.data
        with patch.object(app.os.path, "isfile", return_value=True), \
             patch.object(app.subprocess, "run", side_effect=[
                 Mock(returncode=1), subprocess.TimeoutExpired("codex", 600), Mock(returncode=0)]) as cli, \
             patch.object(app, "fetch_usage", side_effect=RuntimeError("offline")) as fetch:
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
        self.assertEqual(cli.call_args.args[0][-1], "login")

    def test_browser_permission_is_committed_after_success_and_preserves_other_settings(self):
        complete = threading.Event()
        def connect(_allow):
            self.assertTrue(complete.wait(2))
            return {"windows": [{"tag": "w", "used_percent": 2}]}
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
    def test_all_presets_reach_the_native_drawing_model_and_preserve_alerts(self):
        bar = bare_bar()
        for bg in ("#1c1c1c", "#f2f2f2"):
            bar.bg = bg
            seen = set()
            for key in colors.SCHEMES:
                bar.cfg["palette"] = key
                palette = colors.quota_palette(bg, key)
                with patch.object(app.ctypes, "windll", Mock(user32=User32())):
                    bar.render()
                actual = tuple(bar.canvas.items[f"fg{i}-0"]["fill"] for i in range(3))
                self.assertEqual(actual, palette["providers"])
                seen.add(actual)
                self.assertEqual(bar._remain_color(25, 1, palette), colors.quota_palette(bg)["warning"])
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
