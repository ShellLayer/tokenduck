"""Offline route selection, network transitions and recovery scheduling."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.request

import network_route as net
import tokenduck as app
from test_tokenduck import bare_bar


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(app, "_network_route", ("auto", "")))
        self.enterContext(patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:7890",
                                                 "NO_PROXY": "*"}))
        self.windows = self.enterContext(patch.object(net, "windows_proxy", return_value=(False, "", "", "")))
        # Stop at the final HTTPS handler before any DNS or socket activity.
        self.transport = self.enterContext(patch.object(urllib.request.HTTPSHandler, "https_open",
                                                        autospec=True, side_effect=lambda handler, request: request))
        self.enterContext(patch.object(urllib.request.HTTPErrorProcessor, "https_response",
                                       autospec=True, side_effect=lambda handler, request, result: result))

    def test_auto_ignores_environment_and_rechecks_windows_on_every_request(self):
        req = urllib.request.Request(app.KIMI_QUOTA_URL, data=b"{}")
        self.assertEqual(app._urlopen(req).host, "www.kimi.com")
        self.windows.return_value = False, "", "http=one:1111;https=two:2222", ""
        self.assertEqual(app._urlopen(req).host, "two:2222")
        self.windows.return_value = False, "", "two:2222", "*.kimi.com;other.example"
        self.assertEqual(app._urlopen(req).host, "www.kimi.com")
        self.assertEqual(req.host, "www.kimi.com")
        self.assertEqual(os.environ["HTTPS_PROXY"], "http://127.0.0.1:7890")

    def test_direct_and_custom_obey_explicit_route_even_with_no_proxy(self):
        app._configure_network({"network_mode": "custom", "proxy_address": "127.0.0.1:3128"})
        for url in (app.USAGE_URL, app.KIMI_WEB_REFRESH_URL, app.KIMI_SUBSCRIPTION_URL, app.ZCODE_USAGE_URL):
            req = urllib.request.Request(url)
            result = app._urlopen(req)
            self.assertEqual(result.host, "127.0.0.1:3128")
            self.assertEqual(result._tunnel_host, req.host)
        app._configure_network({"network_mode": "direct"})
        self.assertEqual(app._urlopen(req).host, req.host)
        self.windows.assert_not_called()

    def test_invalid_custom_route_never_connects_directly(self):
        app._configure_network({"network_mode": "custom", "proxy_address": ""})
        with self.assertRaisesRegex(RuntimeError, "代理地址"):
            app._urlopen(app.USAGE_URL)
        self.transport.assert_not_called()

    def test_pac_and_windows_bypass(self):
        self.windows.return_value = False, "https://example.invalid/proxy.pac", "default:1234", ""
        with patch.object(net, "_resolve_script", return_value=("pac-host:8080", "")) as resolve:
            self.assertEqual(app._urlopen(app.USAGE_URL).host, "pac-host:8080")
            resolve.assert_called_once_with(app.USAGE_URL, self.windows.return_value[1])
        self.windows.return_value = True, "", "fallback:8080", ""
        with patch.object(net, "_resolve_script", return_value=None):
            self.assertEqual(app._urlopen(app.USAGE_URL).host, "fallback:8080")
        with patch.object(net, "_resolve_script", return_value=("", "")):
            self.assertEqual(app._urlopen(app.USAGE_URL).host, "chatgpt.com")

    def test_proxy_validation(self):
        for value in ("proxy:1", "http://127.0.0.1:7890/", "[::1]:3128"):
            self.assertEqual(net.proxy_address(value), value.removeprefix("http://").rstrip("/"))
        for value in ("", "a:0", "a:65536", "a:xx", "user:password@proxy:80", "a:80/abc",
                      "a:80?query", "https://a:443", "socks5://a:80", "a:80\nexample", "a#x:80"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                net.proxy_address(value)

    def test_legacy_default_and_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(app, "DATA_DIR", directory):
            path = Path(directory, "config.json")
            with patch.object(app, "CONFIG_PATH", str(path)):
                path.write_text('{"interval_minutes": 7}')
                cfg = app.load_config()
                self.assertEqual(cfg["network_mode"], "auto")
                app.save_config(dict(cfg, network_mode="custom", proxy_address="http://proxy:3128"))
                saved = app.load_config()
                self.assertEqual((saved["network_mode"], saved["proxy_address"], saved["interval_minutes"]),
                                 ("custom", "proxy:3128", 7))
                app.save_config(dict(cfg, proxy_address="http://private@proxy:3128"))
                self.assertNotIn("private", path.read_text())
                path.write_text(json.dumps({"network_mode": [], "proxy_address": {}}))
                self.assertEqual(app.load_config()["network_mode"], "auto")


class ReconnectTests(unittest.TestCase):
    def setUp(self):
        self.bar = bare_bar()
        self.bar._schedule_refresh = Mock()

    def test_retry_backoff_and_recovery(self):
        now = 100
        original = self.bar.kimi_data
        with patch.object(app, "fetch_kimi_quota", side_effect=app.TemporaryQuotaError("offline")):
            for delay in (5, 10, 20, 40, 60, 60):
                with patch.object(app.time, "monotonic", return_value=now):
                    self.bar._fetch_provider("kimi")
                self.assertIs(self.bar.kimi_data, original)
                self.bar._recover_network(now + delay - 1)
                self.bar._schedule_refresh.assert_not_called()
                now += delay
                self.bar._recover_network(now)
                self.bar._recover_network(now+1)
                self.bar._schedule_refresh.assert_called_once_with(["kimi"])
                self.bar._schedule_refresh.reset_mock()
        self.bar._accept_quota("kimi", original)
        self.bar._recover_network(now+100)
        self.bar._schedule_refresh.assert_not_called()

    def test_route_change_skips_auth_and_rate_rejections(self):
        with patch.object(app, "fetch_usage", side_effect=app.QuotaAuthError("auth")), \
             patch.object(app, "fetch_kimi_quota", side_effect=app.QuotaRateLimitError("rate")), \
             patch.object(app, "fetch_zcode_quota", side_effect=app.TemporaryQuotaError("offline")):
            for provider in app.DEFAULT_PROVIDERS:
                self.bar._fetch_provider(provider)
        self.bar._recover_network(0, changed=True)
        self.bar._schedule_refresh.assert_called_once_with(["zcode"])

    def test_poll_loop_detects_network_changes_without_waiting_for_interval(self):
        self.bar.cfg["interval_minutes"] = 120
        self.bar.stop_event = Mock()
        self.bar.stop_event.wait.side_effect = [False, False, False, True]
        route = app._network_route
        with patch.object(app, "network_signature", side_effect=[(route, x) for x in (1, 1, 2, 2)]), \
             patch.object(app.time, "monotonic", side_effect=[0, 3, 6, 9]):
            self.bar.poll_loop()
        self.assertEqual(self.bar._schedule_refresh.call_count, 2)
        self.bar._schedule_refresh.assert_called_with(list(app.DEFAULT_PROVIDERS))
