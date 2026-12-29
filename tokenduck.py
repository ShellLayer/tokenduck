"""TokenDuck —— Windows 任务栏内嵌显示 Codex CLI 用量额度 + Kimi 用量额度 + ZCode 用量额度。

数据来源：
- codex：~/.codex/auth.json 的 ChatGPT 登录态（支持 CODEX_HOME）+ wham/usage 接口。
- kimi：kimi.com 网页登录态（优先从桌面端导入并建立独立会话，
  见 fetch_kimi_quota）+ 订阅页“额度”接口（5 小时/每周窗口 + 月总额度）。
  绑定账号保持固定；换号时使用右键菜单“账户与登录…”。
- zcode：ZCode 桌面端（bigmodel/GLM）~/.zcode/v2/credentials.json 的加密凭证
  （AES-256-GCM，密钥为本机推导）+ 官方 MCP 额度接口（月总额度）。
纯标准库实现（tkinter + ctypes + urllib），零第三方依赖。
本工具的凭证由 Windows 当前用户加密；新安装存放在 %APPDATA%/tokenduck/，
已有用户原地复用旧目录。卸载和数据清理见 docs/USAGE.md。
Antigravity：仅在启用时调用 Google 签名的 agy usage --json。
调试：python tokenduck.py --once 单次拉取已启用平台数据并打印。
"""

import base64
import copy
import ctypes
from contextlib import nullcontext
import faulthandler
import getpass
import glob
import hashlib
import http.client
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox, ttk
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from secure_store import CredentialStore, CredentialStoreError, protect_bytes, unprotect_bytes
import antigravity
from subscription_menu import (countdown_parts, format_percent, make_passive_window, native_menu_active,
                               reset_caption, subscription_menu_rows)
from native_taskbar import TaskbarCanvas, request_open_settings, taskbar_bounds, tray_left, windows_api
from taskbar_layout import TaskbarLayout
from taskbar_probe import TaskbarProbe
from network_route import QuotaProxyHandler, network_signature, proxy_address
from quota_monitor import RecoveryNotice, ResetWatch, poll_seconds
from quota_errors import (ISSUE_LABELS, QuotaAuthError, QuotaRateLimitError, TemporaryQuotaError,
                          issue_kind, quota_http_error, retry_after_seconds)
from quota_colors import (PalettePicker, SCHEMES, TINT_STRENGTH, blend as _blend,
                          contrast_text_color as _contrast_text_color, fill_text_color,
                          quota_palette as _quota_palette, valid_custom)

APP_VERSION = "0.11.0"
RESOURCE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else RESOURCE_DIR
# 敏感数据（登录令牌）统一放 %APPDATA%，避免桌面目录被 OneDrive 等网盘同步上云
def select_data_directory(appdata):
    """新安装使用 TokenDuck 目录；已有用户原地复用旧数据，不复制或解密凭证。"""
    current = os.path.join(appdata, "tokenduck")
    legacy = os.path.join(appdata, "codexbar")
    known_files = ("accounts.dat", "config.json", "kimi_web.json", "usage_cache.json")
    populated = lambda directory: any(os.path.isfile(os.path.join(directory, name))
                                      for name in known_files)
    return legacy if populated(legacy) and not populated(current) else current


DATA_DIR = select_data_directory(
    os.environ.get("APPDATA", os.path.expanduser("~/AppData/Roaming")))
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LEGACY_CONFIG_PATH = os.path.join(APP_DIR, "config.json")
CACHE_PATH = os.path.join(DATA_DIR, "usage_cache.json")
ACCOUNT_STORE = CredentialStore(os.path.join(DATA_DIR, "accounts.dat"))
AUTH_PATH = os.path.join(
    os.environ.get("CODEX_HOME", os.path.expanduser("~/.codex")), "auth.json")
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
CODEX_BILLING_URL = "https://chatgpt.com/#settings/Billing"
CODEX_BILLING_ACTION = "订阅到期：查看 ChatGPT 账单…"

DEFAULT_PROVIDERS = ("codex", "kimi", "zcode")
METER_STYLES = {"auto": "自动", "compact": "C 紧凑", "accent": "D 彩色", "tint": "E 填充"}
PROVIDERS = (*DEFAULT_PROVIDERS, "agy")


def enabled_providers(cfg):
    """Keep the display order and palette stable, including after an upgrade."""
    selected = cfg.get("enabled_providers")
    if not isinstance(selected, (list, tuple)):
        return DEFAULT_PROVIDERS
    return tuple(p for p in PROVIDERS if p in selected) or DEFAULT_PROVIDERS


DEFAULT_CONFIG = {
    "enabled_providers": list(DEFAULT_PROVIDERS),
    "smart_refresh": False,
    "notify_recovery": False,
    "network_mode": "auto",
    "proxy_address": "",
    "interval_minutes": 5,   # 自动刷新间隔
    "offset_x": 8,           # 与托盘图标区间的像素间距
    "meter_width": 0,       # 0 为自动，否则为额度区域的目标像素宽度
    "font_size": 9,          # 上限；按任务栏高度自动缩小
    "data_font_size": 8,     # 常驻额度文字大小，按任务栏高度自动缩小
    "quota_display": "remaining",  # remaining=剩余，used=已用；统一百分比和进度条口径
    "palette": "classic",
    "meter_style": "auto",
    "custom_colors": [],
    "text_color": "",        # 留空 = 跟随系统主题自动
    "background": "",        # 留空 = 透明背景；可填 "#202020" 等变为纯色卡片
    "chip": False,           # 默认无底纹；旧圆角色块可由配置显式启用
    "allow_browser_import": False,  # 仅在连接窗口中主动选择后启用浏览器导入
}

# 调试日志：TOKENDUCK_DEBUG=1 记录详情；未开启时也限频记录意外回调异常
DEBUG = bool(os.environ.get("TOKENDUCK_DEBUG") or os.environ.get("CODEXBAR_DEBUG"))
LOG_PATH = os.path.join(os.environ.get("TEMP", APP_DIR), "tokenduck_debug.log")
_last_forced_log = 0.0
_CRASH_STREAM = None


def _dbg(msg, force=False):
    global _last_forced_log
    if not DEBUG:
        if not force:
            return
        now = time.monotonic()
        if now - _last_forced_log < 60:
            return
        _last_forced_log = now
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (
                datetime.now().strftime("%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def migrate_data_files():
    """迁移配置与旧凭证；先加密并校验，再移除旧明文。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    for old in (os.path.join(DATA_DIR, "kimi_web.json"), os.path.join(APP_DIR, "kimi_web.json")):
        if os.path.isfile(old):
            with open(old, "r", encoding="utf-8-sig") as f:
                cred = json.load(f)
            user = cred.get("_user") or _jwt_user(cred.get("access_token", ""))
            ACCOUNT_STORE.migrate_json(old, "kimi_web", {"kimi_account_id": user} if user else {})
    if not os.path.exists(CONFIG_PATH) and os.path.isfile(LEGACY_CONFIG_PATH):
        with open(LEGACY_CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            legacy = json.load(f)
        if isinstance(legacy, dict):
            _migrate_config_key(legacy, LEGACY_CONFIG_PATH)
            save_config(legacy)
    elif os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                current = json.load(f)
        except (OSError, ValueError):
            current = None
        if isinstance(current, dict) and current.get("kimi_api_key"):
            _migrate_config_key(current, CONFIG_PATH)


def _migrate_config_key(config, source):
    key = config.get("kimi_api_key")
    if isinstance(key, str) and key.strip():
        existing = ACCOUNT_STORE.get("kimi_api_key")
        if existing and existing != key.strip():
            raise CredentialStoreError("新旧 Kimi key 不一致，未覆盖原配置")
        ACCOUNT_STORE.update({"kimi_api_key": key.strip()})
        if ACCOUNT_STORE.get("kimi_api_key") != key.strip():
            raise CredentialStoreError("key 加密校验失败，已保留原配置")
        clean = dict(config)
        clean.pop("kimi_api_key", None)
        temporary = source + ".tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
        os.replace(temporary, source)
    config.pop("kimi_api_key", None)


def _meter_width(value):
    return value if type(value) is int and 120 <= value <= 2048 else 0


def save_config(config):
    """公开设置不保存 key 或令牌。"""
    safe = {k: config.get(k, value) for k, value in DEFAULT_CONFIG.items()}
    safe["enabled_providers"] = list(enabled_providers(config))
    safe["meter_width"] = _meter_width(safe["meter_width"])
    if safe["proxy_address"]:
        try:
            safe["proxy_address"] = proxy_address(safe["proxy_address"])
        except ValueError:
            safe["proxy_address"] = ""
    os.makedirs(DATA_DIR, exist_ok=True)
    temporary = CONFIG_PATH + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(safe, f, ensure_ascii=False, indent=2)
    os.replace(temporary, CONFIG_PATH)

def select_startup_path(appdata):
    directory = os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    current = os.path.join(directory, "tokenduck.vbs")
    legacy = os.path.join(directory, "codexbar.vbs")
    # 原地更新已有自启，避免更名后重复启动；不删除其他程序的启动项。
    return legacy if os.path.isfile(legacy) and not os.path.isfile(current) else current


STARTUP_VBS = select_startup_path(os.environ.get("APPDATA", ""))


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
                if isinstance(raw, dict):
                    cfg.update(raw)
        except (OSError, ValueError, TypeError):
            _dbg("配置文件不可读，使用默认配置", force=True)
    else:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    for key, lo, hi in (("interval_minutes", 1, 1440),
                        ("offset_x", -1000, 10000), ("font_size", 6, 24),
                        ("data_font_size", 6, 14)):
        try:
            n = int(cfg[key])
            cfg[key] = n if lo <= n <= hi else DEFAULT_CONFIG[key]
        except (TypeError, ValueError, OverflowError):
            cfg[key] = DEFAULT_CONFIG[key]
    cfg["offset_x"] = max(0, cfg["offset_x"])
    cfg["meter_width"] = _meter_width(cfg.get("meter_width"))
    for key in ("background", "text_color"):
        value = cfg.get(key)
        if not isinstance(value, str) or (value and not re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
            cfg[key] = DEFAULT_CONFIG[key]
    cfg["enabled_providers"] = list(enabled_providers(cfg))
    for key in ("chip", "smart_refresh", "notify_recovery"):
        if not isinstance(cfg.get(key), bool):
            cfg[key] = DEFAULT_CONFIG[key]
    if cfg.get("quota_display") not in ("remaining", "used"):
        cfg["quota_display"] = DEFAULT_CONFIG["quota_display"]
    if not valid_custom(cfg.get("custom_colors")):
        cfg["custom_colors"] = []
    scheme = cfg.get("palette")
    if not isinstance(cfg.get("meter_style"), str) or cfg["meter_style"] not in METER_STYLES:
        cfg["meter_style"] = "auto"
    if not isinstance(scheme, str) or not (scheme in SCHEMES or scheme == "custom" and cfg["custom_colors"]):
        cfg["palette"] = "classic"
    cfg.pop("kimi_api_key", None)
    if not isinstance(cfg.get("allow_browser_import"), bool):
        cfg["allow_browser_import"] = False
    if cfg["network_mode"] not in ("auto", "direct", "custom"):
        cfg["network_mode"] = "auto"
    try:
        cfg["proxy_address"] = proxy_address(cfg["proxy_address"])
    except ValueError:
        cfg["proxy_address"] = ""
    return cfg


_QUOTA_HOSTS = {"chatgpt.com", "www.kimi.com", "auth.kimi.com", "api.kimi.com",
                "zcode.z.ai", "open.bigmodel.cn", "api.z.ai"}
_network_route = ("auto", "")


def _configure_network(cfg):
    global _network_route
    mode = cfg.get("network_mode", "auto")
    _network_route = (mode, cfg.get("proxy_address", "") if mode == "custom" else "")


class _SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (after.scheme != "https" or after.netloc.casefold() != before.netloc.casefold()):
            raise urllib.error.HTTPError(req.full_url, code, "已阻止跨站或不安全的重定向", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urlopen(request, timeout=15):
    url = request.full_url if isinstance(request, urllib.request.Request) else request
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in _QUOTA_HOSTS or
            parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)):
        raise RuntimeError("已阻止向非官方或不安全的地址发送凭证")
    try:
        # A CONNECT tunnel mutates Request.host. Every retry needs the original destination.
        handler = QuotaProxyHandler(*_network_route)
        opener = urllib.request.build_opener(handler, _SameOriginRedirect())
        return opener.open(copy.copy(request), timeout=timeout)
    except urllib.error.HTTPError as e:
        e.close()
        raise


def _read_quota_json(request, timeout, *, retry=True):
    """Allow a single brief retry of a read-only GET within its original time budget."""
    deadline = time.monotonic() + timeout
    try:
        with _urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (OSError, http.client.IncompleteRead) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            transient = exc.code in (408, 502, 503, 504) and not (exc.headers and "Retry-After" in exc.headers)
        else:
            transient = isinstance(getattr(exc, "reason", exc),
                                   (TimeoutError, ConnectionResetError, ConnectionAbortedError, http.client.IncompleteRead))
        if not retry or request.get_method() != "GET" or not transient or deadline - time.monotonic() <= 0.5:
            raise
        time.sleep(0.25)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise
    with _urlopen(request, timeout=remaining) as response:
        return json.load(response)


def _rr_points(x1, y1, x2, y2, r):
    """圆角矩形多边形顶点（配合 canvas smooth 使用）。"""
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1, x1 + r, y1]


def _system_uses_light_theme():
    """读取系统任务栏深浅设置；读取失败时返回 None。"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "SystemUsesLightTheme")[0])
    except Exception:
        return None


def _theme_palette(bg, fg):
    return bg, fg, _blend(fg, bg, 0.35), _blend(bg, fg, 0.14)


def detect_theme_colors(exclude_rect=None):
    """采样任务栏实际像素，返回 (背景色, 文字色, 弱化色, 进度条底色)。

    exclude_rect 用于排除额度区域自身，避免把上次渲染结果当成任务栏颜色。
    明确偏深/偏浅的采样支持自定义任务栏；中间亮度以系统主题稳定文字色。
    """
    colors = []
    dc = None
    try:
        user32, gdi32, _ = windows_api()
        host = taskbar_bounds(user32)
        if host:
            shell, rect = host
            y = (rect.top + rect.bottom) // 2
            edge = tray_left(user32, shell, rect) or rect.right
            x1 = edge - 200
            if (exclude_rect and exclude_rect[1] <= y < exclude_rect[3]
                    and exclude_rect[0] < x1 < exclude_rect[2] + 250):
                x1 = exclude_rect[0] - 4
            x0 = max(rect.left + 20, x1 - 250)
            dc = user32.GetDC(0)
            x = x0
            while x < x1:
                excluded = (exclude_rect is not None and
                            exclude_rect[0] <= x < exclude_rect[2] and
                            exclude_rect[1] <= y < exclude_rect[3])
                if not excluded:
                    c = gdi32.GetPixel(dc, x, y)
                    if c != -1:
                        colors.append((c & 0xFF, (c >> 8) & 0xFF,
                                       (c >> 16) & 0xFF))
                x += 8
    except Exception:
        colors = []
    finally:
        if dc:
            try:
                user32.ReleaseDC(0, dc)
            except Exception:
                pass
    light = _system_uses_light_theme()
    if colors:
        rs = sorted(c[0] for c in colors)
        gs = sorted(c[1] for c in colors)
        bs = sorted(c[2] for c in colors)
        mid = len(colors) // 2
        bg = "#%02x%02x%02x" % (rs[mid], gs[mid], bs[mid])
        lum = 0.299 * rs[mid] + 0.587 * gs[mid] + 0.114 * bs[mid]
        if lum <= 80:
            light = False
        elif lum >= 180:
            light = True
        elif light is None:
            light = lum >= 128
    else:
        if light is None:
            light = False
        bg = "#f2f2f2" if light else "#1c1c1c"
    fg = "#1b1b1b" if light else "#ffffff"
    return _theme_palette(bg, fg)


def _read_codex_login():
    """Give the official client one short interval to finish updating its file."""
    for attempt in range(2):
        try:
            with open(AUTH_PATH, encoding="utf-8-sig") as file:
                auth = json.load(file)
        except FileNotFoundError:
            failure = QuotaAuthError("未找到 Codex 登录记录，请在官方客户端确认登录")
        except (OSError, ValueError):
            failure = TemporaryQuotaError("Codex 登录记录暂时无法读取，请稍后验证")
        else:
            tokens = auth.get("tokens") if isinstance(auth, dict) else None
            if isinstance(tokens, dict) and all(
                    isinstance(tokens.get(key), str) and tokens[key].strip()
                    for key in ("access_token", "account_id")):
                return tokens
            failure = QuotaAuthError("请在 Codex 官方客户端登录 ChatGPT，再点“验证连接”")
        if attempt == 0:
            time.sleep(0.15)
    raise failure


def _codex_login_identity(tokens):
    claims = _jwt_claims(tokens["access_token"])
    account = claims.get("https://api.openai.com/auth")
    user = account.get("chatgpt_user_id") if isinstance(account, dict) else None
    return tokens["account_id"], user or claims.get("sub")


def _source_id(*parts):
    """An in-process comparison only. Never write this digest to a public cache."""
    if not all(isinstance(part, str) and part.strip() for part in parts):
        return None
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode("ascii")).digest()


class _Reading(dict):
    """Carry the actual request source separately from all serializable response fields."""
    def __init__(self, data, owner):
        super().__init__(data)
        self.owner = owner


def _codex_owner(tokens):
    workspace, user = _codex_login_identity(tokens)
    account = _jwt_claims(tokens["access_token"]).get("https://api.openai.com/auth")
    if isinstance(account, dict) and account.get("chatgpt_account_id") not in (None, workspace):
        return None
    return _source_id("codex", workspace, user)


class _CodexAccountChanged(TemporaryQuotaError):
    """The quota reply belongs to the previous login."""


def _same_codex_login(tokens):
    latest = _read_codex_login()
    if _codex_login_identity(latest) != _codex_login_identity(tokens):
        raise _CodexAccountChanged("Codex 官方登录已切换，请刷新当前账号的额度")
    return latest


def fetch_usage(timeout=15):
    """Read official login snapshots without modifying or refreshing the official session."""
    deadline = time.monotonic() + timeout
    tokens = _read_codex_login()
    rejected = "额度服务未接受当前 Codex 登录（HTTP 401），请在官方客户端确认登录后再验证"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TemporaryQuotaError("Codex 额度请求超时，请稍后刷新")
        req = urllib.request.Request(USAGE_URL, headers={
            "Authorization": "Bearer " + tokens["access_token"], "ChatGPT-Account-Id": tokens["account_id"],
            "User-Agent": "tokenduck", "Accept": "application/json",
        })
        try:
            data = _read_quota_json(req, remaining, retry=attempt == 0)
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or attempt:
                raise quota_http_error("Codex", exc.code, rejected, exc.headers) from None
            latest = _same_codex_login(tokens)
            if latest["access_token"] == tokens["access_token"]:
                raise QuotaAuthError(rejected) from None
            tokens = latest
            continue
        except (OSError, http.client.HTTPException):
            raise TemporaryQuotaError("Codex 额度服务连接中断，请稍后刷新") from None
        except ValueError:
            raise RuntimeError("Codex 额度响应无法解析，请稍后刷新") from None
        if not isinstance(data, dict):
            raise RuntimeError("Codex 额度响应格式异常，请稍后刷新")
        latest = _same_codex_login(tokens)
        data["subscription_until"] = _codex_subscription_until(latest, data.get("plan_type"))
        return _Reading(data, _codex_owner(latest))


# ---------- kimi：网页登录态 + 订阅额度（5h/每周窗口 + 月总额度） ----------

KIMI_WEB_CRED_PATH = os.path.join(DATA_DIR, "kimi_web.json")
# 网页版“订阅-额度”页的数据接口（connect-RPC，JSON over POST）。
# 鉴权用 kimi.com 网页登录态（浏览器 localStorage 的 access_token / refresh_token）；
# kimi CLI 的 OAuth token 与此网关不兼容（签名算法不同，401），不能混用。
_KIMI_MEMBERSHIP = "https://www.kimi.com/apiv2/kimi.gateway.membership.v2.MembershipService/"
KIMI_QUOTA_URL = _KIMI_MEMBERSHIP + "GetSubscriptionStats"
KIMI_SUBSCRIPTION_URL = _KIMI_MEMBERSHIP + "GetSubscription"
# 以下 RPC 都在 auth.kimi.com（网页版 AuthService；字段用蛇形命名也能解析）
KIMI_WEB_REFRESH_URL = ("https://auth.kimi.com/api/account.gateway.v1"
                        ".AuthService/RefreshToken")
KIMI_QR_CREATE_URL = ("https://auth.kimi.com/api/account.gateway.v1"
                      ".AuthService/CreateLoginQRCode")
KIMI_QR_SCAN_URL = ("https://auth.kimi.com/api/account.gateway.v1"
                    ".AuthService/ScanLoginQRCode")
KIMI_QR_CONFIRM_URL = ("https://auth.kimi.com/api/account.gateway.v1"
                       ".AuthService/ConfirmLoginQRCode")
KIMI_QR_STATUS_URL = ("https://auth.kimi.com/api/account.gateway.v1"
                      ".AuthService/GetLoginQRCodeStatus")


def _connect_post(url, obj, token=None, timeout=15):
    """connect-RPC 一元调用（JSON）。HTTP/网络错误原样抛出。"""
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
        "Accept": "application/json",
        "User-Agent": "tokenduck",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=json.dumps(obj).encode(),
                                 headers=headers)
    with _urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _read_kimi_web_cred():
    """只读本工具的加密会话；解密失败须报错，不能悄悄覆盖原凭证。"""
    cred = ACCOUNT_STORE.get("kimi_web")
    if isinstance(cred, dict) and isinstance(cred.get("access_token"), str) and cred["access_token"]:
        return cred
    return None


def _save_kimi_web_cred(cred):
    user = cred.get("_user") or _jwt_user(cred.get("access_token", ""))
    changes = {"kimi_web": cred}
    changes["kimi_auth_mode"] = "web"
    if user:
        changes["kimi_account_id"] = user
    ACCOUNT_STORE.update(changes)


def _jwt_claims(tok):
    """不解签名地取 JWT 的 claims dict；取不到返回 {}。"""
    try:
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        c = json.loads(base64.urlsafe_b64decode(p))
        return c if isinstance(c, dict) else {}
    except Exception:
        return {}


def _jwt_exp(tok):
    """不解签名地取 JWT 的 exp；取不到返回 0（视为过期）。"""
    try:
        return float(_jwt_claims(tok).get("exp", 0))
    except Exception:
        return 0.0


def _codex_subscription_until(tokens, plan_type):
    """Read an account/user/plan-matched subscription snapshot, never JWT exp."""
    namespace = "https://api.openai.com/auth"
    account = tokens.get("account_id")
    access = _jwt_claims(tokens.get("access_token", "")).get(namespace)
    if not isinstance(account, str) or not isinstance(access, dict) or access.get("chatgpt_account_id") != account:
        return None
    previous = None
    for name in ("id_token", "access_token"):
        claims = _jwt_claims(tokens.get(name, "")).get(namespace)
        if not isinstance(claims, dict) or claims.get("chatgpt_account_id") != account:
            continue
        if access.get("chatgpt_user_id") and claims.get("chatgpt_user_id") != access["chatgpt_user_id"]:
            continue
        if not plan_type or claims.get("chatgpt_plan_type") != plan_type:
            continue
        until = _timestamp(claims.get("chatgpt_subscription_active_until"))
        if until is not None and 0 < until < 253402214400:
            if until > time.time():
                return until
            previous = previous or until
    return previous


def _jwt_user(tok):
    """取 JWT 里的账号身份（abstract_user_id 优先），取不到返回 None。"""
    c = _jwt_claims(tok)
    return c.get("abstract_user_id") or c.get("sub") or c.get("user_id")


# 本机可能存有 kimi.com 登录态的 localStorage leveldb 位置（只读扫描）
_BROWSER_LS_BASES = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""),
                 r"Google\Chrome\User Data"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""),
                 r"Microsoft\Edge\User Data"),
]
_KIMI_DESKTOP_LS = os.path.join(os.environ.get("APPDATA", ""),
                                r"kimi-desktop\Local Storage\leveldb")
_KIMI_DESKTOP_DIR = os.path.join(os.environ.get("APPDATA", ""), "kimi-desktop")
_LS_KEY_RE = re.compile(
    rb"_https://(?:www\.|auth\.)?kimi\.(?:com|ai)\x00\x01(access_token|refresh_token)")
_JWT_RE = re.compile(rb"eyJ[A-Za-z0-9_.\-]+")


