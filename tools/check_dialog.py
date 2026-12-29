"""Exercise visible settings across native timers and deferred data updates."""

import ctypes
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tokenduck as app
import native_taskbar
from quota_colors import colorchooser, quota_palette


def check_key_dialog(bar, store):
    """Exercise retry and closing/reopening while a candidate key is being checked."""
    def widgets(parent):
        for child in parent.winfo_children():
            yield child
            yield from widgets(child)

    def wait_until(predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            assert time.monotonic() < deadline, "Account dialog did not reach the expected state"
            bar.root.update()
            time.sleep(.01)

    release = threading.Event()

    def validate(key):
        if key == "first-fixture":
            raise RuntimeError("测试 key 无效")
        assert key == "second-fixture" and release.wait(5)
        return {"windows": [{"tag": "w", "used_percent": 0}]}

    with patch.object(app, "_fetch_kimi_by_api_key", side_effect=validate) as verify:
        bar._save_browser_option(True)
        bar.show_account_settings()
        methods = bar._account_buttons["kimi"][1]
        menu = methods.nametowidget(str(methods["menu"]))
        assert menu.type("end") == "checkbutton" and bar._browser_option.get()
        menu.invoke("end")
        assert not app.load_config()["allow_browser_import"]
        menu.invoke("Kimi Code key…")
        account = bar._account_window
        key_window = next(w for w in account.winfo_children() if isinstance(w, app.tk.Toplevel))
        entry = next(w for w in widgets(key_window) if isinstance(w, app.ttk.Entry))
        submit = next(w for w in widgets(key_window) if isinstance(w, app.ttk.Button) and w.cget("text") == "验证并保存")
        assert entry.cget("show") and entry.get() == ""
        entry.insert(0, "first-fixture")
        submit.invoke()
        wait_until(lambda: "kimi" not in bar._account_busy)
        assert key_window.winfo_exists() and "测试 key 无效" in bar._account_notice_text.get()
        assert "测试 key 无效" not in bar._account_status_vars["kimi"].get()
        assert not store.get("kimi_api_key") and submit.instate(["!disabled"])
        entry.insert(0, "second-fixture")
        submit.invoke()
        assert entry.get() == "" and submit.instate(["disabled"])
        account.destroy()
        bar.show_account_settings()
        assert bar._account_badges["kimi"].get() == "进行中"
        release.set()
        wait_until(lambda: bar._account_badges["kimi"].get() == "已连接" and
                   "Kimi Code key" in bar._account_status_vars["kimi"].get())
        assert verify.call_count == 2 and store.get("kimi_api_key") == "second-fixture"
        methods = bar._account_buttons["zcode"][1]
        menu = methods.nametowidget(str(methods["menu"]))
        menu.invoke("套餐 key…")
        glm_window = next(w for w in bar._account_window.winfo_children() if isinstance(w, app.tk.Toplevel))
        submit = next(w for w in widgets(glm_window) if isinstance(w, app.ttk.Button)
                      and w.cget("text") == "选择站点后验证")
        assert submit.instate(["disabled"])
        radio = next(w for w in widgets(glm_window) if isinstance(w, app.ttk.Radiobutton) and w.cget("text") == "Z.ai")
        radio.invoke()
        assert submit.instate(["!disabled"]) and "Z.ai" in submit.cget("text")
        glm_window.destroy()
        bar._account_window.destroy()


def check_connection_menu(bar, user32):
    """Exercise keyboard invocation and guard against spurious closure on a data update."""
    user32.EndMenu.argtypes = []
    bar.show_account_settings()
    codex = bar._account_buttons["codex"][1]
    methods = codex.nametowidget(str(codex["menu"]))
    with patch.object(app.os.path, "exists", return_value=True), \
         patch.object(app.os.path, "isfile", return_value=True), \
         patch.object(app.messagebox, "askokcancel", return_value=False) as confirm, \
         patch.object(app.os, "startfile") as launch:
        methods.invoke("官方登录…")
        confirm.assert_called_once()
        assert "重新登录" in confirm.call_args.args[1]
        methods.invoke("查看 ChatGPT 账单…")
        launch.assert_called_once_with(app.CODEX_BILLING_URL)
    button = bar._account_buttons["kimi"][1]
    samples = []

    def post():
        button.focus_force()
        button.event_generate("<KeyPress-Down>")

    def close():
        if app.native_menu_active():
            user32.EndMenu()

    bar.root.after(150, post)
    bar.root.after(450, lambda: samples.append(app.native_menu_active()))
    bar.root.after(550, bar._data_updated)
    bar.root.after(750, bar.anchor)
    bar.root.after(1050, lambda: samples.append(app.native_menu_active()))
    bar.root.after(1200, close)
    bar.root.after(1450, bar.root.quit)
    bar.root.mainloop()
    assert samples == [True, True], "Connection menu closed unexpectedly"
    bar._account_window.destroy()


def main():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = W.HWND
    u.SetForegroundWindow.argtypes = [W.HWND]
    u.GetAncestor.argtypes, u.GetAncestor.restype = [W.HWND, W.UINT], W.HWND
    u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u.IsWindowVisible.argtypes = [W.HWND]
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetTickCount.restype = W.DWORD
    foreground = u.GetForegroundWindow()
    with tempfile.TemporaryDirectory() as directory, \
            patch.object(app, "DATA_DIR", directory), \
            patch.object(app, "CONFIG_PATH", str(Path(directory)/"config.json")), \
            patch.object(app, "CACHE_PATH", str(Path(directory)/"usage_cache.json")), \
            patch.object(app, "AUTH_PATH", str(Path(directory)/"missing-auth.json")), \
            patch.object(app, "fetch_usage") as read_codex, \
            patch.object(app, "fetch_kimi_quota") as read_kimi, \
            patch.object(app, "fetch_zcode_quota") as read_glm, \
            patch.object(app.antigravity, "fetch_antigravity") as read_agy, \
            patch.object(app, "_urlopen", side_effect=AssertionError("Unexpected live quota request")), \
            patch.object(app, "subprocess") as processes, \
            patch.object(app, "ACCOUNT_STORE", app.CredentialStore(str(Path(directory)/"accounts.dat"))) as store:
        release = threading.Event()

        def quota():
            assert release.wait(5)
            if read_codex.call_count == 1:
                raise app.TemporaryQuotaError("合成的临时服务故障")
            return {"rate_limit": {"primary_window": {"used_percent": 8, "limit_window_seconds": 18000}}}

        read_codex.side_effect = quota
        # Simulate login starting the app before Explorer exposes its taskbar.
        api = native_taskbar.windows_api()
        with patch.object(native_taskbar, "windows_api", return_value=api), \
                patch.object(api[0], "FindWindowW", return_value=0):
            bar = app.TokenDuck(dict(app.DEFAULT_CONFIG), hidden=True)
        assert bar.canvas.hwnd is None and bar.root.winfo_exists()
        bar.root.deiconify()
        bar.root.update_idletasks()
        bar.anchor()
        assert bar.canvas.hwnd and bar.canvas._snapshot
        bar.error = bar.kimi_error = bar.zcode_error = None
        events, handles, errors = [], {}, []
        checked = {"used": False, "remaining": False}
        start = kernel.GetTickCount()
        holds = {}
        hook_type = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)

        @hook_type
        def changed(_hook, event, hwnd, object_id, child_id, _thread, stamp):
            if object_id == 0 and child_id == 0 and hwnd in handles.values():
                rect = W.RECT()
                u.GetWindowRect(hwnd, ctypes.byref(rect))
                events.append(((stamp - start) & 0xffffffff, event, hwnd,
                               (rect.left, rect.top, rect.right, rect.bottom)))

        u.SetWinEventHook.argtypes = [W.DWORD, W.DWORD, W.HMODULE, hook_type, W.DWORD, W.DWORD, W.DWORD]
        u.SetWinEventHook.restype = W.HANDLE
        u.UnhookWinEvent.argtypes = [W.HANDLE]
        hook = u.SetWinEventHook(0x8002, 0x800b, None, changed, os.getpid(), 0, 0)
        assert hook

        def fail(exc, value, _traceback):
            errors.append(exc.__name__+": "+str(value))
            bar.root.quit()

        def watch(name, window):
            # The initial native show can be delivered well after Tk's scheduled open.
            bar.root.update_idletasks()
            hwnd = handles[name] = u.GetAncestor(window.winfo_id(), 2)
            assert hwnd and u.IsWindowVisible(hwnd), name
            holds[name] = [(kernel.GetTickCount() - start) & 0xffffffff]

        def end_watch(name):
            assert u.IsWindowVisible(handles[name]), name
            holds[name].append((kernel.GetTickCount() - start) & 0xffffffff)

        def open_settings():
            bar.show_display_settings()
            watch("settings", bar._settings_window)
            bar.root.after(250, check_monitoring)
            bar.root.after(500, lambda: select("used"))
            bar.root.after(700, lambda: threading.Thread(target=lambda: bar._post_ui(bar.render), daemon=True).start())
            bar.root.after(800, bar._anchor_tick)
            bar.root.after(900, bar._render_tick)
            bar.root.after(1100, lambda: select("remaining"))
            bar.root.after(1500, lambda: select("used"))
            bar.root.after(2300, save)

        def check_monitoring():
            providers = bar._settings_providers
            for key in ("compact", "accent", "tint", "auto"):
                bar._style_buttons[key].invoke()
                assert bar._settings_preview.cfg["meter_style"] == key
                assert bar.cfg["meter_style"] == "auto"
            assert not providers["agy"].instate(["selected"])
            preview = bar._settings_preview
            original_width = preview.width
            providers["agy"].invoke()
            assert app.enabled_providers(preview.cfg) == app.PROVIDERS
            assert preview.width == original_width
            assert all(preview.canvas.itemcget(item, "state") == "normal" for item in preview.seg_timers[3])
            assert len(bar._settings_palette.swatches) == 4
            providers["agy"].invoke()
            providers["kimi"].invoke()
            providers["codex"].invoke()
            assert providers["zcode"].instate(["disabled"])
            preview = bar._settings_preview
            assert app.enabled_providers(preview.cfg) == ("zcode",)
            assert app.enabled_providers(bar.cfg) == app.DEFAULT_PROVIDERS
            assert preview.canvas.itemcget(preview.row_items[0][0], "state") == "hidden"
            providers["kimi"].invoke()
            providers["zcode"].invoke()
            bar._settings_fields["data_font_size"].set("14")
            bar.root.update_idletasks()
            assert preview.width + preview.tray.winfo_reqwidth() <= preview.strip.winfo_width()
            providers["codex"].invoke()
            providers["zcode"].invoke()
            old_width = bar.width
            bar._width_slider.set(preview.min_width + 1)
            assert not bar._width_auto.instate(["selected"])
            assert preview.width == preview.min_width + 1 == int(bar._settings_fields["meter_width"].get())
            assert bar.width == old_width and bar.cfg["meter_width"] == 0
            bar._width_auto.invoke()
            assert preview.width == preview.auto_width
            for option in bar._settings_options.values():
                assert option.instate(["!selected"])
                option.invoke()
                assert option.instate(["selected"])

        def select(mode):
            assert bar._settings_window.state() == "normal"
            bar._settings_mode_buttons[mode].invoke()
            checked[mode] = bar._settings_mode_buttons[mode].instate(["selected"])
            preview = bar._settings_preview
            assert preview.quota_display() == mode and bar.quota_display() == "remaining"
            field = bar._settings_fields["data_font_size"]
            field.set("14" if mode == "used" else "7")
            assert preview.cfg["data_font_size"] == int(field.get())
            assert all(preview.canvas.coords(row[0][0])[2] > 0 for row in preview.bars[:3])
            bar._settings_fields["offset_x"].set("12" if mode == "used" else "4")
            assert preview.cfg["offset_x"] in (12, 4)
            assert preview.canvas.winfo_ismapped()
            assert bar._network_buttons["auto"].instate(["selected"])
            for choice in ("direct", "custom", "auto"):
                bar._network_buttons[choice].invoke()
                assert bar._network_buttons[choice].instate(["selected"])
                assert bar._proxy_entry.instate(["!disabled"] if choice == "custom" else ["disabled"])

        def save():
            assert bar._render_pending
            picker = bar._settings_palette
            picker.choices["garden"].invoke()
            preview = bar._settings_preview
            assert preview.canvas.itemcget(preview.bars[0][0][1], "fill") == quota_palette(bar.bg, "garden")["providers"][0]
            with patch.object(colorchooser, "askcolor", return_value=(None, None)):
                picker.swatches[0].invoke()
            assert picker.scheme.get() == "garden"
            chosen = "#558ac4"
            with patch.object(colorchooser, "askcolor", return_value=((85, 138, 196), chosen)):
                picker.swatches[0].invoke()
            assert picker.scheme.get() == "custom" and picker.custom[0] == chosen
            assert bar.cfg == app.DEFAULT_CONFIG
            target = preview.min_width + 13
            bar._settings_fields["meter_width"].set(str(target))
            assert preview.width == bar._width_slider.get() == target
            assert bar.cfg["meter_width"] == 0
            bar._network_buttons["custom"].invoke()
            bar._proxy_entry.insert(0, "http://127.0.0.1:8123")
            assert preview.canvas.itemcget(preview.bars[0][0][1], "fill") == quota_palette(
                bar.bg, "custom", picker.custom)["providers"][0]
            end_watch("settings")
            bar._style_buttons["tint"].invoke()
            bar._settings_save_button.invoke()
            cfg = app.load_config()
            assert cfg["meter_style"] == "tint"
            assert cfg["meter_width"] == target == bar.width
            assert cfg["smart_refresh"] and cfg["notify_recovery"]
            assert (cfg["network_mode"], cfg["proxy_address"]) == ("custom", "127.0.0.1:8123")
            assert app._network_route == ("custom", "127.0.0.1:8123")
            assert cfg["data_font_size"] == 14 and cfg["offset_x"] == 12
            assert cfg["quota_display"] == "used" and cfg["palette"] == "custom" and cfg["custom_colors"][0] == chosen
            assert not bar._settings_window.winfo_exists()
            bar.show_display_settings(hidden=True)
            assert bar._network_buttons["custom"].instate(["selected"])
            assert bar._style_buttons["tint"].instate(["selected"])
            bar._style_buttons["compact"].invoke()
            assert bar._settings_preview.width == target
            assert not bar._width_auto.instate(["selected"])
            bar._width_auto.invoke()
            assert all(b.instate(["selected"]) for b in bar._settings_options.values())
            bar._network_buttons["auto"].invoke()
            assert bar._settings_palette.choices["custom"].instate(["selected"])
            bar._settings_palette.choices["coast"].invoke()
            bar._settings_window.destroy()
            assert app.load_config()["meter_width"] == target == bar.width
            assert bar.cfg["palette"] == cfg["palette"] == app.load_config()["palette"]
            assert app.load_config()["network_mode"] == "custom"
            assert bar.cfg["meter_style"] == app.load_config()["meter_style"] == "tint"
            bar.show_display_settings(hidden=True)
            bar._style_buttons["accent"].invoke()
            bar._width_auto.invoke()
            bar._network_buttons["auto"].invoke()
            for option in bar._settings_options.values():
                option.invoke()
            bar._settings_providers["zcode"].invoke()
            bar._settings_save_button.invoke()
            assert app.enabled_providers(app.load_config()) == ("codex", "kimi")
            assert app.load_config()["meter_width"] == 0 and bar.width == bar.auto_width
            assert not bar.cfg["smart_refresh"] and not bar.cfg["notify_recovery"]
            assert bar.canvas.itemcget(bar.row_items[2][0], "state") == "hidden"
            bar.show_display_settings(hidden=True)
            bar._settings_providers["zcode"].invoke()
            bar._settings_save_button.invoke()
            assert app.enabled_providers(app.load_config()) == app.DEFAULT_PROVIDERS
            bar.show_display_settings(hidden=True)
            bar._settings_providers["agy"].invoke()
            bar._settings_save_button.invoke()
            assert app.enabled_providers(app.load_config()) == app.PROVIDERS
            assert bar.canvas.itemcget(bar.row_items[3][0], "state") == "normal"
            assert app._network_route == ("auto", "")
            assert app.load_config()["network_mode"] == "auto"
            bar.root.after(300, open_accounts)

        def open_accounts():
            bar.show_account_settings()
            watch("accounts", bar._account_window)
            bar.root.after(400, check_account)
            bar.root.after(500, bar.render)
            bar.root.after(750, release.set)
            bar.root.after(900, bar.apply_theme)
            bar.root.after(1200, retry_account)
            bar.root.after(1900, check_result)
            bar.root.after(2300, close_accounts)

        def close_accounts():
            end_watch("accounts")
            bar._account_window.destroy()
            bar.root.after(1200, bar.root.quit)

        def check_account():
            read_agy.assert_not_called()
            read_agy.return_value = {"windows": [
                {"tag": "5h", "used_percent": 31, "reset_at": time.time()+3600},
                {"tag": "w", "used_percent": 52, "reset_at": time.time()+86400}]}
            agy_button, agy_methods = bar._account_buttons["agy"]
            assert agy_button.instate(["!disabled"])
            assert agy_methods.nametowidget(str(agy_methods["menu"])).index("end") == 1
            agy_button.invoke()
            assert agy_button.instate(["disabled"])
            button = bar._account_buttons["codex"][0]
            button.invoke()
            assert button.instate(["disabled"]) and bar._account_badges["codex"].get() == "进行中"
            assert bar._account_buttons["kimi"][0].instate(["!disabled"])
            bar.verify_account("codex")

        def retry_account():
            read_codex.assert_called_once_with()
            assert bar._account_badges["codex"].get() == "暂时不可用"
            bar._account_buttons["codex"][0].invoke()

        def check_result():
            read_agy.assert_called_once_with()
            assert bar._account_badges["agy"].get() == "已连接"
            assert "agy" not in app.load_usage_cache()
            assert read_codex.call_count == 2
            read_kimi.assert_not_called()
            read_glm.assert_not_called()
            assert bar._account_badges["codex"].get() == "已连接"
            assert "最近读取" in bar._account_status_vars["codex"].get()
            assert "上次异常" in bar._account_status_vars["codex"].get()
            assert bar._account_buttons["codex"][0].instate(["!disabled"])

        bar.root.report_callback_exception = fail
        try:
            bar.root.after(0, bar._native_tick)
            bar.root.after(100, open_settings)
            bar.root.mainloop()
            assert not errors, errors
            assert all(checked.values())
            expected = quota_palette(bar.bg, "custom", bar.cfg["custom_colors"])["providers"][0]
            assert bar.canvas.itemcget(bar.bars[0][0][1], "fill") == expected
            assert not bar._render_pending, "Deferred data did not resume after closing the dialogs"
            assert all(any(e[2] == handles[name] for e in events) for name in ("settings", "accounts")), \
                "Native window events were not observed for both dialogs"
            stable = []
            for name, (opened, closed) in holds.items():
                assert closed - opened >= 2200, (name, opened, closed)
                stable.extend(e for e in events if e[2] == handles[name] and opened < e[0] < closed)
            flickers = [e for e in stable if e[1] in (0x8002, 0x8003, 0x800b)]
            assert not flickers, flickers[:8]
            check_connection_menu(bar, u)
            check_key_dialog(bar, store)
            assert not errors, errors
            processes.Popen.assert_not_called()
            print(json.dumps({"visible_settings_operated": True, "visible_accounts_checked": True,
                              "network_modes_save_cancel_and_restore": True,
                              "keyboard_connection_menu_stable": True, "glm_explicit_destination": True,
                              "palette_preview_save_cancel_and_native_bar": True,
                              "provider_selection_and_refresh_options_persist": True,
                              "fourth_row_preview_same_width": True,
                              "official_cli_simulation_independent": True,
                              "width_slider_entry_save_cancel_and_auto": True,
                              "single_provider_busy_to_verified_in_open_dialog": True,
                              "key_failure_retry_and_reopen_during_verification": True,
                              "mode_buttons_and_save_work": True, "post_opening_show_hide_resize_events": len(flickers),
                              "native_window_events_observed": len(events),
                              "stable_hold_ms": {name: end - begin for name, (begin, end) in holds.items()},
                              "deferred_update_resumed": True, "delayed_taskbar_startup_recovers": True,
                              "screen_capture_used": False}))
        finally:
            u.UnhookWinEvent(hook)
            bar.quit()
            if foreground:
                u.SetForegroundWindow(foreground)


if __name__ == "__main__":
    main()
