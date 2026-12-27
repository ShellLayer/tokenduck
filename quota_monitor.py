"""Local monitoring policy and optional short-lived Windows notifications."""

import ctypes
from ctypes import wintypes as W


def poll_seconds(minutes, smart, remaining):
    base = minutes * 60
    if not smart or remaining is None or remaining <= 0:
        return base
    if remaining <= 20:
        return 60
    if remaining > 50:
        return max(300, base)
    return base


class _NotifyIconData(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("hWnd", W.HWND), ("uID", W.UINT),
                ("uFlags", W.UINT), ("uCallbackMessage", W.UINT), ("hIcon", W.HICON),
                ("szTip", W.WCHAR * 128), ("dwState", W.DWORD), ("dwStateMask", W.DWORD),
                ("szInfo", W.WCHAR * 256), ("uTimeout", W.UINT), ("szInfoTitle", W.WCHAR * 64),
                ("dwInfoFlags", W.DWORD), ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", W.HICON)]


def _shell_icon(action, data):
    notify = ctypes.WinDLL("shell32").Shell_NotifyIconW
    notify.argtypes = [W.DWORD, ctypes.POINTER(_NotifyIconData)]
    notify.restype = W.BOOL
    return notify(action, ctypes.byref(data))


class RecoveryNotice:
    """One temporary Shell notification. No focus changes, modal dialogs or persistent icon."""
    def __init__(self, root):
        self.root = root
        self.data = None
        self.timer = None

    def show(self, name):
        self.close()
        data = _NotifyIconData()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd, data.uID = self.root.winfo_id(), 1
        load_icon = ctypes.WinDLL("user32").LoadIconW
        load_icon.argtypes, load_icon.restype = [W.HINSTANCE, ctypes.c_void_p], W.HICON
        data.hIcon = load_icon(None, 32516)  # Shared system information icon.
        data.uFlags = 0x02 | 0x04 | 0x10 | 0x40  # ICON, TIP, INFO, REALTIME
        data.szTip = data.szInfoTitle = "TokenDuck"
        data.szInfo = name + " 订阅额度已恢复，可在任务栏查看。"
        data.dwInfoFlags = 0x01 | 0x10 | 0x80  # INFO, NOSOUND, RESPECT_QUIET_TIME
        if _shell_icon(0, data):
            self.data = data
            self.timer = self.root.after(12000, self.close)

    def close(self):
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.data is not None:
            _shell_icon(2, self.data)
            self.data = None