def _scan_leveldb_tokens(path):
    """分块扫描一个 LevelDB 文件，返回按写入位置倒序排列的令牌记录。"""
    recs = {}
    carry = b""
    offset = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            offset += len(chunk)
            data = carry + chunk
            base = offset - len(data)
            for m in _LS_KEY_RE.finditer(data):
                j = _JWT_RE.search(data, m.end(), m.end() + 800)  # 值紧跟键名
                if j:
                    recs[(base + m.start(), m.group(1))] = j.group()
            carry = data[-65536:]
    return [(pos, kind, tok) for (pos, kind), tok in sorted(
        recs.items(), key=lambda item: item[0][0], reverse=True)]


def import_kimi_web_from_desktop(expected_user=None):
    """只读桌面端的结构化登录；不导入、续期其 refresh_token。"""
    share = os.path.join(_KIMI_DESKTOP_DIR, "daimon-share")
    try:
        with open(os.path.join(_KIMI_DESKTOP_DIR, "daimon-storage.json"), encoding="utf-8-sig") as f:
            target = json.load(f).get("shareDir")
        if isinstance(target, str) and os.path.isabs(target):
            share = target
    except (OSError, ValueError, AttributeError):
        pass
    path = os.path.join(share, "daimon", "config.json")
    try:
        if os.path.getsize(path) > 8 * 1024 * 1024:
            return None
        with open(path, encoding="utf-8-sig") as f:
            web = (json.load(f).get("credentials") or {}).get("kimiWeb") or {}
        access = web.get("accessToken")
        user = _jwt_user(access) if isinstance(access, str) else None
        if (not user or _jwt_exp(access) <= time.time() + 60 or
                expected_user and user != expected_user):
            return None
        return {"_来源": "本机 Kimi 桌面端（只读）", "_user": user,
                "access_token": access, "refresh_token": ""}
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def import_kimi_web_from_browser(expected_user=None):
    """从本机浏览器 / kimi 桌面端的 localStorage 里提取 kimi.com 登录令牌
    （只读原文件，不复制浏览器数据库，不导入浏览器的续期令牌）。
    仅在用户主动启用浏览器导入后使用。"""
    def newest_valid(seq, margin):
        seen = set()
        for t in seq:
            if t not in seen:
                seen.add(t)
                user = _jwt_user(t)
                if (user and (not expected_user or user == expected_user) and
                        _jwt_exp(t) > time.time() + margin):
                    return t
        return None

    entries = []
    for lv in _iter_leveldb_dirs():
        for path in glob.glob(os.path.join(lv, "*.log")) + \
                   glob.glob(os.path.join(lv, "*.ldb")):
            try:
                entries.append((os.path.getmtime(path), path))
            except OSError:
                pass

    for _, path in sorted(entries, reverse=True):
        try:
            records = _scan_leveldb_tokens(path)
        except OSError:
            continue
        access = newest_valid([tok.decode("ascii") for _, kind, tok in records
                               if kind == b"access_token"], 60)
        if access:
            return {"_来源": "本机浏览器（只读）", "_user": _jwt_user(access),
                    "access_token": access, "refresh_token": ""}
    return None


def _iter_leveldb_dirs():
    for base in _BROWSER_LS_BASES:
        for prof in glob.glob(os.path.join(base, "*")):
            lv = os.path.join(prof, "Local Storage", "leveldb")
            if os.path.isdir(lv):
                yield lv
    if os.path.isdir(_KIMI_DESKTOP_LS):
        yield _KIMI_DESKTOP_LS


class KimiAuthError(QuotaAuthError):
    """Kimi 登录缺失、身份不符或凭证被明确拒绝。"""


def _kimi_own_session(cred):
    return bool(cred and str(cred.get("_来源", "")).startswith("独立会话"))


