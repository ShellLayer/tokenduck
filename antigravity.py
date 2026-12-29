"""Read-only bridge to the Google-signed Antigravity CLI on Windows.

The official runtime handles sign-in and transport. Never inspect its login
storage, execute a prompt, or pass the CLI response to a logger or disk cache.
"""

import ctypes
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import subprocess

from quota_errors import QuotaAuthError, QuotaRateLimitError, TemporaryQuotaError


USAGE_GUIDE = "https://antigravity.google/docs/cli/commands/usage/"
CLI_GUIDE = "https://antigravity.google/docs/cli/"
INTERVAL_SECONDS = 15 * 60
_UPDATE = "请更新官方 Antigravity CLI，确认支持 agy usage --json 后再验证。"
_LOGIN = "请在官方 Antigravity CLI 登录 Google 订阅账号，再点“验证连接”。"
_SIGNATURE = "无法验证 agy.exe 的 Google LLC 签名，已停止调用。请检查官方安装。"
_UNKNOWN = "官方 CLI 未返回可识别的订阅额度，请在 agy 中查看 /usage。"
_WINDOWS = {"5h": "5h", "weekly": "w"}


def cli_path():
    # Do not look up an executable in the launch directory or on PATH.
    base = Path(os.environ.get("LOCALAPPDATA", ""))
    if not base.is_absolute():
        return None
    return base / "agy" / "bin" / "agy.exe"


def _environment():
    # Keep the CLI out of project-specific API-key, agent and proxy environments.
    allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
               "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "USERPROFILE",
               "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "COMPUTERNAME", "OS",
               "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "PATHEXT"}
    result = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    system = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system))
    if not 0 < length < len(system):
        raise RuntimeError(_SIGNATURE)
    result["PATH"] = system.value
    result["NO_COLOR"] = "1"
    return result


def _run(args, directory, env, timeout):
    return subprocess.run(args, shell=False, cwd=str(directory), env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def _identity(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except OSError:
        raise RuntimeError("未找到官方 Antigravity CLI。安装并登录后再点“验证连接”。") from None


@lru_cache(maxsize=1)
def _check_install(path, identity):
    # Revalidate after upgrades. Neither filenames nor account data enter the script.
    env = _environment()
    system = Path(env["PATH"])
    powershell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    check = (
        "$ErrorActionPreference='Stop';"
        "$s=Microsoft.PowerShell.Security\\Get-AuthenticodeSignature -LiteralPath "
        "(Join-Path $env:LOCALAPPDATA 'agy\\bin\\agy.exe');"
        "if($s.Status -ne 'Valid' -or $s.SignerCertificate.GetNameInfo('SimpleName',$false) "
        "-ne 'Google LLC'){exit 1};Write-Output 'verified'"
    )
    result = _run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", check], system, env, 12)
    if result.returncode or result.stdout.strip() != b"verified" or _identity(path) != identity:
        raise RuntimeError(_SIGNATURE)
    # Older CLI builds can interpret an unknown subcommand as a prompt.
    result = _run([str(path), "--help"], path.parent, env, 10)
    if result.returncode or not re.search(rb"(?m)^\s*usage\s+", result.stdout + result.stderr):
        raise RuntimeError(_UPDATE)


def _failure(message):
    text = message.lower()
    if any(token in text for token in ("429", "rate limit", "too many requests", "resource_exhausted")):
        raise QuotaRateLimitError("Antigravity 请求受限", INTERVAL_SECONDS)
    if any(token in text for token in ("401", "unauthenticated", "log in", "not logged",
                                       "login required", "sign in", "authentication required",
                                       "not authenticated", "invalid_grant", "api key")):
        raise QuotaAuthError(_LOGIN)
    if any(token in text for token in ("unknown command", "unknown flag", "unrecognized option")):
        raise RuntimeError(_UPDATE)
    if any(token in text for token in ("timeout", "deadline", "network", "unavailable", "connection",
                                       "no such host", "temporarily", "503", "502")):
        raise TemporaryQuotaError("Antigravity 暂时无法连接，稍后自动重试。")
    raise RuntimeError(_UNKNOWN)


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None:
            return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def parse_usage(payload):
    """Reduce the CLI envelope to known model groups and numeric quota windows."""
    if not isinstance(payload, dict):
        raise RuntimeError(_UNKNOWN)
    if payload.get("status") != "SUCCESS":
        _failure(str(payload.get("error", "")) + " " + str(payload.get("response", "")))
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        raise RuntimeError(_UNKNOWN)
    data = command.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise RuntimeError(_UNKNOWN)
    found = {"gemini": {}, "3p": {}}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        for item in group["buckets"]:
            if not isinstance(item, dict):
                continue
            key, _, suffix = str(item.get("id", "")).rpartition("-")
            if key not in found or suffix not in _WINDOWS or item.get("window") != suffix:
                continue
            ratio = item.get("remaining_fraction")
            if type(ratio) not in (int, float) or not 0 <= ratio <= 1 or not math.isfinite(ratio):
                continue
            tag = _WINDOWS[suffix]
            found[key][tag] = {"tag": tag, "used_percent": (1 - ratio) * 100,
                               "reset_at": _timestamp(item.get("reset_time"))}
    def ordered(key):
        return [found[key][tag] for tag in ("5h", "w") if tag in found[key]]

    if not found["gemini"]:
        raise RuntimeError(_UNKNOWN)
    return {"windows": ordered("gemini"), "other_windows": ordered("3p")}


def fetch_antigravity():
    path = cli_path()
    if path is None:
        raise RuntimeError(_SIGNATURE)
    try:
        identity = _identity(path)
        _check_install(path, identity)
        if identity != _identity(path):
            raise RuntimeError(_SIGNATURE)
        result = _run([str(path), "usage", "--json"], path.parent, _environment(), 25)
    except subprocess.TimeoutExpired:
        raise TemporaryQuotaError("官方 CLI 查询超时，稍后自动重试。") from None
    except OSError:
        raise RuntimeError("无法启动已验证的 Antigravity CLI，请检查官方安装。") from None
    if result.returncode:
        _failure((result.stderr + result.stdout)[:8192].decode("utf-8", "ignore"))
    try:
        payload = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise RuntimeError(_UNKNOWN) from None
    return parse_usage(payload)
