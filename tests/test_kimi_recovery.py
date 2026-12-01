"""Kimi quota and renewal failures use synthetic sessions and no external requests."""

import http.client
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import tokenduck as app
from test_tokenduck import session


class KimiRecoveryTests(unittest.TestCase):
    def http_error(self, code):
        error = HTTPError("https://example.invalid/", code, "fixture", {}, None)
        self.addCleanup(error.close)
        return error

    def test_ambiguous_or_transient_renewal_failure_preserves_binding(self):
        expired = session(time.time() - 10)
        cases = ((self.http_error(400), RuntimeError), (self.http_error(403), RuntimeError),
                 (self.http_error(429), app.QuotaRateLimitError), (self.http_error(503), app.TemporaryQuotaError),
                 (TimeoutError(), app.TemporaryQuotaError), (http.client.IncompleteRead(b""), app.TemporaryQuotaError))
        for response, kind in cases:
            with self.subTest(response=response), patch.object(app, "_read_kimi_web_cred", return_value=expired), \
                 patch.object(app, "_connect_post", side_effect=response) as post, \
                 patch.object(app, "_save_kimi_web_cred") as save, patch.object(app, "_bind_kimi_web") as bind, \
                 patch.object(app, "_discard_kimi_web_cred") as discard, self.assertRaises(kind) as caught:
                app._fetch_kimi_by_web()
            self.assertIs(type(caught.exception), kind)
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0], app.KIMI_WEB_REFRESH_URL)
            save.assert_not_called()
            bind.assert_not_called()
            discard.assert_not_called()

    def test_a_quota_denial_after_preemptive_renewal_does_not_rotate_twice(self):
        with patch.object(app, "_read_kimi_web_cred", return_value=session(time.time() - 10)), \
             patch.object(app, "_kimi_web_refresh", return_value=session()) as renew, \
             patch.object(app, "_connect_post", side_effect=self.http_error(401)) as quota, \
             patch.object(app, "_bind_kimi_web") as bind, patch.object(app, "_discard_kimi_web_cred") as discard, \
             self.assertRaisesRegex(app.QuotaAuthError, "已保留独立会话") as caught:
            app._fetch_kimi_by_web()
        self.assertIs(type(caught.exception), app.QuotaAuthError)
        renew.assert_called_once()
        quota.assert_called_once()
        bind.assert_not_called()
        discard.assert_not_called()

    def test_only_explicit_renewal_denial_starts_same_account_recovery(self):
        old = session(time.time() - 10)
        fresh = session()
        quota = {"ratelimitCode5h": {"enabled": True}}
        with patch.object(app, "_read_kimi_web_cred", return_value=old), \
             patch.object(app, "_connect_post", side_effect=[self.http_error(401), quota]), \
             patch.object(app, "_discard_kimi_web_cred") as discard, \
             patch.object(app, "_bind_kimi_web", return_value=fresh) as bind:
            result = app._fetch_kimi_by_web()
        self.assertTrue(result["windows"])
        bind.assert_called_once_with(15, "test-user")
        discard.assert_called_once()

    def test_web_quota_transport_errors_never_enter_login_recovery(self):
        for failure, kind in ((self.http_error(429), app.QuotaRateLimitError),
                              (ConnectionResetError(), app.TemporaryQuotaError)):
            with self.subTest(failure=failure), patch.object(app, "_read_kimi_web_cred", return_value=session()), \
                 patch.object(app, "_connect_post", side_effect=failure) as fetch, \
                 patch.object(app, "_kimi_web_refresh") as renew, patch.object(app, "_bind_kimi_web") as bind, \
                 patch.object(app, "_discard_kimi_web_cred") as discard, self.assertRaises(kind):
                app._fetch_kimi_by_web()
            fetch.assert_called_once()
            renew.assert_not_called()
            bind.assert_not_called()
            discard.assert_not_called()

    def test_key_quota_response_classifies_auth_and_transient_failures(self):
        for status, kind in ((401, app.QuotaAuthError), (429, app.QuotaRateLimitError), (503, app.TemporaryQuotaError)):
            with self.subTest(status=status), patch.object(app, "_read_quota_json", side_effect=self.http_error(status)), \
                 self.assertRaises(kind):
                app._fetch_kimi_by_api_key("fixture")
