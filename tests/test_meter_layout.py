"""Quota layout regressions with synthetic data and fonts; the tests never create a window."""

import unittest
from collections import deque
from contextlib import nullcontext
from unittest.mock import Mock, patch

import native_taskbar as native
import quota_colors as colors
import tokenduck as app
from test_tokenduck import bare_bar, Font


class MeterLayoutTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.bar.tb_h = 48
        self.bar.anchor = lambda: self.bar._layout_rows(self.bar.tb_h)
        self.items = self.bar.canvas.items

    def test_week_and_month_cannot_look_like_five_hours_and_week(self):
        self.bar.kimi_data = {"windows": [{"tag": "w", "used_percent": 80},
                                         {"tag": "5h", "used_percent": 20}]}
        self.bar.render()
        standard = [self.items[f"pct1-{j}"]["text"] for j in (0, 1)]
        self.assertEqual(standard, ["80%", "20%"])
        self.bar.kimi_data = {"windows": [{"tag": "w", "used_percent": 20}], "used_ratio": .8}
        self.bar.render()
        self.assertEqual([self.items[f"pct1-{j}"]["text"] for j in (0, 1)], ["周 80%", "月 20%"])

    def test_monthly_only_keeps_one_labeled_full_width_slot(self):
        self.bar.kimi_data = {"used_ratio": 0}
        self.bar.render()
        self.assertEqual(self.items["pct1-0"]["text"], "月 100%")
        self.assertEqual(self.items["pct1-1"]["state"], "hidden")
        x1, _, x2, _ = self.items["bg1-0"]["coords"]
        self.assertEqual(x2 - x1, self.bar.bars_zone)

    def test_widest_period_label_and_countdown_fit_within_meter(self):
        self.bar.kimi_data = {"windows": [{"tag": "90m", "used_percent": 0, "reset_at": 86400 * 123 + 7200},
                                         {"tag": "w", "used_percent": 0, "reset_at": 3600}]}
        with patch.object(app.time, "time", return_value=0):
            self.bar.render()
        for j in (0, 1):
            pct = self.items[f"pct1-{j}"]
            timer = self.items[f"cd1-{j}"]
            right = pct["coords"][0] + self.bar.font_seg.measure(pct["text"])
            left = timer["coords"][0] - self.bar.font_cd.measure(timer["text"])
            self.assertGreaterEqual(left - right, 5)
            self.assertLess(timer["coords"][0], self.bar.width)
            self.assertEqual(timer["fill"], self.bar.muted_color)
            self.assertNotEqual(pct["fill"], timer["fill"])

    def test_exhausted_window_number_warns_in_both_modes_and_goes_muted_when_stale(self):
        self.bar.data = {"rate_limit": {"limit_reached": False, "primary_window": {
            "limit_window_seconds": 18000, "used_percent": 100}}}
        critical = self.bar._provider_palette()["critical"]
        for mode, expected in (("remaining", 0), ("used", 100)):
            self.bar.cfg["quota_display"] = mode
            self.bar.render()
            self.assertEqual(self.items["pct0-0"]["text"], f"5h {expected}%")
            self.assertEqual(self.items["pct0-0"]["fill"], critical)
            left, _, right, _ = self.items["fg0-0"]["coords"]
            self.assertEqual(right - left, self.bar.bars_zone * expected / 100)
        self.bar.error = "offline"
        self.bar.render()
        self.assertEqual(self.items["pct0-0"]["fill"], self.bar.muted_color)
        self.assertEqual(self.items["label0"]["text"], "codex*")
        hint = self.bar.row_items[0][2]
        self.assertEqual(self.items[hint]["state"], "normal")
        self.bar.error = None
        self.bar.render()
        self.assertEqual(self.items[hint]["state"], "hidden")

    def test_pending_reset_differs_from_missing_or_under_one_minute(self):
        for provider in ("codex", "kimi", "zcode"):
            for stamp, text in ((None, ""), (0, ""), (999, "待刷新"), (1000, "待刷新"),
                                (1000.01, "<1m"), (1059, "<1m"), (1060, "1m")):
                with self.subTest(provider=provider, stamp=stamp):
                    window = {"tag": "w", "used_percent": 25, "reset_at": stamp}
                    self.assertEqual(app.quota_timing(provider, window, now=1000)[0], text)

    def test_automatic_font_size_keeps_a_visible_progress_line(self):
        class SizedFont(Font):
            def __init__(self, size):
                self.size = size

            def cget(self, option):
                return self.size

            def configure(self, *, size):
                self.size = size

            def metrics(self, option):
                return {6: 13, 7: 15, 8: 18, 9: 20}[self.size]

        del self.bar._apply_font_size
        self.bar._font_layout_key = None
        self.bar.root.tk = Mock()
        self.bar.root.tk.call.return_value = 1.35
        self.bar.font = SizedFont(9)
        self.bar.font_top = SizedFont(8)
        self.bar.font_seg, self.bar.font_cd = SizedFont(8), SizedFont(8)
        for height, expected_size, line in ((48, 7, 2), (30, 6, 1)):
            self.bar.tb_h = height
            self.bar.render()
            self.assertEqual(self.bar.font_seg.size, expected_size)
            for i in range(3):
                _, top, _, bottom = self.items[f"bg{i}-0"]["coords"]
                self.assertEqual(bottom - top, line)
                self.assertLessEqual(bottom, height)

    def test_empty_track_is_subordinate_and_muted_type_stays_legible(self):
        def contrast(a, b):
            low, high = sorted((colors._luminance(a), colors._luminance(b)))
            return (high + .05) / (low + .05)

        for bg, fg in (("#1c1c1c", "#ffffff"), ("#f2f2f2", "#1b1b1b")):
            _, _, muted, track = app._theme_palette(bg, fg)
            self.assertLess(contrast(bg, track), 2)
            self.assertGreater(contrast(bg, muted), 4.5)
            for ink in colors.quota_palette(bg)["providers"]:
                self.assertGreater(contrast(ink, track), 3)


