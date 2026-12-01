"""Exercise concurrent official login changes using only temporary files and synthetic quota replies."""

import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import tokenduck as app
from test_codex_subscription import jwt


def login(generation=1, account="fixture-account", user="fixture-person"):
    claims = {"chatgpt_account_id": account, "chatgpt_user_id": user, "chatgpt_plan_type": "plus"}
    access = jwt({"iat": generation, "https://api.openai.com/auth": claims})
    identity = jwt({"https://api.openai.com/auth": dict(claims, chatgpt_subscription_active_until=2000+generation)})
    return {"tokens": {"account_id": account, "access_token": access, "id_token": identity}}


class CodexRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "auth.json"
        self.enterContext(patch.object(app, "AUTH_PATH", str(self.path)))
        self.request = self.enterContext(patch.object(app, "_urlopen"))
        self.initial = self.write_login()

    def write_login(self, **kwargs):
        auth = login(**kwargs)
        self.path.write_text(json.dumps(auth), encoding="utf-8")
        return auth

    def http_error(self, code):
        exc = urllib.error.HTTPError(app.USAGE_URL, code, "quota request failed", {}, None)
        self.addCleanup(exc.close)
        return exc

    def test_official_token_rotated_in_flight_is_used_once_for_the_same_account(self):
        def respond(request, timeout):
            if self.request.call_count == 1:
                self.assertEqual(request.get_header("Authorization"), "Bearer " + self.initial["tokens"]["access_token"])
                self.write_login(generation=2)
                raise self.http_error(401)
            self.assertEqual(request.get_header("Authorization"), "Bearer " + login(2)["tokens"]["access_token"])
            return io.StringIO('{"plan_type":"plus"}')

        self.request.side_effect = respond
        self.assertEqual(app.fetch_usage(), {"plan_type": "plus", "subscription_until": 2002})
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(json.loads(self.path.read_bytes()), login(2))

    def test_same_rejected_token_needs_verification_and_is_never_replayed(self):
        before = self.path.read_bytes()
        self.request.side_effect = self.http_error(401)
        with self.assertRaises(app.QuotaAuthError):
            app.fetch_usage()
        self.assertEqual(self.path.read_bytes(), before)
        self.request.assert_called_once()

    def test_changed_account_or_user_is_not_used_to_replay_a_rejected_request(self):
        for fields in ({"account": "fixture-other"}, {"user": "another-fixture-person"}):
            with self.subTest(fields=fields):
                self.write_login()
                def switch(*_args, **_kwargs):
                    self.write_login(generation=2, **fields)
                    raise self.http_error(401)
                self.request.reset_mock()
                self.request.side_effect = switch
                with self.assertRaisesRegex(app.TemporaryQuotaError, "切换"):
                    app.fetch_usage()
                self.request.assert_called_once()

    def test_partial_official_file_is_reread_after_a_short_pause(self):
        self.path.write_text('{"tokens":', encoding="utf-8")
        self.request.return_value = io.StringIO('{"plan_type":"plus"}')
        with patch.object(app.time, "sleep", side_effect=lambda _: self.write_login(generation=2)) as wait:
            self.assertEqual(app.fetch_usage()["subscription_until"], 2002)
        wait.assert_called_once()
        self.request.assert_called_once()

    def test_read_failures_are_distinct_from_a_missing_file_or_key_only_login(self):
        self.path.write_bytes(b"{")
        with patch.object(app.time, "sleep"):
            with self.assertRaises(app.TemporaryQuotaError):
                app.fetch_usage()
            with patch("builtins.open", side_effect=PermissionError()), self.assertRaises(app.TemporaryQuotaError):
                app.fetch_usage()
            self.path.unlink()
            with self.assertRaises(app.QuotaAuthError):
                app.fetch_usage()
            self.path.write_text('{"auth_mode":"apikey","tokens":null}', encoding="utf8")
            with self.assertRaises(app.QuotaAuthError):
                app.fetch_usage()
        self.request.assert_not_called()

    def test_rate_limit_and_network_error_preserve_the_official_login(self):
        before = self.path.read_bytes()
        for exc, expected in ((self.http_error(429), app.QuotaRateLimitError),
                              (self.http_error(500), app.TemporaryQuotaError),
                              (urllib.error.URLError("unreachable"), app.TemporaryQuotaError)):
            with self.subTest(expected=expected):
                self.request.reset_mock()
                self.request.side_effect = exc
                with self.assertRaises(expected):
                    app.fetch_usage()
                self.request.assert_called_once()
                self.assertEqual(self.path.read_bytes(), before)

    def test_network_retry_and_rotation_share_a_bounded_request_budget(self):
        def respond(*_args, **_kwargs):
            if self.request.call_count == 1:
                raise ConnectionResetError()
            if self.request.call_count == 2:
                self.write_login(generation=2)
                raise self.http_error(401)
            raise self.http_error(503)

        self.request.side_effect = respond
        with patch.object(app.time, "sleep"), self.assertRaises(app.TemporaryQuotaError):
            app.fetch_usage()
        self.assertEqual(self.request.call_count, 3)

    def test_no_rotation_retry_past_deadline(self):
        def rotate(*_args, **_kwargs):
            self.write_login(generation=2)
            raise self.http_error(401)

        with patch.object(app, "_read_quota_json", side_effect=rotate) as read, \
             patch.object(app.time, "monotonic", side_effect=[100, 100, 116]), \
             self.assertRaises(app.TemporaryQuotaError):
            app.fetch_usage(timeout=15)
        read.assert_called_once()


if __name__ == "__main__":
    unittest.main()
