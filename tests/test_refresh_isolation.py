"""Provider coordination, account changes and public quota caches, with no UI or network."""

import json
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import tokenduck as app
from test_tokenduck import bare_bar


class RefreshIsolationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.cache = Path(directory, "usage_cache.json")
        self.enterContext(patch.object(app, "DATA_DIR", directory))
        self.enterContext(patch.object(app, "CACHE_PATH", str(self.cache)))
        # An unplanned provider call is a test failure, never a request to a real account.
        self.reads = {p: self.enterContext(patch.object(app, function)) for p, function in (
            ("codex", "fetch_usage"), ("kimi", "fetch_kimi_quota"), ("zcode", "fetch_zcode_quota"))}
        self.bar = bare_bar()
        self.bar._post_ui = Mock()
        self.sample = {"codex": {"rate_limit": {"primary_window": {"used_percent": 12}}},
                       "kimi": {"windows": [{"tag": "w", "used_percent": 13}]},
                       "zcode": {"windows": [{"tag": "w", "used_percent": 14}]}}
        for provider, read in self.reads.items():
            read.return_value = self.sample[provider]

    def wait_for_workers(self, workers):
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive(), "Provider worker did not finish")

    def test_busy_platform_queues_one_read_while_other_results_reach_ui_and_disk(self):
        delivered = queue.Queue()
        self.bar._post_ui = delivered.put
        with self.bar._provider_locks["kimi"]:
            workers = self.bar._schedule_refresh()
            for _ in range(8):
                self.bar.refresh_now()
            for _ in range(4):  # Each fast provider may have one coalesced follow-up.
                delivered.get(timeout=3)
                records = app.load_usage_cache()
                if all(records.get(p, {}).get("data") == self.sample[p] for p in ("codex", "zcode")):
                    break
            self.assertEqual(records["codex"]["data"], self.sample["codex"])
            self.assertEqual(records["zcode"]["data"], self.sample["zcode"])
            self.reads["kimi"].assert_not_called()
            with self.bar._refresh_lock:
                workers = set(workers) | set(self.bar._refresh_workers.values())
        self.wait_for_workers(workers)
        self.reads["kimi"].assert_called_once()
        self.assertEqual({p: v["data"] for p, v in app.load_usage_cache().items()}, self.sample)

    def test_reset_checks_are_provider_specific_once_and_stop_after_rejection(self):
        now = time.time()
        self.bar._accept_quota("kimi", {"windows": [{"tag": "w", "used_percent": 12, "reset_at": now+20}],
                                        "used_ratio": .1, "reset_at": now+5})
        self.bar._accept_quota("zcode", {"windows": [{"tag": "5h", "used_percent": 7, "reset_at": now+9}]})
        with patch.object(self.bar, "_schedule_refresh") as schedule:
            self.bar._check_resets(now)
            schedule.assert_not_called()
            self.bar._check_resets(now+6)
            self.bar._check_resets(now+7)
            schedule.assert_called_once_with(["kimi"])
            self.reads["zcode"].side_effect = app.QuotaRateLimitError("rate")
            self.bar._fetch_provider("zcode")
            self.bar._check_resets(now+30)
            schedule.assert_called_once_with(["kimi"])

    def test_repeated_requests_during_reads_produce_only_one_followup_per_provider(self):
        entered = {p: threading.Event() for p in self.reads}
        release = threading.Event()

        def read(provider):
            entered[provider].set()
            if not release.wait(4):
                raise RuntimeError("Test worker timed out")
            return self.sample[provider]

        for provider, mock in self.reads.items():
            mock.side_effect = lambda p=provider: read(p)
        workers = self.bar._schedule_refresh()
        try:
            self.assertTrue(all(event.wait(2) for event in entered.values()))
            for _ in range(16):
                self.assertEqual(self.bar._schedule_refresh(), workers)
        finally:
            release.set()
            self.wait_for_workers(workers)
        self.assertEqual([mock.call_count for mock in self.reads.values()], [2, 2, 2])
        self.assertFalse(self.bar._refresh_workers)
        self.assertEqual({p: e["data"] for p, e in app.load_usage_cache().items()}, self.sample)

    def test_queued_requests_share_an_explicit_auth_or_rate_rejection(self):
        for exc in (app.QuotaAuthError("rejected"), app.QuotaRateLimitError("limited")):
            with self.subTest(error=type(exc).__name__):
                # Each denial starts with a fresh connection. The first case pauses automatic reads.
                self.bar._forget_quota("kimi")
                entered, release = threading.Event(), threading.Event()

                def deny():
                    entered.set()
                    release.wait(4)
                    raise exc

                self.reads["kimi"].reset_mock()
                self.reads["kimi"].side_effect = deny
                workers = self.bar._schedule_refresh()
                try:
                    self.assertTrue(entered.wait(2))
                    self.bar.refresh_now()
                    with self.bar._refresh_lock:
                        workers = set(workers) | set(self.bar._refresh_workers.values())
                finally:
                    release.set()
                    self.wait_for_workers(workers)
                self.reads["kimi"].assert_called_once()
                self.assertEqual(self.bar.last_issues["kimi"]["kind"], app.issue_kind(exc))

    def test_corrupt_record_isolated_on_load_including_its_independent_issue(self):
        self.bar._save_cache()
        stored = json.loads(self.cache.read_text(encoding="utf8"))
        stamp = time.time()
        stored["codex"].update(data={"rate_limit": "unexpected"}, last_issue={"kind": "read", "at": stamp})
        self.cache.write_text(json.dumps(stored), encoding="utf8")
        loaded = app.load_usage_cache()
        self.assertEqual(loaded["codex"], {"last_issue": {"kind": "read", "at": stamp}})
        for p in ("kimi", "zcode"):
            self.assertEqual(loaded[p], stored[p])

    def test_malformed_live_response_does_not_overwrite_other_readings_or_last_success(self):
        old, stamp = self.bar.data, self.bar.last_success["codex"]
        for data in ({"rate_limit": "broken"}, {"credits": []}, {"rate_limit": {"primary_window": 1}},
                     {"rate_limit": {"primary_window": {"used_percent": 12, "reset_at": "unparseable"}}}):
            with self.subTest(data=data):
                self.reads["codex"].return_value = data
                self.bar.fetch_once()
                self.assertIs(self.bar.data, old)
                self.assertEqual(self.bar.last_success["codex"], stamp)
                self.assertEqual(self.bar.last_issues["codex"]["kind"], "read")
                self.assertEqual(len(self.bar.bar_rows()), len(app.PROVIDERS))
                self.assertEqual(app.load_usage_cache()["zcode"]["data"], self.sample["zcode"])

    def test_cache_projects_nested_fields_and_round_trips_plan_without_quota_windows(self):
        entries = {
            "codex": {"saved_at": time.time(), "data": {"plan_type": "plus",
                      "credits": {"has_credits": True, "balance": "12", "unexpected": "fixture-secret"}}},
            "kimi": {"saved_at": time.time(), "data": {"windows": [
                      {"tag": "w", "used_percent": "17", "reset_at": None, "unexpected": "fixture-secret"}]}},
        }
        app.save_usage_cache(entries)
        self.assertNotIn("fixture-secret", self.cache.read_text(encoding="utf8"))
        loaded = app.load_usage_cache()
        self.assertEqual(loaded["codex"]["data"]["credits"], {"has_credits": True, "balance": 12})
        self.assertEqual(loaded["kimi"]["data"]["windows"][0], {"tag": "w", "used_percent": 17, "reset_at": None})

    def test_manual_key_remove_persists_invalidation_before_committing_and_fallback(self):
        self.bar._save_cache()
        order = []

        def capture(point):
            order.append((point, set(app.load_usage_cache())))

        def fallback():
            capture("read")
            raise app.TemporaryQuotaError("offline")

        self.reads["kimi"].side_effect = fallback
        with patch.object(app.ACCOUNT_STORE, "update", side_effect=lambda *a, **kw: capture("credential")):
            self.bar._change_key("kimi", "", "bigmodel", True)
        unaffected = {"codex", "zcode"}
        self.assertEqual(order, [("credential", unaffected), ("read", unaffected)])
        self.assertNotIn("data", app.load_usage_cache()["kimi"])

    def test_successful_cli_login_clears_previous_disk_reading_before_new_verification(self):
        self.bar._save_cache()
        observed = []

        def read():
            observed.append(set(app.load_usage_cache()))
            return self.sample["codex"]

        self.reads["codex"].side_effect = read
        self.bar._check_one("codex", new_login=True)
        self.assertEqual(observed, [{"kimi", "zcode"}])
        self.assertEqual(app.load_usage_cache()["codex"]["data"], self.sample["codex"])

    def test_account_mutation_requires_cache_invalidation_and_failed_store_restores_old_cache(self):
        self.bar._save_cache()
        old, expected = self.bar.kimi_data, app.load_usage_cache()
        with patch.object(app.os, "replace", side_effect=PermissionError()), \
             patch.object(app.ACCOUNT_STORE, "update") as save, self.assertRaisesRegex(RuntimeError, "缓存"):
            self.bar._change_key("kimi", "", "bigmodel", True)
        save.assert_not_called()
        self.assertIs(self.bar.kimi_data, old)
        self.assertEqual(app.load_usage_cache(), expected)
        with patch.object(app.ACCOUNT_STORE, "update", side_effect=app.CredentialStoreError("fixture")), \
             self.assertRaises(app.CredentialStoreError):
            self.bar._change_key("kimi", "", "bigmodel", True)
        self.reads["kimi"].assert_not_called()
        self.assertIs(self.bar.kimi_data, old)
        self.assertEqual(app.load_usage_cache(), expected)

    def test_credential_commit_cannot_race_another_providers_cache_write(self):
        self.bar._save_cache()
        entered, release, other, finished = (threading.Event() for _ in range(4))
        failures = []

        def persist():
            self.assertNotIn("kimi", app.load_usage_cache())
            entered.set()
            self.assertTrue(release.wait(4))

        def switch():
            try:
                self.bar._commit_connection("kimi", self.sample["kimi"], persist)
            except Exception as error:
                failures.append(error)

        def update_other():
            try:
                self.bar._accept_quota("codex", self.sample["codex"])
                other.set()
                self.bar._save_cache()
                finished.set()
            except Exception as error:
                failures.append(error)

        a, b = threading.Thread(target=switch), threading.Thread(target=update_other)
        a.start()
        try:
            self.assertTrue(entered.wait(2))
            b.start()
            self.assertTrue(other.wait(2))
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            self.wait_for_workers(thread for thread in (a, b) if thread.ident is not None)
        self.assertFalse(failures, failures)
        loaded = app.load_usage_cache()
        self.assertEqual(loaded["kimi"]["data"], self.sample["kimi"])
        self.assertEqual(loaded["codex"]["data"], self.sample["codex"])


if __name__ == "__main__":
    unittest.main()
