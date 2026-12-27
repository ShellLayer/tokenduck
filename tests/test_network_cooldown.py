"""Synthetic responses only. No account store, socket I/O or UI."""

import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import network_route
import tokenduck as app
from quota_errors import retry_after_seconds
from test_tokenduck import bare_bar


class NetworkCooldownTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.bar._save_cache = Mock()
        self.bar._post_ui = Mock()
        self.clock = self.enterContext(patch.object(app.time, "monotonic", return_value=100))
        self.enterContext(patch.object(app, "_urlopen", side_effect=AssertionError("Unexpected network I/O")))
        self.enterContext(patch.object(app, "ACCOUNT_STORE", Mock()))

    def test_retry_after_parses_seconds_and_http_dates(self):
        self.assertEqual(retry_after_seconds({"Retry-After": " 120 "}), 120)
        with patch.object(app.time, "time", return_value=1704067200.2):
            self.assertEqual(retry_after_seconds({"Retry-After": "Mon, 01 Jan 2024 00:02:00 GMT"}), 120)
        for invalid in ("", "0", "-2", "202x", None, "Mon, 01 Jan 1990 00:00:00 GMT"):
            self.assertEqual(retry_after_seconds({"Retry-After": invalid}), 0)

    def test_quota_sources_propagate_server_delay_without_exposing_header_text(self):
        exc = HTTPError("https://example.invalid", 503, "", {"Retry-After": "120"}, None)
        self.addCleanup(exc.close)
        credential = {"access_token": "fixture", "refresh_token": "fixture"}
        with patch.object(app, "_read_codex_login", return_value=dict(credential, account_id="test")), \
             patch.object(app, "_read_quota_json", side_effect=exc), \
             patch.object(app, "_connect_post", side_effect=exc):
            for read, args in ((app.fetch_usage, ()), (app._kimi_web_refresh, (credential,)),
                               (app._read_kimi_web_quota, (credential, 15)),
                               (app._fetch_kimi_by_api_key, ("fixture",)),
                               (app._read_zcode_quota, (Request("https://example.invalid"), 15))):
                with self.subTest(source=read.__name__), self.assertRaises(app.TemporaryQuotaError) as error:
                    read(*args)
                self.assertEqual(error.exception.retry_after, 120)

    def test_cooldown_filters_route_reset_manual_and_periodic_refresh_until_due(self):
        for code in (429, 503):
            self.clock.return_value = 100
            failure = app.quota_http_error("Kimi", code, "", {"Retry-After": "120"})
            sample = {"windows": [{"tag": "5h", "used_percent": 10}]}
            with self.subTest(code=code), patch.object(app, "fetch_kimi_quota", side_effect=[failure, sample]) as read, \
                 patch.object(app, "fetch_usage", return_value=self.bar.data) as codex, \
                 patch.object(app, "fetch_zcode_quota", return_value=sample) as glm:
                self.bar._fetch_provider("kimi")
                self.clock.return_value = 160
                self.bar.fetch_once()
                codex.assert_called_once()
                glm.assert_called_once()
                self.bar._reset_checks["kimi"] = 160
                self.bar._check_resets(160)
                self.bar._recover_network(160, changed=True)
                with self.assertRaisesRegex(RuntimeError, "60 秒"):
                    self.bar._check_one("kimi")
                read.assert_called_once()
                self.clock.return_value = 220
                self.bar._recover_network(220)
                with self.bar._refresh_lock:
                    workers = tuple(self.bar._refresh_workers.values())
                for worker in workers:
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                self.assertEqual(read.call_count, 2)
                self.assertIsNone(self.bar.kimi_error)
                self.assertNotIn("kimi", self.bar._server_cooldown)

    def test_switching_account_discards_previous_wait(self):
        failure = app.quota_http_error("Kimi", 429, "", {"Retry-After": "120"})
        sample = {"windows": [{"tag": "w", "used_percent": 25}]}
        with patch.object(app, "fetch_kimi_quota", side_effect=[failure, sample]) as read:
            self.bar._fetch_provider("kimi")
            self.bar._commit_connection("kimi", sample, lambda: None)
            self.bar._check_one("kimi")
        self.assertEqual(read.call_count, 2)

    def test_manual_rejection_is_shared_by_an_already_queued_automatic_read(self):
        for failure in (app.QuotaAuthError("denied"), app.QuotaRateLimitError("limited")):
            waiting, release = threading.Event(), threading.Event()

            def deny():
                waiting.set()
                release.wait(3)
                raise failure

            with self.subTest(reason=type(failure)), patch.object(app, "fetch_kimi_quota", side_effect=deny) as read:
                manual = threading.Thread(target=self.bar._check_one, args=("kimi",))
                manual.start()
                self.assertTrue(waiting.wait(2))
                workers = self.bar._schedule_refresh(["kimi"])
                release.set()
                for worker in (manual, *workers):
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                read.assert_called_once()
                self.bar._check_one("kimi")
                self.assertEqual(read.call_count, 2)

    def test_winhttp_probe_failure_does_not_stop_polling(self):
        self.bar.stop_event = Mock()
        self.bar.stop_event.wait.side_effect = [False, True]
        self.bar._schedule_refresh = Mock()
        self.clock.side_effect = [100, 103]
        with patch.object(app, "_network_route", ("auto", "")), \
             patch.object(network_route.socket, "socket", side_effect=OSError("no route")), \
             patch.object(network_route, "windows_proxy", side_effect=[OSError("offline"), (False, "", "", "")]):
            self.bar.poll_loop()
        self.assertEqual(self.bar._schedule_refresh.call_count, 2)
