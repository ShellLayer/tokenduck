"""Offline scenarios for selectable rows, adaptive refresh, and confirmed recovery."""

from itertools import combinations
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import quota_monitor
import tokenduck as app
from test_tokenduck import bare_bar


class SelectionTests(unittest.TestCase):
    def test_upgrade_ignores_invalid_selection_and_flags(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(app, "DATA_DIR", directory), \
                patch.object(app, "CONFIG_PATH", str(Path(directory, "config.json"))):
            for selected in (None, [], "kimi", {"codex": True}, ["invalid", []]):
                Path(app.CONFIG_PATH).write_text(json.dumps({
                    "notify_recovery": "false", "smart_refresh": 1, "offset_x": -5,
                    "enabled_providers": selected}), encoding="utf-8")
                cfg = app.load_config()
                self.assertEqual(app.enabled_providers(cfg), app.DEFAULT_PROVIDERS)
                self.assertFalse(cfg["smart_refresh"] or cfg["notify_recovery"])
                self.assertEqual(cfg["offset_x"], 0)
            app.save_config(dict(cfg, enabled_providers=["zcode", "kimi", "zcode"], notify_recovery=True))
            self.assertEqual(app.load_config()["enabled_providers"], ["kimi", "zcode"])
            self.assertTrue(app.load_config()["notify_recovery"])

    def test_every_selection_has_the_right_labels_colors_and_hit_area(self):
        bar = bare_bar()
        bar.anchor = lambda: bar._layout_rows(48)
        items = bar.canvas.items
        for count in (1, 2, 3, 4):
            for subset in combinations(app.PROVIDERS, count):
                with self.subTest(subset=subset):
                    bar.cfg["enabled_providers"] = list(subset)
                    bar.render()
                    self.assertEqual(tuple(s["id"] for s in bar.subscription_sections()), subset)
                    for i, p in enumerate(app.PROVIDERS):
                        label = items[f"label{i}"]
                        if p not in subset:
                            self.assertEqual(label["state"], "hidden")
                            self.assertEqual(items[f"pct{i}-0"]["state"], "hidden")
                            self.assertEqual(items[f"fg{i}-0"]["coords"], (0, 0, 0, 0))
                            continue
                        self.assertEqual(label["state"], "normal")
                        self.assertEqual(label["coords"][1], (subset.index(p)+.5)*48/count)
                        ink = bar._provider_palette()["providers"][i]
                        if count <= 2:
                            ink = app._blend(bar.bg, ink, app.TINT_STRENGTH)
                        self.assertEqual(items[f"fg{i}-0"]["fill"], ink)

    def test_disabled_sources_do_not_start_workers_or_read_account_store(self):
        bar = bare_bar()
        bar.cfg["enabled_providers"] = ["codex"]
        bar._save_cache = Mock()
        bar._account_window = Mock()
        with patch.object(app, "ACCOUNT_STORE") as store, patch.object(app, "fetch_usage", return_value=bar.data), \
                patch.object(app, "fetch_kimi_quota") as kimi, patch.object(app, "fetch_zcode_quota") as glm:
            bar._load_account_sources()
            bar.fetch_once()
            bar._check_one("kimi")
            bar._check_one("zcode")
            kimi.assert_not_called()
            glm.assert_not_called()
            store.connection_labels.assert_not_called()

    def test_late_failures_do_not_rearm_disabled_providers(self):
        for exc in (app.QuotaAuthError("401"), app.TemporaryQuotaError("timeout"),
                    app.QuotaRateLimitError("429", 60)):
            bar = bare_bar()
            def late_read():
                bar.cfg["enabled_providers"] = ["kimi"]
                raise exc
            with patch.object(app, "fetch_usage", side_effect=late_read), \
                    patch.object(app, "_credential_signature", return_value=("x",)):
                bar._fetch_provider("codex")
            self.assertNotIn("codex", bar._auth_paused)
            self.assertNotIn("codex", bar._network_retries)
            self.assertNotIn("codex", bar.last_issues)
            self.assertEqual("codex" in bar._server_cooldown, isinstance(exc, app.QuotaRateLimitError))

    def test_current_month_blocks_code_without_changing_the_numbers_or_size(self):
        bar = bare_bar()
        bar.anchor = lambda: bar._layout_rows(48)
        bar.kimi_data.update(used_ratio=1, reset_at=time.time()+120)
        items = bar.canvas.items
        bar.render()
        width = bar.width
        self.assertEqual(items["pct1-1"]["text"], "100%")
        self.assertEqual(items["cd1-1"]["text"], "月已尽")
        self.assertEqual(items["pct1-0"]["fill"], bar.muted_color)
        self.assertIn("订阅月额度已用尽", str(bar.subscription_sections()[1]["notes"]))
        bar.cfg["quota_display"] = "used"
        bar.render()
        self.assertEqual(items["pct1-1"]["text"], "0%")
        self.assertEqual(bar.width, width)
        bar.kimi_error = "offline"
        bar.render()
        self.assertNotEqual(items["cd1-1"]["text"], "月已尽")
        bar.kimi_error = None
        bar.kimi_data["reset_at"] = time.time()-60
        bar.render()
        self.assertEqual(items["label1"]["fill"], bar._provider_palette()["labels"][1])
        self.assertNotIn("订阅月额度已用尽", str(bar.subscription_sections()[1]["notes"]))


class SchedulingTests(unittest.TestCase):
    def test_interval_adapts_per_provider_and_uses_hidden_month(self):
        bar = bare_bar()
        cfg = bar.cfg
        cfg.update(interval_minutes=15, smart_refresh=True, quota_display="used")
        bar.kimi_data.update(used_ratio=.87)
        self.assertEqual(bar._poll_seconds("kimi", time.time()), 60)
        self.assertEqual(bar._poll_seconds("zcode", time.time()), 900)
        bar.kimi_error = "network"
        self.assertEqual(bar._poll_seconds("kimi", time.time()), 900)
        cfg["interval_minutes"] = 1
        self.assertEqual(bar._poll_seconds("codex", time.time()), 300)
        for remaining, expected in ((0, 600), (.01, 60), (20, 60), (20.1, 600), (None, 600)):
            self.assertEqual(quota_monitor.poll_seconds(10, True, remaining), expected)
        self.assertEqual(quota_monitor.poll_seconds(10, False, .01), 600)

    def test_wake_and_reset_coalesce_and_do_not_bypass_rate_deadline(self):
        bar = bare_bar()
        bar._server_cooldown["kimi"] = 500
        bar._reset_checks["codex"] = 1010
        bar._schedule_refresh = Mock()
        bar.stop_event = Mock()
        bar.stop_event.wait.side_effect = [False, True]
        with patch.object(app.time, "monotonic", side_effect=[0, 1]), \
                patch.object(app.time, "time", side_effect=[1000, 1020]), \
                patch.object(app, "network_signature", return_value=(app._network_route, None)):
            bar.poll_loop()
        self.assertEqual(bar._schedule_refresh.call_count, 2)
        bar._schedule_refresh.assert_called_with(["codex", "zcode"])

    def test_repeated_menu_clicks_share_an_update(self):
        bar = bare_bar()
        bar._schedule_refresh = Mock()
        with patch.object(app.time, "monotonic", side_effect=[1, 2, 5, 6]):
            for _ in range(4):
                bar._manual_refresh()
        self.assertEqual(bar._schedule_refresh.call_count, 2)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.bar.cfg["notify_recovery"] = True
        self.bar._post_ui = lambda callback: callback()
        self.bar._recovery_notice = Mock()
        self.show = self.bar._recovery_notice.show
        self.signature = self.enterContext(patch.object(app, "_credential_signature", return_value=("a",)))

    def reading(self, used, **kwargs):
        self.bar._accept_quota("kimi", {"windows": [{"tag": "5h", "used_percent": 13}],
                                        "used_ratio": used, **kwargs})

    def test_only_a_confirmed_recovery_notifies_once(self):
        for used in (.1, 1, 1, .99, .5, .2):
            self.reading(used)
        self.show.assert_called_once_with("Kimi")

    def test_switch_missing_error_and_expired_values_never_announce_recovery(self):
        self.reading(1)
        self.signature.return_value = ("new",)
        self.reading(.02)
        self.reading(1)
        self.reading(.02, reset_at=time.time()-3)
        self.reading(.02)
        self.reading(1)
        self.bar._accept_quota("kimi", {"used_ratio": .5}, new_connection=True)
        self.reading(1)
        with patch.object(app, "fetch_kimi_quota", side_effect=app.TemporaryQuotaError("offline")):
            self.bar._fetch_provider("kimi")
        self.reading(.01)
        self.reading(1)
        self.reading(None)
        self.show.assert_not_called()

    def test_disabled_notifications_do_not_query_or_call_windows(self):
        self.bar.cfg["notify_recovery"] = False
        self.reading(1)
        self.reading(0)
        self.signature.assert_not_called()
        self.show.assert_not_called()

    def test_native_notice_cleanup_is_idempotent(self):
        root = Mock()
        root.winfo_id.return_value = 123
        notice = quota_monitor.RecoveryNotice(root)
        with patch.object(quota_monitor, "_shell_icon", return_value=True) as icon:
            notice.show("Kimi")
            self.assertIn("Kimi", notice.data.szInfo)
            root.after.assert_called_once_with(12000, notice.close)
            notice.close()
            notice.close()
            self.assertEqual([c.args[0] for c in icon.call_args_list], [0, 2])


if __name__ == "__main__":
    unittest.main()
