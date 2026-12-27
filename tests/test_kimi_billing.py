"""Subscription calendar, cache boundaries and quota precision. All responses are synthetic."""

import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import tokenduck as app
from test_tokenduck import bare_bar, session, token


NOW = 1800000000
BILLING = NOW + 20 * 86400 + 60
EXPIRY = NOW + 21 * 86400


def plan(billing=BILLING, status="ACTIVE", unit="MONTH", level="INTERMEDIATE"):
    return {"subscription": {
        "status": "SUBSCRIPTION_STATUS_" + status,
        "goods": {"membershipLevel": "LEVEL_" + level, "billingCycle": {"timeUnit": "TIME_UNIT_" + unit}},
        "nextBillingTime": billing,
    }}


class KimiBillingTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(app.time, "time", return_value=NOW))
        self.elapsed = self.enterContext(patch.object(app.time, "monotonic", return_value=100))
        self.enterContext(patch.object(app, "_kimi_billing_cache", app._KimiBillingCache()))
        self.cred = session(NOW + 3600)
        self.stats = {"ratelimitCode5h": {"enabled": True, "ratio": .0128, "resetTime": NOW + 1000},
                      "subscriptionBalance": {"id": "fixture-balance", "amountUsedRatio": .0192,
                                              "kimiCodeUsedRatio": .0036, "expireTime": EXPIRY}}
        self.extra = plan()
        self.calls = []
        self.enterContext(patch.object(app, "_connect_post", side_effect=self.respond))

    def respond(self, url, payload, access, timeout):
        self.calls.append(url)
        self.assertEqual(payload, {})
        self.assertEqual(access, self.cred["access_token"])
        if url == app.KIMI_QUOTA_URL:
            return self.stats
        self.assertEqual(url, app.KIMI_SUBSCRIPTION_URL)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 3)
        if isinstance(self.extra, Exception):
            raise self.extra
        return self.extra

    def read(self):
        return app._read_kimi_web_quota(self.cred, 15)

    def test_live_quota_is_always_read_but_subscription_is_cached(self):
        first = self.read()
        self.assertEqual(first["reset_at"], BILLING)
        self.assertEqual(first["windows"][0]["reset_at"], NOW + 1000)
        self.assertAlmostEqual(first["windows"][0]["used_percent"], 1.28)
        self.assertEqual(first["used_ratio"], .0192)
        self.assertEqual(first["code_used_ratio"], .0036)
        self.stats["subscriptionBalance"]["amountUsedRatio"] = .0234
        second = self.read()
        self.assertEqual(second["used_ratio"], .0234)
        self.assertEqual(second["reset_at"], BILLING)
        self.assertEqual(self.calls, [app.KIMI_QUOTA_URL, app.KIMI_SUBSCRIPTION_URL, app.KIMI_QUOTA_URL])
        self.elapsed.return_value += 3601
        self.extra = plan(status="CANCEL")
        self.assertEqual(self.read()["reset_at"], EXPIRY)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 2)

    def test_only_eligible_monthly_plans_override_expiry(self):
        for response in (plan(status="CANCEL"), plan(status="PRE_PAID"), plan(unit="YEAR"), plan(level="FREE"),
                         plan(level="UNSPECIFIED"), plan(level="ANONYMOUS"), plan(level="UNKNOWN")):
            with self.subTest(response=response):
                self.assertIsNone(app._kimi_billing_reset(response, NOW))

    def test_snake_case_and_iso_dates_preserve_time_zone(self):
        response = {"subscription": {"status": "SUBSCRIPTION_STATUS_ACTIVE",
                    "goods": {"membership_level": 25, "billing_cycle": {"time_unit": "TIME_UNIT_MONTH"}},
                    "next_billing_time": "2030-03-12T00:01:00.123456Z"}}
        stamp = app._kimi_billing_reset(response, 1700000000)
        self.assertEqual(stamp, app._timestamp("2030-03-12T08:01:00.123456+08:00"))

    def test_auxiliary_lookup_errors_do_not_trigger_login_or_quota_failure(self):
        for error in (401, 403, 429, 503):
            failure = HTTPError("https://example.invalid", error, "test", {}, None)
            self.addCleanup(failure.close)
            with self.subTest(status=error), patch.object(app, "_read_kimi_web_cred", return_value=self.cred), \
                 patch.object(app, "_kimi_web_refresh") as refresh, patch.object(app, "_bind_kimi_web") as bind, \
                 patch.object(app, "_discard_kimi_web_cred") as discard:
                self.calls.clear()
                self.extra = failure
                self.elapsed.return_value += 301
                result = app._fetch_kimi_by_web()
                self.assertEqual(result["reset_at"], EXPIRY)
                self.assertEqual(result["used_ratio"], .0192)
                self.read()
                self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 1)
                refresh.assert_not_called()
                bind.assert_not_called()
                discard.assert_not_called()

    def test_bad_metadata_and_expired_dates_fall_back_to_balance(self):
        for response in (None, [], {}, {"subscription": "invalid"}, plan("bad"), plan(NOW-1), plan(1e30), TimeoutError()):
            with self.subTest(response=response):
                self.extra = response
                self.elapsed.return_value += 3601
                self.assertEqual(self.read()["reset_at"], EXPIRY)

    def test_lookup_timeout_keeps_confirmed_date_for_same_cycle_only(self):
        self.assertEqual(self.read()["reset_at"], BILLING)
        self.extra = TimeoutError()
        self.elapsed.return_value += 3601
        self.assertEqual(self.read()["reset_at"], BILLING)
        self.stats["subscriptionBalance"]["id"] = "different-cycle"
        self.assertEqual(self.read()["reset_at"], EXPIRY)
        self.extra = plan(BILLING+30)
        self.cred["access_token"] = token(NOW+3600, "another-account")
        self.assertEqual(self.read()["reset_at"], BILLING+30)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 4)

    def test_due_date_is_rechecked_even_before_cache_ttl(self):
        self.extra = plan(NOW+30)
        self.assertEqual(self.read()["reset_at"], NOW+30)
        self.clock.return_value += 31
        self.extra = plan(BILLING)
        self.assertEqual(self.read()["reset_at"], BILLING)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 2)

    def test_plan_delay_leaves_kimi_quota_reads_active(self):
        self.extra = HTTPError("https://example.invalid", 429, "", {"Retry-After": "600"}, None)
        self.addCleanup(self.extra.close)
        self.assertEqual(self.read()["reset_at"], EXPIRY)
        self.extra = plan()
        self.elapsed.return_value += 301
        self.assertEqual(self.read()["reset_at"], EXPIRY)
        self.elapsed.return_value += 300
        self.assertEqual(self.read()["reset_at"], BILLING)
        self.assertEqual(self.calls.count(app.KIMI_QUOTA_URL), 3)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 2)

    def test_new_token_for_same_account_reuses_metadata_but_new_cycle_does_not(self):
        self.read()
        self.cred["access_token"] = token(NOW+7200)
        self.assertEqual(self.read()["reset_at"], BILLING)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 1)
        self.stats["subscriptionBalance"]["expireTime"] = EXPIRY+86400
        self.extra = plan(BILLING+86400)
        self.assertEqual(self.read()["reset_at"], BILLING+86400)
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 2)

    def test_spent_request_budget_skips_optional_lookup(self):
        self.elapsed.side_effect = [100, 116, 116]
        self.assertEqual(self.read()["reset_at"], EXPIRY)
        self.assertEqual(self.calls, [app.KIMI_QUOTA_URL])

    def test_zero_and_missing_balance_are_distinct(self):
        del self.stats["subscriptionBalance"]["amountUsedRatio"]
        self.stats["subscriptionBalance"].pop("kimiCodeUsedRatio")
        self.assertEqual(self.read()["used_ratio"], 0)
        self.stats["subscriptionBalance"]["amountUsedRatio"] = None
        self.assertIsNone(self.read()["used_ratio"])
        del self.stats["subscriptionBalance"]
        self.assertIsNone(self.read()["used_ratio"])
        self.assertEqual(self.calls.count(app.KIMI_SUBSCRIPTION_URL), 1)

    def test_only_public_quota_and_resolved_time_reach_cache_and_display(self):
        quota = self.read()
        entries = app._public_cache_entries({"kimi": {"data": quota, "saved_at": NOW}})
        encoded = json.dumps(entries)
        for private in ("fixture-balance", "test-user", "billingCycle", "access_token", "nextBillingTime"):
            self.assertNotIn(private, encoded)
        bar = bare_bar()
        bar.kimi_data = entries["kimi"]["data"]
        self.assertEqual(bar.kimi_data["reset_at"], BILLING)
        self.assertAlmostEqual(bar.kimi_data["windows"][0]["used_percent"], 1.28)
        for mode, expected in (("remaining", [98.72, 98.08]), ("used", [1.28, 1.92])):
            bar.cfg["quota_display"] = mode
            rows = bar.subscription_sections(now=NOW)[1]["windows"]
            self.assertEqual([w["tag"] for w in rows], ["5h", "月"])
            self.assertEqual([w["display_percent"] for w in rows], expected)

    def test_api_key_ratios_and_legacy_counters_keep_precision_without_web_lookup(self):
        data = app._parse_kimi_api_quota({"usages": {
            "limit5h": {"usedRatio": .0128}, "limitMonthTotal": {"usedRatio": .0192, "resetTime": BILLING},
            "limitMonthCode": {"usedRatio": .0036}}})
        self.assertEqual(data["reset_at"], BILLING)
        self.assertAlmostEqual(data["windows"][0]["used_percent"], 1.28)
        self.assertEqual(data["code_used_ratio"], .0036)
        legacy = app._parse_kimi_api_quota({"usage": {"limit": 300, "used": 1}})
        self.assertAlmostEqual(legacy["windows"][0]["used_percent"], 1/3)
        self.assertFalse(self.calls)
