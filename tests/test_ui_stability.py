"""Menu/dialog interaction must not compete with taskbar placement."""

import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_tokenduck import bare_bar, User32


class WindowInteractionTests(unittest.TestCase):
    def setUp(self):
        self.bar = app.TokenDuck.__new__(app.TokenDuck)
        self.bar._menu_active = False
        self.bar.root = Mock()
        self.bar.root.tk.call.return_value = ""
        self.bar.root.winfo_children.return_value = []
        self.native = patch.object(app, "native_menu_active", return_value=False)
        self.native.start()
        self.addCleanup(self.native.stop)


    def test_menu_grabs_and_native_popups_defer_rendering(self):
        self.bar._menu_active = True
        self.assertTrue(self.bar._interaction_active())
        self.bar._menu_active = False
        self.bar.root.tk.call.return_value = ".selector.popdown"
        self.assertTrue(self.bar._interaction_active())
        self.bar.root.tk.call.return_value = ""
        with patch.object(app, "native_menu_active", return_value=True):
            self.assertTrue(self.bar._interaction_active())

    def test_settings_interaction_ends_when_the_window_closes(self):
        window = Mock(spec=app.tk.Toplevel)
        window.state.return_value = "normal"
        self.bar.root.winfo_children.return_value = [window]
        self.assertTrue(self.bar._interaction_active())
        window.state.return_value = "withdrawn"
        self.assertFalse(self.bar._interaction_active())

    def test_posted_menu_blocks_font_changes_and_canvas_redraws(self):
        self.bar._menu_active = True
        self.bar.canvas = Mock()
        self.bar._apply_font_size = Mock()
        self.bar.render()
        self.bar.anchor()
        self.bar.apply_theme()
        self.assertTrue(self.bar._render_pending)
        self.bar._apply_font_size.assert_not_called()
        self.assertEqual(self.bar.canvas.method_calls, [])
        self.bar.root.geometry.assert_not_called()

    def test_deferred_render_runs_once_when_interaction_ends(self):
        self.bar._render_pending = True
        self.bar.apply_theme = Mock()
        self.bar.render = Mock(side_effect=lambda: setattr(self.bar, "_render_pending", False))
        self.bar._resume_render()
        self.bar._resume_render()
        self.bar.apply_theme.assert_called_once()
        self.bar.render.assert_called_once()


    def test_popup_guard_resets_after_error_and_prevents_reentry(self):
        self.bar._show_menu = Mock(side_effect=app.tk.TclError("closed"))
        with self.assertRaises(app.tk.TclError):
            self.bar.show_menu(Mock())
        self.assertFalse(self.bar._menu_active)
        self.bar._show_menu.reset_mock()
        self.bar._menu_active = True
        self.bar.show_menu(Mock())
        self.bar._show_menu.assert_not_called()

    def test_failed_startup_change_restores_actual_checkmark_without_changing_quota_errors(self):
        self.bar.autostart_var = Mock()
        for enabled, failure, existing in ((True, "write_autostart", None), (False, "os.remove", "原有额度错误")):
            self.bar.error = existing
            self.bar.autostart_var.get.return_value = enabled
            with self.subTest(enabled=enabled), patch("tokenduck." + failure, side_effect=PermissionError()), \
                    patch.object(self.bar, "autostart_enabled", return_value=not enabled), \
                    patch.object(app.messagebox, "showerror") as prompt:
                self.bar.toggle_autostart()
                self.bar.autostart_var.set.assert_called_with(not enabled)
                prompt.assert_called_once()
                self.assertEqual(self.bar.error, existing)

    def test_unchanged_taskbar_geometry_is_not_reapplied_each_second(self):
        bar = bare_bar()
        bar.root.geometry = Mock()
        bar._interaction_active = lambda: False
        with patch.object(app.ctypes, "windll", type("DLL", (), {"user32": User32()})()):
            for _ in range(5):
                bar.anchor()
        bar.root.geometry.assert_called_once()

    def test_idle_ticks_skip_layout_until_time_or_data_changes(self):
        bar = bare_bar()
        bar.data["rate_limit"]["primary_window"]["reset_at"] = 1120
        bar.canvas.commit = Mock()
        with patch.object(app.ctypes, "windll", type("DLL", (), {"user32": User32()})()), \
                patch.object(app.time, "time", return_value=1000) as clock:
            bar.render()
            for _ in range(10):
                bar.anchor()
            bar.canvas.commit.assert_called_once()
            self.assertEqual(bar.canvas.items["cd0-0"]["text"], "2m")
            clock.return_value = 1061
            bar.anchor()
            self.assertEqual(bar.canvas.items["cd0-0"]["text"], "<1m")
            clock.return_value = 1121
            bar.anchor()
            self.assertEqual(bar.canvas.items["cd0-0"]["text"], "待刷新")
            bar.error = "offline"
            bar.render()
            self.assertEqual(bar.canvas.items["label0"]["text"], "codex*")
            self.assertEqual(bar.canvas.commit.call_count, 4)

    def test_geometry_changes_wait_until_menu_or_dialog_closes(self):
        bar = bare_bar()
        bar.root.geometry = Mock()
        bar._interaction_active = lambda: True
        with patch.object(app.ctypes, "windll", type("DLL", (), {"user32": User32()})()):
            bar.anchor()
            bar.root.geometry.assert_not_called()
            bar._interaction_active = lambda: False
            bar.anchor()
        bar.root.geometry.assert_called_once()


if __name__ == "__main__":
    unittest.main()
