"""Taskbar placement under shell replacement and display changes. No desktop access."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import native_taskbar as native
import tokenduck as app
from test_tokenduck import bare_bar


class Shell:
    def __init__(self):
        self.hwnd = 0x100000023
        self.bounds = (0, 1032, 1920, 1080)
        self.trays = []

    def FindWindowW(self, name, title):
        return self.hwnd

    def FindWindowExW(self, shell, after, name, title):
        index = after or 0
        return index + 1 if index < len(self.trays) else 0

    def GetWindowRect(self, hwnd, output):
        rect = self.bounds if hwnd == self.hwnd else self.trays[hwnd - 1]
        if rect is None:
            return False
        value = output._obj
        value.left, value.top, value.right, value.bottom = rect
        return True


class TaskbarStabilityTests(unittest.TestCase):
    def setUp(self):
        self.shell = Shell()
        self.enterContext(patch.object(app.ctypes, "windll", SimpleNamespace(user32=self.shell)))
        self.bar = bare_bar()
        self.bar.canvas.set_geometry = Mock()
        self.bar.cfg["offset_x"] = 8

    def test_duplicate_trays_skip_empty_unreadable_and_offscreen_rectangles(self):
        self.shell.trays = [(0, 1032, 0, 1032), None, (1480, 0, 1920, 48),
                            (2000, 1032, 2160, 1080), (1600, 1032, 1920, 1080)]
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x + self.bar.width, 1592)
        self.assertEqual(self.bar.screen_y, 1032)

    def test_wide_meter_does_not_hide_all_background_samples(self):
        self.shell.trays = [(0, 0, 0, 0), (1600, 1032, 1920, 1080)]
        self.shell.GetDC = Mock(return_value=77)
        self.shell.ReleaseDC = Mock()
        gdi = Mock()
        gdi.GetPixel.return_value = 0x242322
        with patch.object(app, "windows_api", return_value=(self.shell, gdi, None)), \
                patch.object(app, "_system_uses_light_theme", return_value=False):
            self.assertEqual(app.detect_theme_colors((1092, 1032, 1592, 1080))[0], "#222324")
        self.assertGreater(gdi.GetPixel.call_count, 20)
        self.assertTrue(all(call.args[1] < 1092 for call in gdi.GetPixel.call_args_list))
        self.shell.ReleaseDC.assert_called_once_with(0, 77)

    def test_intermittent_missing_tray_keeps_previous_anchor_and_tracks_new_bounds(self):
        self.shell.trays = [(1550, 1032, 1920, 1080)]
        self.bar.anchor()
        self.shell.trays = []
        self.bar.anchor()
        self.shell.trays = [(0, 1032, 0, 1032)]
        self.bar.anchor()
        self.bar.canvas.set_geometry.assert_called_once()
        self.assertEqual(self.bar.screen_x + self.bar.width, 1542)
        self.shell.trays = [(1610, 1032, 1920, 1080)]
        self.bar.anchor()
        self.assertEqual(self.bar.canvas.set_geometry.call_count, 2)
        self.assertEqual(self.bar.screen_x + self.bar.width, 1602)

    def test_replaced_host_gets_its_own_clock_gap_until_tray_is_available(self):
        self.shell.trays = [(1550, 1032, 1920, 1080)]
        self.bar.anchor()
        self.shell.hwnd += 1
        self.shell.trays = []
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x + self.bar.width, 1920 - 4 * 48 - 8)
        self.shell.bounds = (-2560, 1528, 0, 1600)
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x + self.bar.width, -4 * 72 - 8)
        self.shell.trays = [(-512, 1528, 0, 1600)]
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x + self.bar.width, -520)

    def test_invalid_taskbar_and_legacy_negative_offset_cannot_move_over_the_clock(self):
        self.bar.cfg["offset_x"] = -500
        for bounds in ((1000, 1032, 1000, 1080), (0, 0, 48, 1080)):
            self.shell.bounds = bounds
            self.bar.anchor()
        self.bar.canvas.set_geometry.assert_not_called()
        self.shell.bounds = (0, 1032, 1920, 1080)
        self.shell.trays = [(1500, 1032, 1920, 1080)]
        self.bar.anchor()
        self.assertEqual(self.bar.screen_x + self.bar.width, 1500)

    def test_dpi_changes_remeasure_once_only_outside_interaction(self):
        scale = 96 / 72

        def scaling(_tk, _scaling, value=None):
            nonlocal scale
            if value is not None:
                scale = value
            return scale

        self.shell.GetDpiForWindow = Mock(return_value=96)
        self.bar.root.tk = Mock()
        self.bar.root.tk.call.side_effect = scaling
        self.bar.font, self.bar.font_top, self.bar.font_seg, self.bar.font_cd = (Mock() for _ in range(4))
        self.bar.anchor()
        self.shell.GetDpiForWindow.return_value = 144
        self.bar._interaction_active = lambda: True
        self.bar.anchor()
        self.bar.font_seg.configure.assert_not_called()
        self.bar._interaction_active = lambda: False
        self.bar.anchor()
        self.bar.anchor()
        self.assertEqual(scale, 2)
        self.bar.font_seg.configure.assert_called_once()
        self.shell.GetDpiForWindow.return_value = 96
        self.bar.anchor()
        self.assertEqual(scale, 96 / 72)
        self.assertEqual(self.bar.font_seg.configure.call_count, 2)

    def make_native_canvas(self):
        u, g, k, root = (Mock() for _ in range(4))
        k.GetModuleHandleW.return_value = 1
        u.GetWindowThreadProcessId.side_effect = lambda _h, p: setattr(p._obj, "value", os.getpid())
        u.FindWindowW.return_value = u.GetAncestor.return_value = 800
        u.CreateWindowExW.side_effect = [100, 101, 102, 103]
        u.SetThreadDpiAwarenessContext.return_value = None

        def client_rect(_hwnd, output):
            output._obj.right, output._obj.bottom = (1920, 48)
            return True

        u.GetClientRect.side_effect = client_rect
        with patch.object(native, "windows_api", return_value=(u, g, k)):
            canvas = native.TaskbarCanvas(root, "#101010", hidden=True, capture_background=True)
        self.addCleanup(canvas.close)
        return canvas, u

    def test_empty_client_at_startup_waits_and_recovers_without_showing_at_origin(self):
        canvas, u = self.make_native_canvas()
        valid_client = u.GetClientRect.side_effect
        with patch.object(native.time, "monotonic", return_value=100) as clock:
            u.GetClientRect.side_effect = lambda _hwnd, _rect: True
            canvas.set_geometry(200, 48, 1400, 0)
            self.assertIsNone(canvas.hwnd)
            self.assertIsNone(canvas._input_hwnd)
            u.SetWindowPos.assert_not_called()
            u.ShowWindow.assert_not_called()
            u.GetClientRect.side_effect = valid_client
            canvas.poll_events()
            self.assertIsNone(canvas.hwnd)
            clock.return_value += 1
            canvas.poll_events()
            self.assertEqual((canvas._input_hwnd, canvas.hwnd), (102, 103))
            self.assertEqual(u.ShowWindow.call_count, 2)

    def test_shell_disappears_between_lookup_and_child_creation(self):
        for sequence in ([0, 202, 203], [201, 0, 202, 203]):
            with self.subTest(sequence=sequence):
                canvas, u = self.make_native_canvas()
                u.FindWindowW.side_effect = [800, 0, 900]
                u.CreateWindowExW.side_effect = sequence
                canvas.set_geometry(200, 48, 1100, 0)
                self.assertIsNone(canvas.hwnd)
                self.assertIsNone(canvas._input_hwnd)
                u.ShowWindow.assert_not_called()
                canvas.set_geometry(200, 48, 1100, 0)
                self.assertEqual((canvas.parent, canvas._input_hwnd, canvas.hwnd), (900, 202, 203))

    def test_transient_move_failure_is_retried_only_until_it_succeeds(self):
        canvas, u = self.make_native_canvas()
        with patch.object(native.time, "monotonic", return_value=100) as clock:
            canvas.set_geometry(200, 48, 1400, 0)
            u.SetWindowPos.reset_mock()
            u.SetWindowPos.return_value = False
            canvas.set_geometry(220, 48, 1200, 0)
            self.assertTrue(canvas._placement_pending)
            u.SetWindowPos.return_value = True
            clock.return_value += 1
            canvas.poll_events()
            self.assertFalse(canvas._placement_pending)
            self.assertEqual(u.SetWindowPos.call_args.args[2:6], (1200, 0, 220, 48))
            u.SetWindowPos.reset_mock()
            clock.return_value += 1
            canvas.poll_events()
            u.SetWindowPos.assert_not_called()
            self.assertEqual(u.ShowWindow.call_count, 2)

    def test_new_shell_waits_for_fresh_geometry_before_recreating_both_children(self):
        canvas, u = self.make_native_canvas()
        with patch.object(native.time, "monotonic", return_value=100) as clock:
            canvas.set_geometry(200, 48, 1400, 0)
            canvas.poll_events()
            relocated = Mock()
            canvas.bind("<<HostReady>>", relocated)
            u.FindWindowW.return_value = 900
            clock.return_value += 1
            canvas.poll_events()
            relocated.assert_called_once()
            self.assertIsNone(canvas.hwnd)
            self.assertEqual(u.CreateWindowExW.call_count, 2)
            self.assertEqual(u.DestroyWindow.call_count, 2)
            u.GetAncestor.return_value = 900
            canvas.set_geometry(220, 48, 1000, 0)
            self.assertEqual((canvas.parent, canvas._input_hwnd, canvas.hwnd), (900, 102, 103))
            self.assertEqual(u.SetWindowPos.call_args.args[2:6], (1000, 0, 220, 48))
            canvas.set_geometry(220, 48, 1000, 0)
            self.assertEqual(u.SetWindowPos.call_count, 4)