class NativeSnapshotTests(unittest.TestCase):
    def test_same_contents_skip_paint_and_new_host_paints_the_committed_frame(self):
        canvas = native.TaskbarCanvas.__new__(native.TaskbarCanvas)
        canvas.u, canvas._owned_window = Mock(), Mock(return_value=True)
        canvas._items, canvas._snapshot = {}, ()
        canvas.hwnd, canvas._input_hwnd = 18, None
        bar = canvas.create_rectangle(0, 0, 42, 2, fill="#5588bb")
        canvas.commit()
        canvas.coords(bar, 0, 0, 42, 2)
        canvas.itemconfig(bar, fill="#5588bb")
        canvas.commit()
        canvas.u.InvalidateRect.assert_called_once_with(18, None, False)
        canvas.coords(bar, 0, 0, 40, 2)
        canvas.commit()
        self.assertEqual(canvas.u.InvalidateRect.call_count, 2)
        snapshot = canvas._snapshot
        canvas._closed = False
        canvas._geometry = (128, 48, 0, 0)
        canvas.hidden, canvas.capture_background = True, False
        canvas._events = deque()
        canvas._instance, canvas._class_name = 1, "fixture"
        canvas._set_opacity, canvas._place = Mock(), Mock()
        canvas._owned_window.return_value = False
        canvas.hwnd = None
        canvas.u.CreateWindowExW.return_value = 27
        with patch.object(native, "parent_dpi", return_value=nullcontext()):
            self.assertTrue(canvas.ensure_window(force=True))
        self.assertIs(canvas._snapshot, snapshot)
        canvas.u.InvalidateRect.assert_called_with(27, None, False)

    def test_theme_change_invalidates_even_if_item_colors_stay_the_same(self):
        canvas = native.TaskbarCanvas.__new__(native.TaskbarCanvas)
        canvas.u, canvas._owned_window = Mock(), Mock(return_value=True)
        canvas._set_opacity = Mock()
        canvas.hwnd, canvas._input_hwnd, canvas.bg = 18, 19, "#123456"
        canvas.configure(bg="#123456")
        canvas.u.InvalidateRect.assert_not_called()
        canvas.configure(bg="#202020")
        self.assertEqual([call.args[0] for call in canvas.u.InvalidateRect.call_args_list], [19, 18])


if __name__ == "__main__":
    unittest.main()
