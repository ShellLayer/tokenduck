"""Public failure categories for quota reads. Exception text stays out of the cache."""

from email.utils import parsedate_to_datetime
import math
import time


def retry_after_seconds(headers):
    """Read a relative delay or HTTP date. Only the interval survives translation."""
    raw = (headers.get("Retry-After") if headers else None) or ""
    if not isinstance(raw, str) or not raw.strip():
        return 0
    value = raw.strip()
    if value.isascii() and value.isdecimal():
        return int(value) if len(value) <= 10 else 0
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(0, math.ceil(date.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return 0


class _RetryableQuotaError(RuntimeError):
    def __init__(self, message, retry_after=0):
        self.retry_after = retry_after
        if retry_after:
            message += f"，服务要求等待 {retry_after} 秒"
        super().__init__(message)


class TemporaryQuotaError(_RetryableQuotaError):
    """Connectivity or temporary service failure."""


class QuotaAuthError(RuntimeError):
    """The selected connection requires authentication."""


class QuotaRateLimitError(_RetryableQuotaError):
    """The provider is limiting requests."""


ISSUE_LABELS = {"temporary": "暂时不可用", "auth": "需验证账号", "rate": "请求受限", "read": "读取失败"}


def issue_kind(error):
    if isinstance(error, QuotaAuthError):
        return "auth"
    if isinstance(error, QuotaRateLimitError):
        return "rate"
    if isinstance(error, TemporaryQuotaError):
        return "temporary"
    return "read"


def quota_http_error(provider, code, auth_message, headers=None):
    if code == 401:
        return QuotaAuthError(auth_message)
    if code == 429:
        return QuotaRateLimitError(f"{provider} 请求过于频繁（HTTP 429）", retry_after_seconds(headers))
    if code == 408 or 500 <= code <= 599:
        return TemporaryQuotaError(f"{provider} 请求超时或服务暂时不可用（HTTP {code}）", retry_after_seconds(headers))
    if code == 403:
        return RuntimeError(f"{provider} 拒绝访问额度（HTTP 403），请检查套餐权限")
    return RuntimeError(f"{provider} 额度请求失败（HTTP {code}）")
