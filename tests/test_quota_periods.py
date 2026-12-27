"""Pure display-model checks for window labels and countdown boundaries."""

import unittest
from unittest.mock import patch

import tokenduck as app
from subscription_menu import subscription_menu_rows
from test_tokenduck import bare_bar


class QuotaPeriodTests(unittest.TestCase):
    def test_kimi_counter_windows_use_the_same_duration_labels_as_codex(self):
        data = app._parse_kimi_api_quota({"limits": [
            {"window": {"duration": n, "timeUnit": unit}, "detail": {"limit": 100, "used": 2}}
            for n, unit in ((1, "DAY"), (45, "SECOND"), (90, "MINUTE"), (1, "WEEK"), (5, "HOUR"))
        ]})
        self.assertEqual([w["tag"] for w in data["windows"]], ["45s", "90m", "5h", "1d", "w"])

    def test_glm_multiple_weeks_and_missing_duration_do_not_look_like_one_week(self):
        data = {"limits": [{"unit": unit, "number": n, "percentage": 25}
                           for unit, n in ((3, 5), (6, 1), ("6", "2"), (3, 1.5), (6, None), (3, 0))]}
        with patch.object(app, "_read_zcode_quota", return_value=data), \
             patch.object(app._zcode_plan_cache, "get", return_value=(None, None)):
            windows, *_ = app._fetch_zcode_monitor(credential=("fixture", "https://example.invalid"))
        self.assertEqual([w["tag"] for w in windows], ["5h", "w", "14d", "90m", "", ""])
        self.assertTrue(all(w["used_percent"] == 25 for w in windows))

    def test_codex_labels_match_actual_duration_on_both_surfaces(self):
        bar = bare_bar()
        bar.anchor = lambda: bar._layout_rows(48)
        for seconds, label, heading in (
                (18000, "5h", "5 小时额度"), (604800, "周", "周额度"),
                (7200, "2h", "2 小时额度"), (86400, "1d", "1 天额度"),
                ("2592000", "30d", "30 天额度"), (5400, "90m", "90 分钟额度"),
                (45, "45s", "45 秒额度")):
            with self.subTest(seconds=seconds):
                window = {"used_percent": 40, "limit_window_seconds": seconds}
                bar.data = {"rate_limit": {"primary_window": window}}
                bar.render()
                self.assertEqual(bar.canvas.items["pct0-0"]["text"], label + " 60%")
                codex = bar.subscription_sections(now=1000)[0]
                self.assertEqual(subscription_menu_rows([codex])[0], ("Codex · " + heading, True))

    def test_unknown_codex_duration_keeps_reading_and_does_not_guess_period(self):
        bar = bare_bar()
        bar.anchor = lambda: bar._layout_rows(48)
        for seconds in (None, 0, -1, "unknown", True, float("nan")):
            with self.subTest(seconds=seconds):
                window = {"used_percent": 40, "reset_at": 9999999999}
                if seconds is not None:
                    window["limit_window_seconds"] = seconds
                bar.data = {"plan_type": "plus", "rate_limit": {"primary_window": window}}
                bar.render()
                self.assertEqual(bar.canvas.items["pct0-0"]["text"], "60%")
                codex = bar.subscription_sections(now=1000)[0]
                self.assertEqual(subscription_menu_rows([codex])[0], ("Codex · Plus", True))

    def test_missing_tags_do_not_imply_calendar_months(self):
        for provider in ("kimi", "zcode"):
            with self.subTest(provider=provider):
                windows = [{"used_percent": 2}, {"tag": None, "secs": 7200, "used_percent": 12}]
                visible = app._display_windows(provider, {"windows": windows})
                self.assertEqual([w["tag"] for w in visible], ["", "2h"])
                self.assertEqual(app._taskbar_prefix(visible, visible[0]), "")
        monthly = {"windows": [{"used_percent": 25}], "used_percent": 25, "limit": 120, "remaining": 90}
        self.assertEqual(app._display_windows("zcode", monthly)[0]["tag"], "月")
        self.assertEqual(app._display_windows("kimi", {"used_ratio": .25})[0]["tag"], "月")

    def test_countdown_rounding_agrees_across_minute_hour_and_day_boundaries(self):
        for seconds, short, detail in (
                (59, "<1m", "不足1分钟"), (60, "1m", "1分钟"), (60.1, "2m", "2分钟"),
                (3599, "1h0m", "1小时"), (3601, "1h1m", "1小时1分"),
                (86399, "1d", "1天"), (90000, "1d1h", "1天1小时")):
            for provider, tag, verb in (("kimi", "月", "重置"), ("zcode", "5h", "恢复")):
                with self.subTest(seconds=seconds, provider=provider):
                    window = {"tag": tag, "reset_at": 1000 + seconds}
                    meter, menu, _ = app.quota_timing(provider, window, now=1000)
                    if provider == "zcode" and seconds > 18060:
                        self.assertEqual(meter, "滚动")
                        self.assertIn("暂无精确恢复时间", menu)
                        continue
                    self.assertEqual(meter, short)
                    self.assertTrue(menu.startswith(f"{detail}后{verb} · "), menu)


if __name__ == "__main__":
    unittest.main()