def _kimi_web_refresh(cred, timeout=15):
    """access_token 过期后用 refresh_token 换新并写回（令牌会轮换）。
    失败抛 RuntimeError。"""
    rt = cred.get("refresh_token")
    if not rt:
        raise KimiAuthError("Kimi 会话无法续期，请在官方客户端登录并在账户页重新连接。")
    try:
        data = _connect_post(KIMI_WEB_REFRESH_URL, {"refresh_token": rt},
                             timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise KimiAuthError("Kimi 续期凭证已被拒绝，请在账户页重新连接。") from e
        if e.code in (400, 403):
            raise RuntimeError("Kimi 续期请求被拒绝（HTTP %s），已保留会话。如持续失败，请在账户页点“连接 / 切换”。" % e.code) from e
        raise quota_http_error("Kimi 续期", e.code, "请在账户页重新连接 Kimi。", e.headers) from e
    except (OSError, http.client.IncompleteRead) as e:
        raise TemporaryQuotaError("Kimi 续期服务暂时无法连接，已保留会话。") from e
    except ValueError as e:
        raise RuntimeError("Kimi 续期响应格式异常，已保留会话。") from e
    at = (data.get("accessToken") or data.get("access_token")) if isinstance(data, dict) else None
    if not isinstance(at, str) or not at:
        raise RuntimeError("Kimi 续期响应格式异常，已保留会话。")
    old_user = cred.get("_user") or _jwt_user(cred.get("access_token", ""))
    if (_jwt_exp(at) <= time.time() or not _jwt_user(at) or
            old_user and _jwt_user(at) != old_user):
        raise RuntimeError("kimi 续期返回的账号或有效期不符，未覆盖已绑定账号")
    new = dict(cred)
    new["access_token"] = at
    new_rt = data.get("refreshToken") or data.get("refresh_token")
    if new_rt:
        new["refresh_token"] = new_rt
    try:
        _save_kimi_web_cred(new)
    except Exception as e:
        raise RuntimeError("kimi 网页令牌写回失败：%s" % e)
    return new


def _kimi_web_bootstrap(access_token, timeout=15):
    """借一份新鲜的网页 access_token，走扫码登录 RPC 为 tokenduck 建立一个
    **独立会话**（自己的 refresh_token 链，续期不会影响浏览器/桌面端的登录态）。
    成功返回新凭证 dict，任何一步失败都返回 None（调用方回退到直接借用）。"""
    try:
        code = (_connect_post(KIMI_QR_CREATE_URL, {}, timeout=timeout)
                or {}).get("code")
        if not code:
            return None
        _connect_post(KIMI_QR_SCAN_URL, {"code": code},
                      token=access_token, timeout=timeout)
        _connect_post(KIMI_QR_CONFIRM_URL, {"code": code},
                      token=access_token, timeout=timeout)
        st = _connect_post(KIMI_QR_STATUS_URL, {"code": code},
                           timeout=timeout) or {}
        at = st.get("accessToken") or st.get("access_token")
        if not at:
            return None
        return {"_来源": "独立会话（自动绑定）",
                "access_token": at,
                "refresh_token": st.get("refreshToken")
                                 or st.get("refresh_token") or ""}
    except Exception:
        return None


def _num(x):
    if isinstance(x, bool):
        return None
    try:
        n = float(x)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _timestamp(value):
    """解析接口的 ISO 时间或秒/毫秒时间戳；缺失和非法值保持未知。"""
    if value is None or isinstance(value, bool):
        return None
    n = _num(value)
    if n is not None:
        return n / 1000.0 if n > 1e12 else n
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _kimi_level(tok):
    """从会话 JWT 的 membership 类 claim 取会员等级字符串；取不到返回 None。
    claim 可能是字符串（LEVEL_XXX）或 dict（{"level": 25}，数值档）。"""
    c = _jwt_claims(tok)
    for k in ("code_membership", "membership"):
        v = c.get(k)
        if isinstance(v, str) and v:
            return v.replace("LEVEL_", "")
        if isinstance(v, dict):
            n = v.get("level")
            if isinstance(n, (int, float)):
                return {25: "INTERMEDIATE"}.get(int(n), "Lv.%d" % n)
    return None


def fetch_kimi_quota(timeout=15):
    """优先用本地加密保存的 API key，
    否则用网页登录态。两条路径都隔离错误。"""
    key = (ACCOUNT_STORE.get("kimi_api_key") or "").strip()
    mode = ACCOUNT_STORE.get("kimi_auth_mode")
    if key and mode != "web":
        return _fetch_kimi_by_api_key(key, timeout)
    if mode == "key" and not key:
        raise RuntimeError("已选择 Kimi Code key，请在账户与登录中设置有效 key")
    return _fetch_kimi_by_web(timeout)


def _fetch_kimi_by_api_key(key, timeout=15):
    """读取 coding/v1/usages，兼容计数版和新版 usages 比例格式。"""
    req = urllib.request.Request(
        "https://api.kimi.com/coding/v1/usages",
        headers={"Authorization": "Bearer " + key,
                 "Accept": "application/json", "User-Agent": "tokenduck"})
    try:
        data = _read_quota_json(req, timeout)
    except urllib.error.HTTPError as e:
        raise quota_http_error("Kimi Code", e.code, "Kimi Code key 被拒绝，请在账户页检查套餐 key。", e.headers) from e
    except (OSError, http.client.IncompleteRead) as e:
        raise TemporaryQuotaError("Kimi Code 额度暂时无法连接，请稍后重试。") from e
    except ValueError as e:
        raise RuntimeError("Kimi Code 额度响应格式异常。") from e

    return _Reading(_parse_kimi_api_quota(data), _source_id("kimi-key", key))


def _parse_kimi_api_quota(data):
    if not isinstance(data, dict):
        raise RuntimeError("kimi API key 额度响应格式异常")
    # 兼容网关包裹的响应；不把错误响应或未知结构当成零用量。
    if isinstance(data.get("data"), dict):
        data = data["data"]
    if isinstance(data.get("quota"), dict):
        data = data["quota"]
    usages = data.get("usages") or {}
    if not isinstance(usages, dict):
        usages = {}

    def ratio_entry(*keys):
        entry = next((usages[k] for k in keys if isinstance(usages.get(k), dict)), {})
        ratio = _num(entry.get("used_ratio", entry.get("usedRatio")))
        reset = _timestamp(entry.get("reset_time") or entry.get("resetTime") or entry.get("resetAt")
                           or entry.get("reset_at"))
        return ratio, reset

    wins = {}
    for keys, tag, secs in ((("limit_5h", "limit5h"), "5h", 18000),
                             (("limit_7d", "limit7d"), "w", 604800)):
        ratio, reset = ratio_entry(*keys)
        if ratio is not None:
            wins[tag] = {"tag": tag, "used_percent": ratio * 100,
                         "reset_at": reset, "secs": secs}

    def counter_window(detail, tag, secs):
        if not isinstance(detail, dict):
            return None
        total = _num(detail.get("limit"))
        used, left = _num(detail.get("used")), _num(detail.get("remaining"))
        if total is None or total <= 0:
            return None
        if used is None and left is not None:
            used = total - left
        if used is None:
            return None
        return {"tag": tag, "used_percent": used / total * 100,
                "reset_at": _timestamp(detail.get("resetTime") or detail.get("reset_time") or
                                        detail.get("resetAt") or detail.get("reset_at")),
                "secs": secs, "amount": total,
                "amount_left": left if left is not None else total - used}

    now = time.time()

    def merge_counter(win):
        if not win:
            return
        tag = win["tag"]
        if tag in wins:
            # Counts can correct a zeroed ratio, but must not replace a known current
            # period with a different window. Allow two seconds of timestamp precision loss.
            previous = wins[tag]["reset_at"]
            incoming = win["reset_at"]
            if previous and not incoming:
                return
            if incoming and incoming <= now and (not previous or previous > now):
                return
            if previous and incoming and abs(previous - incoming) > 2 and not previous <= now < incoming:
                return
        wins[tag] = win

    for lim in data.get("limits") or []:
        if not isinstance(lim, dict):
            continue
        window = lim.get("window") or {}
        if not isinstance(window, dict):
            continue
        dur = _num(window.get("duration"))
        unit = str(window.get("timeUnit") or "HOUR").upper()
        factors = (("MINUTE", 60), ("HOUR", 3600), ("DAY", 86400),
                   ("WEEK", 604800), ("SECOND", 1))
        factor = next((n for name, n in factors if name in unit), None)
        if dur is None or dur <= 0 or factor is None:
            continue
        secs = dur * factor
        tag = _duration_tag(secs)
        if not tag:
            continue
        merge_counter(counter_window(lim.get("detail") or window, tag, secs))

    monthly, month_reset = ratio_entry("limit_month_total", "limitMonthTotal", "month_total", "monthTotal")
    code_monthly, code_reset = ratio_entry("limit_month_code", "limitMonthCode", "month_code", "monthCode")
    if month_reset and code_reset and abs(month_reset - code_reset) > 2:
        code_monthly = None  # A different cycle cannot explain the current monthly total.
    # usage 是旧套餐的周额度；即使 limits 已有短窗口，也必须单独读取。
    if monthly is None or "w" in wins:
        merge_counter(counter_window(data.get("usage"), "w", 604800))
    if not wins and monthly is None:
        raise RuntimeError("kimi API key 未返回额度数据")
    return {"windows": sorted(wins.values(), key=lambda w: w["secs"]),
            "level": None, "used_ratio": monthly,
            "amount": None, "amount_left": None,
            "code_used_ratio": code_monthly, "reset_at": month_reset,
            "source": "API key"}


def _discard_kimi_web_cred():
    # 保留绑定的账号身份，防止下次失败恢复时导入另一个账号。
    ACCOUNT_STORE.update(remove=("kimi_web",))


def _bind_kimi_web(timeout=15, expected_user=None, *, replace_account=False,
                   persist=True, allow_browser=None):
    """优先只读桌面端，以新鲜访问令牌建立工具自己的续期链。"""
    if not replace_account:
        expected_user = expected_user or ACCOUNT_STORE.get("kimi_account_id")
    imported = import_kimi_web_from_desktop(expected_user)
    if allow_browser is None:
        allow_browser = load_config().get("allow_browser_import", False)
    if not imported and allow_browser:
        imported = import_kimi_web_from_browser(expected_user)
    if not imported or not imported.get("access_token"):
        message = ("未找到已绑定账号的有效登录；请在 Kimi 桌面端登录原账号，"
                   "或在账户页点击“连接 / 切换”" if expected_user else
                   "请在 Kimi 桌面端登录后点击“连接 / 切换”，也可主动勾选浏览器连接")
        raise KimiAuthError(message)
    cred = _kimi_web_bootstrap(imported["access_token"], timeout) or imported
    user = _jwt_user(cred["access_token"])
    source_user = imported.get("_user") or _jwt_user(imported["access_token"])
    if not user or user != source_user or expected_user and user != expected_user:
        raise KimiAuthError("Kimi 登录账号不一致，未保存或切换账号")
    # 若独立会话创建失败，只借用访问令牌；绝不消费桌面端/浏览器的续期令牌。
    if not _kimi_own_session(cred):
        cred = dict(cred, refresh_token="")
    cred["_user"] = user
    if persist:
        _save_kimi_web_cred(cred)
    return cred


def _kimi_billing_reset(response, now):
    """Match the subscription page's active monthly plan rule."""
    if not isinstance(response, dict) or not isinstance(response.get("subscription"), dict):
        raise ValueError("Missing subscription")
    subscription = response["subscription"]
    goods = subscription.get("goods")
    if not isinstance(goods, dict):
        raise ValueError("Missing subscription goods")
    cycle = goods.get("billingCycle") or goods.get("billing_cycle")
    if not isinstance(cycle, dict):
        return None
    if (subscription.get("status") != "SUBSCRIPTION_STATUS_ACTIVE" or
            cycle.get("timeUnit", cycle.get("time_unit")) != "TIME_UNIT_MONTH"):
        return None
    # Kimi's membership enum uses FREE=10. Higher tiers follow the monthly billing boundary.
    level = goods.get("membershipLevel", goods.get("membership_level"))
    if isinstance(level, str):
        eligible = level.removeprefix("LEVEL_") in (
            "FREE_FRESHMAN", "TRIAL", "BASIC", "INTERMEDIATE", "ADVANCED", "STANDARD", "PLUS", "PREMIUM", "ELITE")
    else:
        eligible = isinstance(level, int) and level > 10
    if not eligible:
        return None
    billing = _timestamp(subscription.get("nextBillingTime") or subscription.get("next_billing_time"))
    if billing is None or billing <= now or billing > 253402300799:
        raise ValueError("No upcoming billing date")
    return billing


class _KimiBillingCache:
    """Single in-memory entry. The provider lock serializes reads and account changes."""
    def __init__(self):
        self.key = None
        self.billing = None
        self.check_after = 0

    def reset(self, cred, balance, quota, timeout):
        expiry = quota["reset_at"]
        user = cred.get("_user") or _jwt_user(cred["access_token"])
        if not user:
            return expiry
        key = (user, balance.get("id"), expiry, quota.get("level"))
        now = time.time()
        if self.key != key or (self.billing is not None and self.billing <= now):
            self.key, self.billing, self.check_after = key, None, 0
        if time.monotonic() < self.check_after or timeout <= 0:
            return self.billing or expiry
        try:
            response = _connect_post(KIMI_SUBSCRIPTION_URL, {}, cred["access_token"], min(3, timeout))
            self.billing = _kimi_billing_reset(response, time.time())
        except (OSError, http.client.HTTPException, RuntimeError, ValueError, OverflowError, RecursionError) as exc:
            # An optional lookup cannot invalidate a successful quota read or trigger login recovery.
            delay = retry_after_seconds(exc.headers) if isinstance(exc, urllib.error.HTTPError) else 0
            self.check_after = time.monotonic() + max(300, delay)
        else:
            self.check_after = time.monotonic() + 3600
        return self.billing if self.billing is not None and self.billing > time.time() else expiry


_kimi_billing_cache = _KimiBillingCache()


def _read_kimi_web_quota(cred, timeout):
    deadline = time.monotonic() + timeout
    try:
        data = _connect_post(KIMI_QUOTA_URL, {}, cred["access_token"], timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise KimiAuthError("Kimi 额度访问凭证被拒绝（401），请在账户页验证连接。") from exc
        raise quota_http_error("Kimi 额度", exc.code, "请在账户页验证 Kimi 登录。", exc.headers) from exc
    except (OSError, http.client.IncompleteRead) as exc:
        raise TemporaryQuotaError("Kimi 额度服务暂时无法连接，请稍后重试。") from exc
    except ValueError as exc:
        raise RuntimeError("Kimi 额度响应格式异常。") from exc
    quota = _parse_kimi_web_quota(data, cred["access_token"])
    if quota["used_ratio"] is not None:
        balance = data.get("subscriptionBalance") or data.get("subscription_balance")
        quota["reset_at"] = _kimi_billing_cache.reset(cred, balance, quota, deadline - time.monotonic())
    return _Reading(quota, _source_id("kimi-web", _jwt_user(cred["access_token"])))


def _fetch_kimi_by_web(timeout=15):
    """请求订阅页“额度”接口：kimi 5h/每周用量窗口 + 会员月总额度。

    凭证策略（互不影响他人登录态为前提）：
    - 加密保存的独立会话自动续期，不修改其他客户端的续期链；
    - 账号保持绑定，失败恢复只接受同一账号；用户可主动重新绑定；
    - 只读桌面端为首选，浏览器导入需主动开启。
    返回规整 dict：{windows, level, used_ratio(0~1), amount, amount_left,
    code_used_ratio, reset_at}。失败抛 RuntimeError。"""
    cred = _read_kimi_web_cred()
    now = time.time()
    expected_user = (cred or {}).get("_user") or _jwt_user((cred or {}).get("access_token", ""))
    expected_user = expected_user or ACCOUNT_STORE.get("kimi_account_id")
    renewed = False
    if cred is not None and _jwt_exp(cred["access_token"]) < now + 60:
        if _kimi_own_session(cred) and cred.get("refresh_token"):
            try:
                cred = _kimi_web_refresh(cred, timeout)
                renewed = True
            except KimiAuthError:
                # 仅在服务端明确拒绝凭证时重绑；断网/超时不能清除有效会话。
                _discard_kimi_web_cred()
                cred = None
        else:
            cred = None                         # 借来的令牌不刷新，重新导入
    if cred is None:
        cred = _bind_kimi_web(timeout, expected_user)
    for attempt in range(2):
        try:
            return _read_kimi_web_quota(cred, timeout)
        except KimiAuthError as exc:
            if renewed or attempt == 1:
                if _kimi_own_session(cred) and cred.get("refresh_token"):
                    # A quota-service denial does not invalidate a separate renewal credential.
                    raise QuotaAuthError("Kimi 额度接口拒绝访问（401），已保留独立会话。请在账户页验证连接。") from exc
                _discard_kimi_web_cred()
                raise
        if _kimi_own_session(cred) and cred.get("refresh_token"):
            try:
                cred = _kimi_web_refresh(cred, timeout)
                renewed = True
                continue
            except KimiAuthError:
                pass
        _discard_kimi_web_cred()
        cred = _bind_kimi_web(timeout, expected_user)


def connect_kimi_account(allow_browser=None, timeout=15, *, commit=None):
    """主动连接：先验证新账号额度，全部成功后才替换加密绑定。"""
    candidate = _bind_kimi_web(timeout, replace_account=True, persist=False,
                               allow_browser=allow_browser)
    data = _read_kimi_web_quota(candidate, timeout)
    if commit is None:
        _save_kimi_web_cred(candidate)
    else:
        commit(data, lambda: _save_kimi_web_cred(candidate))
    return data


def _parse_kimi_web_quota(data, access_token=""):
    if not isinstance(data, dict):
        raise RuntimeError("kimi 网页额度响应格式异常")

    # 5h / 每周用量窗口（coding 额度，与 CLI usages 接口的数据同源）
    wins = []
    for key, snake_key, tag, secs in (
            ("ratelimitCode5h", "ratelimit_code_5h", "5h", 18000),
            ("ratelimitCode7d", "ratelimit_code_7d", "w", 604800)):
        rl = data.get(key, data.get(snake_key))
        if not isinstance(rl, dict) or rl.get("enabled") is False:
            continue
        wreset = _timestamp(rl.get("resetTime") or rl.get("reset_time"))
        ratio = _num(rl.get("ratio"))
        # Connect/ProtoJSON 默认省略数值 0。已启用的窗口仍然是已用 0%，
        # 不能因此跳过整行；空对象、显式 null 和非法比例继续按未知处理。
        if "ratio" not in rl and (rl.get("enabled") is True or wreset is not None):
            ratio = 0.0
        if ratio is None:
            continue
        wins.append({"tag": tag, "used_percent": ratio * 100,
                     "reset_at": wreset, "secs": secs})

    bal = data.get("subscriptionBalance") or data.get("subscription_balance")
    if not isinstance(bal, dict):
        bal = {}
    used_ratio = _num(bal.get("amountUsedRatio", bal.get("amount_used_ratio")))
    amount = _num(bal.get("amount"))
    left = _num(bal.get("amountLeft", bal.get("amount_left")))
    if used_ratio is None and amount and left is not None and amount > 0:
        used_ratio = (amount - left) / amount
    et = bal.get("expireTime") or bal.get("expire_time")
    reset_at = _timestamp(et)
    if (used_ratio is None and "amountUsedRatio" not in bal and
            "amount_used_ratio" not in bal and reset_at is not None and
            reset_at > time.time()):
        # 有明确有效期的订阅余额同样可能省略默认的零比例。
        used_ratio = 0.0
    if not wins and used_ratio is None:
        raise RuntimeError("无订阅额度数据（可能未开通会员）")
    return {
        "windows": wins,                 # [{tag, used_percent, reset_at, secs}]
        "level": _kimi_level(access_token),
        "used_ratio": used_ratio,        # 月总额度已用比例（0~1，可能 None）
        "amount": amount,                # 总额度（可能为 None）
        "amount_left": left,             # 剩余额度（可能为 None）
        "code_used_ratio": _num(bal.get("kimiCodeUsedRatio",
                                        bal.get("kimi_code_used_ratio"))),
        "reset_at": reset_at,
    }


# ---------- zcode：ZCode 桌面端（bigmodel/GLM）订阅额度 ----------

ZCODE_HOME = os.path.expanduser(os.environ.get("ZCODE_HOME", "~/.zcode"))
ZCODE_CRED_PATH = os.path.join(ZCODE_HOME, "v2", "credentials.json")
ZCODE_CFG_PATH = os.path.join(ZCODE_HOME, "v2", "config.json")
ZCODE_USAGE_URL = "https://zcode.z.ai/api/v1/mcp/usage"   # 回退：月度总额度
# monitor 接口（与 ZCode 客户端/magpie 一致）：5h + 周窗口、剩余量、重置时间
ZCODE_MONITOR_PATH = "/api/monitor/usage/quota/limit"
ZCODE_SUB_PATH = "/api/biz/subscription/list"             # 订阅到期时间


# ---- 纯标准库 AES-256-GCM（解 ZCode 桌面端凭证用，免第三方依赖） ----

def _gf_mul128(x, y):
    """GCM GF(2^128) 乘法（NIST SP800-38D）：x 的位从 MSB 起参与，R=E1||0^120。"""
    r = 0xE1 << 120
    z = 0
    v = y
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= v
        lsb = v & 1
        v >>= 1
        if lsb:
            v ^= r
    return z


def _aes_sbox():
    def mul(a, b):
        def xt(x):
            return ((x << 1) ^ 0x1B) & 0xFF if x & 0x80 else x << 1
        r = 0
        for _ in range(8):
            if b & 1:
                r ^= a
            b >>= 1
            a = xt(a)
        return r

    def inv(a):
        if a == 0:
            return 0
        for b in range(1, 256):
            if mul(a, b) == 1:
                return b
        return 0

    sbox = [0] * 256
    for i in range(256):
        x = inv(i)
        for _ in range(4):
            x = ((x << 1) | (x >> 7)) & 0xFF ^ inv(i)
        sbox[i] = x ^ 0x63
    return sbox


_AES_SBOX = None   # 延迟生成（约 100ms，只在首次解密 zcode 凭证时初始化）


def _aes_gcm_decrypt(key, iv, cipher, tag):
    """AES-256-GCM 解密（验证 tag）。仅用于 12 字节 IV / 16 字节 tag 场景。"""
    global _AES_SBOX
    if _AES_SBOX is None:
        _AES_SBOX = _aes_sbox()
    sbox = _AES_SBOX

    def mul(a, b):
        def xt(x):
            return ((x << 1) ^ 0x1B) & 0xFF if x & 0x80 else x << 1
        r = 0
        for _ in range(8):
            if b & 1:
                r ^= a
            b >>= 1
            a = xt(a)
        return r

    # 密钥扩展（FIPS-197）
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [sbox[b] for b in t]
            t[0] ^= rcon
            rcon = mul(rcon, 2)
        elif nk > 6 and i % nk == 4:
            t = [sbox[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])

    def block(blk):
        s = [[blk[4 * c + r] for c in range(4)] for r in range(4)]
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[c][r]
        for rnd in range(1, nr + 1):
            for r in range(4):
                for c in range(4):
                    s[r][c] = sbox[s[r][c]]
            for r in range(1, 4):
                s[r] = s[r][r:] + s[r][:r]
            if rnd != nr:
                for c in range(4):
                    a = [s[r][c] for r in range(4)]
                    s[0][c] = mul(a[0], 2) ^ mul(a[1], 3) ^ a[2] ^ a[3]
                    s[1][c] = a[0] ^ mul(a[1], 2) ^ mul(a[2], 3) ^ a[3]
                    s[2][c] = a[0] ^ a[1] ^ mul(a[2], 2) ^ mul(a[3], 3)
                    s[3][c] = mul(a[0], 3) ^ a[1] ^ a[2] ^ mul(a[3], 2)
            for c in range(4):
                for r in range(4):
                    s[r][c] ^= w[rnd * 4 + c][r]
        out = bytearray(16)
        for c in range(4):
            for r in range(4):
                out[4 * c + r] = s[r][c]
        return bytes(out)

    h = int.from_bytes(block(b"\0" * 16), "big")
    j0 = int.from_bytes(iv + b"\x00\x00\x00\x01", "big")
    # CTR 解密（从 inc32(J0) 起）
    out = bytearray()
    ctr = j0
    for i in range(0, len(cipher), 16):
        ctr = (ctr + 1) & ((1 << 128) - 1)
        ks = block(ctr.to_bytes(16, "big"))
        out += bytes(a ^ b for a, b in zip(cipher[i:i + 16], ks))
    # GHASH(AAD 空)：C 块 + 位长度块（注意是对密文 C，不是明文）
    def pad16(b):
        return b + b"\0" * ((16 - len(b) % 16) % 16)

    data = pad16(cipher) + (len(cipher) * 8).to_bytes(16, "big")
    s = 0
    for i in range(0, len(data), 16):
        s = _gf_mul128(s ^ int.from_bytes(data[i:i + 16], "big"), h)
    ek = block(j0.to_bytes(16, "big"))
    calc = (s ^ int.from_bytes(ek, "big")).to_bytes(16, "big")[:len(tag)]
    if calc != tag:
        raise ValueError("auth tag mismatch")
    return bytes(out)


def _zcode_secret():
    """复现 ZCode 桌面端的凭证加密密钥：
    环境变量 ZCODE_CREDENTIAL_SECRET 优先，否则用本机可推导的 fallback
    （与 ZCode app.asar 中 createCredentialCipherProvider 的逻辑一致）。"""
    env = os.environ.get("ZCODE_CREDENTIAL_SECRET")
    if env:
        return env
    try:
        user = getpass.getuser()
    except Exception:
        user = "unknown"
    return "zcode-credential-fallback:win32:%s:%s" % (
        os.path.expanduser("~"), user)


def _zcode_decrypt(value):
    """解密 ZCode credentials.json 里的 enc:v1: 字段（AES-256-GCM）。
    格式：enc:v1:<iv12(b64url)>.<tag16(b64url)>.<ciphertext(b64url)>。
    密钥 = sha256(secret)。返回明文字符串；失败抛 RuntimeError。"""
    prefix = "enc:v1:"
    if not value.startswith(prefix):
        return value                       # 兼容未加密的明文
    parts = value[len(prefix):].split(".")
    if len(parts) != 3:
        raise RuntimeError("zcode 凭证密文格式非法")

    def b64url_dec(s):
        s = s + "=" * (-len(s) % 4)
        return base64.urlsafe_b64decode(s)

    iv, tag, cipher = (b64url_dec(p) for p in parts)
    if len(iv) != 12 or len(tag) != 16:
        raise RuntimeError("zcode 凭证 IV/AuthTag 长度非法")
    key = hashlib.sha256(_zcode_secret().encode("utf-8")).digest()
    try:
        return _aes_gcm_decrypt(key, iv, cipher, tag).decode("utf-8")
    except Exception:
        raise RuntimeError("zcode 凭证解密失败（密钥不匹配或数据损坏）")


def _read_zcode_quota(request, timeout, *, monitor=False, allow_missing_endpoint=False):
    source = "GLM 套餐 key" if monitor else "ZCode 月度额度"
    auth_message = ("GLM 套餐 key 验证失败（401），请核对套餐 key 和站点" if monitor else
                    "ZCode 桌面登录验证失败（401），请在客户端重新登录后验证")
    try:
        payload = _read_quota_json(request, timeout)
    except urllib.error.HTTPError as exc:
        if allow_missing_endpoint and exc.code in (404, 405):
            return None
        raise quota_http_error(source, exc.code, auth_message, exc.headers) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise TemporaryQuotaError(f"{source} 网络连接中断或超时，请稍后刷新") from exc
    except ValueError as exc:
        raise RuntimeError(f"{source} 响应格式异常，请稍后刷新") from exc

    if not isinstance(payload, dict):
        raise RuntimeError(f"{source} 响应格式异常")
    code = str(payload.get("code"))
    success_codes = ("0", "200") if monitor else ("0",)
    if code not in success_codes:
        if code in ("401", "403", "408", "429") or re.fullmatch(r"5[0-9]{2}", code):
            raise quota_http_error(source, int(code), auth_message)
        # Never copy vendor messages or arbitrary server-provided text into account status or logs.
        detail = f"（服务代码 {code}）" if re.fullmatch(r"[0-9]{1,8}", code) else ""
        raise RuntimeError(f"{source} 接口未返回额度{detail}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"{source} 额度数据格式异常")
    return data


def fetch_zcode_quota(timeout=15):
    """读 ZCode 桌面端凭证，查 GLM Coding Plan 额度。

    优先路径（与 ZCode 客户端/magpie 一致）：~/.zcode/v2/config.json 里
    coding-plan 的 apiKey 是明文，直接调 monitor 接口拿 5h + 周双窗口
    （含剩余量/重置时间）+ 订阅到期。
    回退路径：解密 credentials.json 调官方 MCP 额度接口（仅月度总额度）。
    返回 {windows, level, plan_name, until} 或月度版。失败抛 RuntimeError。"""
    # ---- 优先：monitor 接口（明文 apiKey，无需解密） ----
    manual = ACCOUNT_STORE.get("zcode_key") or {}
    key, root = _zcode_api_key(manual)
    has_manual_key = isinstance(manual, dict) and bool(manual.get("key"))
    monthly_available = not has_manual_key and os.path.isfile(ZCODE_CRED_PATH)
    if key:
        wins, level, plan_name, until = _fetch_zcode_monitor(
            timeout, credential=(key, root), allow_missing_endpoint=monthly_available)
        if wins is not None:
            return _Reading({"windows": wins, "level": level, "plan_name": plan_name, "until": until},
                            _source_id("glm-plan", root, key))
        if not monthly_available:
            raise RuntimeError("GLM 套餐 key 未返回可显示的额度，请检查套餐和站点")

    # Older desktop plans only expose a monthly usage endpoint.
    if not monthly_available:
        raise QuotaAuthError("请先在 ZCode 桌面端登录，或添加套餐 key")
    try:
        with open(ZCODE_CRED_PATH, "r", encoding="utf-8") as f:
            cred = json.load(f)
        zjwt = _zcode_decrypt(cred["zcodejwttoken"])
        at = _zcode_decrypt(cred["oauth:bigmodel:access_token"])
    except (FileNotFoundError, KeyError) as exc:
        raise QuotaAuthError("ZCode 桌面端尚未提供完整登录，请在客户端确认账号后验证") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise TemporaryQuotaError("暂时无法读取 ZCode 登录文件，请等待客户端就绪后刷新") from exc
    except (TypeError, ValueError) as exc:
        raise RuntimeError("ZCode 登录文件格式异常，请在客户端检查登录状态") from exc

    req = urllib.request.Request(
        ZCODE_USAGE_URL,
        headers={
            "Authorization": "Bearer " + zjwt,
            "X-Bigmodel-Authorization": "Bearer " + at,
            "Bigmodel-Target-Type": "PERSONAL",
            "Accept": "application/json",
            "User-Agent": "tokenduck",
        })
    d = _read_zcode_quota(req, timeout)
    tu = d.get("total_usage") or {}
    if not isinstance(tu, dict):
        raise RuntimeError("ZCode 月度额度数据格式异常")
    used, limit = _num(tu.get("used")), _num(tu.get("limit"))
    remaining = _num(tu.get("remaining"))
    if used is not None and limit:
        used_percent = used / limit * 100
        if remaining is None:
            remaining = limit - used
    else:
        used_percent = None
    return _Reading({
        "windows": ([{"tag": "月", "used_percent": used_percent,
                      "reset_at": _num(d.get("next_refresh_at")),
                      "amount": limit, "amount_left": remaining}]
                    if used_percent is not None else []),
        "level": d.get("level"),
        "plan_name": None, "until": None,
        # 兼容字段
        "used": used, "limit": limit, "remaining": remaining,
        "used_percent": used_percent,
    }, _glm_desktop_owner(cred, key, root))


def _zcode_api_key(manual=None):
    """从 ~/.zcode/v2/config.json 取 coding-plan 的明文 apiKey 及其站点。
    返回 (key, root_url)，找不到返回 (None, None)。"""
    if manual is None:
        manual = ACCOUNT_STORE.get("zcode_key")
    if isinstance(manual, dict) and manual.get("key"):
        site = manual.get("site")
        if site not in ("bigmodel", "zai"):
            raise RuntimeError("ZCode key 的站点无效，请重新连接")
        return manual["key"], ("https://open.bigmodel.cn" if site == "bigmodel" else "https://api.z.ai")
    try:
        with open(ZCODE_CFG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        return None, None
    except (ValueError, OSError) as exc:
        raise TemporaryQuotaError("暂时无法读取 ZCode 套餐配置，请等待客户端就绪后刷新") from exc
    provs = cfg.get("provider") or {}
    # bigmodel-coding-plan（国内）/ zai-coding-plan（国际）优先于 start-plan
    for pid in sorted(provs):
        if "coding-plan" not in pid or "start" in pid:
            continue
        opts = (provs[pid].get("options") or {})
        key = opts.get("apiKey")
        if isinstance(key, str) and key:
            if key.startswith("enc:"):
                key = _zcode_decrypt(key)
            base = opts.get("baseURL") or opts.get("baseUrl")
            if base:
                parsed = urllib.parse.urlsplit(base)
                if (parsed.scheme != "https" or parsed.hostname not in ("open.bigmodel.cn", "api.z.ai") or
                        parsed.username is not None or parsed.port not in (None, 443)):
                    raise RuntimeError("ZCode 配置中的站点不是受支持的官方地址，未发送 key")
                root = "https://" + parsed.hostname
            else:
                root = "https://api.z.ai" if "zai" in pid else "https://open.bigmodel.cn"
            return key, root
    return None, None


def _parse_zcode_plan(response):
    if not isinstance(response, dict) or not isinstance(response.get("data"), list):
        raise ValueError("Invalid subscription list")
    for plan in response["data"]:
        if not isinstance(plan, dict) or str(plan.get("status", "")).upper() != "VALID":
            continue
        name = plan.get("productName")
        until = None
        # The provider's validity range ends in a Beijing local date or date and time.
        match = re.search(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}:\d{2}))?\s*$",
                          str(plan.get("valid") or ""))
        if match:
            stamp = match.group(1) + ("T" + match.group(2) if match.group(2) else "")
            until = datetime.fromisoformat(stamp).replace(tzinfo=timezone(timedelta(hours=8))).timestamp()
        return name if isinstance(name, str) else None, until
    return None, None


class _ZCodePlanCache:
    """Keep only one plan in memory, scoped to the endpoint, credential and quota tier."""
    def __init__(self):
        self.identity = None
        self.plan = (None, None)
        self.check_after = 0

    def get(self, root, key, level, headers, timeout):
        identity = (root, hashlib.sha256(key.encode()).digest(), level)
        until = self.plan[1]
        if identity != self.identity or (until is not None and until <= time.time()):
            self.identity = identity
            self.plan = (None, None)
            self.check_after = 0
        if time.monotonic() < self.check_after or timeout <= 0:
            return self.plan
        try:
            request = urllib.request.Request(root + ZCODE_SUB_PATH, headers=headers)
            with _urlopen(request, timeout=min(3, timeout)) as response:
                self.plan = _parse_zcode_plan(json.load(response))
        except (OSError, http.client.HTTPException, RuntimeError, ValueError, OverflowError, RecursionError) as exc:
            delay = retry_after_seconds(exc.headers) if isinstance(exc, urllib.error.HTTPError) else 0
            self.check_after = time.monotonic() + max(300, delay)
        else:
            self.check_after = time.monotonic() + 900
        return self.plan


_zcode_plan_cache = _ZCodePlanCache()


def _fetch_zcode_monitor(timeout=15, credential=None, *, allow_missing_endpoint=False):
    """用明文 apiKey 调 monitor 接口。返回 (windows, level, plan_name, until)。
    windows 为 None 表示不可用（回退旧路径）。"""
    key, root = credential if credential is not None else _zcode_api_key()
    if not key:
        return None, None, None, None
    headers = {"Authorization": "Bearer " + key,
               "Accept": "application/json", "User-Agent": "ZCode/3.14.4"}
    request = urllib.request.Request(root + ZCODE_MONITOR_PATH, headers=headers)
    deadline = time.monotonic() + timeout
    data = _read_zcode_quota(request, timeout, monitor=True, allow_missing_endpoint=allow_missing_endpoint)
    if data is None:
        return None, None, None, None
    limits = data.get("limits", [])
    if not isinstance(limits, list) or any(not isinstance(limit, dict) for limit in limits):
        raise RuntimeError("GLM 套餐额度数据格式异常")
    level = data.get("level")
    wins = []
    for x in limits:
        # unit 3 counts hours, unit 6 counts weeks. Ignore unrelated TIME_LIMIT entries.
        if "type" in x and x["type"] not in ("CREDIT_LIMIT", "TOKENS_LIMIT"):
            continue
        factor = {3: 3600, 6: 604800}.get(_num(x.get("unit")))
        if not factor:
            continue
        duration = _num(x.get("number"))
        tag = _duration_tag(duration * factor if duration is not None else None)
        pct = _num(x.get("percentage"))
        usage = _num(x.get("usage"))
        remaining = _num(x.get("remaining"))
        current = _num(x.get("currentValue"))
        if usage is not None:
            if remaining is None and current is not None:
                remaining = float(Decimal(str(usage)) - Decimal(str(current)))
            elif current is None and remaining is not None:
                current = float(Decimal(str(usage)) - Decimal(str(remaining)))
        if pct is None and usage and current is not None:
            pct = current / usage * 100
        if pct is None:
            continue
        reset = _glm_reset(tag, _timestamp(x.get("nextResetTime")))
        wins.append({"tag": tag, "used_percent": pct, "reset_at": reset,
                     "amount": usage, "amount_left": remaining, "amount_used": current})
    if not wins:
        return None, None, None, None

    plan_name, until = _zcode_plan_cache.get(root, key, level, headers, deadline - time.monotonic())
    return wins, level, plan_name, until


def window_tag(win):
    if not isinstance(win, dict):
        return ""
    return _duration_tag(win.get("limit_window_seconds", win.get("secs")))


def _duration_tag(seconds):
    """Label only the supplied duration. Calendar months require an explicit monthly source."""
    secs = _num(seconds)
    if secs is None or secs <= 0 or not secs.is_integer():
        return ""
    if secs == 604800:
        return "w"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if secs % size == 0:
            return f"{int(secs // size)}{unit}"
    return f"{int(secs)}s"


def fmt_countdown(reset_at):
    secs = max(0, int(reset_at - time.time()))
    d, secs = divmod(secs, 86400)
    h, secs = divmod(secs, 3600)
    m = secs // 60
    if d:
        return "%dd%dh" % (d, h)
    if h:
        return "%dh%dm" % (h, m)
    return "%dm" % m


def fmt_countdown_short(reset_at, now=None):
    """精确到分钟：≤1h→45m，≤1d→2h30m，>1d→5d12h。"""
    remaining = reset_at - (time.time() if now is None else now)
    if 0 < remaining < 60:
        return "<1m"
    d, h, m = countdown_parts(remaining)
    if d:
        return "%dd%dh" % (d, h) if h else "%dd" % d
    if h:
        return "%dh%dm" % (h, m)
    return "%dm" % m


def _fit_timer(text, reset, now, available, font):
    """Keep the exact clock when it fits. Compact estimates are explicit upper bounds."""
    if not text or font.measure(text) <= available:
        return text
    if reset and reset > now and text[-1] in "dhm":
        seconds = reset - now
        size, unit = (86400, "d") if seconds >= 86400 else (3600, "h")
        if seconds >= size:
            short = f"≤{math.ceil(seconds / size)}{unit}"
            if font.measure(short) <= available:
                return short
    return ""


def _remain(used_percent):
    return quota_percent(used_percent)


def quota_percent(used_percent, mode="remaining"):
    """Convert display units only; cached/provider data always retains used percent."""
    used = _num(used_percent)
    if used is None:
        return "?"
    # Round once in hundredths. The two display modes must always sum to 100%.
    used = max(0, min(100, used))
    hundredths = int((Decimal(str(used)) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if 0 < used < 100 and hundredths in (0, 10000):
        # Retain the distinction between a tiny consumption and a truly unused quota.
        return used if mode == "used" else 100 - used
    value = hundredths if mode == "used" else 10000 - hundredths
    return value // 100 if value % 100 == 0 else value / 100


def _glm_reset(tag, reset, now=None):
    """Allow one minute of clock skew but never infer a timezone correction."""
    if tag == "5h" and reset is not None:
        now = time.time() if now is None else now
        if reset > now + 5 * 3600 + 60:
            return None
    return reset


def quota_timing(provider, window, mode="remaining", stale=False, now=None):
    """Return taskbar text, detail caption and date label without inventing a reset."""
    now = time.time() if now is None else now
    reset = _num(window.get("reset_at"))
    rolling = provider == "zcode" and window.get("tag") == "5h"
    if rolling:
        reset = _glm_reset("5h", reset, now)
    date_label = "恢复于 " if rolling else "重置于 "
    if reset is not None and reset > now:
        caption = reset_caption(reset, now)
        if rolling:
            caption = caption.replace("后重置", "后恢复")
        return fmt_countdown_short(reset, now), caption, date_label
    if rolling:
        if stale:
            return "待刷新", "上次记录 · 等待刷新", date_label
        if reset is not None and reset > 0:
            return "待刷新", "恢复时间已到 · 等待刷新", date_label
        unused = _num(window.get("used_percent")) == 0
        amount, left = _num(window.get("amount")), _num(window.get("amount_left"))
        if amount is not None and amount > 0 and left is not None:
            unused = unused and left >= amount
        if unused:
            state = "未用" if mode == "used" else "已满"
            caption = "当前未用" if mode == "used" else "余量已满"
            return state, caption + " · 消耗 5 小时后恢复", date_label
        return "滚动", "滚动恢复 · 暂无精确恢复时间", date_label
    short = "待刷新" if reset is not None and reset > 0 else ""
    return short, reset_caption(reset, now), date_label


def _kimi_month(data):
    if not isinstance(data, dict):
        return None, None
    if data.get("used_ratio") is not None:
        return _num(data.get("used_ratio")), _num(data.get("reset_at"))
    for window in data.get("windows") or ():
        if isinstance(window, dict) and window.get("tag") == "月":
            used = _num(window.get("used_percent"))
            return (used / 100 if used is not None else None), _num(window.get("reset_at"))
    return None, _num(data.get("reset_at"))


def kimi_month_expired(data, now=None):
    """The last reported monthly window has ended and needs a new reading."""
    _, reset = _kimi_month(data)
    return reset is not None and 0 < reset <= (time.time() if now is None else now)


def kimi_month_exhausted(data, now=None):
    """Only a current, explicitly exhausted shared pool can block Code usage."""
    ratio, _ = _kimi_month(data)
    return ratio is not None and ratio >= 1 and not kimi_month_expired(data, now)


def _primary_allowance(provider, data, now):
    """Use all active subscription windows, never credits or model-specific pools."""
    if not data:
        return None, ()
    windows = _display_windows(provider, data)
    if provider == "kimi" and data.get("used_ratio") is not None and not any(w["tag"] == "月" for w in windows):
        windows.append({"tag": "月", "used_percent": data["used_ratio"] * 100, "reset_at": data.get("reset_at")})
    values = []
    for w in windows:
        reset = _num(w.get("reset_at"))
        if (reset and reset <= now) or not 0 <= w["used_percent"] <= 100:
            return None, ()
        values.append(100 - w["used_percent"])
    if not values:
        return None, ()
    limits = data.get("rate_limit") or {}
    remaining = 0 if limits.get("limit_reached") or limits.get("allowed") is False else min(values)
    return remaining, tuple(sorted(w["tag"] for w in windows))


def _taskbar_windows(provider, data):
    windows = _display_windows(provider, data)
    short = next((w for w in windows if w["tag"] == "5h"), None)
    weekly = next((w for w in windows if w["tag"] == "w"), None)
    return [short, weekly] if short and weekly else windows[:2]


def _fmt_amount(n):
    """额度数值缩写显示：>=10000 用“万”。"""
    if n is None:
        return "?"
    if abs(n) >= 10000:
        return ("%.1f" % (n / 10000.0)).rstrip("0").rstrip(".") + "万"
    return "%d" % n if n == int(n) else "%.1f" % n


def _fmt_exact_amount(n):
    """Keep provider quota counts readable without rounding them to 万."""
    text = format(Decimal(str(n)), ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _glm_display_window(window):
    """Resolve display counts on a copy, including readings cached before v0.6.2."""
    total = _num(window.get("amount"))
    left = _num(window.get("amount_left"))
    used = _num(window.get("amount_used"))
    if total is None or total <= 0 or (left is None and used is None):
        return window
    if any(n < 0 or n > total for n in (left, used) if n is not None):
        return window
    limit = Decimal(str(total))
    if left is None:
        left = float(limit - Decimal(str(used)))
    difference = limit - Decimal(str(left))
    if used is not None and difference != Decimal(str(used)):
        if not (total.is_integer() and left.is_integer() and used.is_integer()
                and difference - Decimal(str(used)) == 1):
            return window
        # Keep the service's available balance. A one-credit shortfall is an estimate,
        # so identify the derived used count in the menu and preserve the raw response.
        window = dict(window, derived_used=True)
    return dict(window, amount_left=left, amount_used=float(difference),
                used_percent=float(difference * 100 / limit))


def _display_windows(provider, data):
    """统一文字、进度条与倒计时的数据，过滤缺失值时保持三者对齐。"""
    if not isinstance(data, dict):
        return []
    if provider == "codex":
        rl = data.get("rate_limit") or {}
        windows = [rl.get("primary_window"), rl.get("secondary_window")]
    else:
        windows = list(data.get("windows") or [])
    valid = []
    for win in windows:
        if not isinstance(win, dict):
            continue
        tag = win.get("tag") or window_tag(win)
        if provider == "zcode":
            if not tag and len(windows) == 1 and _num(data.get("used_percent")) is not None:
                tag = "月"  # Legacy ZCode monthly response with top-level usage.
            if tag == "5h":
                win = dict(win, reset_at=_glm_reset(tag, _num(win.get("reset_at"))))
            if tag == "月" and win.get("amount") is None:
                win = dict(win, amount=data.get("limit"), amount_used=data.get("used"),
                           amount_left=data.get("remaining"))
            win = _glm_display_window(win)
        pct = _num(win.get("used_percent"))
        if pct is None:
            continue
        valid.append(dict(win, used_percent=pct, tag=tag))
    # 普通会员或新套餐可能只返回月余额；仍在任务栏中显示，而不是留空。
    monthly = _num(data.get("used_ratio")) if provider == "kimi" else None
    if monthly is not None and len(valid) < 2 and not any(w["tag"] == "月" for w in valid):
        valid.append({"tag": "月", "used_percent": monthly * 100,
                      "reset_at": data.get("reset_at")})
    if not valid and provider == "zcode":
        pct = _num(data.get("used_percent"))
        if pct is not None:
            valid.append(_glm_display_window({"tag": "月", "used_percent": pct, "reset_at": data.get("reset_at"),
                                              "amount": data.get("limit"), "amount_left": data.get("remaining"),
                                              "amount_used": data.get("used")}))
    return valid


_ACCOUNT_FIELDS = {"codex": ("data", "error"), "kimi": ("kimi_data", "kimi_error"),
                   "zcode": ("zcode_data", "zcode_error"), "agy": ("agy_data", "agy_error")}


def _quota_fields(data, numbers=(), labels=(), flags=()):
    """Project provider JSON onto the public fields used by the meter and cache."""
    if not isinstance(data, dict):
        raise ValueError("quota object expected")
    clean = {}
    for key in numbers:
        if key in data:
            value = data[key]
            parsed = _num(value)
            if value is not None and parsed is None:
                raise ValueError("invalid quota number")
            clean[key] = value if isinstance(value, int) else parsed
    for key in labels:
        if key in data:
            value = data[key]
            if value is not None and not isinstance(value, str):
                if key != "level" or _num(value) is None:
                    raise ValueError("invalid quota label")
            clean[key] = value
    for key in flags:
        if key in data:
            if data[key] is not None and not isinstance(data[key], bool):
                raise ValueError("invalid quota flag")
            clean[key] = data[key]
    return clean


def _credential_signature(provider):
    """Watch local file metadata only; no account identifiers or secrets are persisted."""
    if provider == "agy":
        return ()  # The CLI owns the session. Never inspect Google credential files.
    if provider == "codex":
        paths = (AUTH_PATH,)
    elif provider == "zcode":
        paths = (ZCODE_CFG_PATH, ZCODE_CRED_PATH)
    else:
        paths = (getattr(ACCOUNT_STORE, "path", None), os.path.join(_KIMI_DESKTOP_DIR, "daimon-storage.json"),
                 os.path.join(_KIMI_DESKTOP_DIR, "daimon-share", "daimon", "config.json"))
    signature = []
    for path in paths:
        try:
            info = os.stat(path)
            signature.append((info.st_mtime_ns, info.st_size, info.st_ino))
        except (OSError, TypeError, ValueError):
            signature.append(None)
    return tuple(signature)


def _codex_extra_limits(data):
    """Keep only valid, named secondary buckets; never promote them to the main quota."""
    extras = data.get("additional_rate_limits")
    buckets = extras if isinstance(extras, list) else []
    review = data.get("code_review_rate_limit")
    if isinstance(review, dict):
        buckets = [{"metered_feature": "code_review", "limit_name": "代码审查", "rate_limit": review}, *buckets]
    result, seen = [], set()
    for bucket in buckets:
        if not isinstance(bucket, dict) or not isinstance(bucket.get("rate_limit"), dict):
            continue
        name = bucket.get("limit_name")
        feature = bucket.get("metered_feature") or name
        if not isinstance(feature, str) or not feature.strip() or feature.strip().lower() == "codex":
            continue
        label = name if isinstance(name, str) and name.strip() else feature
        label = " ".join(label.split())
        if not re.fullmatch(r"[\w .()+:/-]{1,80}", label):
            continue
        key = feature.strip().lower().replace("-", "_")
        if not re.fullmatch(r"[\w .()+:/]{1,80}", key):
            continue
        limits = {}
        for slot in ("primary_window", "secondary_window"):
            raw = bucket["rate_limit"].get(slot)
            if not isinstance(raw, dict):
                continue
            used = _num(raw.get("used_percent"))
            if used is None or not 0 <= used <= 100:
                continue
            duration = _num(raw.get("limit_window_seconds"))
            identity = (key, duration if duration and duration > 0 else slot)
            if identity in seen:
                continue
            seen.add(identity)
            limits[slot] = {"used_percent": used, "limit_window_seconds": duration,
                            "reset_at": _num(raw.get("reset_at"))}
        if limits:
            result.append({"metered_feature": key, "limit_name": label, "rate_limit": limits})
    return result


def _codex_extra_notes(data, mode, now):
    kind = "已用" if mode == "used" else "剩余"
    for bucket in _codex_extra_limits(data):
        label = bucket["limit_name"]
        if "spark" in bucket["metered_feature"] or "spark" in label.lower():
            label = "Spark"
        elif len(label) > 16:
            label = label[:15] + "…"
        for win in bucket["rate_limit"].values():
            tag = window_tag(win)
            period = "周" if tag == "w" else tag
            percent = format_percent(quota_percent(win["used_percent"], mode))
            timing = quota_timing("codex", win, mode, now=now)[0]
            yield " · ".join(filter(None, (label, period, f"{kind} {percent}", timing)))


def _public_quota(provider, data):
    """Validate at both ingress points so one malformed provider cannot break other rows."""
    if provider == "agy":
        if not isinstance(data, dict) or not data.get("windows"):
            raise ValueError("missing Antigravity windows")
        result = {}
        for key in ("windows", "other_windows"):
            values = data.get(key, [])
            if not isinstance(values, list):
                raise ValueError("invalid Antigravity group")
            result[key] = [_quota_fields(w, ("used_percent", "reset_at"), ("tag",)) for w in values]
            if any(w.get("tag") not in ("5h", "w") or w.get("used_percent") is None
                   or not 0 <= w["used_percent"] <= 100 for w in result[key]):
                raise ValueError("invalid Antigravity reading")
        return result
    if provider == "codex":
        clean = _quota_fields(data, ("subscription_until",), ("plan_type",))
        extras = _codex_extra_limits(data)
        if extras:
            clean["additional_rate_limits"] = extras
        if not extras and not any(k in data for k in ("plan_type", "rate_limit", "credits")):
            raise ValueError("unrecognized Codex quota")
        if data.get("rate_limit") is not None:
            limits = data["rate_limit"]
            rates = _quota_fields(limits, flags=("allowed", "limit_reached"))
            for key in ("primary_window", "secondary_window"):
                if limits.get(key) is not None:
                    rates[key] = _quota_fields(limits[key], ("used_percent", "reset_at", "limit_window_seconds"))
            clean["rate_limit"] = rates
        if data.get("credits") is not None:
            clean["credits"] = _quota_fields(data["credits"], ("balance",), flags=("has_credits", "unlimited"))
        return clean

    if provider == "kimi":
        clean = _quota_fields(data, ("used_ratio", "amount", "amount_left", "code_used_ratio", "reset_at"),
                              ("level", "source"))
        for key in ("used_ratio", "code_used_ratio"):
            if clean.get(key) is not None and not math.isfinite(clean[key] * 100.0):
                raise ValueError("invalid quota ratio")
    else:
        clean = _quota_fields(data, ("until", "used", "limit", "remaining", "used_percent", "reset_at"),
                              ("level", "plan_name"))
    if "windows" in data:
        windows = data["windows"]
        if not isinstance(windows, list):
            raise ValueError("quota windows list expected")
        clean["windows"] = [_quota_fields(w, ("used_percent", "reset_at", "secs", "amount",
                                              "amount_left", "amount_used"), ("tag",)) for w in windows]
    if not clean:
        raise ValueError("unrecognized quota")
    return clean


def _public_issue(value):
    if not isinstance(value, dict):
        return None
    kind, at = value.get("kind"), _num(value.get("at"))
    if isinstance(kind, str) and kind in ISSUE_LABELS and at is not None and 0 < at <= time.time() + 60:
        return {"kind": kind, "at": at}
    return None


def _glm_desktop_owner(cred, key, root):
    # The legacy fallback also depends on the configured monitor being unchanged.
    return _source_id("glm-desktop", cred["zcodejwttoken"], cred["oauth:bigmodel:access_token"],
                      root or "no-monitor", key or "no-monitor")


def _current_owner(provider, data):
    """Local identity lookup on a provider worker. Never refresh or import a login here."""
    try:
        if provider == "codex":
            return _codex_owner(_read_codex_login())
        if provider == "kimi":
            mode = ACCOUNT_STORE.get("kimi_auth_mode")
            key = (ACCOUNT_STORE.get("kimi_api_key") or "").strip()
            if mode != "web" and (key or mode == "key"):
                return _source_id("kimi-key", key)
            cred = _read_kimi_web_cred() or {}
            user = _jwt_user(cred.get("access_token", ""))
            if (cred.get("_user") not in (None, user) or
                    ACCOUNT_STORE.get("kimi_account_id") not in (None, user)):
                return None
            return _source_id("kimi-web", user)
        if provider == "zcode":
            manual = ACCOUNT_STORE.get("zcode_key") or {}
            key, root = _zcode_api_key(manual)
            if "used_percent" not in data:
                return _source_id("glm-plan", root, key)
            if manual.get("key"):
                return None
            with open(ZCODE_CRED_PATH, encoding="utf-8") as file:
                return _glm_desktop_owner(json.load(file), key, root)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    return None


def _observation_id(provider, owner, data, saved_at):
    record = json.dumps([provider, float(saved_at), data], sort_keys=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(b"TokenDuck snapshot v1\0" + owner + record).digest()


def _protect_observation(provider, owner, data, saved_at):
    if owner is None:
        return None
    try:
        digest = _observation_id(provider, owner, data, saved_at)
        return base64.b64encode(protect_bytes(digest)).decode("ascii")
    except (OSError, ValueError, TypeError, CredentialStoreError):
        # A failed offline cache must not turn a successful quota read into a login error.
        return None


def _matches_observation(provider, owner, entry):
    if owner is None:
        return False
    try:
        proof = base64.b64decode(entry["owner_proof"], validate=True)
        return unprotect_bytes(proof) == _observation_id(provider, owner, entry["data"], entry["saved_at"])
    except (OSError, ValueError, TypeError, KeyError, CredentialStoreError):
        return False


def load_usage_cache(*, include_proofs=False):
    """Parse local records. Only the provider worker may admit a verified record for display."""
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    safe = _public_cache_entries(raw)
    if include_proofs:
        for name, entry in safe.items():
            proof = raw[name].get("owner_proof")
            if "data" in entry and isinstance(proof, str) and 0 < len(proof) <= 4096:
                entry["owner_proof"] = proof
    return safe


def _public_cache_entries(entries):
    safe = {}
    if not isinstance(entries, dict):
        return safe
    # CLI usage has no reliable account identity. Never persist or reuse it across restarts.
    for name in DEFAULT_PROVIDERS:
        entry = entries.get(name)
        if not isinstance(entry, dict):
            continue
        saved_at = _num(entry.get("saved_at"))
        if saved_at is not None and 0 < saved_at <= time.time() + 60:
            try:
                data = _public_quota(name, entry.get("data"))
                # Validate an old reset against the original observation, not the restart time.
                if name == "zcode":
                    for window in data.get("windows", ()):
                        if window.get("tag") == "5h" and "reset_at" in window:
                            window["reset_at"] = _glm_reset("5h", window["reset_at"], saved_at)
            except (ValueError, OverflowError):
                pass
            else:
                safe[name] = {"saved_at": saved_at, "data": data}
        issue = _public_issue(entry.get("last_issue"))
        if issue:
            safe.setdefault(name, {})["last_issue"] = issue
    return safe


def save_usage_cache(entries, *, required=False, proofs=None):
    safe = _public_cache_entries(entries)
    for name, entry in safe.items():
        if "data" in entry and proofs and proofs.get(name):
            entry["owner_proof"] = proofs[name]
    tmp = CACHE_PATH + ".tmp"
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(safe, f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, CACHE_PATH)
    except (OSError, ValueError, TypeError) as e:
        if required:
            raise RuntimeError("无法更新本机额度缓存，请检查数据目录后重试") from e
        _dbg("保存额度缓存失败: %s" % type(e).__name__)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


_ACCOUNT_TITLES = {"codex": "Codex", "kimi": "Kimi", "zcode": "GLM / ZCode", "agy": "Antigravity"}
_LOGIN_HINTS = {
    "codex": "已有 ChatGPT 登录可直接验证。首次登录可选“连接方式 → 官方登录”。",
    "kimi": "登录 Kimi 桌面端后，可选“连接方式 → 连接 / 切换”。",
    "zcode": "先在 ZCode 登录套餐账号，再点击“验证连接”，也可使用套餐 key。",
    "agy": "请先在官方 Antigravity CLI 登录 Google 订阅账号，再点击“验证连接”。",
}


def _subscription_plan(provider, data):
    if not isinstance(data, dict):
        return ""
    if provider == "agy":
        return "Gemini" if data.get("windows") else ""
    plan = (data.get("plan_type") if provider == "codex" else data.get("level")
            if provider == "kimi" else data.get("plan_name") or data.get("level"))
    if not isinstance(plan, (str, int)) or isinstance(plan, bool) or not plan:
        return ""
    text = " ".join(str(plan).split())
    return "ChatGPT " + text.replace("_", " ").title() if provider == "codex" else text


def desktop_login_link(provider):
    """Only use named Start menu entries. The web fallback is labeled separately."""
    appname = {"kimi": "Kimi", "zcode": "ZCode"}[provider]
    for base in ("APPDATA", "PROGRAMDATA"):
        root = os.environ.get(base)
        if root:
            programs = os.path.join(root, "Microsoft", "Windows", "Start Menu", "Programs")
            for folder in ("", appname):
                path = os.path.join(programs, folder, appname + ".lnk")
                if os.path.isfile(path):
                    return "打开 " + appname, path
    return (("Kimi 官网", "https://www.kimi.com/") if provider == "kimi" else
            ("获取 ZCode", "https://zcode.z.ai/"))


def open_accounts_at_start(arguments, last_success):
    return "--accounts" in arguments or ("--background" not in arguments and not last_success)


class QuotaMeter:
    """Shared typography, quota windows and drawing for the taskbar and settings sample."""

    def _init_meter(self):
        self._font_layout_key = None
        size = int(self.cfg["font_size"])
        self.font = tkfont.Font(family="Microsoft YaHei UI", size=size,
                                weight="bold")           # 数据行
        self.font_top = tkfont.Font(family="Microsoft YaHei UI",
                                    size=max(6, size - 1))  # 标签行
        self.chip_color = self._chip_color()
        if self.transparent and self.cfg.get("chip", False):
            self.chip = self.canvas.create_polygon(
                _rr_points(1, 1, 10, 10, 7), smooth=True, splinesteps=36,
                fill=self.chip_color, outline="")
        else:
            self.chip = None
        # Paint the tracks before ALL text, including the single-window stale hint.
        colors = self._provider_palette()["providers"]
        self.bars = []
        for color in colors:
            segs = []
            for _ in range(2):
                bg = self.canvas.create_rectangle(0, 0, 0, 0, outline="",
                                                  fill=self.track_color)
                fg = self.canvas.create_rectangle(0, 0, 0, 0, outline="", fill=color)
                segs.append((bg, fg))
            self.bars.append(segs)
        # Each row has a provider label, an empty-state placeholder and a stale-reading hint.
        self.row_items = []
        for provider in PROVIDERS:
            label = self.canvas.create_text(5, 0, anchor="w",
                                            fill=self.muted_color, font=self.font_top, text=provider)
            main = self.canvas.create_text(5, 0, anchor="w",
                                           fill=self.fg, font=self.font, text="")
            stale = self.canvas.create_text(0, 0, anchor="w", fill=self.muted_color,
                                            font=self.font_top, text="上次", state="hidden")
            self.row_items.append((label, main, stale))
        self.seg_texts = []            # 每窗口的 "%数字" 文字
        self.seg_timers = []           # 每窗口的倒计时文字
        self.font_seg = tkfont.Font(family="Microsoft YaHei UI", size=self.cfg.get("data_font_size", 8),
                                    weight="bold")
        self.font_cd = tkfont.Font(family="Microsoft YaHei UI", size=self.cfg.get("data_font_size", 8))
        for _ in PROVIDERS:
            pct = [self.canvas.create_text(0, 0, anchor="w",
                                           fill=self.fg, font=self.font_seg,
                                           text="", state="hidden")
                   for _ in range(2)]
            cd = [self.canvas.create_text(0, 0, anchor="e",
                                          fill=self.muted_color,
                                          font=self.font_cd,
                                          text="", state="hidden")
                  for _ in range(2)]
            self.seg_texts.append(pct)
            self.seg_timers.append(cd)

    def quota_display(self):
        mode = getattr(self, "cfg", {}).get("quota_display", "remaining")
        return "used" if mode == "used" else "remaining"

    def _provider_palette(self):
        cfg = getattr(self, "cfg", DEFAULT_CONFIG)
        return _quota_palette(getattr(self, "bg", "#1c1c1c"), cfg.get("palette", "classic"), cfg.get("custom_colors", ()))

    def _style(self, height):
        choice = self.cfg.get("meter_style", "auto")
        if choice != "auto":
            return choice
        room = height / len(enabled_providers(self.cfg)) / max(.5, getattr(self, "_meter_scale", 1))
        return "compact" if room < 11.5 else "accent" if room < 19 else "tint"

    def _label_color(self, provider, error, exhausted, palette, style):
        if error:
            return self.muted_color
        if exhausted:
            return palette["critical"]
        if style == "accent":
            return palette["labels"][PROVIDERS.index(provider)]
        return self.fg

    def bar_rows(self):
        """Read each provider's data and error together, without wrapping Tk in a lock."""
        with getattr(self, "_state_lock", nullcontext()):
            return [(p, getattr(self, d), getattr(self, e)) for p, (d, e) in _ACCOUNT_FIELDS.items()]

    def _draw_meter(self):
        self._apply_font_size()
        enabled = enabled_providers(self.cfg)
        self._rows = self.bar_rows()
        self.seg_windows = [_taskbar_windows(p, data) if p in enabled else [] for p, data, _ in self._rows]
        self.seg_resets = [[_num(w.get("reset_at")) for w in wins] or [None] for wins in self.seg_windows]
        self._measure_rows()

    @staticmethod
    def _percent_width(font):
        digit = max("0123456789", key=font.measure)
        pair = digit * 2
        return max(font.measure(text) for text in ("100%", f"{pair}.{pair}%", "<0.01%", ">99.99%"))

    def _measure_columns(self, top, seg, cd, rows):
        # Reserve the stale mark and the widest percentage, independent of period labels.
        label_w = max(top.measure(p + "*") for p in PROVIDERS)
        timer_w = max(cd.measure(text) for text in ("23h59m", "31d23h", "待刷新", "月已尽", "<1m"))
        value_w = self._percent_width(seg)
        natural_slot = max(70, value_w + timer_w + 6)
        now = time.time()
        for windows in rows:
            for window in windows:
                stamp = _num(window.get("reset_at"))
                days = int((stamp - now) / 86400) if stamp is not None and stamp > now else 0
                if days >= 100:
                    needed = value_w + cd.measure(f"{days}d23h") + 6
                    natural_slot = max(natural_slot, needed if len(windows) == 2 else (needed - 2) // 2)
        return label_w + 15 + 2 * natural_slot, label_w, value_w

    def _measure_rows(self):
        self._last_layout = None
        self.auto_width, self.label_w, self._value_width = self._measure_columns(
            self.font_top, self.font_seg, self.font_cd, self.seg_windows)
        if getattr(self, "_use_reference", False):
            # Preserve the natural width when adding a fourth row or selecting C.
            rows = self.seg_windows[:3] if len(enabled_providers(self.cfg)) == 4 else self.seg_windows
            self.auto_width = self._measure_columns(*self._reference_fonts, rows)[0]
        # A manual width valid in C must also fit D/E, even after a single window
        # expands into two. Reserve one pixel for the font bearing in each column.
        slot = max(self._value_width, getattr(self, "_regular_value_width", 0)) + 1
        self.min_width = max(120, self.label_w + 15 + 2 * slot)
        self.auto_width = max(self.min_width, self.auto_width)
        self.max_width = max(self.min_width, min(2048, round(460 * getattr(self, "_meter_scale", 1))))
        target = _meter_width(self.cfg.get("meter_width"))
        self._preferred_width = max(self.min_width, min(target, self.max_width)) if target else self.auto_width
        self._fit_width(self._preferred_width)

    def _fit_width(self, width):
        # The tray can grow temporarily. Never persist this constraint as a user preference.
        if self._last_layout is not None and self.width == width:
            return
        self._last_layout = None
        self.width = width
        self._bars_only = width < self.label_w + 32
        self.bars_zone = width if self._bars_only else width - (5 + self.label_w + 4 + 3)
        self._column_gap = 3 if self.bars_zone >= 12 else 0
        self.seg_w = (self.bars_zone - self._column_gap) // 2

    def _apply_font_size(self):
        """Fit the data and its progress line to the taskbar height, up to the selected font size."""
        count = len(enabled_providers(self.cfg))
        key = (self.tb_h, count, self.cfg["font_size"], self.cfg.get("meter_style", "auto"),
               self.cfg.get("data_font_size", 8), float(self.root.tk.call("tk", "scaling")))
        if key == self._font_layout_key:
            return False
        self._meter_scale = round(key[-1] * 72 / 96, 2)
        # Keep cached Tk font measurements in sync even when point sizes did not change.
        if self._font_layout_key and self._font_layout_key[-1] != key[-1]:
            for font in (self.font, self.font_top, self.font_seg, self.font_cd):
                font.configure(size=font.cget("size"))
        row_h = self.tb_h / min(count, 3)
        for size in range(int(self.cfg["font_size"]), 5, -1):
            if self.font.cget("size") != size:
                self.font.configure(size=size)
            if self.font_top.cget("size") != max(6, size - 1):
                self.font_top.configure(size=max(6, size - 1))
            if self.font.metrics("linespace") <= row_h:
                break
        for size in range(int(self.cfg.get("data_font_size", 8)), 5, -1):
            if self.font_seg.cget("size") != size:
                self.font_seg.configure(size=size)
            if self.font_cd.cget("size") != size:
                self.font_cd.configure(size=size)
            line_height = max(self.font_seg.metrics("linespace"), self.font_cd.metrics("linespace"))
            if self._bar_height(row_h, line_height) == 2:
                break
        compact = self._style(self.tb_h) == "compact"
        self._use_reference = count == 4 or compact
        self._regular_value_width = 0
        if self._use_reference:
            # The line box includes padding. Leave room for one independent progress
            # stroke per row, including on displays with non-integral scaling.
            fonts = (self.font_top, self.font_seg, self.font_cd)
            if not hasattr(self, "_reference_fonts"):
                self._reference_fonts = tuple(f.copy() for f in fonts)
            for ref, font in zip(self._reference_fonts, fonts):
                ref.configure(size=font.cget("size"))
            for font in (*fonts, self.font):
                while font.cget("size") > 6 and font.metrics("linespace") > self.tb_h // count + 2:
                    font.configure(size=font.cget("size") - 1)
            if compact:
                self._regular_value_width = self._percent_width(self.font_seg)
                for font in (self.font_seg, self.font_cd):
                    font.configure(size=max(6, font.cget("size") - 1))
        self._font_layout_key = key
        return True

    @staticmethod
    def _bar_height(row_height, line_height):
        # The font's line box includes a few blank pixels below the glyphs.
        return 2 if line_height - 3 + 2 <= row_height else 1

    def _layout_rows(self, tb_h):
        """Share native and preview geometry. Canvas indices always identify providers."""
        if not hasattr(self, "seg_windows"):
            return
        now = time.time()
        # Anchor checks run every second. Rebuild only if the displayed clock changed,
        # or if _measure_rows invalidated the layout after a data, theme or font change.
        clocks = tuple(fmt_countdown_short(stamp, now) if stamp and stamp > now else ""
                       for row in self.seg_resets for stamp in row)
        enabled = enabled_providers(self.cfg)
        month_empty = any(p == "kimi" and p in enabled and not error and kimi_month_exhausted(data, now)
                          for p, data, error in self._rows)
        style = self._style(tb_h)
        layout = (tb_h, clocks, enabled, month_empty, style)
        if self._last_layout == layout:
            return
        if self.chip is not None and not self._bars_only:
            self.canvas.coords(self.chip, *_rr_points(1, 1, self.width - 1, tb_h - 1, 7))
        if self.chip is not None:
            self.canvas.itemconfig(self.chip, state="hidden" if self._bars_only else "normal")
        row_h = tb_h / len(enabled)
        linespace = max(self.font_seg.metrics("linespace"), self.font_cd.metrics("linespace"))
        bar_h = 2 if row_h >= 12 else self._bar_height(row_h, linespace)
        tinted = style == "tint"
        track_color = _blend(self.bg, self.fg, .07) if tinted else getattr(self, "track_color", self.muted_color)
        clock_color = _blend(self.fg, self.bg, .17) if tinted else self.muted_color
        zone_x = 0 if self._bars_only else 5 + self.label_w + 4
        mode = self.quota_display()
        palette = self._provider_palette()
        for i, (provider, data, error) in enumerate(self._rows):
            windows = self.seg_windows[i]
            label_item, main_item, stale_item = self.row_items[i]
            if provider not in enabled:
                self.canvas.itemconfig(label_item, text=provider)
                for item in (label_item, main_item, stale_item, *self.seg_texts[i], *self.seg_timers[i]):
                    self.canvas.itemconfig(item, state="hidden")
                for pair in self.bars[i]:
                    for item in pair:
                        self.canvas.coords(item, 0, 0, 0, 0)
                continue
            position = enabled.index(provider)
            self.canvas.itemconfig(label_item, state="hidden" if self._bars_only else "normal")
            center = (position + 0.5) * row_h
            if provider == "codex":
                blocked = bool(((data or {}).get("rate_limit") or {}).get("limit_reached"))
            elif provider == "kimi":
                blocked = month_empty or any(w["tag"] != "月" and w["used_percent"] >= 100 for w in windows)
            else:
                blocked = any(w["used_percent"] >= 100 for w in windows)
            self.canvas.itemconfig(label_item, text=provider + ("*" if error else ""),
                                   fill=self._label_color(provider, error, blocked, palette, style))
            self.canvas.itemconfig(main_item, text="--", fill=self.muted_color if error else self.fg)
            self.canvas.coords(label_item, 5, center)
            self.canvas.coords(main_item, zone_x, center)
            self.canvas.itemconfig(main_item, state="hidden" if windows or self._bars_only else "normal")
            y_text = center - .5 if tinted else center - bar_h / 2 - .5
            if not tinted and row_h == 12 and linespace == 14:
                # Align the glyphs above the strokes on a 48 px four-row taskbar.
                y_text = center - 2
            self.canvas.itemconfig(stale_item, state="hidden")
            bottom = round((position + 1) * row_h) - 1
            top = round(position * row_h) if tinted else bottom - bar_h
            for j, (track, bar) in enumerate(self.bars[i]):
                pct, timer = self.seg_texts[i][j], self.seg_timers[i][j]
                if j >= len(windows):
                    self.canvas.coords(track, 0, 0, 0, 0)
                    self.canvas.coords(bar, 0, 0, 0, 0)
                    self.canvas.itemconfig(pct, state="hidden")
                    self.canvas.itemconfig(timer, state="hidden")
                    continue
                window = windows[j]
                used = window["used_percent"]
                rem = max(0, min(100, 100 - used))
                value = quota_percent(used, mode)
                blocked_by_month = provider == "kimi" and month_empty and window["tag"] != "月"
                muted = error or blocked_by_month
                ink = self.muted_color if muted else self._remain_color(rem, i, palette)
                fill = _blend(self.bg, ink, TINT_STRENGTH) if tinted else ink
                value_ink = ink if muted or rem <= 25 else self.fg
                if tinted:
                    value_ink = fill_text_color(value_ink, fill, track_color)
                left = zone_x + (self.seg_w + self._column_gap) * j
                right = zone_x + self.bars_zone if j == len(windows) - 1 else left + self.seg_w
                slot_w = right - left
                self.canvas.coords(pct, left, y_text)
                value_text = format_percent(value)
                fits = not self._bars_only and slot_w >= self._value_width + 1
                self.canvas.itemconfig(pct, text=value_text, state="normal" if fits else "hidden", fill=value_ink)
                timing = quota_timing(provider, window, mode, bool(error), now)[0]
                show_limit = blocked_by_month and j == len(windows)-1 and not any(w["tag"] == "月" for w in windows)
                if show_limit:
                    timing = "月已尽"
                if self.width < self.auto_width:
                    space = slot_w - self._value_width - 5
                    timing = _fit_timer(timing, self.seg_resets[i][j], now, space, self.font_cd)
                    if show_limit:
                        self.canvas.itemconfig(label_item, text="kimi" if timing else "kimi!")
                if self._bars_only:
                    timing = ""
                if error and fits and len(windows) == 1:
                    hint_x = left + self.font_seg.measure(value_text) + 5
                    if hint_x + self.font_top.measure("上次") + 5 <= right - self.font_cd.measure(timing):
                        self.canvas.coords(stale_item, hint_x, y_text)
                        self.canvas.itemconfig(stale_item, state="normal", fill=value_ink)
                self.canvas.coords(timer, right, y_text)
                timer_ink = palette["critical"] if show_limit else clock_color
                if tinted:
                    timer_ink = fill_text_color(timer_ink, fill, track_color)
                self.canvas.itemconfig(timer, text=timing, state="normal" if timing else "hidden",
                                       fill=timer_ink)
                fill_w = min(slot_w, max(2, round(slot_w * value / 100))) if value else 0
                self.canvas.coords(track, left, top, right, bottom)
                self.canvas.coords(bar, left, top, left + fill_w, bottom)
                self.canvas.itemconfig(track, fill=track_color)
                self.canvas.itemconfig(bar, fill=fill)
        if hasattr(self.canvas, "commit"):
            self.canvas.commit()
        self._last_layout = layout

    @staticmethod
    def _remain_color(rem, provider, palette):
        if rem <= 10:
            return palette["critical"]
        if rem <= 25:
            return palette["warning"]
        return palette["providers"][provider]

    def _chip_color(self):
        """垫层色：任务栏色混入少量文字色，近似透明但整块可点击。"""
        return _blend(self.bg, self.fg, 0.09)


def _preview_quota(provider, data, now):
    """Use only the period labels of the current layout. All readings and clocks are examples."""
    examples = {"codex": (("w",), (18, 34)), "kimi": (("5h", "月"), (4.25, 14.5)),
                "zcode": (("5h", "w"), (21, 37)), "agy": (("5h", "w"), (32, 13.5))}
    fallback, readings = examples[provider]
    tags = [window["tag"] for window in _taskbar_windows(provider, data)] or fallback
    windows = []
    for tag, used in zip(tags, readings):
        delay = {"5h": 16500, "月": 435700, "w": 267000}.get(tag, 3600)
        reset = None if provider == "zcode" and tag == "5h" else now + delay
        windows.append({"tag": tag, "used_percent": used, "reset_at": reset})
    if provider == "codex":
        return {"rate_limit": dict(zip(("primary_window", "secondary_window"), windows))}
    return {"windows": windows}


class MeterPreview(QuotaMeter):
    """Draw an isolated sample at the current taskbar's actual height and DPI."""

    def __init__(self, parent, app, caption):
        self.root = app.root
        self.cfg = dict(app.cfg)
        self.bg, self.fg = app.bg, app.fg
        self.track_color, self.muted_color = app.track_color, app.muted_color
        self.transparent = app.transparent
        self.tb_h = app.tb_h
        self.caption = caption
        # Reserve the widest one-row preview at 14 pt up front; resizing a live
        # dialog as checkboxes change would also move the button under the cursor.
        preview_width = max(tkfont.nametofont("TkDefaultFont").measure("额") * 32,
                            round(parent.winfo_fpixels("5.5i")))
        self.strip = tk.Frame(parent, background=self.bg, height=self.tb_h + 12, width=preview_width)
        self.canvas = tk.Canvas(self.strip, bg=self.bg, highlightthickness=0, borderwidth=0)
        self._init_meter()
        self.error = self.kimi_error = self.zcode_error = None
        now = time.time()
        self.data = _preview_quota("codex", app.data, now)
        self.kimi_data = _preview_quota("kimi", app.kimi_data, now)
        self.zcode_data = _preview_quota("zcode", app.zcode_data, now)
        self.agy_data = _preview_quota("agy", app.agy_data, now)
        self.agy_error = None
        self.tray = tk.Label(self.strip, text="12:00", bg=self.bg, fg=self.fg, padx=8)
        self.tray.place(relx=1, rely=0.5, anchor="e")
        self.strip.bind("<Configure>", self._position)

    def update(self, **changes):
        self.cfg.update(changes)
        self._draw_meter()
        self._layout_rows(self.tb_h)
        self._position()

    def _position(self, event=None):
        # Tk can deliver a queued resize while the parent is destroying its children.
        if not self.caption.winfo_exists() or not self.canvas.winfo_exists() or not self.tray.winfo_exists():
            return
        strip_width = event.width if event else self.strip.winfo_width()
        if strip_width <= 1:
            strip_width = self.strip.winfo_reqwidth()
        edge = strip_width - self.tray.winfo_reqwidth()
        x = edge - self.cfg["offset_x"] - self.width
        # Keep the sample visible even for offsets wider than this preview strip.
        visible_x = max(0, min(x, edge - self.width))
        self.canvas.place(x=visible_x, rely=0.5, anchor="w", width=self.width, height=self.tb_h)
        size = self.font_seg.cget("size")
        note = " · 间距超出预览" if visible_x != x else ""
        narrow = " · 右键看时间" if self.width < self.auto_width else ""
        style = METER_STYLES[self._style(self.tb_h)]
        self.caption.configure(text=f"{style} · {size} pt · {self.width} 像素{narrow}{note}")


class TokenDuck(QuotaMeter):
    def __init__(self, cfg, hidden=False):
        self.cfg = cfg
        self.stop_event = threading.Event()
        self._init_refresh_state()
        self._stage_cached_quota({} if hidden else load_usage_cache(include_proofs=True))
        self.width = 120
        self._menu_active = False
        self._anchor_geometry = None
        self._taskbar_layout = TaskbarLayout()
        self._taskbar_probe = None if hidden else TaskbarProbe()
        self._render_pending = False
        self._ui_queue = queue.SimpleQueue()
        self.screen_x = 0
        self.screen_y = 0
        self.tb_h = 48                # 最近一次探测到的任务栏高（anchor 里更新）

        self.root = tk.Tk()
        self.root.withdraw()
        self._recovery_notice = RecoveryNotice(self.root)
        self.root.title("TokenDuck")
        self._account_window = None
        self._settings_window = None
        self._account_status_vars = {}
        self._account_busy = {}
        self._account_callbacks = {}
        self._account_notices = {}
        self._account_sources = {}
        self._source_ticket = None
        self._codex_login = None
        icon = os.path.join(RESOURCE_DIR, "assets", "tokenduck.ico")
        if os.path.isfile(icon):
            self.root.iconbitmap(icon)
        self.root.overrideredirect(True)
        self.root.attributes("-toolwindow", True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.0)
        self.root.geometry("1x1+0+0")
        self.root.report_callback_exception = self._tk_exception  # 回调异常兜底
        auto_bg, auto_fg, _, _ = detect_theme_colors()
        # 默认透明背景：色键 = 采样到的任务栏色，文字抗锯齿恰好融入任务栏；
        # config 里设 background 则为纯色卡片模式
        self.transparent = not self.cfg["background"]
        self.bg, self.fg, self.muted_color, self.track_color = \
            self._resolve_theme(auto_bg, auto_fg)
        self.root.configure(bg=self.bg)
        if self.transparent:
            self.root.attributes("-transparentcolor", self.bg)

        self.canvas = TaskbarCanvas(self.root, bg=self.bg, transparent=self.transparent, hidden=hidden,
                                    capture_background=self.transparent and not self.cfg.get("chip", False))
        self.canvas.pack(fill="both", expand=True)
        self._init_meter()

        self.canvas.bind("<ButtonRelease-3>", self.show_menu)  # 松开才弹，避免同一次点击的释放误选菜单项
        self.canvas.bind("<<OpenSettings>>", lambda _event: self.show_account_settings())
        self.canvas.bind("<<HostReady>>", lambda _event: self._host_ready())
        self.canvas.bind("<<NativeError>>", lambda event: _dbg("原生绘制异常: "+str(event.x_root), force=True))

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.configure(disabledforeground=self.menu.cget("foreground"))
        self._menu_detail_count = 0
        self.menu.add_command(label="立即刷新", command=self._manual_refresh)
        self.menu.add_command(label="账户与登录…", command=self.show_account_settings)
        self.menu.add_command(label="显示与刷新设置…", command=self.show_display_settings)
        self.menu.add_separator()
        self.autostart_var = tk.BooleanVar(value=self.autostart_enabled())
        self.menu.add_checkbutton(label="开机启动", variable=self.autostart_var,
                                command=self.toggle_autostart)
        self.menu.add_separator()
        self.menu.add_command(label="关于 TokenDuck…", command=self.show_about)
        self.menu.add_command(label="退出", command=self.quit)

        self.root.update()
        make_passive_window(self.root)
        self.render()
        if not hidden:
            self.root.deiconify()

    @staticmethod
    def _tk_exception(exc, val, tb):
        """tkinter 回调异常兜底：写调试日志而非静默闪退。"""
        import traceback
        _dbg("tkinter 回调异常: %s\n%s" % (exc, "".join(
            traceback.format_exception(exc, val, tb))), force=True)

    # ---------- 数据 ----------

    def _init_refresh_state(self):
        self._provider_locks = {p: threading.Lock() for p in _ACCOUNT_FIELDS}
        self._refresh_lock = threading.Lock()
        self._refresh_workers = {}
        self._refresh_pending = set()
        self._state_lock = threading.Lock()
        self._reset_checks = {}
        self._reset_watches = {}
        self._network_retries = {}
        self._server_cooldown = {}
        self._auth_paused = {}
        self._availability = {}
        self._activated = set()
        self._cache_lock = threading.RLock()
        self._pending_cache = {}
        self._cache_owners = {}
        self._cache_proofs = {}

    def _stage_cached_quota(self, records):
        """No account reads or untrusted cached values on the UI thread."""
        self.data = self.kimi_data = self.zcode_data = None
        self.error = self.kimi_error = self.zcode_error = None
        self.agy_data = self.agy_error = None
        self.last_success, self.last_issues = {}, {}
        active = enabled_providers(self.cfg)
        self._had_usage = "agy" in active or any("data" in records.get(p, {}) for p in active)
        self._pending_cache = {p: records[p] for p in active if p != "agy"
                               if records.get(p, {}).get("owner_proof")}

    def _restore_cached_quota(self, provider):
        # Called under the provider lock. DPAPI and file I/O stay outside the state lock.
        with self._state_lock:
            entry = self._pending_cache.get(provider)
        if not entry:
            return
        before = _credential_signature(provider)
        owner = _current_owner(provider, entry["data"])
        matched = _matches_observation(provider, owner, entry)
        if matched and _credential_signature(provider) != before:
            # An external client may have switched while DPAPI was verifying the record.
            matched = owner == _current_owner(provider, entry["data"])
        with self._state_lock:
            if self._pending_cache.pop(provider, None) is not entry or not matched:
                return
            data, error = _ACCOUNT_FIELDS[provider]
            setattr(self, data, entry["data"])
            setattr(self, error, "上次记录，等待刷新")
            self.last_success[provider] = entry["saved_at"]
            self._cache_owners[provider] = owner
            self._cache_proofs[provider] = entry["owner_proof"]
            if "last_issue" in entry:
                self.last_issues[provider] = entry["last_issue"]
        self._post_ui(self._data_updated)

    def _accept_quota(self, provider, data, *, new_connection=False, owner=None):
        data_field, error_field = _ACCOUNT_FIELDS[provider]
        now = time.time()
        proof = _protect_observation(provider, owner, data, now)
        resets = {(w["tag"], _num(w.get("reset_at"))) for w in _display_windows(provider, data)}
        if provider == "kimi":
            # An active monthly balance can be hidden behind two Code windows.
            resets.add(("月", _num(data.get("reset_at"))))
        with self._state_lock:
            if provider not in enabled_providers(self.cfg):
                return
            setattr(self, data_field, data)
            setattr(self, error_field, None)
            self.last_success[provider] = now
            self._pending_cache.pop(provider, None)
            old_owner = self._cache_owners.get(provider)
            new_connection = new_connection or (old_owner is not None and owner != old_owner)
            self._cache_owners[provider] = owner
            self._cache_proofs[provider] = proof
            self._network_retries.pop(provider, None)
            self._server_cooldown.pop(provider, None)
            self._auth_paused.pop(provider, None)
            if provider == "agy":
                # One check when a known window resets. Do not rapidly relaunch the CLI.
                self._clear_reset_checks(provider)
                next_reset = min((t for _, t in resets if t and t > now), default=None)
            else:
                if new_connection or provider not in self._reset_watches:
                    self._reset_watches[provider] = ResetWatch()
                next_reset = self._reset_watches[provider].observe(
                    ((tag, stamp) for tag, stamp in resets if stamp and stamp > 0), now)
            if next_reset is not None:
                self._reset_checks[provider] = next_reset
            else:
                self._clear_reset_checks(provider)
            if new_connection:
                self.last_issues.pop(provider, None)
        self._reading_accepted(provider, data, new_connection=new_connection)

    def _fetch_provider(self, provider):
        fetch = {"codex": fetch_usage, "kimi": fetch_kimi_quota, "zcode": fetch_zcode_quota,
                 "agy": antigravity.fetch_antigravity}[provider]
        if provider not in enabled_providers(self.cfg):
            return
        # A late 401 belongs to the login that started the request. An official
        # client may already have replaced its files while the response travelled.
        signature = _credential_signature(provider)
        try:
            self._restore_cached_quota(provider)
            data = fetch()
            owner = data.owner if isinstance(data, _Reading) else None
            try:
                data = _public_quota(provider, data)
            except (ValueError, OverflowError) as exc:
                raise RuntimeError("额度数据格式异常，请稍后刷新") from exc
            if (owner is not None and signature != _credential_signature(provider) and
                    owner != _current_owner(provider, data)):
                self._forget_quota(provider)
                raise TemporaryQuotaError("登录来源已变化，正在等待重新读取额度")
            self._accept_quota(provider, data, owner=owner)
        except Exception as exc:
            with self._state_lock:
                old_owner = self._cache_owners.get(provider)
                old_data = getattr(self, _ACCOUNT_FIELDS[provider][0])
            clear_cli = provider == "agy" and not isinstance(exc, (TemporaryQuotaError, QuotaRateLimitError))
            if clear_cli or isinstance(exc, _CodexAccountChanged) or (
                    old_owner is not None and old_owner != _current_owner(provider, old_data)):
                self._forget_quota(provider)
            message = str(exc) if isinstance(exc, RuntimeError) else "读取失败，请稍后重试（%s）" % type(exc).__name__
            kind = issue_kind(exc)
            # Kimi's local discovery errors may recover from an explicitly enabled
            # browser or a moved desktop profile on the normal refresh schedule.
            pause = kind == "auth" and not isinstance(exc, KimiAuthError)
            if pause and provider == "kimi":
                # Kimi may have renewed our own session during the failed read.
                # This write should not immediately trigger another renewal.
                signature = _credential_signature(provider)[:1] + signature[1:]
            with self._state_lock:
                retry_after = getattr(exc, "retry_after", 0)
                if provider not in enabled_providers(self.cfg):
                    # A late response cannot re-enable monitoring. Respect an explicit server deadline.
                    if retry_after:
                        self._server_cooldown[provider] = time.monotonic() + retry_after
                    return kind
                setattr(self, _ACCOUNT_FIELDS[provider][1], message)
                self.last_issues[provider] = {"kind": kind, "at": time.time()}
                self._availability.pop(provider, None)
                if pause:
                    self._auth_paused[provider] = signature
                else:
                    self._auth_paused.pop(provider, None)
                self._clear_reset_checks(provider)
                if retry_after:
                    self._server_cooldown[provider] = time.monotonic() + retry_after
                    self._network_retries.pop(provider, None)
                elif kind == "temporary":
                    previous = self._network_retries.get(provider, (0, 0))[1]
                    first, ceiling = (60, antigravity.INTERVAL_SECONDS) if provider == "agy" else (5, 60)
                    delay = min(ceiling, max(first, previous * 2))
                    self._network_retries[provider] = (time.monotonic() + delay, delay)
                else:
                    self._network_retries.pop(provider, None)
            _dbg("%s 获取失败: %s" % (provider, type(exc).__name__))
            return kind

    def _can_read(self, provider, previous_issue, *, manual=False):
        """Recheck after taking the platform lock: an earlier read may just have been rejected."""
        with self._state_lock:
            if provider not in enabled_providers(self.cfg) or (not manual and provider in self._auth_paused):
                return False
            deadline = self._server_cooldown.get(provider)
            if deadline is not None:
                wait = math.ceil(deadline - time.monotonic())
                if wait > 0:
                    if manual:
                        raise RuntimeError(f"服务要求暂缓请求，约 {wait} 秒后自动重试。")
                    return False
                del self._server_cooldown[provider]
            issue = self.last_issues.get(provider)
            # last_issues entries are replaced, never mutated. A fresh click after a denial is allowed.
            return issue is previous_issue or not issue or issue["kind"] not in ("auth", "rate")

    def _schedule_refresh(self, providers=_ACCOUNT_FIELDS):
        """Share one worker per provider, with at most one outstanding follow-up."""
        with self._refresh_lock:
            if self.stop_event.is_set():
                return ()
            enabled = enabled_providers(self.cfg)
            for provider in providers:
                with self._state_lock:
                    if provider not in enabled or provider in self._auth_paused:
                        continue
                    deadline = self._server_cooldown.get(provider)
                    if deadline is not None and deadline > time.monotonic():
                        continue
                    previous_issue = self.last_issues.get(provider)
                if provider in self._refresh_workers:
                    if provider != "agy":
                        self._refresh_pending.add(provider)
                    continue
                worker = threading.Thread(target=self._refresh_worker, args=(provider, previous_issue), daemon=True)
                worker.start()
                self._refresh_workers[provider] = worker
            return tuple(self._refresh_workers.values())

    def _check_auth_changes(self, *, collect=False):
        """Resume denied providers once their login files change. Run on the poll thread."""
        with self._state_lock:
            paused = dict(self._auth_paused)
        if not paused:
            return []
        changed = []
        for provider in enabled_providers(self.cfg):
            if provider not in paused or _credential_signature(provider) == paused[provider]:
                continue
            with self._refresh_lock, self._state_lock:
                if provider not in self._refresh_workers and self._auth_paused.get(provider) is paused[provider]:
                    del self._auth_paused[provider]
                    changed.append(provider)
        if collect:
            return changed
        if changed:
            self._schedule_refresh(changed)

    def _refresh_worker(self, provider, previous_issue):
        while True:
            outcome = None
            try:
                with self._provider_locks[provider]:
                    # Requests made while waiting for a credential operation share the next read.
                    with self._refresh_lock:
                        self._refresh_pending.discard(provider)
                    if not self.stop_event.is_set() and self._can_read(provider, previous_issue):
                        outcome = self._fetch_provider(provider)
                        self._save_cache()
                self._post_ui(self._data_updated)
            except Exception as exc:
                _dbg("%s 刷新任务异常: %s" % (provider, type(exc).__name__), force=True)
            with self._refresh_lock:
                if self.stop_event.is_set() or provider not in self._refresh_pending or outcome in ("auth", "rate"):
                    self._refresh_pending.discard(provider)
                    del self._refresh_workers[provider]
                    return

    def fetch_once(self):
        """Synchronous entry point. The regular timer and UI use nonblocking scheduling."""
        for worker in self._schedule_refresh():
            worker.join()

    def refresh_now(self):
        self._schedule_refresh()

    def _manual_refresh(self):
        now = time.monotonic()
        if now < getattr(self, "_next_manual", 0):
            return
        self._next_manual = now + 5
        self.refresh_now()

    def _reading_accepted(self, provider, data, *, new_connection=False):
        if provider == "agy" or not self.cfg.get("notify_recovery"):
            return
        remaining, tags = _primary_allowance(provider, data, time.time())
        identity = (_credential_signature(provider), tags, _subscription_plan(provider, data))
        with self._state_lock:
            previous = self._availability.pop(provider, None)
            if (remaining is None or not tags or not all(tags) or not self.cfg.get("notify_recovery")
                    or provider not in enabled_providers(self.cfg)):
                return
            current = (identity, remaining > 0)
            self._availability[provider] = current
        if not new_connection and previous == (identity, False) and current[1]:
            self._post_ui(lambda: self._notify_recovery(provider, current))

    def _notify_recovery(self, provider, current):
        with self._state_lock:
            if (not self.cfg.get("notify_recovery") or self._availability.get(provider) is not current
                    or provider not in enabled_providers(self.cfg)):
                return
        self._recovery_notice.show(_ACCOUNT_TITLES[provider])

    def _forget_quota(self, provider):
        with self._state_lock:
            data_field, error_field = _ACCOUNT_FIELDS[provider]
            setattr(self, data_field, None)
            setattr(self, error_field, None)
            self.last_success.pop(provider, None)
            self._pending_cache.pop(provider, None)
            self._cache_owners.pop(provider, None)
            self._cache_proofs.pop(provider, None)
            self.last_issues.pop(provider, None)
            self._clear_reset_checks(provider)
            self._network_retries.pop(provider, None)
            self._server_cooldown.pop(provider, None)
            self._auth_paused.pop(provider, None)
            self._availability.pop(provider, None)

    def _check_one(self, provider, *, new_login=False):
        with self._state_lock:
            previous_issue = self.last_issues.get(provider)
        with self._provider_locks[provider]:
            if new_login:
                self._forget_quota(provider)
                self._save_cache(required=True)
            elif not self._can_read(provider, previous_issue, manual=True):
                return
            self._fetch_provider(provider)
            self._save_cache()

    def _data_updated(self):
        self._update_account_status()
        self.render()

    def _save_cache(self, *, exclude=None, required=False):
        # Serialize snapshot and replacement in the same order. No network or disk I/O under the state lock.
        with self._cache_lock:
            with self._state_lock:
                entries = {p: {"data": getattr(self, fields[0]), "saved_at": self.last_success.get(p),
                               "last_issue": self.last_issues.get(p)}
                           for p, fields in _ACCOUNT_FIELDS.items() if p != exclude and p != "agy"}
                proofs = dict(self._cache_proofs)
                # A fast provider may finish before other workers verify the startup records.
                for provider, pending in self._pending_cache.items():
                    if provider != exclude:
                        entries[provider] = pending
                        proofs[provider] = pending["owner_proof"]
            save_usage_cache(entries, required=required, proofs=proofs)

    def _commit_connection(self, provider, data, persist):
        """Invalidate the previous disk snapshot before changing a verified credential."""
        owner = data.owner if isinstance(data, _Reading) else None
        if data is not None:
            try:
                data = _public_quota(provider, data)
            except (ValueError, OverflowError) as exc:
                raise RuntimeError("套餐额度数据格式异常") from exc
        with self._cache_lock:
            # Keep another provider's concurrent write from restoring this account in between.
            self._save_cache(exclude=provider, required=True)
            try:
                persist()
            except Exception:
                self._save_cache()  # The old credential is still active.
                raise
            if data is None:
                self._forget_quota(provider)
            else:
                self._accept_quota(provider, data, new_connection=True, owner=owner)
                self._save_cache()

    def _clear_reset_checks(self, provider):
        """Caller holds _state_lock. Never carry retry state across a failed read or switch."""
        self._reset_checks.pop(provider, None)
        self._reset_watches.pop(provider, None)

    def _check_resets(self, now, *, collect=False):
        # A deadline is consumed once. Only a successful read can arm another check.
        due = []
        with self._state_lock:
            enabled = enabled_providers(self.cfg)
            for provider, deadline in tuple(self._reset_checks.items()):
                if (provider not in enabled or provider in self._auth_paused
                        or provider in self._server_cooldown or provider in self._network_retries):
                    self._clear_reset_checks(provider)
                    continue
                if deadline > now or self._provider_locks[provider].locked():
                    continue
                watch = self._reset_watches.get(provider)
                current = watch.deadline(now) if watch else deadline
                if current is None:
                    self._clear_reset_checks(provider)
                    continue
                if current > now:
                    self._reset_checks[provider] = current
                    continue
                del self._reset_checks[provider]
                due.append(provider)
        if collect:
            return due
        if due:
            self._schedule_refresh(due)

    def _recover_network(self, now, changed=False, *, collect=False):
        with self._state_lock:
            if changed:
                # A route change is not a reason to replay rejected credentials or rate-limited reads.
                due = [p for p, fields in _ACCOUNT_FIELDS.items() if not getattr(self, fields[1])
                       or self.last_issues.get(p, {}).get("kind") not in ("auth", "rate")]
            else:
                due = [p for p, (deadline, _) in self._network_retries.items() if deadline <= now]
            enabled = enabled_providers(self.cfg)
            due = [p for p in due if p in enabled and p not in self._server_cooldown]
            due.extend(p for p, deadline in self._server_cooldown.items() if p in enabled and deadline <= now)
            for p in due:
                if p in self._network_retries:
                    self._network_retries[p] = (float("inf"), self._network_retries[p][1])
        if collect:
            return due
        if due:
            self._schedule_refresh(due)

    def _poll_seconds(self, provider, now):
        minutes = max(1, self.cfg["interval_minutes"])
        if provider == "agy":
            return max(antigravity.INTERVAL_SECONDS, minutes * 60)
        if not self.cfg.get("smart_refresh"):
            return minutes * 60
        data, error = _ACCOUNT_FIELDS[provider]
        with self._state_lock:
            reading = None if getattr(self, error) else getattr(self, data)
        remaining, _ = _primary_allowance(provider, reading, now)
        return poll_seconds(minutes, True, remaining)

    def poll_loop(self):
        previous = network_signature(_network_route)
        checked = last_tick = time.monotonic()
        last_wall = time.time()
        started = dict.fromkeys(enabled_providers(self.cfg), checked)
        self.refresh_now()
        while not self.stop_event.wait(1):
            now = time.monotonic()
            wall = time.time()
            # Resuming from sleep can leave the network signature unchanged.
            wake = now - last_tick > 15 or wall - last_wall > 15
            last_tick, last_wall = now, wall
            changed = wake
            if wake or now - checked >= 3 or previous[0] != _network_route:
                current = network_signature(_network_route)
                changed = wake or current != previous
                previous, checked = current, now
                resumed = self._check_auth_changes(collect=True)
            else:
                resumed = []
            active = enabled_providers(self.cfg)
            due = set(self._recover_network(now, changed, collect=True))
            due.update(self._check_resets(wall, collect=True))
            due.update(resumed)
            with self._state_lock:
                due.update(self._activated)
                self._activated.clear()
            for p in active:
                if p not in started or now - started[p] >= self._poll_seconds(p, wall):
                    due.add(p)
            started = {p: now if p in due else started[p] for p in active}
            ready = [p for p in active if p in due]
            if ready:
                self._schedule_refresh(ready)

    # ---------- 显示 ----------

    def subscription_sections(self, now=None):
        """只提取订阅详情需要的显示字段，不复制登录数据。"""
        now = time.time() if now is None else now
        mode = self.quota_display()
        kind = "已用" if mode == "used" else "剩余"
        sections = []
        colors = self._provider_palette()["providers"]
        for (provider, title, data, error), color in zip((
                ("codex", "Codex", self.data, self.error),
                ("kimi", "Kimi", self.kimi_data, self.kimi_error),
                ("zcode", "ZCode", self.zcode_data, self.zcode_error),
                ("agy", "Antigravity", getattr(self, "agy_data", None), getattr(self, "agy_error", None))), colors):
            if provider not in enabled_providers(getattr(self, "cfg", {})):
                continue
            data = data or {}
            windows = _display_windows(provider, data)
            monthly = _num(data.get("used_ratio")) if provider == "kimi" else None
            if monthly is not None and not any(w["tag"] == "月" for w in windows):
                windows.append({"tag": "月", "used_percent": monthly * 100,
                                "reset_at": data.get("reset_at")})
            plan = _subscription_plan(provider, data)
            rows, notes = [], []
            for win in windows:
                _, timing, date_label = quota_timing(provider, win, mode, bool(error), now)
                row = {"label": {"5h": "5 小时额度", "w": "每周额度", "月": "月总额度"}.get(
                           win["tag"], str(win["tag"]) + "额度"),
                       "tag": win["tag"], "full_width": win["tag"] == "月",
                       "remaining": _remain(win["used_percent"]),
                       "display_percent": quota_percent(win["used_percent"], mode),
                       "reset": timing, "reset_label": date_label}
                amount, left = _num(win.get("amount")), _num(win.get("amount_left"))
                if win["tag"] == "月":
                    if provider == "kimi":
                        amount, left = _num(data.get("amount")), _num(data.get("amount_left"))
                    elif provider == "zcode" and amount is None:
                        amount, left = _num(data.get("limit")), _num(data.get("remaining"))
                if amount is not None and amount > 0 and left is not None:
                    selected = max(0, amount - left) if mode == "used" else left
                    if provider == "zcode" and mode == "used":
                        used = _num(win.get("amount_used"))
                        selected = max(0, used) if used is not None else max(
                            0, float(Decimal(str(amount)) - Decimal(str(left))))
                    formatter = _fmt_exact_amount if provider == "zcode" else _fmt_amount
                    row["detail"] = "%s %s / %s" % (kind, formatter(selected), formatter(amount))
                    if mode == "used" and win.get("derived_used"):
                        row["detail"] += "（折算）"
                rows.append(row)
            credits = (data.get("credits") or {}) if provider == "codex" else {}
            if credits.get("has_credits") and _num(credits.get("balance")) is not None:
                notes.append("额外点数余额：" + _fmt_amount(_num(credits["balance"])))
            limited = bool((data.get("rate_limit") or {}).get("limit_reached")) if provider == "codex" else False
            if limited:
                notes.append("当前已达到速率上限")
            if provider == "codex" and data:
                notes.extend(_codex_extra_notes(data, mode, now))
                until = _num(data.get("subscription_until"))
                if until is not None and until > now:
                    try:
                        notes.append(datetime.fromtimestamp(until).strftime("订阅到期（登录记录）：%Y-%m-%d %H:%M"))
                    except (OSError, OverflowError, ValueError):
                        notes.append("订阅到期：暂未提供")
                else:
                    notes.append(CODEX_BILLING_ACTION)
            if provider == "kimi" and not error and kimi_month_exhausted(data, now):
                notes.append("订阅月额度已用尽 · 加油包另计")
            compact = getattr(self, "width", 0) < getattr(self, "auto_width", 0)
            squeezed = getattr(self, "width", 0) < getattr(self, "min_width", 0)
            if provider == "agy":
                for group, group_windows in (("Gemini", windows), ("Claude / GPT", data.get("other_windows", ()))):
                    for win in group_windows:
                        period = "5 小时" if win["tag"] == "5h" else "每周"
                        percent = format_percent(quota_percent(win["used_percent"], mode))
                        clock = quota_timing(provider, win, mode, bool(error), now)[0]
                        notes.append(" · ".join(filter(None, (group, period, kind + " " + percent, clock))))
            elif squeezed and provider != "zcode":
                notes.extend(f'{row["label"]} · {kind} {format_percent(row["display_percent"])} · {row["reset"]}'
                             for row in rows if row["tag"] != "月")
            elif compact or (provider == "kimi" and not error and len(windows) > 2 and kimi_month_exhausted(data, now)):
                notes.extend(row["label"] + " · " + row["reset"] for row in rows
                             if row["tag"] != "月" and row["reset"] != "重置时间暂未提供"
                             and not (provider == "zcode" and "滚动恢复" in row["reset"]))
            code_ratio = _num(data.get("code_used_ratio")) if provider == "kimi" else None
            if code_ratio is not None and code_ratio > 0:
                # 这是消耗来源占比，不是可独立取补数的 Kimi Code 额度。
                attribution = "其中 Kimi Code 消耗月总额度的 " + format_percent(quota_percent(code_ratio * 100, "used"))
                month_row = next((row for row in rows if row["tag"] == "月"), None)
                if month_row is not None:
                    month_row["footnote"] = attribution
                else:
                    notes.append(attribution)
            until = _num(data.get("until")) if provider == "zcode" else None
            if until is not None:
                try:
                    notes.append(datetime.fromtimestamp(until).strftime("订阅到期：%Y-%m-%d %H:%M"))
                except (OSError, OverflowError, ValueError):
                    pass
            updated = ""
            saved_at = self.last_success.get(provider)
            if data and saved_at:
                try:
                    updated = datetime.fromtimestamp(saved_at).strftime("最后成功更新 %m-%d %H:%M:%S")
                except (OSError, OverflowError, ValueError):
                    pass
            sections.append({"id": provider, "title": title, "color": color, "plan": plan,
                             "periods": [w["tag"] for w in _taskbar_windows(provider, data)],
                             "windows": rows, "notes": notes, "error": error, "updated": updated,
                             "limited": limited, "display_mode": mode})
        return sections

    def render(self):
        if self._interaction_active():
            self._render_pending = True
            return
        self._render_pending = False
        self._draw_meter()
        self.anchor()

    def _sync_taskbar_dpi(self, user32, shell):
        get_dpi = getattr(user32, "GetDpiForWindow", None)
        dpi = get_dpi(shell) if get_dpi else 0
        if not dpi or dpi == getattr(self, "_taskbar_dpi", None):
            return
        self._taskbar_dpi = dpi
        if abs(float(self.root.tk.call("tk", "scaling")) * 72 - dpi) > 1:
            self.root.tk.call("tk", "scaling", dpi / 72)
            # Reapply point sizes only once at a DPI transition. Tk may retain the
            # old pixel metrics of fonts created before the scaling change.
            for font in (self.font, self.font_top, self.font_seg, self.font_cd):
                font.configure(size=font.cget("size"))
        self._font_layout_key = None

    def _tray_edge(self, user32, shell, rect):
        key = (shell, rect.left, rect.top, rect.right, rect.bottom, getattr(self, "_taskbar_dpi", None))
        edge = tray_left(user32, shell, rect)
        if edge is not None:
            self._tray_anchor = (key, edge)
            return edge
        if getattr(self, "_tray_anchor", None) and self._tray_anchor[0] == key:
            return self._tray_anchor[1]
        # No usable tray yet on this host. Leave a scaled gap for the clock and
        # notification controls until the next anchor check sees their real bounds.
        self._tray_anchor = None
        return rect.right - 4 * self.tb_h

    def anchor(self):
        """Keep the meter inside the taskbar and place it immediately before the tray."""
        if self._interaction_active():
            return
        try:
            user32 = self.canvas.u if isinstance(self.canvas, TaskbarCanvas) else ctypes.windll.user32
            host = taskbar_bounds(user32)
            if not host:
                return
            shell, rect = host
            self.tb_h = rect.bottom - rect.top
            self._sync_taskbar_dpi(user32, shell)
            if self._apply_font_size() and hasattr(self, "seg_windows"):
                self._measure_rows()
            right_edge = self._tray_edge(user32, shell, rect)
            host_key = (shell, rect.left, rect.top, rect.right, rect.bottom, getattr(self, "_taskbar_dpi", 0))
            probe = getattr(self, "_taskbar_probe", None)
            sample, spans = probe.read(host_key) if probe is not None else (None, None)
            if not hasattr(self, "_taskbar_layout"):
                self._taskbar_layout = TaskbarLayout()
            placement = self._taskbar_layout.place(
                rect.left, right_edge, spans, getattr(self, "_preferred_width", self.width),
                getattr(self, "min_width", self.width), int(self.cfg["offset_x"]), host=host_key, sample=sample)
            if placement is None:
                if isinstance(self.canvas, TaskbarCanvas):
                    self.canvas.park(True)
                return
            self.screen_x, fitted_width = placement
            if hasattr(self, "_preferred_width"):
                self._fit_width(fitted_width)
            self.screen_y = rect.top
            geometry = (self.width, self.tb_h, self.screen_x, rect.top)
            if geometry != getattr(self, "_anchor_geometry", None):
                if hasattr(self.canvas, "set_geometry"):
                    self.canvas.set_geometry(*geometry)
                else:
                    self.root.geometry("%dx%d+%d+%d" % geometry)
                self._anchor_geometry = geometry
            self._layout_rows(self.tb_h)
            if isinstance(self.canvas, TaskbarCanvas):
                self.canvas.park(False)
        except Exception:
            import traceback
            _dbg("anchor 异常:\n" + traceback.format_exc(), force=True)
            if isinstance(self.canvas, TaskbarCanvas) and not self.canvas.hwnd:
                raise

    def _interaction_active(self):
        """菜单、弹出选择器和可交互窗口打开时，延后内容与布局更新。"""
        if getattr(self, "_menu_active", False):
            return True
        try:
            if self.root.tk.call("grab", "current", self.root._w):
                return True
            if any(isinstance(child, tk.Toplevel) and child.state() == "normal"
                   for child in self.root.winfo_children()):
                return True
        except (AttributeError, tk.TclError):
            pass
        return native_menu_active()

    def _post_ui(self, callback):
        if not self.stop_event.is_set():
            self._ui_queue.put(callback)

    def _host_ready(self):
        self._anchor_geometry = None
        self.render()

    def _native_tick(self):
        if self.stop_event.is_set():
            return
        try:
            for _ in range(64):
                try:
                    callback = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                callback()
                if self.stop_event.is_set():
                    return
            self.canvas.poll_events()
        except Exception:
            import traceback
            _dbg("界面队列异常:\n"+traceback.format_exc(), force=True)
        finally:
            if not self.stop_event.is_set():
                self.root.after(25, self._native_tick)

    # ---------- 菜单 / 自启 ----------

    def update_menu_details(self):
        if self._menu_detail_count:
            self.menu.delete(0, self._menu_detail_count-1)
        rows = subscription_menu_rows(self.subscription_sections())
        for index, row in enumerate(rows):
            if row is None:
                self.menu.insert_separator(index)
            else:
                text, heading = row
                if not heading and text == CODEX_BILLING_ACTION:
                    self.menu.insert_command(index, label="  " + text, command=self.open_codex_billing)
                    continue
                self.menu.insert_command(index, label=text if heading else "  "+text,
                                         state="disabled", font=("Microsoft YaHei UI", 9,
                                                                  "bold" if heading else "normal"))
        self._menu_detail_count = len(rows)

    def show_menu(self, event):
        if getattr(self, "_menu_active", False):
            return
        self._menu_active = True
        try:
            self._show_menu(event)
        finally:
            self._menu_active = False
            if getattr(self, "_render_pending", False) and not self.stop_event.is_set():
                self.root.after_idle(self._resume_render)

    def _show_menu(self, event):
        self.update_menu_details()
        self.autostart_var.set(self.autostart_enabled())
        try:
            # 先把本窗口设为前台：菜单才能压在最上层，且点别处能正常收起
            native, wrapper = make_passive_window(self.root)
            if native is not None:
                native.SetForegroundWindow.argtypes = [ctypes.c_void_p]
                native.SetForegroundWindow.restype = ctypes.c_int
                native.SetForegroundWindow(wrapper)
        except Exception:
            pass
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                self.menu.grab_release()
            except tk.TclError:
                pass

    @staticmethod
    def autostart_enabled():
        return os.path.exists(STARTUP_VBS)

    def show_account_settings(self):
        window = self._account_window
        if window is not None and window.winfo_exists():
            window.lift()
            return
        window = self._account_window = tk.Toplevel(self.root)
        window.withdraw()
        window.transient(self.root)
        window.title("TokenDuck · 账户与登录")
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=(16, 10))
        panel.pack(fill="both", expand=True)
        self._account_status_vars, self._account_badges, self._account_buttons = {}, {}, {}
        allow_browser = self._browser_option = tk.BooleanVar(window, value=self.cfg["allow_browser_import"])

        def browser_toggled():
            if not allow_browser.get() and self.cfg["allow_browser_import"]:
                try:
                    self._save_browser_option(False)
                except OSError:
                    allow_browser.set(True)
                    self._account_notices["kimi"] = "浏览器权限修改失败，请检查设置目录。"
                    self._update_account_status()

        body_font = tkfont.nametofont("TkDefaultFont")
        line_height = body_font.metrics("linespace")
        detail_width = max(body_font.measure("0") * 60, body_font.measure("订阅") * 20)
        for provider, title in _ACCOUNT_TITLES.items():
            box = ttk.Frame(panel, padding=(0, 6))
            box.pack(fill="x")
            heading = ttk.Frame(box)
            heading.pack(fill="x")
            ttk.Label(heading, text=title, font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
            badge = self._account_badges[provider] = tk.StringVar(window)
            ttk.Label(heading, textvariable=badge).pack(side="left", padx=(9, 0))
            methods = ttk.Menubutton(heading, text="连接方式", direction="below", takefocus=True)
            methods.pack(side="right")
            menu = tk.Menu(methods, tearoff=False)
            methods.configure(menu=menu)
            for key in ("<Return>", "<Down>"):
                methods.bind(key, lambda event: event.widget.event_generate("<<Invoke>>") or "break")
            primary = ttk.Button(heading, text="验证连接", width=10,
                                 command=lambda p=provider: self._account_primary(p))
            primary.pack(side="right", padx=(6, 5))
            self._account_buttons[provider] = (primary, methods)
            detail = self._account_status_vars[provider] = tk.StringVar(window)
            area = ttk.Frame(box, width=detail_width, height=line_height * 3 + 3)
            area.pack(fill="x", pady=(3, 0))
            area.pack_propagate(False)
            ttk.Label(area, textvariable=detail, wraplength=detail_width, justify="left").pack(anchor="w")
            if provider == "codex":
                menu.add_command(label="查看 ChatGPT 账单…", command=self.open_codex_billing)
                menu.add_command(label="官方登录…", command=self.connect_codex)
            elif provider == "agy":
                menu.add_command(label="官方 CLI 安装与登录指南…",
                                 command=lambda: self._open_login_link("agy", antigravity.CLI_GUIDE))
                menu.add_command(label="官方额度查询说明…",
                                 command=lambda: self._open_login_link("agy", antigravity.USAGE_GUIDE))
            else:
                if provider == "kimi":
                    menu.add_command(label="连接 / 切换", command=lambda: self.rebind_kimi(allow_browser.get()))
                label, target = desktop_login_link(provider)
                menu.add_command(label=label, command=lambda p=provider, t=target: self._open_login_link(p, t))
                menu.add_command(label="Kimi Code key…" if provider == "kimi" else "套餐 key…",
                                 command=lambda p=provider: self.configure_key(p))
            if provider == "kimi":
                menu.add_separator()
                menu.add_checkbutton(label="桌面端无登录时允许读取浏览器（连接成功后记住）",
                                     variable=allow_browser, command=browser_toggled)
            ttk.Separator(panel).pack(fill="x")
        footer = ttk.Frame(panel)
        footer.pack(fill="x", pady=(6, 0))
        close = ttk.Button(footer, text="完成", width=7, command=window.destroy)
        close.pack(side="right")
        width = max(detail_width - close.winfo_reqwidth() - 10, 1)
        note = ttk.Frame(footer, width=width, height=line_height * 3 + 3)
        note.pack(side="left", fill="x", expand=True)
        note.pack_propagate(False)
        self._account_notice_text = tk.StringVar(window)
        ttk.Label(note, textvariable=self._account_notice_text, wraplength=width, justify="left").pack(anchor="w")
        self._update_account_status()
        self._load_account_sources()
        window.deiconify()

    def _account_primary(self, provider):
        if provider == "codex" and self._codex_login is not None:
            self._cancel_codex_login()
        else:
            self.verify_account(provider)

    def _open_login_link(self, provider, target):
        try:
            os.startfile(target)
        except OSError:
            self._account_notices[provider] = "打开失败，请从开始菜单打开官方客户端后再验证。"
            self._update_account_status()

    def _load_account_sources(self):
        window = self._account_window
        if window is None or not window.winfo_exists():
            return
        if not {"kimi", "zcode"}.intersection(enabled_providers(self.cfg)):
            self._account_sources = {}
            self._source_ticket = None
            return
        # DPAPI can wait on another process. Keep this work off the Tk thread.
        ticket = self._source_ticket = object()

        def loaded(labels):
            if self._source_ticket is ticket:
                self._source_ticket = None
                self._account_sources = labels
                self._update_account_status()

        def read():
            try:
                labels = ACCOUNT_STORE.connection_labels()
            except (OSError, CredentialStoreError):
                labels = dict.fromkeys(("kimi", "zcode"), "暂时无法读取加密凭证")
            self._post_ui(lambda: loaded(labels))

        threading.Thread(target=read, daemon=True).start()

    def _update_account_status(self):
        window = getattr(self, "_account_window", None)
        if window is None or not window.winfo_exists():
            return
        for provider, (data_field, error_field) in _ACCOUNT_FIELDS.items():
            if provider not in enabled_providers(self.cfg):
                self._account_badges[provider].set("未监控")
                self._account_status_vars[provider].set("在“显示与刷新设置”中勾选此平台后即可连接。")
                for button in self._account_buttons[provider]:
                    button.state(["disabled"])
                continue
            error = getattr(self, error_field)
            data = getattr(self, data_field)
            stamp = self.last_success.get(provider)
            source = {"codex": "官方 Codex 登录", "agy": "官方 CLI · 常规刷新至少间隔 15 分钟"}.get(
                provider, self._account_sources.get(provider, ""))
            verified = datetime.fromtimestamp(stamp).strftime("最近读取 %m-%d %H:%M:%S") if stamp else ""
            plan = _subscription_plan(provider, data) if stamp else ""
            metadata = " · ".join(filter(None, (plan, source, verified)))
            busy = self._account_busy.get(provider)
            issue = self.last_issues.get(provider)
            if busy:
                badge, detail = "进行中", busy
            elif error == "上次记录，等待刷新":
                badge, detail = "待验证", "上次记录，正在等候刷新。"
            elif error:
                badge = ISSUE_LABELS[issue["kind"]] if issue else "待重试"
                detail = error
                if provider in self._auth_paused and provider != "agy":
                    detail = "等待登录更新，可手动验证。 " + detail
            elif stamp and not _display_windows(provider, data):
                badge, detail = "暂无额度", "服务已响应，当前未提供额度窗口。"
            elif stamp:
                badge, detail = "已连接", ""
                if issue:
                    when = datetime.fromtimestamp(issue["at"]).strftime("%m-%d %H:%M")
                    detail = "上次异常 " + when + " · " + ISSUE_LABELS[issue["kind"]]
            else:
                badge, detail = "待连接", _LOGIN_HINTS[provider]
            self._account_badges[provider].set(badge)
            self._account_status_vars[provider].set("\n".join(filter(None, (metadata, detail))))
            primary, methods = self._account_buttons[provider]
            cancellable = provider == "codex" and self._codex_login is not None and not self._codex_login[1].is_set()
            primary.configure(text="取消本次登录" if cancellable else "验证连接")
            primary.state(["disabled"] if busy and not cancellable else ["!disabled"])
            methods.state(["disabled"] if busy else ["!disabled"])
        last = next(reversed(self._account_notices), None)
        note = (f"{_ACCOUNT_TITLES[last]} 上次操作 · {self._account_notices[last]}"
                if last else "身份验证在官方客户端或网页完成。")
        self._account_notice_text.set(note)

    def _account_action(self, provider, progress, operation, done=None):
        """One interactive operation per provider, including across dialog close/reopen."""
        if provider in self._account_busy or provider not in enabled_providers(self.cfg):
            return
        self._account_busy[provider] = progress
        self._account_notices.pop(provider, None)
        if done:
            # Keep callbacks that own Tk variables alive on the UI thread through shutdown.
            self._account_callbacks[provider] = done
        self._update_account_status()

        def work():
            error = None
            try:
                operation()
            except RuntimeError as exc:
                error = str(exc)
            except Exception as exc:
                error = "操作未完成，请重试（%s）" % type(exc).__name__
            self._post_ui(lambda: self._finish_account_action(provider, error))

        threading.Thread(target=work, daemon=True).start()

    def _finish_account_action(self, provider, error):
        self._account_busy.pop(provider, None)
        if error:
            self._account_notices[provider] = error
        done = self._account_callbacks.pop(provider, None)
        if done:
            done(error)
        if not error and provider in ("kimi", "zcode"):
            self._load_account_sources()
        self._data_updated()

    def verify_account(self, provider):
        self._account_action(provider, "正在读取这个平台的订阅额度…", lambda: self._check_one(provider))

    def _save_browser_option(self, enabled):
        settings = dict(self.cfg, allow_browser_import=enabled)
        save_config(settings)
        self.cfg.update(settings)

    def configure_key(self, provider):
        if provider in self._account_busy:
            return
        window = tk.Toplevel(self._account_window)
        window.transient(self._account_window)
        window.title("设置 " + ("Kimi Code" if provider == "kimi" else "GLM Coding Plan") + " key")
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="套餐 key", font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        ttk.Label(panel, text="验证额度成功后，使用 Windows 当前用户加密保存。").pack(anchor="w", pady=(3, 8))
        sites_by_label = {"BigModel 套餐 key": "bigmodel", "Z.ai 套餐 key": "zai"}
        known_site = sites_by_label.get(self._account_sources.get(provider), "") if self._source_ticket is None else ""
        site = tk.StringVar(window, value=known_site)
        controls = []
        if provider == "zcode":
            sites = ttk.Frame(panel)
            sites.pack(anchor="w", pady=(0, 8))
            ttk.Label(sites, text="key 所属站点").pack(side="left", padx=(0, 8))
            for site_id, name in (("bigmodel", "智谱 BigModel"), ("zai", "Z.ai")):
                radio = ttk.Radiobutton(sites, text=name, value=site_id, variable=site)
                radio.pack(side="left", padx=(0, 8))
                controls.append(radio)
        entry = ttk.Entry(panel, width=44, show="●")
        entry.pack(fill="x")
        status = tk.StringVar(window)
        ttk.Label(panel, textvariable=status, wraplength=350).pack(anchor="w", pady=(4, 0))
        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=(8, 0))

        def save(remove=False):
            if provider in self._account_busy:
                return
            selected_site = site.get()
            if provider == "zcode" and not remove and selected_site not in ("bigmodel", "zai"):
                status.set("请先选择这个 key 所属的站点。")
                return
            key = entry.get().strip()
            if not remove and not key:
                status.set("请填写已有套餐的 key。")
                entry.focus_set()
                return
            progress = "正在移除手动 key 并检查本机连接…" if remove else "正在验证套餐 key…"
            entry.delete(0, "end")
            for control in controls:
                control.state(["disabled"])
            status.set(progress)

            def finish(error):
                if window.winfo_exists():
                    if error:
                        status.set(error)
                        for control in controls:
                            control.state(["!disabled"])
                        entry.focus_set()
                    else:
                        window.destroy()

            self._account_action(provider, progress, lambda: self._change_key(provider, key, selected_site, remove), finish)

        remove_button = ttk.Button(buttons, text="移除手动 key", command=lambda: save(True))
        remove_button.pack(side="left")
        submit = ttk.Button(buttons, text="验证并保存", command=save)
        submit.pack(side="right")
        controls.extend((entry, remove_button, submit))
        if provider == "zcode":
            def update_destination(*_):
                name = {"zai": "Z.ai", "bigmodel": "BigModel"}.get(site.get())
                submit.configure(text=f"在 {name} 验证并保存" if name else "选择站点后验证")
                submit.state(["!disabled"] if name else ["disabled"])
            for radio in sites.winfo_children():
                if isinstance(radio, ttk.Radiobutton):
                    radio.configure(command=update_destination)
            update_destination()
        entry.bind("<Return>", lambda _event: save())
        window.grab_set()
        entry.focus_set()

    def _change_key(self, provider, key, site, remove):
        field = "kimi_api_key" if provider == "kimi" else "zcode_key"
        with self._provider_locks[provider]:
            if remove:
                changes = {"kimi_auth_mode": "web"} if provider == "kimi" else {}
                self._commit_connection(provider, None, lambda: ACCOUNT_STORE.update(changes, remove=(field,)))
                self._fetch_provider(provider)
                self._save_cache()
            else:
                if provider == "kimi":
                    data = _fetch_kimi_by_api_key(key)
                    changes = {field: key, "kimi_auth_mode": "key"}
                else:
                    if site not in ("zai", "bigmodel"):
                        raise RuntimeError("请先选择套餐 key 所属站点。")
                    root = "https://api.z.ai" if site == "zai" else "https://open.bigmodel.cn"
                    wins, level, name, until = _fetch_zcode_monitor(credential=(key, root))
                    if not wins:
                        raise RuntimeError("未读到套餐额度，请检查站点和 key 后重试。")
                    data = _Reading({"windows": wins, "level": level, "plan_name": name, "until": until},
                                    _source_id("glm-plan", root, key))
                    changes = {field: {"key": key, "site": site}}
                self._commit_connection(provider, data, lambda: ACCOUNT_STORE.update(changes))

    def open_codex_billing(self):
        try:
            os.startfile(CODEX_BILLING_URL)
        except OSError:
            window = self._account_window
            parent = window if window is not None and window.winfo_exists() else self.root
            messagebox.showerror("打开账单失败", "请在浏览器打开 chatgpt.com，进入设置 → 账单。",
                                 parent=parent)

    def _check_interrupted_codex_login(self, previous):
        """The official CLI can change its login file even when it exits unsuccessfully."""
        with self._provider_locks["codex"]:
            try:
                current = _codex_login_identity(_read_codex_login())
            except TemporaryQuotaError as exc:
                # The official client may still be saving the same account.
                with self._state_lock:
                    self.error = str(exc)
                    self.last_issues["codex"] = {"kind": "temporary", "at": time.time()}
                self._save_cache()
                return
            except QuotaAuthError:
                current = None
            if current is not None and current == previous:
                return
            self._forget_quota("codex")
            with self._state_lock:
                self.error = ("Codex 登录已变更，请验证当前账号。" if current else
                              "未找到可用的 Codex 登录，请在官方客户端确认登录。")
                self.last_issues["codex"] = {"kind": "auth", "at": time.time()}
            self._save_cache(required=True)

    def connect_codex(self):
        if "codex" in self._account_busy:
            return
        official = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "OpenAI", "Codex", "bin", "codex.exe")
        command = official if os.path.isfile(official) else shutil.which("codex.exe")
        if not command:
            self._account_notices["codex"] = "未找到官方 Codex CLI。安装后可点“官方登录”，已有登录可直接验证。"
            self._update_account_status()
            if messagebox.askokcancel("安装 Codex CLI", "打开官方 Codex CLI 安装指南？", parent=self._account_window):
                self._open_login_link("codex", "https://developers.openai.com/codex/cli/")
            return

        existing = os.path.exists(AUTH_PATH)
        prompt = ("本机已有 Codex 登录记录。重新登录可能中断正在运行的 Codex 会话，取消后也可能需要重新授权。"
                  "\n\n只查到期日可选“查看 ChatGPT 账单”。重新登录不保证更新订阅日期。\n\n确定要在浏览器重新登录吗？"
                  if existing else "将启动官方 CLI 并在浏览器登录。此操作可能改变本机 Codex 登录状态。继续吗？")
        if not messagebox.askokcancel("Codex 官方登录", prompt, default="cancel", parent=self._account_window):
            return
        if not existing and os.path.exists(AUTH_PATH):
            self.verify_account("codex")
            return
        cancelled = threading.Event()
        attempt = self._codex_login = [None, cancelled]

        def verifying():
            if self._codex_login is attempt:
                self._codex_login = None
                self._account_busy["codex"] = "官方登录已完成，正在验证额度…"
                self._update_account_status()

        def login():
            previous = None
            if existing:
                try:
                    previous = _codex_login_identity(_read_codex_login())
                except (TemporaryQuotaError, QuotaAuthError):
                    pass
            if cancelled.is_set():
                raise RuntimeError("已取消本次官方登录。")
            try:
                process = subprocess.Popen([command, "login"], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                raise RuntimeError("未能启动官方 Codex CLI，请检查安装后重试。") from exc
            attempt[0] = process
            try:
                if cancelled.is_set() and process.poll() is None:
                    process.terminate()
                try:
                    code = process.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("官方登录已超时，可以重新发起登录。")
                if cancelled.is_set():
                    raise RuntimeError("已取消本次官方登录。")
                if code:
                    raise RuntimeError("官方登录未完成。可以重新登录，或验证现有连接。")
            except (OSError, RuntimeError):
                if existing or os.path.exists(AUTH_PATH):
                    self._check_interrupted_codex_login(previous)
                raise
            self._post_ui(verifying)
            self._check_one("codex", new_login=True)

        def finished(_error):
            if self._codex_login is attempt:
                self._codex_login = None

        self._account_action("codex", "请在官方浏览器页面完成登录。返回后会自动验证额度。", login, finished)

    def _cancel_codex_login(self):
        if self._codex_login is None:
            return
        process, cancelled = self._codex_login
        if cancelled.is_set() or (process is not None and process.poll() is not None):
            return
        cancelled.set()
        try:
            if process is not None:
                process.terminate()
        except OSError:
            if process.poll() is None:
                cancelled.clear()
                self._account_notices["codex"] = "未能取消本次登录，可稍后重试。"
        if not self.stop_event.is_set():
            self._update_account_status()

    def rebind_kimi(self, allow_browser=None):
        def connect():
            with self._provider_locks["kimi"]:
                try:
                    connect_kimi_account(allow_browser, commit=lambda data, persist:
                                         self._commit_connection("kimi", data, persist))
                except (RuntimeError, OSError) as exc:
                    reason = str(exc) if isinstance(exc, RuntimeError) else "请检查网络后重试"
                    raise RuntimeError("连接失败，已保留原绑定。" + reason) from exc

        def remember(error):
            if error or allow_browser is None or self.cfg["allow_browser_import"] == allow_browser:
                return
            try:
                self._save_browser_option(allow_browser)
            except OSError:
                self._account_notices["kimi"] = "账号已连接，浏览器选项保存失败，请检查设置目录。"
            else:
                if self._account_window is not None and self._account_window.winfo_exists():
                    self._browser_option.set(allow_browser)

        self._account_action("kimi", "正在验证目标账号的订阅额度…", connect, remember)

    def _apply_monitoring(self, settings):
        previous = enabled_providers(self.cfg)
        current = enabled_providers(settings)
        network_changed = any(self.cfg.get(key) != settings.get(key)
                              for key in ("network_mode", "proxy_address"))
        notify_changed = self.cfg.get("notify_recovery") != settings["notify_recovery"]
        with self._state_lock:
            if notify_changed:
                self._availability.clear()
            self.cfg.update(settings)
            self._activated.update(set(current) - set(previous))
            for provider in set(previous) ^ set(current):
                self._availability.pop(provider, None)
                self._clear_reset_checks(provider)
                self._network_retries.pop(provider, None)
                data, error = _ACCOUNT_FIELDS[provider]
                setattr(self, data, None)
                setattr(self, error, "请确认登录后验证连接。" if provider in self._auth_paused else None)
                self.last_success.pop(provider, None)
                self._pending_cache.pop(provider, None)
                self._cache_owners.pop(provider, None)
                self._cache_proofs.pop(provider, None)
                self._account_notices.pop(provider, None)
        if network_changed:
            _configure_network(settings)
        if (notify_changed and not settings["notify_recovery"]) or previous != current:
            self._recovery_notice.close()
        if current != previous:
            self._update_account_status()
            self._load_account_sources()

    def show_display_settings(self, hidden=False):
        window = getattr(self, "_settings_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            return
        window = self._settings_window = tk.Toplevel(self.root)
        window.withdraw()
        window.transient(self.root)
        window.title("TokenDuck · 显示与刷新设置")
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        ttk.Label(panel, text="任务栏预览", font=("Microsoft YaHei UI", 11, "bold")).grid(
            row=0, column=0, sticky="w")
        caption = ttk.Label(panel, anchor="e", width=43)
        caption.grid(row=0, column=1, sticky="e")
        preview = self._settings_preview = MeterPreview(panel, self, caption)
        preview.strip.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(7, 6))

        enabled = enabled_providers(self.cfg)
        switches = {p: tk.BooleanVar(window, value=p in enabled) for p in PROVIDERS}
        ttk.Label(panel, text="监控平台").grid(row=2, column=0, sticky="w")
        platforms = ttk.Frame(panel)
        platforms.grid(row=2, column=1, sticky="e", pady=(0, 6))
        self._settings_providers = {}

        def selected():
            return [p for p, variable in switches.items() if variable.get()]

        def select_providers():
            active = selected()
            for provider, button in self._settings_providers.items():
                button.state(["disabled"] if active == [provider] else ["!disabled"])
            preview.update(enabled_providers=active)
            sync_width()

        for provider, title in zip(PROVIDERS, ("Codex", "Kimi", "GLM", "Antigravity")):
            button = ttk.Checkbutton(platforms, text=title, variable=switches[provider], command=select_providers)
            button.pack(side="left", padx=(9, 0))
            self._settings_providers[provider] = button
        mode = tk.StringVar(window, value=self.quota_display())
        ttk.Label(panel, text="额度显示").grid(row=3, column=0, sticky="w")
        choices = ttk.Frame(panel)
        choices.grid(row=3, column=1, sticky="e")
        ttk.Style(window).configure("Quota.Toolbutton", padding=(10, 5))
        self._settings_mode_buttons = {}
        for label, value in (("剩余额度", "remaining"), ("已用额度", "used")):
            button = ttk.Radiobutton(choices, text=label, variable=mode, value=value,
                                     style="Quota.Toolbutton", command=lambda: preview.update(quota_display=mode.get()))
            button.pack(side="left", padx=(5, 0))
            self._settings_mode_buttons[value] = button

        ttk.Label(panel, text="显示样式").grid(row=4, column=0, sticky="w", pady=(6, 4))
        style = tk.StringVar(window, value=self.cfg.get("meter_style", "auto"))
        styles = ttk.Frame(panel)
        styles.grid(row=4, column=1, sticky="e", pady=(6, 4))
        self._style_buttons = {}

        def change_style():
            preview.update(meter_style=style.get())
            sync_width()

        for key, title in METER_STYLES.items():
            button = ttk.Radiobutton(styles, text=title, variable=style, value=key,
                                     style="Quota.Toolbutton", command=change_style)
            button.pack(side="left", padx=(4, 0))
            self._style_buttons[key] = button
        picker = self._settings_palette = PalettePicker(
            panel, self.bg, self.cfg["palette"], self.cfg["custom_colors"],
            on_change=lambda scheme, inks: preview.update(palette=scheme, custom_colors=inks))
        picker.grid(row=5, column=0, columnspan=2, sticky="ew")
        ttk.Label(panel, text="点击色块可单独选色。余量 ≤25% 提醒，≤10% 显红色。").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(5, 7))

        values = self._settings_fields = {}
        traces = []
        width_panel = ttk.Frame(panel)
        width_panel.grid(row=7, column=0, columnspan=2, sticky="ew", pady=4)
        width_panel.columnconfigure(1, weight=1)
        ttk.Label(width_panel, text="显示宽度").grid(row=0, column=0, sticky="w")
        automatic = tk.BooleanVar(window, value=not self.cfg.get("meter_width"))
        slider_value = tk.DoubleVar(window)
        pixels = values["meter_width"] = tk.StringVar(window)
        syncing_width = False

        def sync_width():
            nonlocal syncing_width
            syncing_width = True
            try:
                for widget in (slider, width_entry):
                    widget.configure(from_=preview.min_width, to=preview.max_width)
                slider_value.set(preview.width)
                pixels.set(str(preview.width))
            finally:
                syncing_width = False

        def move_width(value):
            if not syncing_width:
                pixels.set(str(round(float(value))))

        def edit_width(*_):
            if syncing_width:
                return
            automatic.set(False)
            try:
                width = int(pixels.get())
            except ValueError:
                return
            if preview.min_width <= width <= preview.max_width:
                slider_value.set(width)
                preview.update(meter_width=width)

        def toggle_width():
            preview.update(meter_width=0 if automatic.get() else preview.width)
            sync_width()

        slider = self._width_slider = ttk.Scale(width_panel, orient="horizontal", variable=slider_value,
                                               command=move_width)
        slider.grid(row=0, column=1, sticky="ew", padx=(16, 9))
        width_entry = self._width_entry = ttk.Spinbox(width_panel, width=6, textvariable=pixels, justify="center")
        width_entry.grid(row=0, column=2)
        ttk.Label(width_panel, text="像素").grid(row=0, column=3, padx=(5, 12))
        self._width_auto = ttk.Checkbutton(width_panel, text="自动", variable=automatic, command=toggle_width)
        self._width_auto.grid(row=0, column=4)
        traces.append((pixels, pixels.trace_add("write", edit_width)))
        select_providers()
        fields = (("data_font_size", "额度字号", "pt", 6, 14),
                  ("offset_x", "与托盘的间距", "像素", 0, 10000),
                  ("interval_minutes", "自动刷新间隔", "分钟", 1, 1440))

        def adjust(key, lo, hi):
            try:
                value = int(values[key].get())
            except ValueError:
                return
            if lo <= value <= hi:
                preview.update(**{key: value})
                if key == "data_font_size":
                    sync_width()

        for row, (key, label, unit, lo, hi) in enumerate(fields, 8):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", pady=4)
            box = ttk.Frame(panel)
            box.grid(row=row, column=1, sticky="e")
            variable = values[key] = tk.StringVar(window, value=str(self.cfg.get(key, DEFAULT_CONFIG[key])))
            spin = ttk.Spinbox(box, from_=lo, to=hi, width=9, textvariable=variable, justify="center")
            spin.pack(side="left")
            ttk.Label(box, text=unit, width=5).pack(side="left", padx=(8, 0))
            if key != "interval_minutes":
                token = variable.trace_add("write", lambda *_, k=key, low=lo, high=hi: adjust(k, low, high))
                traces.append((variable, token))

        options = ttk.Frame(panel)
        options.grid(row=11, column=0, columnspan=2, sticky="ew", pady=(6, 7))
        self._settings_options = {}
        flags = {}
        for key, label in (("smart_refresh", "智能刷新（按余量调整间隔）"),
                           ("notify_recovery", "额度耗尽后恢复时提醒")):
            flags[key] = tk.BooleanVar(window, value=self.cfg.get(key, False))
            button = ttk.Checkbutton(options, text=label, variable=flags[key])
            button.pack(side="left" if key == "smart_refresh" else "right")
            self._settings_options[key] = button
        network = tk.StringVar(window, value=self.cfg["network_mode"])
        address = tk.StringVar(window, value=self.cfg["proxy_address"])
        ttk.Label(panel, text="网络连接").grid(row=12, column=0, sticky="w", pady=(9, 4))
        routing = ttk.Frame(panel)
        routing.grid(row=12, column=1, sticky="e", pady=(9, 4))
        ttk.Label(panel, text="HTTP 代理地址").grid(row=13, column=0, sticky="w", pady=4)
        entry = self._proxy_entry = ttk.Entry(panel, textvariable=address, width=26)
        entry.grid(row=13, column=1, sticky="e")
        hint = ttk.Label(panel, width=48)
        hint.grid(row=14, column=0, columnspan=2, sticky="w", pady=(2, 0))

        def update_network():
            choice = network.get()
            entry.state(["!disabled"] if choice == "custom" else ["disabled"])
            hint.configure(text={"auto": "跟随 Windows 代理设置，换网后自动刷新。",
                                 "direct": "直接连接各平台的额度服务。",
                                 "custom": "填写主机和端口，例如 127.0.0.1:7890。"}[choice])

        self._network_buttons = {}
        for key, label in (("auto", "自动"), ("direct", "直连"), ("custom", "指定代理")):
            button = ttk.Radiobutton(routing, variable=network, value=key, text=label,
                                     style="Quota.Toolbutton", command=update_network)
            button.pack(side="left", padx=(4, 0))
            self._network_buttons[key] = button
        update_network()

        def apply():
            if any(p not in selected() for p in self._account_busy):
                messagebox.showinfo("账户操作进行中", "请等待当前验证完成或取消登录后再停用平台。", parent=window)
                return
            settings = dict(self.cfg, quota_display=mode.get(), palette=picker.scheme.get(),
                            meter_style=style.get(),
                            enabled_providers=selected(), **{k: v.get() for k, v in flags.items()},
                            custom_colors=list(picker.custom), network_mode=network.get())
            settings["meter_width"] = 0
            if not automatic.get():
                try:
                    width = int(pixels.get())
                    if not preview.min_width <= width <= preview.max_width:
                        raise ValueError()
                except ValueError:
                    messagebox.showinfo("请检查宽度", f"请填写 {preview.min_width} 至 {preview.max_width} 之间的整数，或勾选自动。",
                                        parent=window)
                    width_entry.focus_set()
                    return
                # Saving unrelated controls must not replace a preference temporarily
                # constrained by the current font, DPI or quota labels.
                settings["meter_width"] = preview.cfg["meter_width"] or width
            if network.get() == "custom":
                try:
                    settings["proxy_address"] = proxy_address(address.get())
                except ValueError:
                    messagebox.showinfo("请检查代理", "请输入主机和端口，如 127.0.0.1:7890。请勿填写密码。", parent=window)
                    entry.focus_set()
                    return
            for key, label, _, lo, hi in fields:
                try:
                    n = int(values[key].get())
                    if not lo <= n <= hi:
                        raise ValueError()
                except ValueError:
                    messagebox.showinfo("请检查设置", f"{label}应为 {lo} 至 {hi} 之间的整数。", parent=window)
                    return
                settings[key] = n
            try:
                save_config(settings)
            except OSError:
                messagebox.showerror("未能保存", "无法写入本机设置，请稍后重试。", parent=window)
                return
            self._apply_monitoring(settings)
            window.destroy()
            self.render()

        def closed(event):
            if event.widget is window:
                for variable, token in traces:
                    variable.trace_remove("write", token)
                self._settings_fields = {}
                self._style_buttons = {}
                self._width_auto = self._width_slider = self._width_entry = None
                self._settings_providers = self._settings_options = {}
                self._settings_preview = None

        footer = ttk.Frame(panel)
        footer.grid(row=15, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(footer, text="取消", command=window.destroy).pack(side="left", padx=(0, 6))
        self._settings_save_button = ttk.Button(footer, text="保存并应用", command=apply)
        self._settings_save_button.pack(side="left")
        window.bind("<Escape>", lambda _event: window.destroy())
        window.bind("<Destroy>", closed)
        if not hidden:
            window.deiconify()

    def show_about(self):
        messagebox.showinfo("关于 TokenDuck", "TokenDuck " + APP_VERSION +
                            "\nCodex · Kimi · GLM · Antigravity 订阅额度常驻显示\n\n"
                            "本工具凭证由 Windows 当前用户加密保存在本机。\n"
                            "任务栏常驻显示额度；右键查看详情、管理和刷新。", parent=self.root)

    def toggle_autostart(self):
        enabled = self.autostart_var.get()
        try:
            if enabled:
                write_autostart()
            else:
                try:
                    os.remove(STARTUP_VBS)
                except FileNotFoundError:
                    pass
        except OSError:
            self.autostart_var.set(self.autostart_enabled())
            action = "开启" if enabled else "关闭"
            messagebox.showerror("开机启动", f"无法{action}开机启动，请检查启动文件夹的写入权限。", parent=self.root)

    # ---------- 主循环 ----------

    def quit(self):
        self.stop_event.set()
        if getattr(self, "_taskbar_probe", None) is not None:
            self._taskbar_probe.close()
        if hasattr(self, "_recovery_notice"):
            self._recovery_notice.close()
        self._cancel_codex_login()
        self._account_callbacks.clear()
        self.canvas.close()
        while not self._ui_queue.empty():
            self._ui_queue.get_nowait()
        self.root.destroy()

    def run(self):
        self.root.after(0, self._native_tick)
        threading.Thread(target=self.poll_loop, daemon=True).start()
        self.root.after(180, self._anchor_tick)
        self.root.after(30000, self._render_tick)
        self.root.mainloop()

    def _anchor_tick(self):
        try:
            if not self._interaction_active():
                if self._render_pending:
                    self._resume_render()
                else:
                    self.anchor()
        finally:
            if not self.stop_event.is_set():
                self.root.after(1000, self._anchor_tick)

    def _resume_render(self):
        if self._render_pending and not self._interaction_active():
            self.apply_theme()
            self.render()

    def _render_tick(self):
        try:
            self.apply_theme()  # 跟随任务栏颜色变化（深浅主题自动切换等）
            self.render()       # 刷新倒计时显示
        except Exception:
            import traceback
            _dbg("主题/倒计时刷新异常:\n%s" % traceback.format_exc(), force=True)
        finally:
            if not self.stop_event.is_set():
                self.root.after(30000, self._render_tick)

    def _theme_exclude_rect(self):
        if isinstance(self.canvas, TaskbarCanvas):
            return self.canvas.screen_rect()
        try:
            if not self.root.winfo_ismapped():
                return None
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            return x, y, x + self.root.winfo_width(), y + self.root.winfo_height()
        except Exception:
            return None

    def _resolve_theme(self, auto_bg, auto_fg):
        bg = self.cfg["background"] or auto_bg
        if self.cfg["text_color"]:
            fg = self.cfg["text_color"]
        elif self.cfg["background"]:
            fg = _contrast_text_color(bg)
        else:
            fg = auto_fg
        return _theme_palette(bg, fg)

    def apply_theme(self):
        if self._interaction_active():
            self._render_pending = True
            return
        auto_bg, auto_fg, _, _ = detect_theme_colors(self._theme_exclude_rect())
        bg, fg, muted, track = self._resolve_theme(auto_bg, auto_fg)
        if (bg, fg, muted, track) == (self.bg, self.fg,
                                      self.muted_color, self.track_color):
            return
        bg_changed = bg != self.bg
        self.bg, self.fg = bg, fg
        self.muted_color, self.track_color = muted, track
        if self.transparent:
            if bg_changed:
                self.root.configure(bg=bg)
                self.canvas.configure(bg=bg)
                self.root.attributes("-transparentcolor", bg)
        else:
            self.root.configure(bg=bg)
            self.canvas.configure(bg=bg)
        for segs in self.bars:
            for bg_item, _ in segs:
                self.canvas.itemconfig(bg_item, fill=track)
        for label_item, _, stale_item in self.row_items:
            self.canvas.itemconfig(label_item, fill=muted)
            self.canvas.itemconfig(stale_item, fill=muted)
        for texts, timers in zip(self.seg_texts, self.seg_timers):
            for item in texts + timers:
                self.canvas.itemconfig(item, fill=fg)
        if self.chip is not None:
            self.chip_color = self._chip_color()
            self.canvas.itemconfig(self.chip, fill=self.chip_color)


def startup_command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--background"]
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return [pythonw if os.path.isfile(pythonw) else sys.executable,
            os.path.join(APP_DIR, "tokenduck.py"), "--background"]


def write_autostart():
    command = " ".join('"%s"' % part for part in startup_command())
    content = ('Set sh = CreateObject("Wscript.Shell")\r\n'
               'sh.Run "%s", 0, False\r\n' % command.replace('"', '""'))
    os.makedirs(os.path.dirname(STARTUP_VBS), exist_ok=True)
    temporary = STARTUP_VBS + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-16", newline="") as f:
            f.write(content)
        os.replace(temporary, STARTUP_VBS)
    finally:
        try:
            os.remove(temporary)
        except FileNotFoundError:
            pass


_INSTANCE_MUTEX = None


def acquire_instance():
    global _INSTANCE_MUTEX
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    # 保留旧名称，阻止更名前后的程序并行续期同一个会话。
    handle = kernel.CreateMutexW(None, False, "Local\\CodexBarMutex")
    if not handle:
        raise RuntimeError("无法建立单实例保护，请重试启动")
    already_running = ctypes.get_last_error() == 183
    if already_running:
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle(handle)
        return False
    _INSTANCE_MUTEX = handle
    return True


def self_check():
    """安装包离线自检：仅使用合成数据，不读取或续期真实账号。"""
    report = {"version": APP_VERSION, "ok": False}
    try:
        sample = b"TokenDuck synthetic credential self-check"
        report["user_encryption"] = unprotect_bytes(protect_bytes(sample)) == sample
        owner = _source_id("fixture", "primary")
        entry = {"data": {"used_ratio": .5}, "saved_at": 1000.0}
        entry["owner_proof"] = _protect_observation("kimi", owner, entry["data"], entry["saved_at"])
        report["cache_owner_matches"] = _matches_observation("kimi", owner, entry)
        report["cache_owner_isolated"] = not _matches_observation("kimi", _source_id("fixture", "other"), entry)
        report["legacy_cache_skipped"] = not _matches_observation("kimi", owner, {"data": entry["data"]})
        watch = ResetWatch()
        report["bounded_reset_recheck"] = (
            watch.observe([("w", 1000)], 999) == 1000 and watch.observe([("w", 1000)], 1000) == 1005
            and watch.observe([("w", 1000)], 1121) is None)
        layout = TaskbarLayout()
        report["avoid_taskbar_buttons"] = (
            layout.place(0, 1500, [(0, 1300)], 240, 160, 1) == (1300, 200))
        report["stable_width_recovery"] = (
            layout.place(0, 1500, [(0, 1100)], 240, 160, 1) == (1300, 200)
            and layout.place(0, 1500, [(0, 1100)], 240, 160, 1) == (1259, 240))
        reset = time.time() + 86400
        plan = {"subscription": {"status": "SUBSCRIPTION_STATUS_ACTIVE", "nextBillingTime": reset,
                                "goods": {"membershipLevel": "LEVEL_PLUS",
                                          "billingCycle": {"timeUnit": "TIME_UNIT_MONTH"}}}}
        report["kimi_monthly_billing_boundary"] = _kimi_billing_reset(plan, time.time()) == reset
        info = _parse_kimi_web_quota({"ratelimitCode5h": {"ratio": .0125}})
        report["kimi_fractional_usage"] = info["windows"][0]["used_percent"] == 1.25
        report["tiny_usage_distinguishable"] = (
            format_percent(quota_percent(.001, "used")) == "<0.01%" and
            format_percent(quota_percent(.001)) == ">99.99%")
        report["period_labels_from_duration"] = (
            window_tag({"limit_window_seconds": 86400}) == "1d" and window_tag({}) == "")
        request = urllib.request.Request(USAGE_URL, headers={"Authorization": "Bearer synthetic"})
        try:
            _SameOriginRedirect().redirect_request(request, None, 302, "redirect", {}, "https://example.invalid/")
            report["cross_site_redirect_blocked"] = False
        except urllib.error.HTTPError as e:
            e.close()
            report["cross_site_redirect_blocked"] = True
        bar = TokenDuck(dict(DEFAULT_CONFIG), hidden=True)
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.GetAncestor.restype = ctypes.c_void_p
            get_style = (user32.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8
                         else user32.GetWindowLongW)
            get_style.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_style.restype = ctypes.c_ssize_t
            wrapper = user32.GetAncestor(bar.root.winfo_id(), 2)  # GA_ROOT：Tk 的原生外层窗口
            extended_style = get_style(wrapper, -20)  # GWL_EXSTYLE
            report["taskbar_icon_hidden"] = bool(extended_style & 0x80) and not bool(extended_style & 0x40000)
            report["taskbar_does_not_activate"] = bool(extended_style & 0x08000000)
            widget_style = get_style(bar.canvas.hwnd, -16)
            report["native_taskbar_child"] = bool(widget_style & 0x40000000) and not bool(widget_style & 0x80000000)
            report["native_parent_is_taskbar"] = bar.canvas.u.GetAncestor(bar.canvas.hwnd, 1) == bar.canvas.u.FindWindowW("Shell_TrayWnd", None)
            report["default_has_no_shading"] = bar.transparent and bar.chip is None
            report["blank_area_context_target_present"] = bool(bar.canvas._input_hwnd and
                bar.canvas.u.GetAncestor(bar.canvas._input_hwnd, 1) == bar.canvas.parent)
            bar.data = bar.zcode_data = None
            bar.error = bar.kimi_error = bar.zcode_error = None
            now = datetime.now(timezone.utc)
            bar.kimi_data = _parse_kimi_web_quota({
                "ratelimitCode5h": {"enabled": True, "resetTime": (now + timedelta(hours=2)).isoformat()},
                "ratelimitCode7d": {"enabled": True, "resetTime": (now + timedelta(days=6)).isoformat()}})
            bar.render()
            bar.root.update_idletasks()
            report["full_quota_visible"] = all(bar.canvas.itemcget(item, "text") == "100%"
                                                for item in bar.seg_texts[1])
            report["taskbar_labels_clean"] = tuple(bar.canvas.itemcget(row[0], "text") for row in bar.row_items) == PROVIDERS
            report["text_does_not_overlap"] = all(
                bar.canvas.bbox(pct)[2] + 2 <= bar.canvas.bbox(timer)[0]
                for pct, timer in zip(bar.seg_texts[1], bar.seg_timers[1]))
            def menu_labels():
                return [bar.menu.entrycget(i, "label") for i in range(bar._menu_detail_count)
                        if bar.menu.type(i) == "command"]

            bar.update_menu_details()
            report["unknown_monthly_quota_not_invented"] = any("月总额度：暂无数据" in s for s in menu_labels())
            bar.kimi_data.update({"used_ratio": 0, "amount": 1000000, "amount_left": 1000000})
            bar.render()
            bar.update_menu_details()
            report["menu_full_quota_visible"] = any("月总额度：剩余 100%" in s for s in menu_labels())
            report["menu_details_read_only"] = all(
                bar.menu.entrycget(i, "state") == "disabled" and not bar.menu.entrycget(i, "command")
                for i in range(bar._menu_detail_count) if bar.menu.type(i) == "command")
            report["hover_disabled"] = not bar.canvas.bind("<Enter>") and not bar.canvas.bind("<Leave>")
            report["left_click_has_no_action"] = not bar.canvas.bind("<Button-1>")
            report["taskbar_remains_clickable"] = not bool(extended_style & 0x20)
            bar.cfg["quota_display"] = "used"
            bar.render()
            bar.update_menu_details()
            report["used_display_consistent"] = (
                all(bar.canvas.itemcget(item, "text") == "0%" for item in bar.seg_texts[1]) and
                any("月总额度：已用 0%" in s for s in menu_labels()))
            bar.kimi_data.update({"used_ratio": .25, "amount_left": 750000, "code_used_ratio": .1})
            bar.render()
            bar.update_menu_details()
            report["menu_monthly_amount_visible"] = any("已用 25% · 25万 / 100万" in s for s in menu_labels())
            report["menu_code_attribution_visible"] = any("消耗月总额度的 10%" in s for s in menu_labels())
            bar.cfg["quota_display"] = "remaining"
            bar.render()
            bar.update_menu_details()
            report["monthly_mode_switch_consistent"] = any("剩余 75% · 75万 / 100万" in s for s in menu_labels())
            report["menu_refresh_does_not_duplicate_rows"] = sum(s.lstrip().startswith("月总额度：") for s in menu_labels()) == 1
            report["menu_actions_preserved"] = sum(bar.menu.entrycget(i, "label") == "立即刷新"
                for i in range(bar.menu.index("end")+1) if bar.menu.type(i) == "command") == 1
            bar.zcode_data = {"windows": [
                {"tag": "5h", "used_percent": 0, "amount": 12000, "amount_left": 12000},
                {"tag": "w", "used_percent": 4, "amount": 60000, "amount_left": 57374}]}
            bar.update_menu_details()
            report["glm_exact_remaining_counts_visible"] = all(any(text in label for label in menu_labels())
                for text in ("12,000 / 12,000", "57,374 / 60,000"))
            bar.cfg["quota_display"] = "used"
            bar.update_menu_details()
            report["glm_exact_used_counts_visible"] = all(any(text in label for label in menu_labels())
                for text in ("GLM / ZCode · 已用", "0 / 12,000 · 0%", "2,626 / 60,000 · 4.38%"))
            bar.zcode_data["windows"][1].update(amount_used=2625)
            bar.kimi_data.update(used_ratio=.145, code_used_ratio=.0025)
            bar.render()
            bar.update_menu_details()
            report["glm_weekly_shortfall_reconciled"] = (
                any("2,626 / 60,000（折算） · 4.38%" in label for label in menu_labels())
                and bar.canvas.itemcget(bar.seg_texts[2][1], "text") == "4.38%"
                and bar.zcode_data["windows"][1]["amount_used"] == 2625)
            report["fractional_menu_precision"] = (
                any("已用 14.50%" in label for label in menu_labels())
                and any("消耗月总额度的 0.25%" in label for label in menu_labels()))
            bar.cfg["quota_display"] = "remaining"
            bar.zcode_data = {"windows": [
                {"tag": "5h", "used_percent": 0, "amount": 100, "amount_left": 100},
                {"tag": "w", "used_percent": 25, "reset_at": time.time()+7200}]}
            bar.render()
            report["glm_full_state_visible"] = bar.canvas.itemcget(bar.seg_timers[2][0], "text") == "已满"
            bar.cfg["quota_display"] = "used"
            bar.render()
            report["glm_unused_state_visible"] = bar.canvas.itemcget(bar.seg_timers[2][0], "text") == "未用"
            bar.zcode_data["windows"][0].update({"used_percent": 25, "amount_left": 75})
            bar.render()
            report["glm_rolling_state_visible"] = bar.canvas.itemcget(bar.seg_timers[2][0], "text") == "滚动"
            bar.cfg["quota_display"] = "remaining"
            bar.zcode_data["windows"][0].update({"used_percent": 0, "amount_left": 100})
            bar.zcode_error = "synthetic stale reading"
            bar.render()
            pct_item, time_item = bar.seg_texts[2][0], bar.seg_timers[2][0]
            report["glm_stale_time_state_visible"] = bar.canvas.itemcget(time_item, "text") == "待刷新"
            report["glm_time_text_does_not_overlap"] = bar.canvas.bbox(pct_item)[2] + 2 <= bar.canvas.bbox(time_item)[0]
            bar.kimi_error = "synthetic connection failure"
            bar.last_success["kimi"] = time.time()-600
            bar.data = {"plan_type": "plus", "subscription_until": time.time()+86400,
                        "credits": {"has_credits": True, "balance": 20}}
            bar.zcode_data["plan_name"] = "GLM Coding Plan · Pro"
            bar.zcode_data["until"] = time.time()+86400
            bar.update_menu_details()
            labels = menu_labels()
            report["menu_stale_status_visible"] = any("读取失败：synthetic connection failure" in s for s in labels)
            report["menu_last_success_visible"] = any("最后成功更新" in s for s in labels)
            report["menu_plans_credits_expiry_visible"] = (any("Codex · Plus" in s for s in labels) and
                any("额外点数余额：20" in s for s in labels) and any("订阅到期：" in s for s in labels))
            report["codex_subscription_expiry_visible"] = any("订阅到期（登录记录）：" in s for s in labels)
            bar.data["subscription_until"] = time.time() - 86400
            bar.update_menu_details()
            report["expired_snapshot_offers_billing"] = any(
                bar.menu.type(i) == "command" and bar.menu.entrycget(i, "label").strip() == CODEX_BILLING_ACTION
                and bar.menu.entrycget(i, "state") == "normal" and bool(bar.menu.entrycget(i, "command"))
                for i in range(bar._menu_detail_count))
            bar.show_display_settings(hidden=True)
            report["automatic_network_default"] = (bar._network_buttons["auto"].instate(["selected"])
                                                   and bar._proxy_entry.instate(["disabled"]))
            bar._network_buttons["custom"].invoke()
            report["custom_proxy_editable"] = bar._proxy_entry.instate(["!disabled"])
            bar._network_buttons["auto"].invoke()
            choices = bar._settings_mode_buttons
            choices["used"].invoke()
            used_selected = choices["used"].instate(["selected"]) and not choices["remaining"].instate(["selected"])
            choices["remaining"].invoke()
            report["quota_mode_buttons_work"] = used_selected and choices["remaining"].instate(["selected"])
            report["quota_mode_has_two_buttons"] = len(choices) == 2 and all(
                isinstance(button, ttk.Radiobutton) for button in choices.values())
            picker = bar._settings_palette
            picker.choices["coast"].invoke()
            report["palette_picker_available"] = (picker.scheme.get() == "coast" and len(picker.choices) == len(SCHEMES)+1
                                                  and len(picker.swatches) == len(PROVIDERS))
            preview = bar._settings_preview
            bar._settings_fields["data_font_size"].set("14")
            report["preview_is_independent"] = (preview.canvas is not bar.canvas and
                preview.canvas.itemcget(preview.seg_texts[0][0], "text") == "82%" and
                preview.canvas.itemcget(preview.bars[0][0][1], "fill") == _quota_palette(bar.bg, "coast")["providers"][0]
                and bar.cfg["palette"] == "classic" and bar.cfg["data_font_size"] != 14)
            report["large_font_keeps_progress"] = all(
                preview.canvas.coords(row[0][0])[2] > 0 for row in preview.bars[:3])
            bar._settings_providers["agy"].invoke()
            report["four_provider_preview"] = (enabled_providers(preview.cfg) == PROVIDERS and
                all(preview.canvas.itemcget(i, "state") == "normal" for i in preview.seg_timers[3]))
            widths = set()
            for key in ("compact", "accent", "tint", "auto"):
                bar._style_buttons[key].invoke()
                widths.add((preview.width, preview.min_width))
            report["styles_share_width"] = len(widths) == 1
            report["bottom_margin"] = preview.canvas.coords(preview.bars[3][0][0])[3] == preview.tb_h - 1
            report["numeric_meter"] = all(
                preview.canvas.itemcget(item, "text").endswith("%")
                and " " not in preview.canvas.itemcget(item, "text")
                for items in preview.seg_texts for item in items if preview.canvas.itemcget(item, "state") == "normal")
            bar._settings_providers["agy"].invoke()
            width = preview.min_width + 1
            bar._width_slider.set(width)
            report["adjustable_width_preview"] = (preview.width == width and bar.cfg["meter_width"] == 0
                                                  and not bar._width_auto.instate(["selected"]))
            bar._width_auto.invoke()
            report["automatic_width_restored"] = (preview.width == preview.auto_width
                                                  and preview.cfg["meter_width"] == 0)
            bar._settings_providers["codex"].invoke()
            bar._settings_providers["kimi"].invoke()
            report["provider_selection_isolated"] = (
                enabled_providers(preview.cfg) == ("zcode",) and enabled_providers(bar.cfg) == DEFAULT_PROVIDERS
                and bar._settings_providers["zcode"].instate(["disabled"])
                and preview.canvas.itemcget(preview.row_items[1][0], "state") == "hidden")
            report["optional_monitoring_off"] = all(
                button.instate(["!selected"]) for button in bar._settings_options.values())
            report["adaptive_refresh"] = poll_seconds(1, True, 80) == 300 and poll_seconds(5, True, 8) == 60
            report["monthly_limit_expiry"] = (
                kimi_month_exhausted({"used_ratio": 1, "reset_at": 2000}, 1000)
                and not kimi_month_exhausted({"used_ratio": 1, "reset_at": 2000}, 2001))
            report["implausible_reset_rejected"] = (
                quota_timing("zcode", {"tag": "5h", "used_percent": 30, "reset_at": 37000}, now=1000)[0] == "滚动")
            report["extra_windows_separate"] = bool(_codex_extra_limits({
                "code_review_rate_limit": {"primary_window": {"used_percent": 40}}}))
            bar._settings_window.destroy()
        finally:
            bar.quit()
        report["ok"] = all(value for key, value in report.items() if key not in ("version", "ok"))
    except Exception as e:
        report["error"] = type(e).__name__ + ": " + str(e)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "self_check.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    if sys.stdout:
        print(json.dumps(report, ensure_ascii=True))
    return report["ok"]


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    if "--self-check" in sys.argv:
        sys.exit(0 if self_check() else 1)
    if not acquire_instance():
        if "--background" not in sys.argv and not request_open_settings():
            messagebox.showinfo("TokenDuck 已在运行", "程序已经启动，额度显示在任务栏。\n请在额度区域右键查看详情或管理账户。")
        return
    global _CRASH_STREAM
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        _CRASH_STREAM = open(os.path.join(DATA_DIR, "crash.log"), "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_STREAM, all_threads=True)
    except (OSError, RuntimeError):
        pass
    try:
        migrate_data_files()
    except (OSError, ValueError, CredentialStoreError) as e:
        message = "本地账号迁移未完成，原有凭证已保留。\n" + str(e)
        if sys.stdout:
            print(message)
        else:
            messagebox.showerror("TokenDuck · 连接保护", message)
        return
    cfg = load_config()
    _configure_network(cfg)
    # --once：无窗口单次拉取，打印已启用平台的额度。
    if "--once" in sys.argv:
        out = {}
        for name, fn in (("codex", fetch_usage), ("kimi", fetch_kimi_quota),
                         ("zcode", fetch_zcode_quota), ("agy", antigravity.fetch_antigravity)):
            if name not in enabled_providers(cfg):
                continue
            try:
                out[name] = fn()
            except Exception as e:
                out[name] = "ERROR: %s" % e
        text = json.dumps(out, ensure_ascii=False, indent=2, default=str)
        if sys.stdout:
            print(text)
        else:
            with open(os.path.join(DATA_DIR, "quota_diagnostics.json"), "w", encoding="utf-8") as f:
                f.write(text)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    if os.path.isfile(STARTUP_VBS):
        try:
            write_autostart()
        except OSError:
            _dbg("无法同步开机启动路径，继续本次启动", force=True)
    bar = TokenDuck(cfg)
    if open_accounts_at_start(sys.argv[1:], bar._had_usage):
        bar.root.after(200, bar.show_account_settings)
    bar.run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        _dbg("启动失败:\n"+traceback.format_exc(), force=True)
        if _CRASH_STREAM is not None:
            traceback.print_exc(file=_CRASH_STREAM)
        if sys.stderr:
            traceback.print_exc()
        else:
            messagebox.showerror("TokenDuck 启动失败", "程序未能完成启动，错误信息已记录。\n便携版无需安装，请重试或反馈此问题。")
        sys.exit(1)
