"""Width selection and compact clocks, using synthetic quota and font metrics."""

import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_taskbar_stability_v8 import Shell
from test_tokenduck import bare_bar, Font


class WidthTests(unittest.TestCase):
    def setUp(self):
        self.bar = bar = bare_bar()
        bar.anchor = lambda: bar._layout_rows(48)
        self.clock = self.enterContext(patch.object(app.time, "time", return_value=1000))
        bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": 14, "reset_at": 17000}],
                         "used_ratio": .5, "reset_at": 2100000}
        bar.zcode_data = {"windows": [{"tag": "5h", "used_percent": 3, "reset_at": 17000},
                                     {"tag": "w", "used_percent": 43, "reset_at": 200000}]}
        bar.render()
        self.items = bar.canvas.items

    def resize(self, width):
        self.bar.cfg["meter_width"] = width
        self.bar.render()

    def test_auto_is_default_invalid_values_are_not_trusted_and_manual_round_trips(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory, "config.json")
        with patch.object(app, "DATA_DIR", directory), patch.object(app, "CONFIG_PATH", str(path)):
            for invalid in (None, -1, 10, 2049, "wide", False, 183.5):
                path.write_text(json.dumps({"meter_width": invalid}), encoding="utf-8")
                self.assertEqual(app.load_config()["meter_width"], 0)
            app.save_config({"quota_display": "used"})
            self.assertEqual(app.load_config()["meter_width"], 0)
            for width in (187, 380, 0):
                app.save_config(dict(app.load_config(), meter_width=width))
                self.assertEqual(app.load_config()["meter_width"], width)
                self.assertEqual(app.load_config()["quota_display"], "used")

    def test_preview_uses_only_periods_and_does_not_import_live_values(self):
        for provider, source in (
            ("codex", {"rate_limit": {"primary_window": {"limit_window_seconds": 86400, "used_percent": 96},
                                       "secondary_window": {"limit_window_seconds": 2592000, "used_percent": 96}}}),
            ("kimi", {"windows": [{"tag": "5h", "used_percent": 96}, {"tag": "w", "used_percent": 96}]}),
            ("zcode", {"windows": [{"tag": "月", "used_percent": 96, "amount": 77777}]}),
        ):
            sample = app._preview_quota(provider, dict(source, account="private"), 1000)
            self.assertEqual([w["tag"] for w in app._taskbar_windows(provider, sample)],
                             [w["tag"] for w in app._taskbar_windows(provider, source)])
            self.assertNotIn("private", str(sample))
            self.assertNotIn("77777", str(sample))
            self.assertTrue(all(w["used_percent"] != 96 for w in app._taskbar_windows(provider, sample)))

    def test_temporary_tray_growth_clamps_then_restores_the_requested_width(self):
        shell = Shell()
        shell.bounds = (0, 480, 720, 528)
        self.enterContext(patch.object(app.ctypes, "windll", SimpleNamespace(user32=shell)))
        del self.bar.anchor
        self.bar.canvas.set_geometry = Mock()
        self.bar.cfg.update(meter_width=460, offset_x=1)
        for i, (edge, width) in enumerate(((600, 460), (330, 330), (90, 90), (600, 460)), 1):
            shell.trays = [(edge, 480, 720, 528)]
            self.bar.render()
            self.assertEqual(self.bar.width, width)
            self.assertLessEqual(self.bar.screen_x + width, edge)
            self.assertEqual(self.items["bg1-1"]["coords"][2], width-3)
            self.assertEqual(self.bar.cfg["meter_width"], 460)
            if width == 90:
                self.assertEqual(self.items["pct1-0"]["state"], "hidden")
                self.assertIn("86%", str(self.bar.subscription_sections()[1]["notes"]))
            else:
                self.assertEqual(self.items["pct1-0"]["state"], "normal")
            for _ in range(10):
                self.bar.anchor()
            self.assertEqual(self.bar.canvas.set_geometry.call_count, i)

    def test_resizing_never_resets_paused_accounts_cooldowns_or_saved_readings(self):
        bar = self.bar
        bar._recovery_notice = Mock()
        bar._auth_paused["codex"] = ("version",)
        bar._server_cooldown["kimi"] = 5000
        bar._network_retries["zcode"] = (1500, 10)
        bar._availability["kimi"] = ("version", False)
        bar._schedule_refresh = Mock()
        expected = dict(bar.last_success)
        with patch.object(app, "_configure_network") as network, patch.object(app, "ACCOUNT_STORE") as store:
            for width, style in zip((240, 164, 315, 460, 0), ("auto", "compact", "accent", "tint", "auto")):
                bar._apply_monitoring(dict(bar.cfg, meter_width=width, meter_style=style))
                bar.render()
                self.assertEqual(bar.last_success, expected)
                self.assertEqual(bar._auth_paused, {"codex": ("version",)})
                self.assertEqual(bar._server_cooldown, {"kimi": 5000})
                self.assertEqual(bar._network_retries, {"zcode": (1500, 10)})
                self.assertEqual(bar._availability, {"kimi": ("version", False)})
                self.assertFalse(bar._activated)
            self.assertFalse(store.mock_calls)
            bar._schedule_refresh.assert_not_called()
            network.assert_not_called()
            bar._recovery_notice.close.assert_not_called()

    def test_save_width_during_a_refresh_then_recover_each_connection(self):
        bar = self.bar
        bar.cfg["enabled_providers"] = list(app.PROVIDERS)
        bar._recovery_notice = Mock()
        bar._post_ui = Mock()
        bar._save_cache = Mock()
        self.enterContext(patch.object(app, "_configure_network"))
        self.enterContext(patch.object(app, "subprocess", side_effect=AssertionError))
        store = self.enterContext(patch.object(app, "ACCOUNT_STORE"))
        signature = self.enterContext(patch.object(app, "_credential_signature", return_value=("a",)))
        clock = self.enterContext(patch.object(app.time, "monotonic", return_value=100))
        blocked, release = threading.Event(), threading.Event()

        def pending():
            blocked.set()
            if not release.wait(5):
                raise AssertionError("Timed out waiting for width change")
            raise app.QuotaAuthError("simulated 401")

        readers = {p: self.enterContext(patch.object(app, fn,
                   return_value=getattr(bar, app._ACCOUNT_FIELDS[p][0]))) for p, fn in
                   (("codex", "fetch_usage"), ("kimi", "fetch_kimi_quota"), ("zcode", "fetch_zcode_quota"))}
        readers["codex"].side_effect = pending
        readers["kimi"].side_effect = app.TemporaryQuotaError("offline")
        readers["zcode"].side_effect = app.QuotaRateLimitError("429", 120)
        readers["agy"] = self.enterContext(patch.object(app.antigravity, "fetch_antigravity",
                                                        return_value=bar.agy_data))
        readers["agy"].side_effect = app.TemporaryQuotaError("CLI timeout")
        workers = bar._schedule_refresh()
        try:
            self.assertTrue(blocked.wait(5))
            bar._apply_monitoring(dict(bar.cfg, meter_width=181, meter_style="tint"))
            bar.render()
        finally:
            release.set()
            for worker in workers:
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
        bar.render()
        self.assertEqual(bar.width, 181)
        self.assertTrue(all(getattr(bar, d) and getattr(bar, e) for d, e in app._ACCOUNT_FIELDS.values()))
        self.assertEqual(set(bar._auth_paused), {"codex"})
        self.assertEqual(set(bar._network_retries), {"kimi", "agy"})
        self.assertEqual(set(bar._server_cooldown), {"zcode"})
        for reader in readers.values():
            reader.side_effect = None
        for width, style, now, expected in ((317, "compact", 106, ["kimi"]), (181, "accent", 109, ["codex"]),
                                           (241, "tint", 160, ["agy"]), (201, "auto", 221, ["zcode"])):
            bar._apply_monitoring(dict(bar.cfg, meter_width=width, meter_style=style))
            if now == 109:
                signature.return_value = ("b",)
            clock.return_value = now
            due = bar._recover_network(now, collect=True) + bar._check_auth_changes(collect=True)
            self.assertEqual(due, expected)
            for worker in bar._schedule_refresh(due):
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
            bar.render()
            self.assertEqual(bar.width, width)
        self.assertTrue(all(not getattr(bar, error) for _, error in app._ACCOUNT_FIELDS.values()))
        self.assertEqual([r.call_count for r in readers.values()], [2, 2, 2, 2])
        self.assertFalse(store.mock_calls)
        self.assertFalse(app.subprocess.mock_calls)

    def test_manual_width_clamps_without_clipping_or_wasting_odd_pixels(self):
        auto = self.bar.width
        for width in (120, 161, 162, 235, 374, 2048):
            self.resize(width)
            self.assertEqual(self.bar.width, max(self.bar.min_width, min(width, self.bar.max_width)))
            x0, _, x1, _ = self.items["bg1-0"]["coords"]
            x2, _, x3, _ = self.items["bg1-1"]["coords"]
            self.assertEqual(x2-x1, 3)
            self.assertIn((x3-x2)-(x1-x0), (0, 1))
            self.assertEqual(x3, self.bar.width-3)
            self.assertEqual(self.items["bg0-0"]["coords"][2], x3)
        self.resize(0)
        self.assertEqual(self.bar.width, auto)

    def test_clocks_do_not_collide_with_percentages_and_details_are_available(self):
        for target in (self.bar.min_width, self.bar.min_width+17, self.bar.auto_width+45):
            for value in (0, .001, 1.25, 99.999, 100):
                for mode in ("remaining", "used"):
                    self.bar.cfg["quota_display"] = mode
                    self.bar.kimi_data["windows"][0]["used_percent"] = value
                    self.bar.kimi_error = "offline" if value == 1.25 else None
                    self.resize(target)
                    self.assertEqual(self.bar.width, target)
                    for i, wins in enumerate(self.bar.seg_windows):
                        for j, win in enumerate(wins):
                            pct, clock = self.items[f"pct{i}-{j}"], self.items[f"cd{i}-{j}"]
                            edge = pct["coords"][0]+self.bar.font_seg.measure(pct["text"])
                            self.assertLessEqual(edge, self.items[f"bg{i}-{j}"]["coords"][2])
                            if clock["state"] == "normal":
                                self.assertLessEqual(edge+5, clock["coords"][0]-self.bar.font_cd.measure(clock["text"]))
            sections = self.bar.subscription_sections()
            self.assertEqual(any("5 小时额度" in s for s in sections[1]["notes"]), target < self.bar.auto_width)
            self.assertEqual(any("后恢复" in s for s in sections[2]["notes"]), target < self.bar.auto_width)

    def test_short_timer_is_an_upper_bound_without_inventing_a_reset(self):
        for text, reset, space, expected in (("3h1m", 10801, 15, "≤4h"), ("1d2h", 93600, 15, "≤2d"),
                                              ("3h1m", 10801, 14, ""), ("待刷新", None, 5, ""),
                                              ("<1m", 20, 15, "<1m"), ("滚动", None, 10, "滚动")):
            self.assertEqual(app._fit_timer(text, reset, 0, space, Font()), expected)

    def test_hidden_month_warning_expires_even_without_a_new_reading(self):
        self.bar.kimi_data.update(used_ratio=1, reset_at=1030)
        self.bar.kimi_data["windows"].append({"tag": "w", "used_percent": 0})
        self.resize(120)
        self.assertEqual(self.items["label1"]["text"], "kimi!")
        self.assertTrue(any("月额度已用尽" in s for s in self.bar.subscription_sections()[1]["notes"]))
        self.clock.return_value = 1031
        self.bar._layout_rows(48)
        self.assertEqual(self.items["label1"]["text"], "kimi")


if __name__ == "__main__":
    unittest.main()
