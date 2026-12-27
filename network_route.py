"""Windows proxy selection and network-change detection for quota requests."""

import ctypes
from ctypes import wintypes as W
from fnmatch import fnmatchcase
from functools import lru_cache
import ipaddress
import re
import socket
import urllib.parse
import urllib.request

from quota_errors import TemporaryQuotaError


def proxy_address(value):
    """Accept an HTTP CONNECT proxy. Never store usernames, secrets or URL paths."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请填写代理地址和端口。")
    value = value.strip()
    if re.search(r"[\s\\@?#%]", value):
        raise ValueError("代理地址不能包含账号、密码或其他参数。")
    parsed = urllib.parse.urlsplit(value if "://" in value else "http://" + value)
    host = parsed.hostname or ""
    if parsed.scheme != "http" or not parsed.port or parsed.path not in ("", "/"):
        raise ValueError("请填写 HTTP 代理地址和端口。")
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host)}]"
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise ValueError("代理主机名无效。")
    return f"{host}:{parsed.port}"


class _UserProxy(ctypes.Structure):
    _fields_ = [("detect", W.BOOL), ("pac", W.LPVOID), ("proxy", W.LPVOID), ("bypass", W.LPVOID)]


class _Options(ctypes.Structure):
    _fields_ = [("flags", W.DWORD), ("detect", W.DWORD), ("url", W.LPCWSTR),
                ("reserved", W.LPVOID), ("reserved2", W.DWORD), ("login", W.BOOL)]


class _ProxyInfo(ctypes.Structure):
    _fields_ = [("access", W.DWORD), ("proxy", W.LPVOID), ("bypass", W.LPVOID)]


def _take(pointer):
    if not pointer:
        return ""
    try:
        return ctypes.wstring_at(pointer)
    finally:
        ctypes.windll.kernel32.GlobalFree(ctypes.c_void_p(pointer))


@lru_cache(maxsize=1)
def _winhttp():
    api = ctypes.WinDLL("winhttp", use_last_error=True)
    api.WinHttpGetIEProxyConfigForCurrentUser.argtypes = [ctypes.POINTER(_UserProxy)]
    api.WinHttpOpen.argtypes = [W.LPCWSTR, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD]
    api.WinHttpOpen.restype = W.HANDLE
    api.WinHttpCloseHandle.argtypes = [W.HANDLE]
    api.WinHttpGetProxyForUrl.argtypes = [W.HANDLE, W.LPCWSTR, ctypes.POINTER(_Options), ctypes.POINTER(_ProxyInfo)]
    api.WinHttpSetTimeouts.argtypes = [W.HANDLE, W.INT, W.INT, W.INT, W.INT]
    return api


def windows_proxy():
    if not hasattr(ctypes, "WinDLL"):
        return False, "", "", ""
    config = _UserProxy()
    if not _winhttp().WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(config)):
        raise TemporaryQuotaError("暂时无法读取 Windows 代理设置")
    return bool(config.detect), _take(config.pac), _take(config.proxy), _take(config.bypass)


def _resolve_script(url, pac):
    """Ask Windows to resolve PAC / WPAD, without automatic credential submission."""
    api = _winhttp()
    session = api.WinHttpOpen("TokenDuck", 1, None, None, 0)
    if not session:
        raise TemporaryQuotaError("Windows 代理服务暂时不可用")
    try:
        api.WinHttpSetTimeouts(session, 3000, 3000, 3000, 3000)
        options = _Options(2, 0, pac) if pac else _Options(1, 3, None)
        info = _ProxyInfo()
        if not api.WinHttpGetProxyForUrl(session, url, ctypes.byref(options), ctypes.byref(info)):
            if not pac and ctypes.get_last_error() == 12180:  # AUTODETECTION_FAILED
                return None
            raise TemporaryQuotaError("Windows 代理脚本暂时不可用")
        return _take(info.proxy), _take(info.bypass)
    finally:
        api.WinHttpCloseHandle(session)


def _select_proxy(host, servers, bypass):
    if any(fnmatchcase(host, pattern.lower()) for pattern in re.split(r"[;\s]+", bypass) if pattern):
        return ""
    entries = [entry for entry in re.split(r"[;\s]+", servers) if entry]
    for entry in entries:
        if "=" in entry:
            scheme, entry = entry.split("=", 1)
            if scheme.lower() != "https":
                continue
        if entry.upper() == "DIRECT":
            return ""
        try:
            return proxy_address(entry)
        except ValueError:
            raise TemporaryQuotaError("请检查 Windows 的 HTTPS 代理地址和端口。") from None
    return ""


class QuotaProxyHandler(urllib.request.ProxyHandler):
    """Override urllib's environment discovery and NO_PROXY for every HTTPS hop."""

    def __init__(self, mode, address):
        super().__init__({})
        self.mode = mode
        self.address = address

    def https_open(self, request):
        if self.mode == "direct":
            return
        if self.mode == "custom":
            try:
                server = proxy_address(self.address)
            except ValueError:
                raise RuntimeError("请在显示与刷新设置中重新填写代理地址。") from None
        else:
            detect, pac, servers, bypass = windows_proxy()
            if pac or detect:
                resolved = _resolve_script(request.full_url, pac)
                if resolved is not None:
                    servers, bypass = resolved
            server = _select_proxy(urllib.parse.urlsplit(request.full_url).hostname, servers, bypass)
        if server:
            request.set_proxy(server, "http")


def network_signature(route):
    """Local route selection only. UDP connect chooses an interface without sending packets."""
    addresses = []
    for family, destination in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((destination, 443))
                addresses.append(sock.getsockname()[0])
        except OSError:
            addresses.append(None)
    try:
        proxy = windows_proxy() if route[0] == "auto" else None
    except (TemporaryQuotaError, OSError, ctypes.ArgumentError):
        # An unavailable WinHTTP probe must not terminate the background poller.
        proxy = None
    return route, tuple(addresses), proxy
