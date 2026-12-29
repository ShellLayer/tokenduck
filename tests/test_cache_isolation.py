"""Local snapshot ownership, using disposable accounts and no external calls."""

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_codex_recovery import login
from test_codex_subscription import jwt
from test_tokenduck import bare_bar


class CacheIsolationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for attr, filename in (("AUTH_PATH", "login.json"), ("CACHE_PATH", "cache.json"),
                               ("ZCODE_CFG_PATH", "zcode.json"), ("ZCODE_CRED_PATH", "credentials.json")):
            self.enterContext(patch.object(app, attr, str(directory / filename)))
        self.enterContext(patch.object(app, "DATA_DIR", str(directory)))
        self.enterContext(patch.object(app, "ACCOUNT_STORE", app.CredentialStore(str(directory/"accounts.dat"))))
        self.enterContext(patch.object(app, "subprocess", Mock()))
        app.subprocess.Popen.side_effect = AssertionError("unexpected sign-in")
        for name in ("_urlopen", "import_kimi_web_from_desktop", "import_kimi_web_from_browser"):
            self.enterContext(patch.object(app, name, side_effect=AssertionError("unexpected network/import")))
        self.auth = Path(app.AUTH_PATH)
        self.auth.write_text(json.dumps(login()), encoding="utf-8")
        app.ACCOUNT_STORE.update({"kimi_api_key": "fixture-kimi", "kimi_auth_mode": "key",
                                  "zcode_key": {"key": "fixture-glm", "site": "bigmodel"}})
        self.codex = {"plan_type": "plus", "rate_limit": {"primary_window": {
            "used_percent": 49, "limit_window_seconds": 604800}}}
        self.kimi = {"usages": {"limit_5h": {"used_ratio": .3}, "limit_month_total": {"used_ratio": .85}}}
        self.glm = [{"tag": "5h", "used_percent": 93, "reset_at": time.time() + 60}]

    def bar(self):
        bar = bare_bar()
        bar._post_ui = Mock()
        bar._stage_cached_quota(app.load_usage_cache(include_proofs=True))
        return bar

    def prime(self):
        bar = self.bar()
        with patch.object(app, "_read_quota_json", side_effect=[self.codex.copy(), self.kimi]), \
                patch.object(app, "_fetch_zcode_monitor", return_value=(self.glm, "lite", "GLM Lite", None)):
            for p in app.DEFAULT_PROVIDERS:
                bar._check_one(p)
        self.assertEqual(set(bar.last_success), set(app.DEFAULT_PROVIDERS))
        self.assertTrue(all(bar._cache_proofs.values()))
        return bar

    def test_startup_does_not_display_unverified_cache_and_owner_matches_on_worker(self):
        primed = self.prime()
        self.auth.write_text(json.dumps(login(2)), encoding="utf-8")
        with patch.object(app, "_current_owner") as current, patch.object(app, "unprotect_bytes") as decrypt:
            bar = self.bar()
            self.assertFalse(bar.last_success)
            self.assertTrue(bar._had_usage)
            self.assertTrue(all(getattr(bar, field) is None for field, _ in app._ACCOUNT_FIELDS.values()))
            current.assert_not_called()
            decrypt.assert_not_called()
        with patch.object(app, "_read_quota_json", side_effect=TimeoutError()), \
                patch.object(app, "_fetch_zcode_monitor", side_effect=TimeoutError()):
            bar.fetch_once()
        self.assertEqual(bar.last_success, primed.last_success)
        for p in app.DEFAULT_PROVIDERS:
            data, error = app._ACCOUNT_FIELDS[p]
            self.assertEqual(getattr(bar, data), getattr(primed, data))
            self.assertTrue(getattr(bar, error))
        self.assertFalse(bar._availability)
        self.assertFalse(bar._reset_checks)
        self.assertNotIn("fixture-", Path(app.CACHE_PATH).read_text(encoding="utf8"))
        self.assertNotIn("owner_proof", json.dumps(app.load_usage_cache()))
        for digest in bar._cache_owners.values():
            self.assertNotIn(digest.hex(), Path(app.CACHE_PATH).read_text(encoding="utf8"))

    def test_other_worker_saves_do_not_lose_unchecked_entries(self):
        self.prime()
        bar = self.bar()
        bar._restore_cached_quota("codex")
        bar._save_cache()
        self.assertEqual(set(self.bar()._pending_cache), set(app.DEFAULT_PROVIDERS))
        self.assertEqual(set(bar.last_success), {"codex"})

    def test_changed_workspace_user_or_missing_user_cannot_reuse_cache(self):
        self.prime()
        for value in (login(account="second-workspace"), login(user="someone-else"),
                      {"tokens": {"account_id": "fixture-account", "access_token": "opaque"}}, {}):
            with self.subTest():
                self.auth.write_text(json.dumps(value), encoding="utf8")
                with patch.object(app.time, "sleep"):
                    bar = self.bar()
                    bar._restore_cached_quota("codex")
                self.assertIsNone(bar.data)
                self.assertNotIn("codex", bar.last_success)
                self.assertFalse(bar._post_ui.called)

    def test_switch_while_proof_is_being_checked_cannot_show_an_old_workspace(self):
        self.prime()
        bar = self.bar()
        decrypt = app.unprotect_bytes

        def switch(proof):
            self.auth.write_text(json.dumps(login(account="new-workspace")), encoding="utf8")
            return decrypt(proof)

        with patch.object(app, "unprotect_bytes", side_effect=switch):
            bar._restore_cached_quota("codex")
        self.assertIsNone(bar.data)
        self.assertNotIn("codex", bar.last_success)
        bar._post_ui.assert_not_called()

    def test_legacy_unbound_tampered_and_copied_proofs_are_not_displayed(self):
        self.prime()
        original = app.load_usage_cache(include_proofs=True)
        for fields in ({"owner_proof": None}, {"owner_proof": "not-base64!"},
                       {"owner_proof": original["zcode"]["owner_proof"]},
                       {"saved_at": 1234}, {"data": {"plan_type": "pro"}}):
            with self.subTest():
                edited = dict(original, codex=dict(original["codex"], **fields))
                Path(app.CACHE_PATH).write_text(json.dumps(edited), encoding="utf8")
                bar = self.bar()
                bar._restore_cached_quota("codex")
                self.assertIsNone(bar.data)
                bar._restore_cached_quota("kimi")
                self.assertIsNotNone(bar.kimi_data)

    def test_key_or_site_changes_invalidate_only_their_own_records(self):
        self.prime()
        app.ACCOUNT_STORE.update({"kimi_api_key": "different", "zcode_key": {"key": "fixture-glm", "site": "zai"}})
        bar = self.bar()
        for p in app.PROVIDERS:
            bar._restore_cached_quota(p)
        self.assertEqual(set(bar.last_success), {"codex"})

    def test_runtime_switch_then_offline_cannot_leave_a_different_accounts_balance(self):
        bar = self.prime()
        self.auth.write_text(json.dumps(login(user="replacement")), encoding="utf8")
        with patch.object(app, "fetch_usage", side_effect=app.TemporaryQuotaError("offline")):
            bar._check_one("codex")
        self.assertIsNone(bar.data)
        self.assertNotIn("data", app.load_usage_cache()["codex"])
        self.assertEqual(set(bar.last_success), {"kimi", "zcode"})

    def test_kimi_session_renewal_preserves_binding_but_not_user_switch(self):
        def session(user, gen):
            return {"access_token": jwt({"sub": user, "iat": gen, "exp": 4000000000})}
        app._save_kimi_web_cred(session("fixture-first", 1))
        bar = self.bar()
        with patch.object(app, "_connect_post", return_value={"ratelimitCode5h": {"ratio": .35}}):
            bar._check_one("kimi")
        app._save_kimi_web_cred(session("fixture-first", 2))
        renewed = self.bar()
        renewed._restore_cached_quota("kimi")
        self.assertIsNotNone(renewed.kimi_data)
        app._save_kimi_web_cred(session("fixture-next", 1))
        changed = self.bar()
        changed._restore_cached_quota("kimi")
        self.assertIsNone(changed.kimi_data)
        self.assertNotIn("fixture-", Path(app.CACHE_PATH).read_text(encoding="utf8"))

    def test_legacy_glm_monthly_sources_are_checked_without_decrypting_login(self):
        path = Path(app.ZCODE_CRED_PATH)
        app.ACCOUNT_STORE.update(remove=("zcode_key",))
        path.write_text(json.dumps({"zcodejwttoken": "fixture-1", "oauth:bigmodel:access_token": "fixture-2"}))
        with patch.object(app, "_zcode_decrypt", return_value="fixture"), \
                patch.object(app, "_read_zcode_quota", return_value={"total_usage": {"used": 2, "limit": 20}}):
            self.bar()._check_one("zcode")
        with patch.object(app, "_zcode_decrypt", side_effect=AssertionError("refresh not needed")):
            same = self.bar()
            same._restore_cached_quota("zcode")
            self.assertIsNotNone(same.zcode_data)
            path.write_text(json.dumps({"zcodejwttoken": "other", "oauth:bigmodel:access_token": "fixture-2"}))
            changed = self.bar()
            changed._restore_cached_quota("zcode")
            self.assertIsNone(changed.zcode_data)

    def test_proof_failure_never_blocks_fresh_quota_or_a_verified_key_change(self):
        bar = self.prime()
        with patch.object(app, "_read_quota_json", return_value=self.codex.copy()), \
                patch.object(app, "protect_bytes", side_effect=app.CredentialStoreError("locked")):
            bar._check_one("codex")
        self.assertIsNone(bar.error)
        self.assertNotIn("codex", self.bar()._pending_cache)
        with patch.object(app, "_read_quota_json", return_value=self.kimi):
            bar._change_key("kimi", "fixture-second-key", "", False)
        loaded = self.bar()
        loaded._restore_cached_quota("kimi")
        self.assertEqual(loaded.kimi_data, bar.kimi_data)


if __name__ == "__main__":
    unittest.main()
