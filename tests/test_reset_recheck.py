"""Expired quota windows and bounded rereads. No desktop, real credentials or network."""

import threading
import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_tokenduck import bare_bar


def sample(tag="5h", reset=1000, used=100):
    return {"windows": [{"tag": tag, "reset_at": reset, "used_percent": used}]}


class ResetRecheckTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(app.time, "time", return_value=999))
        self.enterContext(patch.object(app, "_credential_signature", return_value=("fixture",)))
        self.enterContext(patch.object(app, "_urlopen", side_effect=AssertionError("Unexpected network read")))
        self.enterContext(patch.object(app, "subprocess"))
        app.subprocess.Popen.side_effect = AssertionError("Unexpected login")
        self.reads = {p: self.enterContext(patch.object(app, fn)) for p, fn in (
            ("codex", "fetch_usage"), ("kimi", "fetch_kimi_quota"), ("zcode", "fetch_zcode_quota"))}
        self.bar = bare_bar()
        self.bar._post_ui = Mock()
        self.bar._save_cache = Mock()
        self.bar._recovery_notice = Mock()

    def due(self, now):
        self.clock.return_value = now
        return self.bar._check_resets(now, collect=True)

    def test_only_observed_future_resets_get_a_bounded_retry_budget(self):
        self.bar._accept_quota("kimi", sample())
        for when in (1000, 1005, 1015, 1030, 1060, 1090):
            self.assertEqual(self.due(when-.01), [])
            self.assertEqual(self.due(when), ["kimi"])
            self.assertEqual(self.due(when), [])
            self.bar._accept_quota("kimi", sample())
        self.assertEqual(self.due(1100), [])
        self.bar._accept_quota("kimi", sample())
        self.assertEqual(self.due(1200), [])
        self.assertNotIn("kimi", self.bar._reset_watches)

    def test_no_retries_for_old_first_read_missing_or_different_period(self):
        self.bar._accept_quota("kimi", sample(reset=998))
        self.assertEqual(self.due(999), [])
        for response in (sample(tag="w"), sample(reset=998), sample(reset=None)):
            with self.subTest(response=response):
                self.clock.return_value = 999
                self.bar._accept_quota("kimi", sample())
                self.assertEqual(self.due(1000), ["kimi"])
                self.bar._accept_quota("kimi", response)
                self.assertEqual(self.due(1010), [])

    def test_slow_reads_or_sleep_never_extend_the_deadline(self):
        self.bar._accept_quota("zcode", sample())
        self.assertEqual(self.due(1000), ["zcode"])
        self.clock.return_value = 1110
        self.bar._accept_quota("zcode", sample())
        self.assertEqual(self.due(1114), [])
        self.assertEqual(self.due(1121), [])
        self.assertNotIn("zcode", self.bar._reset_checks)

    def test_unresolved_month_does_not_hide_other_windows_or_reschedule_on_early_reads(self):
        data = {"windows": [*sample(reset=1008)["windows"], *sample("w", 1350)["windows"]],
                "reset_at": 1000, "used_ratio": .6}
        self.bar._accept_quota("kimi", data)
        self.assertEqual(self.due(1000), ["kimi"])
        self.bar._accept_quota("kimi", data)
        self.clock.return_value = 1003
        self.bar._accept_quota("kimi", data)  # A manual refresh before the planned check.
        self.assertEqual(self.due(1005), ["kimi"])
        self.bar._accept_quota("kimi", data)
        self.assertEqual(self.due(1008), ["kimi"])
        self.bar._accept_quota("kimi", data)
        self.assertEqual(self.due(1013), ["kimi"])
        self.bar._accept_quota("kimi", data)
        self.assertEqual(self.due(1015), ["kimi"])
        self.bar._accept_quota("kimi", data)
        self.assertEqual(self.due(1130), [])  # Both extra timers expired while asleep.
        self.assertEqual(self.due(1350), ["kimi"])

    def test_new_cycle_replaces_old_deadline_and_checks_only_affected_provider(self):
        def codex(reset):
            return {"rate_limit": {"primary_window": {
                "used_percent": 18, "reset_at": reset, "limit_window_seconds": 604800}}}
        self.bar._accept_quota("codex", codex(1000))
        self.bar._accept_quota("zcode", sample(reset=1300))
        self.assertEqual(self.due(1000), ["codex"])
        self.bar._accept_quota("codex", codex(1000))
        self.assertEqual(self.due(1005), ["codex"])
        self.bar._accept_quota("codex", codex(1500))
        self.assertEqual(self.due(1015), [])
        self.assertEqual(self.due(1300), ["zcode"])
        self.assertEqual(self.due(1500), ["codex"])

    def test_coincident_month_and_short_resets_share_a_single_fetch_per_deadline(self):
        quota = dict(sample(), used_ratio=1, reset_at=1000)
        self.bar._accept_quota("kimi", quota)
        self.reads["kimi"].side_effect = [quota, dict(sample(reset=1300), used_ratio=.2, reset_at=7000)]
        for now in (1000, 1005):
            self.clock.return_value = now
            self.bar._check_resets(now)
            with self.bar._refresh_lock:
                workers = tuple(self.bar._refresh_workers.values())
            for worker in workers:
                worker.join(5)
                self.assertFalse(worker.is_alive())
            self.assertEqual(self.due(now), [])
        self.assertEqual(self.due(1200), [])
        self.assertEqual(self.bar._reset_checks, {"kimi": 1300})
        self.assertEqual([r.call_count for r in self.reads.values()], [0, 2, 0])

    def test_forgetting_switching_or_disabling_drops_retry_state(self):
        self.bar._accept_quota("kimi", sample())
        self.bar._accept_quota("zcode", sample())
        self.assertEqual(set(self.due(1000)), {"kimi", "zcode"})
        self.bar._accept_quota("kimi", sample(), new_connection=True)
        self.bar._accept_quota("zcode", sample())
        self.assertEqual(set(self.bar._reset_watches), {"zcode"})
        self.bar._forget_quota("zcode")
        self.assertEqual(self.due(1005), [])
        self.bar._accept_quota("kimi", sample(reset=1010))
        self.assertEqual(self.due(1010), ["kimi"])
        self.bar._accept_quota("kimi", sample(reset=1010))
        with patch.object(app, "_configure_network"):
            self.bar._apply_monitoring(dict(self.bar.cfg, enabled_providers=["codex"]))
        self.assertEqual(self.due(1015), [])
        self.assertFalse(self.bar._reset_watches)

    def test_auth_denial_rate_limit_and_network_failure_cancel_extra_checks(self):
        for error in (app.QuotaAuthError("denied"), app.QuotaRateLimitError("wait", 90),
                      app.TemporaryQuotaError("offline"), RuntimeError("bad response")):
            with self.subTest(error=error):
                self.clock.return_value = 999
                self.bar._forget_quota("kimi")
                self.bar._accept_quota("kimi", sample())
                self.assertEqual(self.due(1000), ["kimi"])
                self.bar._accept_quota("kimi", sample())
                self.reads["kimi"].side_effect = error
                self.bar._fetch_provider("kimi")
                self.assertNotIn("kimi", self.bar._reset_watches)
                self.assertEqual(self.due(1010), [])
                if isinstance(error, app.TemporaryQuotaError):
                    self.assertIn("kimi", self.bar._network_retries)
                if isinstance(error, app.QuotaRateLimitError):
                    self.assertIn("kimi", self.bar._server_cooldown)
                if isinstance(error, app.QuotaAuthError):
                    self.assertIn("kimi", self.bar._auth_paused)

    def test_expired_snapshot_showing_room_cannot_trigger_recovery(self):
        self.bar.cfg["notify_recovery"] = True
        self.bar._accept_quota("kimi", sample())
        self.assertEqual(self.due(1000), ["kimi"])
        self.bar._accept_quota("kimi", sample(used=0))
        self.assertEqual(self.due(1005), ["kimi"])
        self.bar._accept_quota("kimi", sample(used=11))
        self.bar._post_ui.assert_not_called()

    def test_active_request_spanning_boundary_does_not_get_an_immediate_duplicate(self):
        entered, release = threading.Event(), threading.Event()

        def read():
            entered.set()
            if not release.wait(5):
                raise AssertionError("Test worker timed out")
            return sample()

        self.reads["kimi"].side_effect = read
        self.bar._accept_quota("kimi", sample())
        workers = self.bar._schedule_refresh(["kimi"])
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.due(1000), [])
        finally:
            release.set()
            for worker in workers:
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.reads["kimi"].assert_called_once()
        self.assertEqual(self.due(1004), [])
        self.assertEqual(self.due(1005), ["kimi"])


if __name__ == "__main__":
    unittest.main()
