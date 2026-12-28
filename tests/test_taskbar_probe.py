"""Geometry and worker races with synthetic taskbars. Never inspect a real desktop."""

from contextlib import nullcontext
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import taskbar_probe as probe
import tokenduck as app
from test_taskbar_stability_v8 import Shell
from test_tokenduck import bare_bar


class ProbeTests(unittest.TestCase):
    def test_only_interactive_taskbar_controls_are_counted(self):
        host = (7, -1920, 1032, 0, 1080, 96)
        items = [(50000, -1930, 1032, -1876, 1080), (50007, -1250, 1040, -1200, 1078),
                 (50000, -1450, 100, -1400, 152), (50000, -1200, 1080, -1150, 1100),
                 (50033, -1640, 1032, -185, 1080), (50000, -1920, 1032, 0, 1080),
                 (50000, -800, 1032, -800, 1080), (50004, -123, 1035, 1, 1070)]

        def obj(method, *params):
            return nullcontext(params[-1] if method is probe._element else None)

        def bounds(index, output):
            rect = output._obj
            rect.left, rect.top, rect.right, rect.bottom = items[index][1:]

        with patch.object(probe, "_interface", side_effect=obj), \
                patch.object(probe, "_length", lambda _, n: setattr(n._obj, "value", len(items))), \
                patch.object(probe, "_control_type", lambda i, n: setattr(n._obj, "value", items[i][0])), \
                patch.object(probe, "_rectangle", bounds):
            self.assertEqual(probe._buttons((None, None, None), host),
                             ((-1920, -1876), (-1250, -1200), (-123, 0)))
            items[:] = [(50033, -1640, 1032, -185, 1080)]
            self.assertEqual(probe._buttons((None, None, None), host), ())
            items.clear()
            self.assertIsNone(probe._buttons((None, None, None), host))

    def test_delayed_old_host_and_transient_failures_do_not_replace_new_samples(self):
        entered = threading.Event()
        release = threading.Event()
        done = threading.Event()

        def buttons(_api, host):
            if host == "old":
                entered.set()
                release.wait(3)
                return ((40, 60),)
            if not done.is_set():
                done.set()
                return ((100, 120),)
            raise OSError("Explorer unavailable")

        with patch.object(probe, "_automation", return_value=nullcontext(None)), \
                patch.object(probe, "_buttons", side_effect=buttons):
            worker = probe.TaskbarProbe(interval=.03)
            try:
                self.assertEqual(worker.read("old"), (0, None))
                self.assertTrue(entered.wait(2))
                self.assertEqual(worker.read("new"), (0, None))
                release.set()
                self.assertTrue(done.wait(2))
                # The next scan has either failed or is about to fail. Neither case
                # should change the generation or expose the first host.
                for _ in range(100):
                    if worker.read("new")[0]:
                        break
                    threading.Event().wait(.01)
                self.assertEqual(worker.read("new"), (1, ((100, 120),)))
            finally:
                release.set()
                worker.close()
                worker._thread.join(2)
            self.assertFalse(worker._thread.is_alive())


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.shell = Shell()
        self.shell.trays = [(1503, 1032, 1920, 1080)]
        self.enterContext(patch.object(app.ctypes, "windll", SimpleNamespace(user32=self.shell)))
        self.bar = bare_bar()
        self.bar.cfg.update(meter_width=240, offset_x=1)
        self.bar.canvas.set_geometry = Mock()
        self.bar._taskbar_probe = self.probe = Mock()

    def check(self, sample, span, x, width):
        self.probe.read.return_value = sample, ((0, span),)
        self.bar.render()
        self.assertEqual((self.bar.screen_x, self.bar.width), (x, width))
        self.assertEqual(self.bar.cfg["meter_width"], 240)

    def test_new_buttons_shrink_once_and_repeated_ticks_do_not_count_as_observations(self):
        self.check(1, 1050, 1262, 240)
        self.check(2, 1300, 1300, 203)
        for _ in range(15):
            self.check(3, 1050, 1300, 203)
        self.check(4, 1050, 1262, 240)
        self.assertEqual(self.bar.canvas.set_geometry.call_count, 3)

    def test_no_reposition_while_user_interacts(self):
        self.check(1, 1050, 1262, 240)
        self.bar._interaction_active = lambda: True
        self.probe.read.return_value = 2, ((0, 1300),)
        self.bar.anchor()
        self.bar.render()
        self.assertEqual(self.bar.canvas.set_geometry.call_count, 1)
        self.bar._interaction_active = lambda: False
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x, 1300)

    def test_tiny_gap_keeps_progress_bars_and_context_details(self):
        self.check(1, 1480, 1480, 23)
        items = self.bar.canvas.items
        self.assertEqual(items["label1"]["state"], "hidden")
        self.assertEqual(items["pct1-1"]["state"], "hidden")
        self.assertEqual(items["bg1-1"]["coords"][2], 23)
        self.assertIn("100%", str(self.bar.subscription_sections()[1]["notes"]))
        self.check(2, 1050, 1480, 23)
        self.check(3, 1050, 1262, 240)
        self.assertEqual(items["label1"]["state"], "normal")
        self.assertEqual(items["pct1-1"]["state"], "normal")
