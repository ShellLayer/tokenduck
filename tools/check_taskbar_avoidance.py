"""Verify real native placement using measured bounds and simulated occupancy. No account I/O."""

import ctypes
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokenduck as app
from taskbar_probe import TaskbarProbe


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    bar = app.TokenDuck(dict(app.DEFAULT_CONFIG, enabled_providers=list(app.PROVIDERS),
                             data_font_size=7, offset_x=1), hidden=True)
    canvas, u = bar.canvas, bar.canvas.u
    u.GetForegroundWindow.restype = W.HWND
    initial_foreground = u.GetForegroundWindow()
    foreground_changes = []
    hook_type = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)

    def owner(hwnd):
        pid = W.DWORD()
        if hwnd:
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    @hook_type
    def activated(_hook, _event, hwnd, _obj, _child, _thread, _stamp):
        foreground_changes.append(owner(hwnd))

    u.SetWinEventHook.argtypes = [W.DWORD, W.DWORD, W.HMODULE, hook_type, W.DWORD, W.DWORD, W.DWORD]
    u.SetWinEventHook.restype = W.HANDLE
    u.UnhookWinEvent.argtypes = [W.HANDLE]
    hook = u.SetWinEventHook(3, 3, None, activated, 0, 0, 0)  # EVENT_SYSTEM_FOREGROUND
    assert hook
    probe = TaskbarProbe(interval=.25)
    bar._taskbar_probe = probe
    errors = []
    bar.root.report_callback_exception = lambda kind, value, tb: errors.append(kind.__name__)
    try:
        bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": 19}, {"tag": "w", "used_percent": 45}]}
        bar.agy_data = {"windows": [{"tag": "5h", "used_percent": 17}, {"tag": "w", "used_percent": 42}]}
        bar.cfg["meter_width"] = max(240, bar.min_width + 55)
        bar.render()
        host, rect = app.taskbar_bounds(u)
        key = host, rect.left, rect.top, rect.right, rect.bottom, bar._taskbar_dpi
        end = time.monotonic() + 6
        revision = 0
        while time.monotonic() < end:
            bar.root.update()
            bar.anchor()
            revision, spans = probe.read(key)
            if revision >= 2:
                break
            time.sleep(.01)
        # Restricted desktops can deny UI Automation. Exercise fallback in that case.
        if spans and not canvas._parked:
            bar.anchor()
            x, _, right, _ = canvas.screen_rect()
            assert all(right <= a or x >= b for a, b in spans)
        probe.close()
        end = time.monotonic() + 3
        while probe._thread.is_alive() and time.monotonic() < end:
            bar.root.update()
            time.sleep(.01)
        assert not probe._thread.is_alive()
        bar._taskbar_probe = source = Mock()
        bar._taskbar_layout = app.TaskbarLayout()
        handles = canvas.hwnd, canvas._input_hwnd
        tray = bar._tray_edge(u, host, rect)
        full = bar.cfg["meter_width"]
        assert tray - rect.left > full

        def scan(seq, room):
            source.read.return_value = (seq, ((rect.left, tray - room),))
            bar.anchor()
            bar.root.update_idletasks()
            assert handles == (canvas.hwnd, canvas._input_hwnd)
            display = canvas.screen_rect()
            hit = W.RECT()
            assert u.GetWindowRect(canvas._input_hwnd, ctypes.byref(hit))
            assert display == (hit.left, hit.top, hit.right, hit.bottom)
            return display

        with patch.object(bar, "_tray_edge", return_value=tray):
            with patch.object(bar, "_interaction_active", return_value=False):
                wide = scan(1, full+44)
                small = scan(2, full-25)
                assert small[0] == tray-full+25 and small[2] == tray
                with patch.object(u, "SetWindowPos", wraps=u.SetWindowPos) as moves:
                    with patch.object(bar, "_interaction_active", return_value=True):
                        assert scan(3, 28) == small
                    for _ in range(40):
                        assert scan(4, full+44) == small
                    assert not moves.called
                assert scan(5, full+44) == wide
                scan(6, 0)
                assert canvas._parked
                scan(7, full+44)
                assert canvas._parked
                assert scan(8, full+44) == wide and not canvas._parked
        bar.root.update()
        final_foreground = u.GetForegroundWindow()
        assert os.getpid() not in foreground_changes and owner(final_foreground) != os.getpid()
        assert initial_foreground == final_foreground, ("foreground changed externally", owner(initial_foreground),
                                                        owner(final_foreground), foreground_changes)
        assert not errors, errors
        print(json.dumps({"measured_scans": revision, "measurement_available": bool(spans),
                          "narrow_and_restore": True, "fixed_handles": True, "unchanged_ticks": 40,
                          "full_taskbar_hit_area_released": True, "foreground_preserved": True,
                          "foreground_changes": len(foreground_changes)}))
    finally:
        u.UnhookWinEvent(hook)
        probe.close()
        bar.quit()


if __name__ == "__main__":
    main()
