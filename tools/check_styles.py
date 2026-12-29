"""Exercise style saves against native drawing and isolated, in-flight quota reads."""

import ctypes
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokenduck as app


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    with tempfile.TemporaryDirectory() as directory, \
            patch.object(app, "DATA_DIR", directory), \
            patch.object(app, "CONFIG_PATH", str(Path(directory, "config.json"))), \
            patch.object(app, "CACHE_PATH", str(Path(directory, "usage_cache.json"))), \
            patch.object(app, "_credential_signature", return_value=("fixture",)), \
            patch.object(app, "_urlopen", side_effect=AssertionError("network access")), \
            patch.object(app, "subprocess") as processes, patch.object(app, "ACCOUNT_STORE") as store, \
            patch.object(app, "messagebox") as dialogs, patch.object(app, "_configure_network") as routes, \
            patch.object(app, "fetch_usage") as codex, patch.object(app, "fetch_kimi_quota") as kimi, \
            patch.object(app, "fetch_zcode_quota") as glm, patch.object(app.antigravity, "fetch_antigravity") as agy:
        processes.Popen.side_effect = AssertionError("unexpected sign-in")
        now = time.time()
        codex.return_value = {"rate_limit": {"primary_window": {
            "limit_window_seconds": 604800, "used_percent": 40, "reset_at": now+86400}}}
        kimi.return_value = {"windows": [{"tag": "5h", "used_percent": .001, "reset_at": now+16000}],
                             "used_ratio": .28, "reset_at": now+2340000}
        glm.return_value = {"windows": [{"tag": "5h", "used_percent": 31},
                                        {"tag": "w", "used_percent": 14, "reset_at": now+20000}]}
        entered, release = threading.Event(), threading.Event()

        def delayed():
            entered.set()
            if not release.wait(20):
                raise AssertionError("The style dialog blocked the provider worker")
            return glm.return_value

        agy.side_effect = delayed
        cfg = dict(app.DEFAULT_CONFIG, enabled_providers=list(app.PROVIDERS), meter_width=148,
                   palette="vivid", data_font_size=7)
        bar = app.TokenDuck(cfg, hidden=True)
        errors = []
        bar.root.report_callback_exception = lambda kind, exc, trace: errors.append(kind.__name__)
        workers = ()
        try:
            bar.root.deiconify()
            bar.root.update()
            bar.canvas.poll_events()
            bar.data, bar.kimi_data, bar.zcode_data, bar.agy_data = (
                codex.return_value, kimi.return_value, glm.return_value, glm.return_value)
            bar.render()
            # Hold environmental changes constant. This test is about style changes.
            initial = bar.canvas.screen_rect()
            handles = (bar.canvas.hwnd, bar.canvas._input_hwnd)
            bar.root.after(0, bar._native_tick)
            bar.show_display_settings(hidden=True)
            window = bar._settings_window
            window.attributes("-alpha", 0.0)
            window.deiconify()
            bar.root.update()
            assert bar._interaction_active()
            preview = bar._settings_preview
            workers = bar._schedule_refresh()
            assert entered.wait(3)
            widths = set()
            with patch.object(bar.canvas, "commit", wraps=bar.canvas.commit) as commit:
                for index in range(80):
                    key = tuple(app.METER_STYLES)[index % 4]
                    bar._style_buttons[key].invoke()
                    bar.render()
                    bar.anchor()
                    bar.root.update()
                    assert preview.cfg["meter_style"] == key and bar.cfg["meter_style"] == "auto"
                    widths.add((preview.width, preview.min_width, preview.auto_width))
                    assert bar.canvas.screen_rect() == initial
                    if index == 39:
                        release.set()
                        for worker in workers:
                            worker.join(5)
                            assert not worker.is_alive()
                commit.assert_not_called()
            assert len(widths) == 1, widths
            assert all(read.call_count == 1 for read in (codex, kimi, glm, agy))
            assert set(bar.last_success) == set(app.PROVIDERS) and not bar.last_issues
            bar._settings_window.destroy()
            bar.root.update()
            bar._resume_render()
            before = dict(bar.last_success)
            width = bar.width
            with patch.object(bar.canvas.u, "ShowWindow", wraps=bar.canvas.u.ShowWindow) as show, \
                    patch.object(bar.canvas.u, "SetWindowPos", wraps=bar.canvas.u.SetWindowPos) as move:
                for key in ("compact", "accent", "tint", "auto") * 3:
                    bar.show_display_settings(hidden=True)
                    assert bar._style_buttons[bar.cfg["meter_style"]].instate(["selected"])
                    bar._style_buttons[key].invoke()
                    bar._settings_save_button.invoke()
                    bar.root.update()
                    assert bar.width == width and bar.canvas.screen_rect() == initial
                    assert (bar.canvas.hwnd, bar.canvas._input_hwnd) == handles
                    assert app.load_config()["meter_style"] == key
                    assert bar.last_success == before and not bar._activated
                    assert all(not getattr(bar, err) for _, err in app._ACCOUNT_FIELDS.values())
                show.assert_not_called()
                move.assert_not_called()
            assert not errors, errors
            assert all(read.call_count == 1 for read in (codex, kimi, glm, agy))
            assert not (dialogs.mock_calls or processes.mock_calls or store.mock_calls or routes.mock_calls)
            print(json.dumps({"preview_changes": 80, "saves_and_reopens": 12, "extra_reads": 0,
                              "meter_moves": 0, "show_hide_calls": 0, "worker_errors": 0}))
        finally:
            release.set()
            for worker in workers:
                worker.join(3)
            bar.quit()


if __name__ == "__main__":
    main()
