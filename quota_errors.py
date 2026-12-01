"""Public failure categories for quota reads. Exception text stays out of the cache."""


class TemporaryQuotaError(RuntimeError):
    """Connectivity or temporary service failure."""


class QuotaAuthError(RuntimeError):
    """The selected connection requires authentication."""


class QuotaRateLimitError(RuntimeError):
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


def quota_http_error(provider, code, auth_message):
    if code == 401:
        return QuotaAuthError(auth_message)
    if code == 429:
        return QuotaRateLimitError(f"{provider} 请求过于频繁（HTTP 429），请稍后刷新")
    if code == 408 or 500 <= code <= 599:
        return TemporaryQuotaError(f"{provider} 请求超时或服务暂时不可用（HTTP {code}）")
    if code == 403:
        return RuntimeError(f"{provider} 拒绝访问额度（HTTP 403），请检查套餐权限")
    return RuntimeError(f"{provider} 额度请求失败（HTTP {code}）")
