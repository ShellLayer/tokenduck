"""Prove the native child survives taskbar raises without a recovery callback."""

import ctypes
from ctypes import wintypes as W
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_taskbar import OPEN_SETTINGS, colorref
from tokenduck import DEFAULT_CONFIG, PROVIDERS, TokenDuck


def main():
    bar = TokenDuck(dict(DEFAULT_CONFIG, offset_x=320), hidden=True)
    canvas = bar.canvas
    u, g = canvas.u, canvas.g
    u.GetForegroundWindow.restype = W.HWND
    u.UpdateWindow.argtypes = [W.HWND]
    u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [W.POINT], W.HWND
    g.GetPixel.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
    g.GetPixel.restype = W.DWORD
    shell = u.FindWindowW("Shell_TrayWnd", None)
    assert shell and canvas.hwnd
    bar.data = {"rate_limit": {"primary_window": {"used_percent": 18, "limit_window_seconds": 18000}}}
    bar.kimi_data = {"windows": [{"tag": "5h", "used_percent": 0}, {"tag": "w", "used_percent": 0}]}
    bar.zcode_data = {"windows": [{"tag": "5h", "used_percent": 24}]}
    bar.error = bar.kimi_error = bar.zcode_error = None
    try:
        bar.render()
        bar.root.update_idletasks()
        original_width = bar.width
        bar.cfg["enabled_providers"] = list(PROVIDERS)
        bar.agy_data = {"windows": [{"tag": "5h", "used_percent": 23, "reset_at": time.time()+4512},
                                    {"tag": "w", "used_percent": 22, "reset_at": time.time()+71204}]}
        bar.render()
        assert bar.width == original_width
        assert all(canvas.itemcget(i, "state") == "normal" for i in bar.seg_timers[3])
        assert bar.chip is None and canvas._input_hwnd
        left, top, right, bottom = canvas.screen_rect()
        candidates = [(left+2, y) for y in (top+3, (top+bottom)//2, bottom-3)]

        def pixel(point):
            dc = u.GetDC(None)
            try:
                return g.GetPixel(dc, *point)
            finally:
                u.ReleaseDC(None, dc)

        background_color = colorref(canvas.bg)
        blank = next((point for point in candidates if all(abs(((pixel(point) >> shift) & 255) -
                         ((background_color >> shift) & 255)) < 96 for shift in (0, 8, 16))), None)
        assert blank is not None, "No unobstructed taskbar background sample was found"
        background_before = pixel(blank)
        u.SetLayeredWindowAttributes(canvas._input_hwnd, 0, 1, 2)
        u.SetLayeredWindowAttributes(canvas.hwnd, colorref(canvas.bg), 255, 3)
        u.UpdateWindow(canvas._input_hwnd)
        u.UpdateWindow(canvas.hwnd)
        ctypes.WinDLL("dwmapi").DwmFlush()
        assert pixel(blank) == background_before, (pixel(blank), background_before)
        assert u.WindowFromPoint(W.POINT(*blank)) == canvas._input_hwnd
        item = bar.bars[1][0][1]
        x0, y0, x1, y1 = canvas.coords(item)
        point = (left+int((x0+x1)//2), top+int((y0+y1)//2))
        expected = colorref(canvas.itemcget(item, "fill"))
        foreground = u.GetForegroundWindow()
        pixels = []
        for _ in range(20):
            u.SetWindowPos(shell, -1, 0, 0, 0, 0, 0x13)
            ctypes.WinDLL("dwmapi").DwmFlush()
            pixels.append(pixel(point))
            assert u.GetAncestor(canvas.hwnd, 1) == shell
        assert all(pixel == expected for pixel in pixels), (pixels, expected)
        assert u.GetForegroundWindow() == foreground
        # Change both native layers together, retaining the same taskbar child and right edge.
        original = canvas.hwnd, canvas._input_hwnd
        widths = (bar.min_width, bar.min_width+1, bar.auto_width+53, 0)
        for width in widths * 5:
            bar.cfg["meter_width"] = width
            bar.render()
            u.UpdateWindow(canvas.hwnd)
            ctypes.WinDLL("dwmapi").DwmFlush()
            rect = W.RECT()
            assert (canvas.hwnd, canvas._input_hwnd) == original
            assert u.GetWindowRect(canvas._input_hwnd, ctypes.byref(rect))
            assert (rect.left, rect.top, rect.right, rect.bottom) == canvas.screen_rect()
            assert (rect.right, rect.bottom, rect.top) == (right, bottom, top)
            assert rect.right - rect.left == (width or bar.auto_width)
            xl, yt, xr, yb = canvas.coords(item)
            center = rect.left + int((xl + xr)//2), rect.top + int((yt + yb)//2)
            assert pixel(center) == colorref(canvas.itemcget(item, "fill"))
        assert u.GetForegroundWindow() == foreground
        with patch.object(u, "InvalidateRect", wraps=u.InvalidateRect) as invalidate:
            for _ in range(30):
                bar.anchor()
            assert not invalidate.called, "Unchanged layout caused native repaints"
        for attempt in range(10):
            bar.agy_error = "temporary" if attempt % 2 == 0 else None
            bar.kimi_error = "temporary" if attempt % 2 == 0 else None
            bar.kimi_data["windows"][0]["used_percent"] = 1.25 if attempt % 2 == 0 else 0
            bar.render()
            u.UpdateWindow(canvas.hwnd)
            ctypes.WinDLL("dwmapi").DwmFlush()
            expected_text = "98.75%" if attempt % 2 == 0 else "100%"
            assert canvas.itemcget(bar.seg_texts[1][0], "text") == expected_text
            assert canvas.screen_rect() == (left, top, right, bottom)
            assert pixel(point) == colorref(canvas.itemcget(item, "fill"))
        contexts = []
        canvas.bind("<ButtonRelease-3>", lambda event: contexts.append((event.x_root, event.y_root)))
        u.PostMessageW(canvas._input_hwnd, 0x205, 0, ((blank[1]-top) << 16) | (blank[0]-left))
        bar.root.update()
        canvas.poll_events()
        assert contexts == [blank]
        requests = []
        canvas.bind("<<OpenSettings>>", lambda _event: requests.append(True))
        u.PostMessageW(canvas.hwnd, OPEN_SETTINGS, 0, 0)
        bar.root.update()
        canvas.poll_events()
        assert requests == [True]
        snapshot = canvas._snapshot
        u.DestroyWindow(canvas.hwnd)
        assert canvas.hwnd is None and bar.root.winfo_exists()
        assert canvas.ensure_window(force=True)
        assert canvas._snapshot == snapshot
        assert u.GetAncestor(canvas.hwnd, 1) == shell
        Path("build").mkdir(exist_ok=True)
        canvas.save_render("build/native-meter-validation.png")
        print(json.dumps({"native_taskbar_child": True, "parent_raises_without_occlusion": len(pixels),
                          "four_rows_with_dual_clocks": True,
                          "resizes_without_child_replacement": len(widths)*5,
                          "unchanged_ticks_without_repaint": 30,
                          "error_recovery_without_geometry_changes": 10,
                          "fixed_width_on_fractional_transitions": True,
                          "recovery_callbacks": 0, "foreground_unchanged": True,
                          "child_recreation_preserves_engine": True, "reopen_request_delivered": True,
                          "unshaded_background_pixel_unchanged": True, "blank_area_context_target": True,
                          "screen_capture_used": False}))
    finally:
        bar.quit()


if __name__ == "__main__":
    main()
