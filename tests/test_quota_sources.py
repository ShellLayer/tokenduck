"""Offline source checks for Kimi cycles and GLM Coding Plan windows."""

import unittest
from unittest.mock import patch

import tokenduck as app
from test_tokenduck import bare_bar


NOW = 1800000000


class KimiSourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(app.time, "time", return_value=NOW))

    def test_month_status_uses_unrounded_shared_ratio_only(self):
        for value in (None, {}, {"used_ratio": .9999999}, {"used_ratio": True}, {"used_ratio": "bad"},
                      {"code_used_ratio": 1}, {"windows": [{"tag": "5h", "used_percent": 100}]}):
            with self.subTest(data=value):
                self.assertFalse(app.kimi_month_exhausted(value))
        for value in ({"used_ratio": 1}, {"used_ratio": 1.1, "reset_at": NOW + 1},
                      {"windows": [{"tag": "月", "used_percent": 100}]}):
            with self.subTest(data=value):
                self.assertTrue(app.kimi_month_exhausted(value))
                self.assertFalse(app.kimi_month_expired(value))

    def test_expired_pool_never_blocks_new_usage(self):
        for reset in (NOW - 1, NOW):
            for data in ({"used_ratio": 1, "reset_at": reset}, {"used_ratio": .4, "reset_at": reset},
                         {"windows": [{"tag": "月", "used_percent": 100, "reset_at": reset}]}):
                with self.subTest(data=data):
                    self.assertTrue(app.kimi_month_expired(data))
                    self.assertFalse(app.kimi_month_exhausted(data))
                    self.assertFalse(app.kimi_month_expired(data, now=NOW - 30))

    def test_counter_precedence_is_limited_to_compatible_cycles(self):
        for relative, legacy, expected in (
                (1000, 1000, 80), (1000, 1002, 80), (1000, 1003, 25),
                (1000, -100, 25), (1000, None, 25), (None, None, 80),
                (None, -1, 25), (None, 1000, 80), (-1, 1000, 80), (1, -1, 25)):
            with self.subTest(ratio=relative, count=legacy):
                ratio = {"usedRatio": .25}
                count = {"limit": 100, "used": 80}
                if relative is not None:
                    ratio["resetTime"] = NOW + relative
                if legacy is not None:
                    count["reset_time"] = (NOW + legacy) * 1000
                result = app._parse_kimi_api_quota({
                    "usages": {"limit5h": ratio, "limit7d": ratio},
                    "limits": [{"window": {"duration": 300, "timeUnit": "MINUTE"}, "detail": count}],
                    "usage": count})
                self.assertEqual([w["tag"] for w in result["windows"]], ["5h", "w"])
                for win in result["windows"]:
                    self.assertEqual(win["used_percent"], expected)
                    if expected == 25:
                        self.assertNotIn("amount", win)
                        self.assertEqual(win["reset_at"], ratio.get("resetTime"))
                    else:
                        self.assertEqual(win["amount_left"], 20)

    def test_mismatched_monthly_attribution_is_not_borrowed_from_another_cycle(self):
        for diff, expected in ((1, .2), (10, None)):
            data = app._parse_kimi_api_quota({"usages": {
                "limitMonthTotal": {"usedRatio": .4, "resetAt": NOW + 4000},
                "limitMonthCode": {"usedRatio": .2, "reset_at": NOW + 4000 + diff}}})
            self.assertEqual(data["used_ratio"], .4)
            self.assertEqual(data["code_used_ratio"], expected)


class GlmSourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(app.time, "time", return_value=NOW))
        self.enterContext(patch.object(app, "_urlopen", side_effect=AssertionError("offline tests only")))
        self.enterContext(patch.object(app._zcode_plan_cache, "get", return_value=(None, None)))

    def monitor(self, limits):
        with patch.object(app, "_read_zcode_quota", return_value={"limits": limits}):
            return app._fetch_zcode_monitor(credential=("fixture", "https://example.invalid"))[0]

    def test_unrelated_quotas_do_not_displace_plan_or_legacy_windows(self):
        row = {"unit": 3, "number": 5, "percentage": 25}
        unrelated = [dict(row, type="TIME_LIMIT"), dict(row, type="OTHER_LIMIT"), dict(row, type=None)]
        self.assertIsNone(self.monitor(unrelated))
        for entry in (row, dict(row, type="CREDIT_LIMIT"), dict(row, type="TOKENS_LIMIT")):
            with self.subTest(entry=entry):
                windows = self.monitor(unrelated + [entry, dict(row, unit=6, number=1, type="CREDIT_LIMIT")])
                self.assertEqual([w["tag"] for w in windows], ["5h", "w"])

    def test_five_hour_reset_boundary_and_other_windows(self):
        for unit, number, seconds, expected in ((3, 5, 18060, True), (3, 5, 18061, False),
                                                 (3, 5, 36000, False), (6, 1, 36000, True)):
            with self.subTest(unit=unit, seconds=seconds):
                result = self.monitor([{"type": "CREDIT_LIMIT", "unit": unit, "number": number,
                                        "percentage": 35, "nextResetTime": (NOW+seconds)*1000}])[0]
                self.assertEqual(result["used_percent"], 35)
                self.assertEqual(result["reset_at"], NOW+seconds if expected else None)

    def test_cached_bad_reset_is_ignored_in_layout_and_recheck_schedule(self):
        win = {"tag": "5h", "used_percent": 35, "reset_at": NOW + 36000}
        data = {"windows": [win]}
        self.assertIsNone(app._display_windows("zcode", data)[0]["reset_at"])
        self.assertEqual(win["reset_at"], NOW + 36000)
        self.assertEqual(app.quota_timing("zcode", win, now=NOW)[0], "滚动")
        self.assertEqual(app.quota_timing("zcode", win, now=NOW, stale=True)[0], "待刷新")
        self.assertEqual(app.quota_timing("zcode", dict(win, used_percent=0), now=NOW)[0], "已满")
        self.assertEqual(app.quota_timing("kimi", win, now=NOW)[0], "10h0m")
        bar = bare_bar()
        bar._accept_quota("zcode", data)
        self.assertNotIn("zcode", bar._reset_checks)
        bar._accept_quota("zcode", {"windows": [win, dict(win, tag="w", reset_at=NOW+45000)]})
        self.assertEqual(bar._reset_checks["zcode"], NOW+45000)

    def test_impossible_reset_in_legacy_cache_does_not_become_valid_after_hours_offline(self):
        data = {"windows": [{"tag": "5h", "used_percent": 35, "reset_at": NOW + 3600}]}
        entries = app._public_cache_entries({"zcode": {"saved_at": NOW - 6 * 3600, "data": data}})
        self.assertIsNone(entries["zcode"]["data"]["windows"][0]["reset_at"])
        self.assertEqual(data["windows"][0]["reset_at"], NOW + 3600)
