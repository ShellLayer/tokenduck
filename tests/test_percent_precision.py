"""Taskbar, progress and context menu use the same percentages and GLM count policy."""

import unittest
from unittest.mock import patch

import tokenduck as app
from test_tokenduck import bare_bar


class PercentPrecisionTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.bar.tb_h = 48
        self.bar.anchor = lambda: self.bar._layout_rows(self.bar.tb_h)

    def menu(self, mode):
        self.bar.cfg["quota_display"] = mode
        self.bar.render()
        return "\n".join(row[0] for row in app.subscription_menu_rows(self.bar.subscription_sections()) if row)

    def test_percent_format_and_complementary_rounding(self):
        for percent, used, left in ((0, "0%", "100%"), (1, "1%", "99%"), (100, "100%", "0%"),
                                    (14.5, "14.50%", "85.50%"), (0.24, "0.24%", "99.76%"),
                                    (1.235, "1.24%", "98.76%"), (100.5, "100%", "0%"),
                                    (0.1 + 0.2, "0.30%", "99.70%"), (None, "?", "?")):
            with self.subTest(percent=percent):
                self.assertEqual(app.format_percent(app.quota_percent(percent, "used")), used)
                self.assertEqual(app.format_percent(app.quota_percent(percent)), left)

    def test_weekly_shortfall_uses_supplied_remaining_and_retains_raw_cache(self):
        win = {"tag": "w", "used_percent": 1, "amount": 60000, "amount_left": 59424, "amount_used": 575}
        self.bar.zcode_data = {"windows": [win]}
        self.assertIn("每周 59,424 / 60,000 · 99.04%", self.menu("remaining"))
        self.assertEqual(self.bar.canvas.items["pct2-0"]["text"], "周 99.04%")
        self.assertIn("每周 576 / 60,000（折算） · 0.96%", self.menu("used"))
        self.assertEqual(self.bar.canvas.items["pct2-0"]["text"], "周 0.96%")
        self.assertEqual(win["amount_used"], 575)
        self.assertNotIn("derived_used", win)

    def test_tiny_usage_is_distinct_from_full_and_empty_in_both_modes(self):
        self.bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": 99.999}],
                              "used_ratio": .00001, "code_used_ratio": .00001}
        for mode, short, monthly in (("remaining", "<0.01%", ">99.99%"), ("used", ">99.99%", "<0.01%")):
            text = self.menu(mode)
            self.assertEqual(self.bar.canvas.items["pct1-0"]["text"], f"5h {short}")
            self.assertEqual(self.bar.canvas.items["pct1-1"]["text"], f"月 {monthly}")
            self.assertIn(monthly, text)
            self.assertIn("消耗月总额度的 <0.01%", text)
        self.bar.kimi_data = {"used_ratio": 0}
        self.assertIn("月总额度：剩余 100%", self.menu("remaining"))
        self.assertIn("月总额度：已用 0%", self.menu("used"))

    def test_only_an_integer_shortfall_of_one_is_reconciled(self):
        for total, left, used in ((100, 40, 60), (100, 40, 58), (100, 40, 61), (100, 40.5, 58.5)):
            with self.subTest(total=total, left=left, used=used):
                w = app._glm_display_window({"amount": total, "amount_left": left, "amount_used": used})
                self.assertEqual(w["amount_used"], used)
                self.assertEqual(w["amount_left"], left)
                self.assertNotIn("derived_used", w)

    def test_glm_percentage_only_is_preserved_and_counters_override_coarse_percentages(self):
        self.bar.zcode_data = {"windows": [{"tag": "5h", "used_percent": 2.5},
                                           {"tag": "w", "used_percent": 1, "amount": 10000,
                                            "amount_left": 9901, "amount_used": 99}]}
        text = self.menu("used")
        self.assertIn("5 小时 2.50%", text)
        self.assertIn("每周 99 / 10,000 · 0.99%", text)
        self.assertNotIn("折算", text)
        self.assertEqual(self.bar.canvas.items["pct2-1"]["text"], "0.99%")

    def test_legacy_monthly_cache_uses_exact_counts(self):
        self.bar.zcode_data = {"limit": 8000, "used": 140, "remaining": 7860, "used_percent": 2}
        self.assertIn("月总额度：剩余 98.25% · 7,860 / 8,000", self.menu("remaining"))
        self.assertEqual(self.bar.canvas.items["pct2-0"]["text"], "月 98.25%")

    def test_kimi_breakdown_and_taskbar_have_matching_precision(self):
        self.bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": 1.16}],
                              "used_ratio": .145, "code_used_ratio": .0024}
        text = self.menu("remaining")
        self.assertIn("月总额度：剩余 85.50%", text)
        self.assertIn("消耗月总额度的 0.24%", text)
        self.assertEqual(self.bar.canvas.items["pct1-0"]["text"], "5h 98.84%")
        self.assertEqual(self.bar.canvas.items["pct1-1"]["text"], "月 85.50%")
        self.assertIn("月总额度：已用 14.50%", self.menu("used"))
        self.assertEqual(self.bar.canvas.items["pct1-0"]["text"], "5h 1.16%")

    def test_integer_fraction_and_stale_transitions_do_not_move_slots(self):
        positions = set()
        with patch.object(app.time, "time", return_value=1000):
            for used in (0, 0.001, 0.01, 10.5, 90.75, 99.999, 100):
                self.bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": used, "reset_at": 87340}],
                                      "used_ratio": .1201, "reset_at": 86400 * 31 + 90000}
                for mode in ("remaining", "used"):
                    self.bar.kimi_error = "offline" if used == 10.5 else None
                    self.menu(mode)
                    items = self.bar.canvas.items
                    positions.add((self.bar.width, items["pct1-0"]["coords"], items["cd1-0"]["coords"]))
                    for j in (0, 1):
                        pct, timer = items[f"pct1-{j}"], items[f"cd1-{j}"]
                        right = pct["coords"][0] + self.bar.font_seg.measure(pct["text"])
                        left = timer["coords"][0] - self.bar.font_cd.measure(timer["text"])
                        self.assertGreaterEqual(left-right, 5)
        self.assertEqual(len(positions), 1)


if __name__ == "__main__":
    unittest.main()
