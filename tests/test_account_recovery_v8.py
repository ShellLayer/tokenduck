"""Synthetic Codex buckets and provider-specific authentication recovery."""

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_tokenduck import bare_bar


class CodexExtraLimitsTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.raw = {
            "plan_type": "plus",
            "rate_limit": {"primary_window": {"used_percent": 91, "limit_window_seconds": 604800}},
            "additional_rate_limits": [
                {"limit_name": "Codex Spark", "metered_feature": "codex_spark", "rate_limit": {
                    "primary_window": {"used_percent": 1.25, "limit_window_seconds": 18000, "reset_at": 5000},
                    "secondary_window": {"used_percent": 6, "limit_window_seconds": 604800}}},
            ],
            "code_review_rate_limit": {"primary_window": {
                "used_percent": 15, "limit_window_seconds": 604800}},
        }

    def test_extra_buckets_are_menu_only_and_do_not_drive_main_quota_or_reset(self):
        self.bar.kimi_data = self.bar.zcode_data = None
        self.bar.kimi_error = self.bar.zcode_error = None
        self.bar.data = app._public_quota("codex", self.raw)
        for mode, spark, weekly, review in (("remaining", "98.75%", "94%", "85%"),
                                             ("used", "1.25%", "6%", "15%")):
            with self.subTest(mode=mode):
                self.bar.cfg["quota_display"] = mode
                sections = self.bar.subscription_sections(now=1400)
                rows = app.subscription_menu_rows(sections)
                menu = "\n".join(text for text, _ in filter(None, rows))
                self.assertIn("Spark · 5h", menu)
                self.assertIn("Spark · 周", menu)
                self.assertIn("代码审查 · 周", menu)
                for expected in (spark, weekly, review, "1h0m"):
                    self.assertIn(expected, menu)
                main = app._taskbar_windows("codex", self.bar.data)
                self.assertEqual([(w["tag"], w["used_percent"]) for w in main], [("w", 91)])
                self.assertEqual(len(sections[0]["windows"]), 1)
                self.assertFalse(sections[0]["limited"])

    def test_bad_or_duplicate_extras_do_not_override_a_valid_main_window(self):
        spark = self.raw["additional_rate_limits"][0]
        self.raw["additional_rate_limits"] += [
            None, {}, {"rate_limit": "invalid"}, dict(spark, metered_feature="codex-spark"),
            dict(spark, metered_feature="codex"), dict(spark, metered_feature="secret@example.invalid"),
            {"metered_feature": "model_B", "rate_limit": {
                "primary_window": {"used_percent": None}, "secondary_window": {
                    "used_percent": 10, "limit_window_seconds": 86400, "reset_at": "bad"}}},
        ]
        clean = app._public_quota("codex", self.raw)
        notes = list(app._codex_extra_notes(clean, "remaining", 1400))
        self.assertEqual(sum(s.startswith("Spark") for s in notes), 2)
        self.assertEqual(sum(s.startswith("model_B · 1d") for s in notes), 1)
        self.assertEqual(len(notes), 4)
        self.assertEqual(clean["rate_limit"], self.raw["rate_limit"])
        self.assertNotIn("secret@", json.dumps(clean))

    def test_cache_round_trip_excludes_other_fields_and_handles_old_cache(self):
        self.raw["additional_rate_limits"][0]["account_id"] = "private-fixture"
        self.raw["additional_rate_limits"][0]["rate_limit"]["primary_window"]["token"] = "private-fixture"
        entry = {"codex": {"data": self.raw, "saved_at": time.time()}}
        clean = app._public_cache_entries(entry)
        self.assertNotIn("private-fixture", json.dumps(clean))
        self.assertEqual(app._public_cache_entries(clean), clean)
        self.assertEqual(list(app._codex_extra_notes({"plan_type": "plus"}, "used", 0)), [])

    def test_extras_without_a_main_quota_never_appear_as_unlimited_main_quota(self):
        del self.raw["rate_limit"]
        clean = app._public_quota("codex", self.raw)
        self.assertEqual(app._display_windows("codex", clean), [])
        self.assertTrue(list(app._codex_extra_notes(clean, "used", 1400)))


class AccountRecoveryTests(unittest.TestCase):
    def setUp(self):
        sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.auth = sandbox / "auth.json"
        self.enterContext(patch.object(app, "AUTH_PATH", str(self.auth)))
        self.enterContext(patch.object(app, "ZCODE_CFG_PATH", str(sandbox / "zcode.json")))
        self.enterContext(patch.object(app, "ZCODE_CRED_PATH", str(sandbox / "credentials.json")))
        self.enterContext(patch.object(app, "_KIMI_DESKTOP_DIR", str(sandbox / "desktop")))
        self.enterContext(patch.object(app, "ACCOUNT_STORE", Mock(path=str(sandbox / "accounts.dat"))))
        self.reads = {provider: self.enterContext(patch.object(app, name)) for provider, name in (
            ("codex", "fetch_usage"), ("kimi", "fetch_kimi_quota"), ("zcode", "fetch_zcode_quota"))}
        self.bar = bare_bar()
        self.bar._save_cache = Mock()
        self.bar._post_ui = Mock()
        for provider, read in self.reads.items():
            read.return_value = getattr(self.bar, app._ACCOUNT_FIELDS[provider][0])

    def wait(self):
        with self.bar._refresh_lock:
            workers = list(self.bar._refresh_workers.values())
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def test_auth_denial_pauses_only_rejected_provider_and_recovers_on_new_login(self):
        self.reads["codex"].side_effect = app.QuotaAuthError("not logged in")
        self.bar._availability["codex"] = True
        self.bar.fetch_once()
        self.bar.fetch_once()
        self.bar._check_auth_changes()
        self.assertEqual([read.call_count for read in self.reads.values()], [1, 2, 2])
        self.assertNotIn("codex", self.bar._availability)
        self.reads["codex"].side_effect = None
        self.auth.write_text("synthetic", encoding="utf8")
        self.bar._check_auth_changes()
        self.wait()
        self.bar._check_auth_changes()
        self.wait()
        self.assertEqual([read.call_count for read in self.reads.values()], [2, 2, 2])
        self.assertNotIn("codex", self.bar._auth_paused)
        self.assertIsNone(self.bar.error)

    def test_manual_verification_can_recheck_unchanged_credentials(self):
        self.reads["zcode"].side_effect = app.QuotaAuthError("rejected")
        self.bar._check_one("zcode")
        self.assertFalse(self.bar._can_read("zcode", self.bar.last_issues["zcode"]))
        self.reads["zcode"].side_effect = None
        self.bar._check_one("zcode")
        self.assertEqual(self.reads["zcode"].call_count, 2)
        self.assertNotIn("zcode", self.bar._auth_paused)
        self.assertIsNone(self.bar.zcode_error)

    def test_late_denial_does_not_pause_a_replacement_login_and_can_join_poll_batch(self):
        def late_denial():
            self.auth.write_text("replacement", encoding="utf8")
            raise app.QuotaAuthError("old session expired")

        self.reads["codex"].side_effect = late_denial
        self.bar._check_one("codex")
        with patch.object(self.bar, "_schedule_refresh") as schedule:
            self.assertEqual(self.bar._check_auth_changes(collect=True), ["codex"])
            self.assertEqual(self.bar._check_auth_changes(collect=True), [])
            schedule.assert_not_called()
        self.reads["codex"].side_effect = None
        self.bar.fetch_once()
        self.assertEqual(self.reads["codex"].call_count, 2)
        self.assertIsNone(self.bar.error)

    def test_kimi_own_session_writes_do_not_loop_but_desktop_changes_resume_reads(self):
        def denied_after_renewal():
            Path(app.ACCOUNT_STORE.path).write_text("renewed", encoding="utf8")
            raise app.QuotaAuthError("quota access denied")

        self.reads["kimi"].side_effect = denied_after_renewal
        self.bar._check_one("kimi")
        self.assertEqual(self.bar._check_auth_changes(collect=True), [])
        self.assertIn("kimi", self.bar._auth_paused)
        desktop = Path(app._KIMI_DESKTOP_DIR)
        desktop.mkdir()
        (desktop / "daimon-storage.json").write_text("fresh", encoding="utf8")
        self.assertEqual(self.bar._check_auth_changes(collect=True), ["kimi"])
        self.reads["kimi"].assert_called_once()

    def test_disabled_provider_is_skipped_after_changes_and_while_waiting(self):
        self.reads["codex"].side_effect = app.QuotaAuthError("missing")
        self.bar._check_one("codex")
        self.bar.cfg["enabled_providers"] = ["kimi"]
        self.auth.write_text("new", encoding="utf8")
        self.bar._check_auth_changes()
        self.bar.fetch_once()
        self.bar._check_one("zcode")
        self.assertEqual([r.call_count for r in self.reads.values()], [1, 1, 0])
        self.bar.cfg["enabled_providers"] = ["codex", "kimi"]
        self.reads["codex"].side_effect = None
        self.bar._check_auth_changes()
        self.wait()
        self.assertEqual(self.reads["codex"].call_count, 2)

    def test_kimi_local_discovery_and_temporary_failures_keep_existing_recovery_paths(self):
        for exc in (app.KimiAuthError("login not yet available"), app.TemporaryQuotaError("offline"),
                    app.QuotaRateLimitError("rate"), RuntimeError("bad response")):
            with self.subTest(error=type(exc).__name__):
                self.reads["kimi"].side_effect = exc
                self.bar._fetch_provider("kimi")
                self.assertNotIn("kimi", self.bar._auth_paused)

    def test_no_file_poll_when_healthy_and_forgetting_clears_auth_pause(self):
        with patch.object(app, "_credential_signature") as signature:
            self.bar._check_auth_changes()
            signature.assert_not_called()
        self.reads["kimi"].side_effect = app.QuotaAuthError("denied")
        self.bar._fetch_provider("kimi")
        self.assertIn("kimi", self.bar._auth_paused)
        self.bar._forget_quota("kimi")
        self.assertNotIn("kimi", self.bar._auth_paused)
        self.assertNotIn("kimi", self.bar._availability)
