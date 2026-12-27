"""The two Apple caches: a conditional SOFA feed fetch, and a TTL'd store version map.

Both existed as unconditional network calls on every run of the light that runs most often
(every 30 minutes) against the slowest-churning data the daemon tracks. The properties worth
pinning are not "it is faster" but the ones a cache can get wrong:

  * a body inside its TTL costs no request at all, and past it costs a header exchange
  * a 304 restarts the clock without rewriting the ~283KB body it confirms
  * a changed feed URL or storefront invalidates what was cached under the old one
  * an *unresolved* store title is never remembered, or an app Apple starts publishing stays
    invisible for a whole TTL - a remembered version is merely stale, a remembered miss is wrong
  * a cache hit keeps its original age, so reading it cannot extend the TTL forever

Every curl invocation is fixtured; nothing here touches the network.
"""

import datetime
import json
import os
import plistlib
import shlex
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Sequence, Tuple

import artifacts
import checks_apple
import dtcommon
import recheck_scenes
import resolution_model
import resolutions
import test_light_promise

# One attempt, no backoff: the retry policy is dtcommon's and is tested there, and a real one
# would make a failure case sleep through its sets.
# The SOFA feed URL the Software Update tests hand the check, and its cache sidecar names.
SOFA_FEED_URL_FIXTURE = "https://sofa.example/v1/macos_data_feed.json"
NO_RETRY: Dict[str, Any] = {
    "attempts_per_set": 1,
    "sets": 1,
    "initial_backoff_seconds": 0,
    "backoff_multiplier": 1,
    "pause_between_sets_seconds": 0,
}
FEED_BODY = json.dumps(
    {
        "XProtectPlistConfigData": {"com.apple.XProtect": "5300"},
        "XProtectPayloads": {"com.apple.XProtectFramework.XProtect": "154"},
    }
)
FEED_URL = "https://sofafeed.macadmins.io/v1/macos_data_feed.json"
FEED_ETAG = '"a1b2c3"'


def curl_dump(status: int, reason: str, headers: Dict[str, str], body: str) -> str:
    """What `curl -D -` writes to stdout: header block, blank line, body. CRLF, as received."""
    lines = ["HTTP/1.1 {} {}".format(status, reason)]
    lines.extend("{}: {}".format(name, value) for name, value in headers.items())
    return "\r\n".join(lines) + "\r\n\r\n" + body


def scripted_run(
    responses: List[Tuple[int, str, str]],
) -> Tuple[Any, List[List[str]]]:
    """(replacement for dtcommon.run, list of argv seen). Fails loudly on an unscripted call."""
    calls: List[List[str]] = []
    queue = list(responses)

    def fake_run(
        argv: Sequence[str],
        timeout: int = 0,
        cwd: Optional[str] = None,
        stdin_text: Optional[str] = None,
    ) -> Tuple[int, str, str]:
        calls.append(list(argv))
        if not queue:
            raise AssertionError("unscripted subprocess call: " + " ".join(argv))
        return queue.pop(0)

    return fake_run, calls


class SupportDirectory(unittest.TestCase):
    def test_caches_land_beside_status_json(self):
        # Derived, not configured: a deployment moves its support directory by moving
        # status_path, and nothing new has to be plumbed through dtconfig.
        where = checks_apple.support_directory({"status_path": "~/Library/Foo/status.json"})
        self.assertEqual(where, os.path.expanduser("~/Library/Foo"))

    def test_a_config_without_a_status_path_does_not_resolve_to_root(self):
        self.assertEqual(checks_apple.support_directory({}), ".")


class CurlResponseSplitting(unittest.TestCase):
    def test_status_headers_and_body_are_separated(self):
        status, headers, body = checks_apple.split_curl_response(
            curl_dump(200, "OK", {"ETag": FEED_ETAG}, FEED_BODY)
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["etag"], FEED_ETAG)
        self.assertEqual(body, FEED_BODY)

    def test_header_names_are_matched_case_insensitively(self):
        _, headers, _ = checks_apple.split_curl_response(
            curl_dump(200, "OK", {"etag": FEED_ETAG}, FEED_BODY)
        )
        self.assertEqual(headers["etag"], FEED_ETAG)

    def test_only_the_last_redirect_hop_is_kept(self):
        # -L dumps a header block per hop. The first hop's 301 is not what we got.
        stdout = curl_dump(301, "Moved", {"Location": "https://elsewhere"}, "") + curl_dump(
            200, "OK", {"ETag": FEED_ETAG}, FEED_BODY
        )
        status, headers, body = checks_apple.split_curl_response(stdout)
        self.assertEqual(status, 200)
        self.assertEqual(headers["etag"], FEED_ETAG)
        self.assertEqual(body, FEED_BODY)

    def test_a_blank_line_inside_the_body_is_not_mistaken_for_the_boundary(self):
        pretty = '{\n  "a": 1,\n\n  "b": 2\n}'
        _, _, body = checks_apple.split_curl_response(curl_dump(200, "OK", {}, pretty))
        self.assertEqual(body, pretty)

    def test_a_304_has_no_body(self):
        status, _, body = checks_apple.split_curl_response(
            curl_dump(304, "Not Modified", {"ETag": FEED_ETAG}, "")
        )
        self.assertEqual(status, 304)
        self.assertEqual(body, "")

    def test_output_with_no_header_block_reports_no_status_rather_than_raising(self):
        status, headers, body = checks_apple.split_curl_response("garbage")
        self.assertEqual((status, headers), (0, {}))
        self.assertEqual(body, "garbage")


class FeedCacheFreshness(unittest.TestCase):
    def test_an_absent_sidecar_is_stale_not_fresh(self):
        # A body someone dropped into place is not fresh because its mtime is recent.
        stale, reason = checks_apple.cache_is_stale(None, FEED_URL)
        self.assertTrue(stale)
        self.assertIn("sidecar", reason)

    def test_a_recent_fetch_is_fresh(self):
        meta = {"fetched_epoch": int(time.time()) - 60, "source": FEED_URL}
        stale, reason = checks_apple.cache_is_stale(meta, FEED_URL)
        self.assertFalse(stale)
        self.assertIn("verified", reason)

    def test_a_fetch_past_the_convergence_window_is_stale(self):
        age = checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60
        meta = {"fetched_epoch": int(time.time()) - age, "source": FEED_URL}
        stale, _ = checks_apple.cache_is_stale(meta, FEED_URL)
        self.assertTrue(stale)

    def test_a_changed_feed_url_invalidates_however_recent_the_fetch(self):
        meta = {"fetched_epoch": int(time.time()), "source": "https://old.example/feed.json"}
        stale, reason = checks_apple.cache_is_stale(meta, FEED_URL)
        self.assertTrue(stale)
        self.assertIn("now configured for", reason)

    def test_a_sidecar_dated_in_the_future_is_of_unknown_age(self):
        # A clock set back read a month-ahead stamp as `verified -43200m ago`, and fetched nothing.
        meta = {"fetched_epoch": int(time.time()) + 30 * 86400, "source": FEED_URL}
        self.assertTrue(checks_apple.cache_is_stale(meta, FEED_URL)[0])
        self.assertIsNone(checks_apple.cache_age_seconds(meta, FEED_URL))

    def test_a_sidecar_with_no_usable_timestamp_is_stale(self):
        meta = {"fetched_epoch": "yesterday", "source": FEED_URL}
        stale, _ = checks_apple.cache_is_stale(meta, FEED_URL)
        self.assertTrue(stale)


class ConditionalFeedFetch(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache_path = os.path.join(self.temporary.name, checks_apple.SOFA_CACHE_NAME)

    def seed_cache(self, body: str = FEED_BODY, age_seconds: int = 0, source: str = FEED_URL):
        with open(self.cache_path, "w") as handle:
            handle.write(body)
        with open(self.cache_path + checks_apple.CACHE_META_SUFFIX, "w") as handle:
            json.dump(
                {
                    "schema": checks_apple.CACHE_META_SCHEMA,
                    "fetched_epoch": int(time.time()) - age_seconds,
                    "source": source,
                    "etag": FEED_ETAG,
                    "body_identity": artifacts.file_identity(self.cache_path),
                },
                handle,
            )

    def sidecar(self) -> Dict[str, Any]:
        with open(self.cache_path + checks_apple.CACHE_META_SUFFIX) as handle:
            loaded: Dict[str, Any] = json.load(handle)
        return loaded

    def fetch(self, responses: List[Tuple[int, str, str]]):
        fake_run, calls = scripted_run(responses)
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", fake_run):
            feed, error, state = checks_apple.fetch_sofa_feed(
                FEED_URL, self.cache_path, "sofa-feed", NO_RETRY
            )
        return feed, error, state, calls

    def test_a_body_inside_the_ttl_costs_no_request_at_all(self):
        self.seed_cache(age_seconds=60)
        feed, error, state, calls = self.fetch([])
        self.assertIsNone(error)
        self.assertEqual(calls, [])
        self.assertEqual(feed["XProtectPayloads"]["com.apple.XProtectFramework.XProtect"], "154")
        self.assertIn("cache hit", state)

    def test_a_first_run_downloads_and_persists_the_body_and_its_etag(self):
        stdout = curl_dump(200, "OK", {"ETag": FEED_ETAG}, FEED_BODY)
        feed, error, state, calls = self.fetch([(0, stdout, "")])
        self.assertIsNone(error)
        self.assertIn("downloaded", state)
        self.assertEqual(feed["XProtectPlistConfigData"]["com.apple.XProtect"], "5300")
        with open(self.cache_path) as handle:
            self.assertEqual(handle.read(), FEED_BODY)
        self.assertEqual(self.sidecar()["etag"], FEED_ETAG)
        self.assertEqual(self.sidecar()["source"], FEED_URL)
        self.assertFalse(self.sidecar()["revalidated"])

    def test_a_first_run_sends_no_if_none_match(self):
        # There is nothing on disk for a 304 to refer to, so offering an ETag would risk being
        # told "unchanged" while having no copy of the thing that has not changed.
        stdout = curl_dump(200, "OK", {"ETag": FEED_ETAG}, FEED_BODY)
        _, _, _, calls = self.fetch([(0, stdout, "")])
        self.assertNotIn("If-None-Match", " ".join(calls[0]))

    def test_past_the_ttl_the_stored_etag_is_offered_for_revalidation(self):
        self.seed_cache(age_seconds=checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60)
        stdout = curl_dump(304, "Not Modified", {}, "")
        _, _, _, calls = self.fetch([(0, stdout, "")])
        self.assertIn("If-None-Match: " + FEED_ETAG, calls[0])
        self.assertIn("-D", calls[0])

    def test_a_304_serves_the_cached_body_and_restarts_the_clock(self):
        expired = checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 3600
        self.seed_cache(age_seconds=expired)
        before = self.sidecar()["fetched_epoch"]
        feed, error, state, _ = self.fetch([(0, curl_dump(304, "Not Modified", {}, ""), "")])
        self.assertIsNone(error)
        self.assertEqual(state, "not modified (304)")
        self.assertEqual(feed["XProtectPlistConfigData"]["com.apple.XProtect"], "5300")
        # The body is untouched; only the sidecar is rewritten, which is what makes the next
        # run a free cache hit rather than another revalidation.
        with open(self.cache_path) as handle:
            self.assertEqual(handle.read(), FEED_BODY)
        self.assertGreater(self.sidecar()["fetched_epoch"], before)
        self.assertTrue(self.sidecar()["revalidated"])
        self.assertEqual(self.sidecar()["etag"], FEED_ETAG)

    def test_a_restarted_clock_makes_the_following_run_free(self):
        self.seed_cache(age_seconds=checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60)
        self.fetch([(0, curl_dump(304, "Not Modified", {}, ""), "")])
        _, error, state, calls = self.fetch([])
        self.assertIsNone(error)
        self.assertEqual(calls, [])
        self.assertIn("cache hit", state)

    def test_a_200_replaces_the_body_and_the_etag(self):
        self.seed_cache(age_seconds=checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60)
        newer = json.dumps({"XProtectPayloads": {"com.apple.XProtectFramework.XProtect": "155"}})
        stdout = curl_dump(200, "OK", {"ETag": '"newer"'}, newer)
        feed, error, _, _ = self.fetch([(0, stdout, "")])
        self.assertIsNone(error)
        self.assertEqual(feed["XProtectPayloads"]["com.apple.XProtectFramework.XProtect"], "155")
        with open(self.cache_path) as handle:
            self.assertEqual(handle.read(), newer)
        self.assertEqual(self.sidecar()["etag"], '"newer"')

    def test_a_changed_feed_url_refetches_without_offering_the_old_etag(self):
        self.seed_cache(age_seconds=60, source="https://old.example/feed.json")
        stdout = curl_dump(200, "OK", {"ETag": FEED_ETAG}, FEED_BODY)
        _, error, _, calls = self.fetch([(0, stdout, "")])
        self.assertIsNone(error)
        self.assertNotIn("If-None-Match", " ".join(calls[0]))

    def test_a_failed_fetch_falls_back_to_the_expired_body(self):
        # A day-old feed still answers the XProtect comparison. Nothing answers nothing.
        self.seed_cache(age_seconds=checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60)
        feed, error, state, _ = self.fetch([(6, "", "could not resolve host")])
        self.assertIsNone(error)
        self.assertEqual(feed["XProtectPlistConfigData"]["com.apple.XProtect"], "5300")
        self.assertIn("unverified cache", state)

    def test_a_failed_fetch_refuses_a_cache_past_the_limit(self):
        # A month-old feed names no XProtect release from that month: unknown, never current.
        self.seed_cache(age_seconds=checks_apple.STALE_FEED_LIMIT_SECONDS + 60)
        feed, error, state, _ = self.fetch([(6, "", "could not resolve host")])
        self.assertIsNone(feed)
        self.assertIn("3-day limit", str(error))
        self.assertIn("refused stale cache", state)

    def test_a_failed_fetch_refuses_a_cache_of_unknown_age(self):
        self.seed_cache(age_seconds=60)
        os.remove(self.cache_path + checks_apple.CACHE_META_SUFFIX)
        feed, error, _, _ = self.fetch([(6, "", "could not resolve host")])
        self.assertIsNone(feed)
        self.assertIn("unknown age", str(error))

    def test_a_failed_fetch_with_nothing_cached_is_an_error(self):
        feed, error, state, _ = self.fetch([(6, "", "could not resolve host")])
        self.assertIsNone(feed)
        self.assertIsNotNone(error)
        self.assertIn("miss", state)

    def test_an_unreadable_cached_body_is_refetched_rather_than_revalidated(self):
        self.seed_cache(body="{ truncated", age_seconds=60)
        stdout = curl_dump(200, "OK", {"ETag": FEED_ETAG}, FEED_BODY)
        _, error, state, calls = self.fetch([(0, stdout, "")])
        self.assertIsNone(error)
        self.assertIn("downloaded", state)
        self.assertNotIn("If-None-Match", " ".join(calls[0]))

    def test_a_body_that_is_not_json_is_reported_rather_than_cached(self):
        stdout = curl_dump(200, "OK", {"ETag": FEED_ETAG}, "<html>proxy login</html>")
        feed, error, _, _ = self.fetch([(0, stdout, "")])
        self.assertIsNone(feed)
        self.assertIn("not valid JSON", str(error))
        self.assertFalse(os.path.exists(self.cache_path))

    def test_an_unexpected_status_is_reported(self):
        feed, error, _, _ = self.fetch([(0, curl_dump(204, "No Content", {}, ""), "")])
        self.assertIsNone(feed)
        self.assertIn("HTTP 204", str(error))


class XProtectStageState(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)

    def test_the_cache_state_comes_back_for_the_stage_line(self):
        cache_path = os.path.join(self.temporary.name, checks_apple.SOFA_CACHE_NAME)
        with open(cache_path, "w") as handle:
            handle.write(FEED_BODY)
        with open(cache_path + checks_apple.CACHE_META_SUFFIX, "w") as handle:
            json.dump(
                {
                    "fetched_epoch": int(time.time()),
                    "source": FEED_URL,
                    "etag": "",
                    "body_identity": artifacts.file_identity(cache_path),
                },
                handle,
            )
        fake_run, calls = scripted_run([])
        # The local halves are fixtures too: the real paths are this Mac's XProtect bundles.
        local = {}
        for name, version in (("config", "5300"), ("payload", "154")):
            local[name] = os.path.join(self.temporary.name, name + "-Info.plist")
            with open(local[name], "wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": version}, handle)
        with (
            unittest.mock.patch.object(checks_apple.dtcommon, "run", fake_run),
            unittest.mock.patch.object(checks_apple, "XPROTECT_CONFIG_PLIST", local["config"]),
            unittest.mock.patch.object(checks_apple, "XPROTECT_PAYLOAD_PLIST", local["payload"]),
        ):
            details, _, cache_state = checks_apple.check_xprotect(
                FEED_URL, self.temporary.name, NO_RETRY
            )
        self.assertEqual(calls, [])
        self.assertIn("cache hit", cache_state)
        self.assertIn("XProtect config: local 5300, feed 5300", details)

    def test_an_unavailable_feed_still_reports_a_cache_state(self):
        with unittest.mock.patch.object(
            checks_apple.dtcommon, "run", scripted_run([(6, "", "no route")])[0]
        ):
            _, failures, cache_state = checks_apple.check_xprotect(
                FEED_URL, self.temporary.name, NO_RETRY
            )
        self.assertEqual([entry["text"] for entry in failures], ["XProtect comparison unavailable"])
        self.assertIn("miss", cache_state)


def lookup_payload(pairs: Dict[str, Any]) -> str:
    """What the iTunes lookup endpoint returns: a results array keyed by trackId.

    Each value is a version, or a dict of the result's other fields with `version` among them.
    """
    results = [
        dict(
            {"trackId": int(adam_id)},
            **(answer if isinstance(answer, dict) else {"version": answer}),
        )
        for adam_id, answer in sorted(pairs.items())
    ]
    return json.dumps({"resultCount": len(results), "results": results})


class StoreVersionCache(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache_path = os.path.join(self.temporary.name, checks_apple.STORE_VERSION_CACHE_NAME)

    def seed_cache(self, versions: Dict[str, str], age_seconds: int = 0, country: str = "us"):
        fetched = int(time.time()) - age_seconds
        with open(self.cache_path, "w") as handle:
            json.dump(
                {
                    "schema": checks_apple.CACHE_META_SCHEMA,
                    "country": country,
                    "versions": {
                        adam_id: {"version": version, "fetched_epoch": fetched}
                        for adam_id, version in versions.items()
                    },
                },
                handle,
            )

    def stored(self) -> Dict[str, Dict[str, Any]]:
        with open(self.cache_path) as handle:
            loaded: Dict[str, Any] = json.load(handle)
        versions: Dict[str, Dict[str, Any]] = loaded["versions"]
        return versions

    def lookup(self, adam_ids: List[str], responses: List[Tuple[int, str, str]], country="us"):
        fake_run, calls = scripted_run(responses)
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", fake_run):
            resolved, error, state = checks_apple.lookup_store_versions(
                adam_ids, country, self.cache_path, NO_RETRY
            )
        self.listings = resolved
        # The version each id resolved to, which is what most of these compare; the listing's
        # other fields are compared through self.listings.
        versions = (
            None
            if resolved is None
            else {adam_id: listing["version"] for adam_id, listing in resolved.items()}
        )
        return versions, error, state, calls

    def test_a_fully_cached_set_costs_no_request(self):
        self.seed_cache({"409183694": "14.4", "409201541": "14.4"}, age_seconds=600)
        resolved, error, state, calls = self.lookup(["409183694", "409201541"], [])
        self.assertIsNone(error)
        self.assertEqual(calls, [])
        self.assertEqual(resolved, {"409183694": "14.4", "409201541": "14.4"})
        self.assertEqual(state, "2/2 from cache")

    def test_a_first_run_asks_apple_and_persists_the_successes(self):
        resolved, error, state, calls = self.lookup(
            ["409183694"], [(0, lookup_payload({"409183694": "14.4"}), "")]
        )
        self.assertIsNone(error)
        self.assertEqual(resolved, {"409183694": "14.4"})
        self.assertIn("asked of Apple", state)
        self.assertEqual(self.stored()["409183694"]["version"], "14.4")
        self.assertIn("id=409183694", " ".join(calls[0]))

    def test_an_unresolved_title_is_never_cached(self):
        # Decision 39: Apple omits first-party titles outright. Remembering the miss would keep
        # an app invisible for a whole TTL after Apple started publishing it - a remembered
        # version is merely stale, a remembered miss is wrong.
        resolved, error, _, _ = self.lookup(
            ["409183694", "999999999"], [(0, lookup_payload({"409183694": "14.4"}), "")]
        )
        self.assertIsNone(error)
        self.assertEqual(resolved, {"409183694": "14.4"})
        self.assertNotIn("999999999", self.stored())

    def test_an_unresolved_title_is_re_asked_on_the_very_next_run(self):
        self.lookup(["409183694", "999999999"], [(0, lookup_payload({"409183694": "14.4"}), "")])
        _, error, state, calls = self.lookup(
            ["409183694", "999999999"],
            [(0, lookup_payload({"409183694": "14.4", "999999999": "1.0"}), "")],
        )
        self.assertIsNone(error)
        self.assertEqual(len(calls), 1)
        self.assertIn("id=999999999", " ".join(calls[0]))
        self.assertNotIn("409183694", " ".join(calls[0]).split("id=")[1])
        self.assertEqual(state, "1/2 from cache, 1 asked of Apple")

    def test_only_the_missing_ids_are_asked_for(self):
        self.seed_cache({"409183694": "14.4"}, age_seconds=600)
        _, _, _, calls = self.lookup(
            ["409183694", "409201541"], [(0, lookup_payload({"409201541": "14.4"}), "")]
        )
        self.assertEqual(len(calls), 1)
        self.assertIn("id=409201541", " ".join(calls[0]))

    def test_a_cache_hit_keeps_its_original_age(self):
        # Restamping on read would extend the TTL indefinitely and the version would never be
        # re-asked, which is the failure mode a per-entry timestamp exists to prevent.
        self.seed_cache({"409183694": "14.4"}, age_seconds=3600)
        original = self.stored()["409183694"]["fetched_epoch"]
        self.lookup(["409183694", "409201541"], [(0, lookup_payload({"409201541": "14.4"}), "")])
        self.assertEqual(self.stored()["409183694"]["fetched_epoch"], original)
        self.assertGreater(self.stored()["409201541"]["fetched_epoch"], original)

    def test_an_entry_past_the_convergence_window_is_re_asked(self):
        expired = checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS + 60
        self.seed_cache({"409183694": "14.3"}, age_seconds=expired)
        resolved, _, state, calls = self.lookup(
            ["409183694"], [(0, lookup_payload({"409183694": "14.4"}), "")]
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(resolved, {"409183694": "14.4"})
        self.assertEqual(state, "0/1 from cache, 1 asked of Apple")

    def test_a_changed_storefront_discards_every_entry(self):
        # The same adam id ships a different version per country; mixing two storefronts would
        # report an app as behind a version it cannot be offered.
        self.seed_cache({"409183694": "14.4"}, age_seconds=60, country="us")
        resolved, _, state, calls = self.lookup(
            ["409183694"], [(0, lookup_payload({"409183694": "14.2"}), "")], country="gb"
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(resolved, {"409183694": "14.2"})
        self.assertIn("0/1 from cache", state)

    def test_an_uninstalled_app_is_pruned_rather_than_kept_forever(self):
        self.seed_cache({"409183694": "14.4", "111111111": "1.0"}, age_seconds=600)
        self.lookup(["409183694", "409201541"], [(0, lookup_payload({"409201541": "14.4"}), "")])
        self.assertNotIn("111111111", self.stored())
        self.assertEqual(sorted(self.stored()), ["409183694", "409201541"])

    def test_a_lookup_failure_is_reported_rather_than_half_answered(self):
        resolved, error, _, _ = self.lookup(["409183694"], [(6, "", "could not resolve host")])
        self.assertIsNone(resolved)
        self.assertIsNotNone(error)
        self.assertFalse(os.path.exists(self.cache_path))

    def test_a_corrupt_cache_file_is_ignored_rather_than_fatal(self):
        with open(self.cache_path, "w") as handle:
            handle.write("{ truncated")
        resolved, error, _, calls = self.lookup(
            ["409183694"], [(0, lookup_payload({"409183694": "14.4"}), "")]
        )
        self.assertIsNone(error)
        self.assertEqual(resolved, {"409183694": "14.4"})
        self.assertEqual(len(calls), 1)

    def test_the_release_date_minimum_os_and_kind_are_cached_with_the_version(self):
        answer = {
            "version": "15.4.2",
            "currentVersionReleaseDate": "2026-10-23T03:50:39Z",
            "minimumOsVersion": "26.0",
            "kind": "software",
        }
        self.lookup(["361285480"], [(0, lookup_payload({"361285480": answer}), "")])
        stored = self.stored()["361285480"]
        self.assertEqual(
            (stored["released_utc"], stored["minimum_os"], stored["kind"]),
            ("2026-10-23T03:50:39Z", "26.0", "software"),
        )
        # And read back from the cache with no request.
        _, _, _, calls = self.lookup(["361285480"], [])
        self.assertEqual(calls, [])
        assert self.listings is not None, "the cache answered nothing"
        self.assertEqual(
            self.listings["361285480"],
            {
                "version": "15.4.2",
                "released_utc": "2026-10-23T03:50:39Z",
                "minimum_os": "26.0",
                "kind": "software",
            },
        )

    def test_an_entry_cached_before_dates_were_recorded_reads_as_undated(self):
        self.seed_cache({"361285480": "15.4.2"}, age_seconds=600)
        _, _, _, calls = self.lookup(["361285480"], [])
        self.assertEqual(calls, [])
        assert self.listings is not None, "the cache answered nothing"
        self.assertEqual(self.listings["361285480"]["released_utc"], "")

    def test_batches_stay_at_the_documented_size(self):
        adam_ids = [str(600000000 + offset) for offset in range(checks_apple.ITUNES_BATCH_SIZE + 5)]
        first = lookup_payload(
            {adam_id: "1.0" for adam_id in adam_ids[: checks_apple.ITUNES_BATCH_SIZE]}
        )
        second = lookup_payload(
            {adam_id: "1.0" for adam_id in adam_ids[checks_apple.ITUNES_BATCH_SIZE :]}
        )
        resolved, error, _, calls = self.lookup(adam_ids, [(0, first, ""), (0, second, "")])
        self.assertIsNone(error)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(resolved), len(adam_ids))


class MacAppStoreStageState(unittest.TestCase):
    def test_no_receipted_apps_still_reports_a_cache_state(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        config = {"apple": {}, "retry": NO_RETRY, "autopkg": {"app_dirs": [temporary.name]}}
        details, failures, cache_state = checks_apple.check_mac_app_store(
            config, temporary.name, "27.0.1"
        )
        self.assertEqual(failures, [])
        self.assertEqual(cache_state, "no store apps")
        self.assertTrue(details)

    def test_no_store_apps_replaces_the_previous_passes_records(self):
        # resolutions turns every update-available record into a blocking row, so a record left
        # by a pass when the app was still installed must not outlive the app.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        records_path = os.path.join(temporary.name, checks_apple.STORE_RECORDS_NAME)
        artifacts.publish(
            records_path,
            checks_apple.STORE_RECORDS_SCHEMA,
            {"apps": [{"app": "Gone", "verdict": "update-available"}], "grace_days": 0},
        )
        config = {"apple": {}, "retry": NO_RETRY, "autopkg": {"app_dirs": [temporary.name]}}
        checks_apple.check_mac_app_store(config, temporary.name, "27.0.1")
        document, error = artifacts.load(records_path, checks_apple.STORE_RECORDS_SCHEMA)
        self.assertEqual(error, "")
        self.assertEqual(document["apps"], [])

    def test_an_inventory_with_a_skipped_wrapper_keeps_the_previous_records(self):
        # An unreadable wrapper is an app nobody looked at, not an empty inventory: publishing
        # empty would clear a row for an app that may still be installed and behind.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        records_path = os.path.join(temporary.name, checks_apple.STORE_RECORDS_NAME)
        previous = {"apps": [{"app": "Kept", "verdict": "update-available"}], "grace_days": 0}
        artifacts.publish(records_path, checks_apple.STORE_RECORDS_SCHEMA, previous)
        wrapper = os.path.join(temporary.name, "Kept.app", "Wrapper")
        os.makedirs(wrapper)
        with open(os.path.join(wrapper, "iTunesMetadata.plist"), "wb") as handle:
            handle.write(TORN_PLIST)
        config = {"apple": {}, "retry": NO_RETRY, "autopkg": {"app_dirs": [temporary.name]}}
        details, failures, state = checks_apple.check_mac_app_store(
            config, temporary.name, "27.0.1"
        )
        document, error = artifacts.load(records_path, checks_apple.STORE_RECORDS_SCHEMA)
        self.assertEqual((error, document["apps"]), ("", previous["apps"]))
        self.assertEqual((failures, state), ([], "no store apps"))
        self.assertIn("  skipped Kept (Wrapper/iTunesMetadata.plist unreadable)", details)


# Cut mid-element, the way an interrupted write leaves a plist; plistlib raises ExpatError on it.
TORN_PLIST = b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n<key>it'
NIHONGO_ADAM = "881697245"
VINEGAR_ADAM = "1591303229"


class StoreAppsFixture(unittest.TestCase):
    """A scratch Applications folder and support directory, and a storefront answered per id.

    No tests of its own. `fake_run` answers mdls for each receipted bundle, the batched lookup
    for the ids in `store`, and a bundle-ID lookup for the ids in `self.by_bundle`; any other
    process, or a bundle ID nobody scripted, fails the test.
    """

    RUNNING_MACOS = "27.0.1"

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.apps = os.path.join(self.temporary.name, "Applications")
        self.support = os.path.join(self.temporary.name, "support")
        os.makedirs(self.apps)
        os.makedirs(self.support)
        self.config: Dict[str, Any] = {
            "apple": {},
            "retry": NO_RETRY,
            "autopkg": {"app_dirs": [self.apps]},
        }
        self.calls: List[List[str]] = []
        self.adam_by_path: Dict[str, str] = {}
        self.by_bundle: Dict[str, Dict[str, Any]] = {}
        # The App Store's update table, which a Creator Studio app is judged by: a scratch path
        # here, so no test reads this Mac's App Store cache. `table` writes one.
        self.store_database = os.path.join(self.temporary.name, "storeSystem.db")
        patcher = unittest.mock.patch.object(
            checks_apple, "APP_STORE_DATABASE", self.store_database
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def table(
        self,
        rows: List[Tuple[str, Any]],
        schema: Tuple[str, int] = ("app_updates", 27000),
        refreshed_days_ago: float = 0.0,
    ) -> None:
        import sqlite3

        connection = sqlite3.connect(self.store_database)
        connection.execute("CREATE TABLE schema_version (name TEXT, version INTEGER)")
        connection.execute("INSERT INTO schema_version VALUES (?, ?)", schema)
        connection.execute("CREATE TABLE mapi_app_update (bundle_id TEXT, install_date DATETIME)")
        connection.executemany("INSERT INTO mapi_app_update VALUES (?, ?)", rows)
        connection.commit()
        connection.close()
        stamp = time.time() - refreshed_days_ago * 86400
        os.utime(self.store_database, (stamp, stamp))

    def plist(self, path: str, contents: Any) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            if isinstance(contents, bytes):
                handle.write(contents)
            else:
                plistlib.dump(contents, handle)

    def wrapped(
        self,
        bundle_version: str = "1.35.4",
        metadata_version: str = "1.30.0",
        bundle: Any = None,
        metadata: Any = None,
    ) -> str:
        # The metadata version differs from the bundle's on purpose, so which one was read shows.
        app_path = os.path.join(self.apps, "Nihongo.app")
        self.plist(
            os.path.join(app_path, "Wrapper", "iTunesMetadata.plist"),
            metadata
            if (metadata is not None)
            else {
                "itemId": int(NIHONGO_ADAM),
                "itemName": "Japanese Dictionary - Nihongo",
                "bundleShortVersionString": metadata_version,
                "softwareVersionBundleId": "com.serpentisei.from-metadata",
            },
        )
        self.plist(os.path.join(app_path, "Wrapper", "BundleMetadata.plist"), {})
        self.plist(
            os.path.join(app_path, "Wrapper", "Nihongo.app", "Info.plist"),
            bundle
            if (bundle is not None)
            else {
                "CFBundleIdentifier": "com.serpentisei.studyjapanese",
                "CFBundleShortVersionString": bundle_version,
            },
        )
        os.symlink("Wrapper/Nihongo.app", os.path.join(app_path, "WrappedBundle"))
        return app_path

    def receipted(
        self,
        version: str = "3.5.3",
        name: str = "Vinegar",
        bundle_id: str = "com.andadinosaur.Vinegar",
        adam_id: str = VINEGAR_ADAM,
    ) -> str:
        app_path = os.path.join(self.apps, name + ".app")
        os.makedirs(os.path.join(app_path, "Contents", "_MASReceipt"))
        self.plist(
            os.path.join(app_path, "Contents", "Info.plist"),
            {
                "CFBundleIdentifier": bundle_id,
                "CFBundleShortVersionString": version,
            },
        )
        self.adam_by_path[app_path] = adam_id
        return app_path

    def fake_run(self, store: Dict[str, Any]) -> Any:
        """Answers mdls per bundle path and the lookup per id asked; anything else is an error."""

        def run(
            argv: Sequence[str],
            timeout: int = 0,
            cwd: Optional[str] = None,
            stdin_text: Optional[str] = None,
        ) -> Tuple[int, str, str]:
            self.calls.append(list(argv))
            if argv[0] == checks_apple.MDLS:
                # Only a receipted bundle is asked; a wrapped one has its id in its metadata.
                return 0, self.adam_by_path[argv[-1]], ""
            if argv[0] == checks_apple.CURL and "?id=" in argv[-1]:
                asked = argv[-1].split("?id=")[1].split("&")[0].split(",")
                return (
                    0,
                    lookup_payload(
                        {adam_id: store[adam_id] for adam_id in asked if adam_id in store}
                    ),
                    "",
                )
            if argv[0] == checks_apple.CURL and "?bundleId=" in argv[-1]:
                asked_bundle = argv[-1].split("?bundleId=")[1].split("&")[0]
                answer = {"resultCount": 1, "results": [self.by_bundle[asked_bundle]]}
                return 0, json.dumps(answer), ""
            raise AssertionError("unscripted subprocess call: " + " ".join(argv))

        return run

    def check(self, store: Dict[str, Any]) -> Tuple[List[str], List[Any], str]:
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", self.fake_run(store)):
            return checks_apple.check_mac_app_store(self.config, self.support, self.RUNNING_MACOS)

    def records(self) -> Dict[str, Dict[str, str]]:
        with open(os.path.join(self.support, checks_apple.STORE_RECORDS_NAME)) as handle:
            return {record["app"]: record for record in json.load(handle)["apps"]}


class WrappedStoreApps(StoreAppsFixture):
    """An iPhone or iPad app on Apple silicon: no _MASReceipt, no Contents/, a Wrapper instead.

    Light 3 counts these as store-managed by their signing authority and nothing compared one
    with the store, so the App Store's Updates page listed Nihongo as out of date while this
    light reported a single app. The shapes below are the ones measured on disk.
    """

    def test_a_wrapped_app_is_found_with_the_version_on_disk(self) -> None:
        app_path = self.wrapped()
        installed, skipped = checks_apple.discover_mas_apps([self.apps])
        self.assertEqual(skipped, [])
        self.assertEqual(
            installed,
            {
                "Nihongo": {
                    "adam_id": NIHONGO_ADAM,
                    "bundle_id": "com.serpentisei.studyjapanese",
                    "version": "1.35.4",
                    "version_source": "Info.plist",
                    "via": "wrapped",
                    "path": app_path,
                }
            },
        )

    def test_the_metadata_answers_only_when_the_bundle_will_not_and_says_so(self) -> None:
        self.wrapped(bundle=TORN_PLIST)
        details, failures, _ = self.check({NIHONGO_ADAM: "1.30.0"})
        record = self.records()["Nihongo"]
        self.assertEqual(
            (record["version"], record["version_source"], record["bundle_id"]),
            ("1.30.0", "iTunesMetadata.plist", "com.serpentisei.from-metadata"),
        )
        self.assertEqual(failures, [])
        self.assertTrue(
            any("Nihongo: version from iTunesMetadata.plist" in line for line in details), details
        )

    def test_no_readable_version_is_unresolved_rather_than_behind(self) -> None:
        # version_tuple("") is (0,), so an unread version compared as older than anything.
        self.wrapped(bundle=TORN_PLIST, metadata={"itemId": int(NIHONGO_ADAM)})
        details, failures, _ = self.check({NIHONGO_ADAM: "1.36.0"})
        self.assertEqual(failures, [])
        self.assertIn("  unresolved Nihongo (installed version unreadable)", details)
        self.assertFalse(any("version from" in line for line in details), details)

    def test_the_adam_id_travels_in_the_same_batched_lookup(self) -> None:
        self.wrapped()
        self.receipted()
        details, _, state = self.check({NIHONGO_ADAM: "1.35.4", VINEGAR_ADAM: "3.5.3"})
        lookups = [argv for argv in self.calls if argv[0] == checks_apple.CURL]
        self.assertEqual(len(lookups), 1, lookups)
        self.assertIn("?id={},{}&".format(VINEGAR_ADAM, NIHONGO_ADAM), lookups[0][-1])
        mdls = [argv[-1] for argv in self.calls if argv[0] == checks_apple.MDLS]
        self.assertEqual(mdls, [os.path.join(self.apps, "Vinegar.app")])
        self.assertIn("Mac App Store: 2 apps (1 receipted + 1 wrapped), 2 resolved", details[0])
        self.assertTrue(state.startswith("1 receipted + 1 wrapped, 0/2 from cache"), state)
        # The same cache, so the next run asks for neither.
        self.calls.clear()
        self.check({})
        self.assertEqual([argv for argv in self.calls if argv[0] == checks_apple.CURL], [])

    def test_a_wrapped_app_behind_the_store_produces_a_row(self) -> None:
        self.wrapped()
        self.receipted()
        _, failures, _ = self.check({NIHONGO_ADAM: "1.36.0", VINEGAR_ADAM: "3.5.3"})
        self.assertEqual(
            [(entry["reason"], entry["count"]) for entry in failures],
            [("store_apps_outdated", 1)],
        )
        self.assertEqual(self.records()["Nihongo"]["via"], "wrapped")
        rows = resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))
        self.assertEqual([row["count"] for row in rows], [1])
        self.assertEqual(
            rows[0]["items"][0]["command"],
            "open macappstore://apps.apple.com/app/id" + NIHONGO_ADAM,
        )
        # Not an app-bundle member, so the Updates page lists it and is offered as the command.
        self.assertEqual(rows[0]["command"], resolutions.STORE_UPDATES_URL)

    def test_a_malformed_metadata_plist_is_skipped_without_failing_the_light(self) -> None:
        self.wrapped(metadata=TORN_PLIST)
        self.receipted()
        details, failures, _ = self.check({VINEGAR_ADAM: "3.5.3"})
        self.assertEqual(failures, [])
        self.assertIn("  skipped Nihongo (Wrapper/iTunesMetadata.plist unreadable)", details)
        self.assertEqual(sorted(self.records()), ["Vinegar"])

    def test_a_malformed_metadata_plist_alone_is_no_store_apps(self) -> None:
        self.wrapped(metadata=plistlib.dumps(["not", "a", "dict"]))
        details, failures, state = self.check({})
        self.assertEqual((failures, state), ([], "no store apps"))
        self.assertIn("  skipped Nihongo (Wrapper/iTunesMetadata.plist unreadable)", details)

    def test_a_recheck_reads_the_wrapped_bundle_rather_than_calling_it_uninstalled(self) -> None:
        self.wrapped()
        self.check({NIHONGO_ADAM: "1.36.0"})
        status_path = os.path.join(self.support, "status.json")
        # The re-check reads the disk and nothing else: any subprocess, the lookup above all, fails.
        offline = unittest.mock.patch.object(
            checks_apple.dtcommon, "run", side_effect=AssertionError("a re-check ran a process")
        )
        offline.start()
        self.addCleanup(offline.stop)
        self.assertEqual(
            checks_apple.installed_versions_at_recorded_paths(list(self.records().values())),
            ({"com.serpentisei.studyjapanese": "1.35.4"}, []),
        )
        rows, _, verified = resolutions.recheck_category("mac-app-store", self.config, status_path)
        self.assertTrue(verified)
        self.assertEqual([row["count"] for row in rows], [1], "the wrapped app read as removed")
        # Updating in the App Store rewrites the wrapped bundle, and that alone closes the row.
        self.plist(
            os.path.join(self.apps, "Nihongo.app", "Wrapper", "Nihongo.app", "Info.plist"),
            {
                "CFBundleIdentifier": "com.serpentisei.studyjapanese",
                "CFBundleShortVersionString": "1.36.0",
            },
        )
        rows, _, verified = resolutions.recheck_category("mac-app-store", self.config, status_path)
        self.assertEqual((rows, verified), ([], True))

    def test_a_recheck_of_an_unreadable_bundle_is_unknown_rather_than_uninstalled(self) -> None:
        app_path = self.receipted(version="3.5.2")
        self.check({VINEGAR_ADAM: "3.5.3"})
        status_path = os.path.join(self.support, "status.json")
        # Still installed, and its Info.plist no longer parses: nothing says it was updated.
        self.plist(os.path.join(app_path, "Contents", "Info.plist"), TORN_PLIST)
        rows, note, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path
        )
        self.assertEqual((rows, verified), ([], False), note)
        self.assertIn("could not be read", note)
        # Removing the bundle is measured, and closes the row.
        shutil.rmtree(app_path)
        rows, _, verified = resolutions.recheck_category("mac-app-store", self.config, status_path)
        self.assertEqual((rows, verified), ([], True))


KEYNOTE_ADAM = "361285480"
PAGES_ADAM = "361309726"
PAGES_BUNDLED_SKU = "409203825"


def released(days_ago: float) -> str:
    """A `currentVersionReleaseDate` this many days before now, in the lookup's own format."""
    moment = dtcommon.utc_now() - datetime.timedelta(days=days_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def listing(
    version: str, days_ago: Optional[float] = None, minimum_os: str = "", kind: str = "software"
) -> Dict[str, Any]:
    """One lookup result's fields; `days_ago` None leaves the release date out, as Apple may."""
    answer: Dict[str, Any] = {"version": version, "kind": kind}
    if days_ago is not None:
        answer["currentVersionReleaseDate"] = released(days_ago)
    if minimum_os:
        answer["minimumOsVersion"] = minimum_os
    return answer


class StoreRecordsNameTheBundleFound(StoreAppsFixture):
    """A store row's item path is the bundle the light found, which the window reveals."""

    def user_applications(self) -> str:
        user_apps = os.path.join(self.temporary.name, "UserApplications")
        os.makedirs(user_apps)
        self.config["autopkg"]["app_dirs"] = [self.apps, user_apps]
        return user_apps

    def move(self, app_path: str, directory: str) -> str:
        moved = os.path.join(directory, os.path.basename(app_path))
        shutil.move(app_path, moved)
        self.adam_by_path[moved] = self.adam_by_path.pop(app_path)
        return moved

    def test_the_first_app_dir_holding_a_name_is_the_one_recorded(self) -> None:
        # /Applications is listed first; a same-named copy in ~/Applications must not replace it.
        user_apps = self.user_applications()
        second = self.move(self.receipted("1.0"), user_apps)
        first = self.receipted("3.5.3")
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", self.fake_run({})):
            installed, _ = checks_apple.discover_mas_apps(self.config["autopkg"]["app_dirs"])
        self.assertNotEqual(first, second)
        self.assertEqual(
            (installed["Vinegar"]["path"], installed["Vinegar"]["version"]), (first, "3.5.3")
        )

    def test_a_superseded_copy_outside_applications_is_named_where_it_is(self) -> None:
        user_apps = self.user_applications()
        self.receipted("15.4", "Keynote Creator Studio", "com.apple.Keynote", KEYNOTE_ADAM)
        old = self.move(
            self.receipted("14.0", "Keynote", "com.apple.iWork.Keynote", "409183694"), user_apps
        )
        self.check({KEYNOTE_ADAM: listing("15.4", days_ago=12)})
        self.assertEqual(self.records()["Keynote"]["via"], "superseded")
        rows = resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))
        paths = [entry["path"] for row in rows for entry in row["items"]]
        self.assertEqual(paths, [old])

    def test_a_recheck_of_an_unreadable_superseded_copy_is_unknown(self) -> None:
        # The superseded row's item is the bundle's path, not its identifier, so an unreadable
        # bundle has to be marked unmeasured under the path that row emits.
        self.receipted("15.4", "Keynote Creator Studio", "com.apple.Keynote", KEYNOTE_ADAM)
        old = self.receipted("14.0", "Keynote", "com.apple.iWork.Keynote", "409183694")
        self.check({KEYNOTE_ADAM: listing("15.4", days_ago=12)})
        status_path = os.path.join(self.support, "status.json")
        rows, _, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path, old
        )
        self.assertEqual(([row["count"] for row in rows], verified), ([1], True), "the control")
        self.plist(os.path.join(old, "Contents", "Info.plist"), TORN_PLIST)
        rows, note, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path, old
        )
        self.assertFalse(verified, note)
        self.assertIn("could not be read", note)

    def test_a_recheck_reads_the_copy_the_light_checked(self) -> None:
        # Light 1 checked /Applications; a newer same-named copy elsewhere must not close its row,
        # and an older one must not keep it open once the checked copy is updated.
        user_apps = self.user_applications()
        other = self.move(self.receipted("3.5.3"), user_apps)
        checked = self.receipted("3.5.2")
        self.check({VINEGAR_ADAM: listing("3.5.3", days_ago=30)})
        self.assertEqual(self.records()["Vinegar"]["path"], checked)
        status_path = os.path.join(self.support, "status.json")
        rows, note, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path
        )
        self.assertEqual(([row["count"] for row in rows], verified), ([1], True), note)
        for app_path, version in ((checked, "3.5.3"), (other, "3.5.1")):
            self.plist(
                os.path.join(app_path, "Contents", "Info.plist"),
                {
                    "CFBundleIdentifier": "com.andadinosaur.Vinegar",
                    "CFBundleShortVersionString": version,
                },
            )
        rows, note, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path
        )
        self.assertEqual((rows, verified), ([], True), note)

    def test_an_unrelated_broken_bundle_of_the_same_name_is_not_the_checked_app(self) -> None:
        user_apps = self.user_applications()
        checked = self.receipted("3.5.2")
        self.check({VINEGAR_ADAM: listing("3.5.3", days_ago=30)})
        status_path = os.path.join(self.support, "status.json")
        shutil.rmtree(checked)
        self.plist(os.path.join(user_apps, "Vinegar.app", "Contents", "Info.plist"), TORN_PLIST)
        rows, note, verified = resolutions.recheck_category(
            "mac-app-store", self.config, status_path
        )
        self.assertEqual((rows, verified), ([], True), note)

    def test_a_record_without_a_path_is_unknown_rather_than_uninstalled(self) -> None:
        # Nothing says where it was checked, so the re-check has nowhere to look.
        record = {"app": "Vinegar", "bundle_id": "com.andadinosaur.Vinegar", "path": ""}
        self.assertEqual(
            checks_apple.installed_versions_at_recorded_paths([record]), ({}, ["Vinegar"])
        )


class CreatorStudioOffers(StoreAppsFixture):
    """A Creator Studio edition is judged by the App Store's update table, not the lookup.

    Measured: Keynote, Numbers and Pages Creator Studio 15.4 were listed at 15.4.2 for twelve
    days while every App Store check received no update for them. The table has a row for an
    update it offers before it is installed, so a fresh table without one means not offered.
    """

    def keynote(self) -> None:
        self.receipted("15.4", "Keynote Creator Studio", "com.apple.Keynote", KEYNOTE_ADAM)

    def test_no_row_in_a_fresh_table_is_not_offered_and_blocks_nothing(self) -> None:
        self.keynote()
        self.table([("com.mactrackerapp.Mactracker", 814252180.6)])
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        self.assertEqual(failures, [])
        record = self.records()["Keynote Creator Studio"]
        self.assertEqual(record["store_hold"], checks_apple.HOLD_NOT_OFFERED)
        rows = resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))
        self.assertEqual([(row["count"], row["blocks_light"]) for row in rows], [(1, False)])
        self.assertIn("Creator Studio", rows[0]["title"])
        # Nothing is offered, so nothing is to do: shown, never counted as work.
        self.assertFalse(rows[0]["actionable"])

    def test_a_pending_row_blocks_however_new_the_release(self) -> None:
        # The App Store says it offers it, so the grace window does not apply either.
        self.keynote()
        self.table([("com.apple.Keynote", None)])
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=1)})
        self.assertEqual([entry["reason"] for entry in failures], ["store_apps_outdated"])
        self.assertEqual(self.records()["Keynote Creator Studio"]["store_hold"], "")

    def test_an_installed_row_is_not_an_offer(self) -> None:
        self.keynote()
        self.table([("com.apple.Keynote", 814252180.6)])
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        self.assertEqual(failures, [])
        self.assertEqual(
            self.records()["Keynote Creator Studio"]["store_hold"], checks_apple.HOLD_NOT_OFFERED
        )

    def test_a_missing_table_is_unconfirmed_not_current_and_not_a_failure(self) -> None:
        self.keynote()
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        self.assertEqual(failures, [])
        self.assertEqual(
            self.records()["Keynote Creator Studio"]["store_hold"],
            checks_apple.HOLD_OFFER_UNCONFIRMED,
        )

    def test_an_unknown_schema_is_unconfirmed(self) -> None:
        self.keynote()
        self.table([], schema=("app_updates", 28000))
        self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        record = self.records()["Keynote Creator Studio"]
        self.assertEqual(record["store_hold"], checks_apple.HOLD_OFFER_UNCONFIRMED)
        self.assertIn("schema", record["store_offer_note"])

    def test_a_table_not_rewritten_since_the_release_is_unconfirmed(self) -> None:
        self.keynote()
        self.table([], refreshed_days_ago=20)
        self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        self.assertEqual(
            self.records()["Keynote Creator Studio"]["store_hold"],
            checks_apple.HOLD_OFFER_UNCONFIRMED,
        )

    def test_any_other_app_keeps_the_lookup_and_the_grace_window(self) -> None:
        # The special case is the Creator Studio name on an Apple bundle id, nothing broader.
        self.receipted("15.4", "Keynote", "com.example.Slides", KEYNOTE_ADAM)
        self.table([])
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=12)})
        self.assertEqual([entry["reason"] for entry in failures], ["store_apps_outdated"])
        self.assertEqual(self.records()["Keynote"]["store_hold"], "")


class StoreUpdatesNotOfferedYet(StoreAppsFixture):
    """Rule 1 for the store: an update the App Store does not offer yet blocks nothing.

    Measured 2026-10-26: the lookup listed Keynote, Numbers and Pages 15.4.2, released three
    days earlier, and the App Store's Updates list offered none of them, so light 1 failed for
    something nobody could do. Two cases are known not to be offered - a release inside
    MacAppStoreGraceDays, and one needing a newer macOS than this Mac runs - and each is
    reported on a row that blocks nothing. Everything else behind the store blocks as before.
    """

    def keynote(self, version: str = "15.4") -> str:
        return self.receipted(version, "Slides", "com.example.Slides", KEYNOTE_ADAM)

    def rows(self) -> List[Any]:
        return resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))

    def reasons(self, failures: List[Any]) -> List[Tuple[str, int]]:
        return [(entry["reason"], entry["count"]) for entry in failures]

    def published(self, failures: List[Any]) -> List[Dict[str, Any]]:
        """Light 1 as status.json would contain it, built from this signal's reasons alone."""
        light = dtcommon.make_light(
            checks_apple.LIGHT_KEY,
            checks_apple.LIGHT_LABEL,
            not failures,
            dtcommon.failure_summary(failures),
            [],
            failures,
        )
        return [dict(light)]

    def test_a_release_inside_the_window_is_reported_and_blocks_nothing(self) -> None:
        self.keynote()
        details, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5)})
        self.assertEqual(failures, [])
        record = self.records()["Slides"]
        self.assertEqual(record["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY)
        moment = dtcommon.parse_utc_stamp(record["store_released_utc"])
        assert moment is not None
        self.assertEqual(
            record["store_blocks_from_utc"],
            (moment + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        self.assertFalse(any("OUTDATED" in line for line in details), details)
        self.assertTrue(
            any(
                line.startswith("  HELD Slides 15.4 < 15.4.2: released ")
                and "MacAppStoreGraceDays=1" in line
                for line in details
            ),
            details,
        )
        rows = self.rows()
        self.assertEqual([(row["count"], row["blocks_light"]) for row in rows], [(1, False)])
        self.assertTrue(
            rows[0]["title"].startswith("1 App Store update released in the last 1 day,"),
            rows[0]["title"],
        )
        self.assertIn(record["store_blocks_from_utc"], rows[0]["items"][0]["name"])
        self.assertEqual(
            rows[0]["items"][0]["command"],
            "open macappstore://apps.apple.com/app/id" + KEYNOTE_ADAM,
        )

    def test_a_release_past_the_window_blocks(self) -> None:
        self.keynote()
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=2)})
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])
        self.assertEqual(self.records()["Slides"]["store_hold"], "")
        self.assertEqual([row["blocks_light"] for row in self.rows()], [True])

    def test_a_release_of_unknown_age_blocks(self) -> None:
        # Unknown is not recent: with no date nothing says the store is not offering it.
        self.keynote()
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2")})
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])
        self.assertEqual(self.records()["Slides"]["store_released_utc"], "")

    def test_a_cache_entry_from_before_dates_were_recorded_blocks(self) -> None:
        # An install upgraded mid-TTL: the cached entry is fresh, so nothing is re-asked, and it
        # has no date, so the app blocks as it did before - until the entry ages out.
        self.keynote()
        with open(os.path.join(self.support, checks_apple.STORE_VERSION_CACHE_NAME), "w") as handle:
            json.dump(
                {
                    "schema": checks_apple.CACHE_META_SCHEMA,
                    "country": "us",
                    "versions": {
                        KEYNOTE_ADAM: {
                            "version": "15.4.2",
                            "fetched_epoch": int(time.time()) - 600,
                        },
                    },
                },
                handle,
            )
        _, failures, state = self.check({})
        self.assertEqual([argv for argv in self.calls if argv[0] == checks_apple.CURL], [])
        self.assertIn("1/1 from cache", state)
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])

    def test_grace_days_zero_disables_the_window(self) -> None:
        # A release an hour old, and one Apple dates a quarter hour ahead of this Mac's clock:
        # zero days past a future date is still in the future, so 0 has to be checked as 0.
        self.config["apple"]["mac_app_store_grace_days"] = 0
        self.keynote()
        for days_ago in (0.04, -0.01):
            details, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago)})
            self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)], days_ago)
            self.assertIn("  OUTDATED Slides 15.4 < 15.4.2", details)
            os.remove(os.path.join(self.support, checks_apple.STORE_VERSION_CACHE_NAME))

    def test_the_window_comes_from_the_preference(self) -> None:
        # Either side of the default: 3 days old holds under 4 and blocks under the default 1.
        self.keynote()
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=3)})
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])
        os.remove(os.path.join(self.support, checks_apple.STORE_VERSION_CACHE_NAME))
        self.config["apple"]["mac_app_store_grace_days"] = 4
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=3)})
        self.assertEqual(failures, [])
        self.assertEqual(
            self.records()["Slides"]["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY
        )

    def test_an_update_needing_a_newer_macos_blocks_nothing_and_says_which(self) -> None:
        # Past the window on purpose, so only the macOS gate can be holding it.
        self.receipted("3.5.3")
        details, failures, _ = self.check(
            {VINEGAR_ADAM: listing("4.0", days_ago=30, minimum_os="28.0", kind="mac-software")}
        )
        self.assertEqual(failures, [])
        self.assertEqual(
            self.records()["Vinegar"]["store_hold"], checks_apple.HOLD_NEEDS_NEWER_MACOS
        )
        self.assertTrue(
            any(
                "HELD Vinegar 3.5.3 < 4.0: needs macOS 28.0 and this Mac runs 27.0.1" in line
                for line in details
            ),
            details,
        )
        rows = self.rows()
        self.assertEqual([(row["count"], row["blocks_light"]) for row in rows], [(1, False)])
        self.assertEqual(rows[0]["items"][0]["name"], "Vinegar 3.5.3 -> 4.0 (needs macOS 28.0)")
        self.assertIn("This Mac runs macOS 27.0.1", rows[0]["detail"])
        self.assertEqual(rows[0]["command"], "")

    def test_a_universal_listings_minimum_is_not_read_as_a_macos_version(self) -> None:
        # Measured: a `software` listing's minimum is the iOS one, 18.6 for Nihongo.
        self.receipted("3.5.3")
        _, failures, _ = self.check(
            {VINEGAR_ADAM: listing("4.0", days_ago=30, minimum_os="28.0", kind="software")}
        )
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])

    def test_a_minimum_this_mac_meets_blocks(self) -> None:
        self.receipted("3.5.3")
        _, failures, _ = self.check(
            {VINEGAR_ADAM: listing("4.0", days_ago=30, minimum_os="26.0", kind="mac-software")}
        )
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])

    def test_an_unknown_running_macos_does_not_hold(self) -> None:
        # Unknown is not a verdict: sw_vers that answered nothing proves no gap.
        self.RUNNING_MACOS = ""
        self.receipted("3.5.3")
        _, failures, _ = self.check(
            {VINEGAR_ADAM: listing("4.0", days_ago=30, minimum_os="28.0", kind="mac-software")}
        )
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])

    def test_the_reason_counts_only_what_blocks(self) -> None:
        self.keynote()
        self.receipted("3.5.3")
        self.receipted("1.0", "Mactracker", "com.mactrackerapp.Mactracker", "430255202")
        _, failures, _ = self.check(
            {
                KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5),
                VINEGAR_ADAM: listing("4.0", days_ago=30, minimum_os="28.0", kind="mac-software"),
                "430255202": listing("8.3.1", days_ago=40, minimum_os="11.0", kind="mac-software"),
            }
        )
        self.assertEqual(self.reasons(failures), [("store_apps_outdated", 1)])
        self.assertEqual(failures[0]["text"], "1 App Store app outdated")
        self.assertEqual(
            sorted((row["title"].split(";")[0], row["blocks_light"]) for row in self.rows()),
            [
                ("1 App Store app behind the store", True),
                ("1 App Store update needs a newer macOS than this Mac runs", False),
                (
                    "1 App Store update released in the last 1 day, which the App Store "
                    "may not offer yet",
                    False,
                ),
            ],
        )

    def test_the_light_and_the_window_agree(self) -> None:
        # The invariant a reader sees: a passing light owns no blocking row, and a failing
        # light's reason has one behind it. Held alone, then held beside one that blocks.
        self.keynote()
        _, failures, _ = self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5)})
        lights = self.published(failures)
        self.assertTrue(lights[0]["passed"])
        self.assertEqual(test_light_promise.disagreements(lights, list(self.rows())), [])
        self.receipted("3.5.3")
        _, failures, _ = self.check(
            {
                KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5),
                VINEGAR_ADAM: listing("4.0", 30),
            }
        )
        lights = self.published(failures)
        self.assertFalse(lights[0]["passed"])
        self.assertEqual(test_light_promise.disagreements(lights, list(self.rows())), [])

    def test_a_wrapped_app_inside_the_window_blocks_nothing(self) -> None:
        self.wrapped()
        _, failures, _ = self.check(
            {NIHONGO_ADAM: listing("1.36.0", days_ago=0.5, minimum_os="18.6", kind="software")}
        )
        self.assertEqual(failures, [])
        record = self.records()["Nihongo"]
        self.assertEqual(
            (record["via"], record["store_hold"]), ("wrapped", checks_apple.HOLD_RELEASED_RECENTLY)
        )

    def test_the_bundle_id_route_is_judged_the_same_way(self) -> None:
        # The receipt's adam ID is the bundled SKU the lookup does not list, so the app resolves
        # by bundle ID, which is the second pass and a second place a judgment could be missed.
        self.receipted("15.4", "Docs", "com.example.Docs", PAGES_BUNDLED_SKU)
        self.by_bundle["com.example.Docs"] = dict(
            listing("15.4.2", days_ago=0.5), trackId=int(PAGES_ADAM)
        )
        _, failures, _ = self.check({})
        self.assertEqual(failures, [])
        record = self.records()["Docs"]
        self.assertEqual(
            (record["via"], record["store_hold"]),
            ("bundle-id", checks_apple.HOLD_RELEASED_RECENTLY),
        )

    def test_a_recheck_inside_the_window_reports_nothing_blocking(self) -> None:
        self.keynote()
        self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5)})
        status_path = os.path.join(self.support, "status.json")
        offline = unittest.mock.patch.object(
            checks_apple.dtcommon, "run", side_effect=AssertionError("a re-check ran a process")
        )
        offline.start()
        self.addCleanup(offline.stop)
        rows, _, verified = resolutions.recheck_category("mac-app-store", self.config, status_path)
        self.assertTrue(verified)
        self.assertEqual([(row["count"], row["blocks_light"]) for row in rows], [(1, False)])
        # Updating closes the held row the way it closes a blocking one.
        self.plist(
            os.path.join(self.apps, "Slides.app", "Contents", "Info.plist"),
            {"CFBundleIdentifier": "com.example.Slides", "CFBundleShortVersionString": "15.4.2"},
        )
        rows, _, verified = resolutions.recheck_category("mac-app-store", self.config, status_path)
        self.assertEqual((rows, verified), ([], True))

    def test_a_recheck_keeps_the_lights_decision_after_the_window_closes(self) -> None:
        # A re-check cannot add a reason, so it must not turn a held row blocking under a light
        # that did not fail for it; light 1's next run decides again.
        self.keynote()
        self.check({KEYNOTE_ADAM: listing("15.4.2", days_ago=0.5)})
        later = dtcommon.utc_now() + datetime.timedelta(days=30)
        with unittest.mock.patch.object(checks_apple.dtcommon, "utc_now", return_value=later):
            rows, _, _ = resolutions.recheck_category(
                "mac-app-store", self.config, os.path.join(self.support, "status.json")
            )
        self.assertEqual([row["blocks_light"] for row in rows], [False])


class AnOfferedUpdateBlocksWhateverHoldsIt(StoreAppsFixture):
    """A pending row in the App Store's update table blocks any app, ahead of store_hold.

    Measured 2026-11-24: the table had a pending row for Vinegar 3.5.7 while a 7-day window
    held Vinegar 3.5.6 as released_recently, so an update the Updates list offered failed
    nothing. Anything short of a pending row leaves store_hold to decide, as before.
    """

    def vinegar_behind(self, **fields: Any) -> Tuple[List[str], List[Any], str]:
        self.receipted("3.5.6")
        return self.check({VINEGAR_ADAM: listing("3.5.7", **fields)})

    def test_a_pending_row_blocks_inside_the_window(self) -> None:
        self.table([("com.andadinosaur.Vinegar", None)])
        details, failures, _ = self.vinegar_behind(days_ago=0.5)
        self.assertEqual([entry["reason"] for entry in failures], ["store_apps_outdated"])
        record = self.records()["Vinegar"]
        self.assertEqual(record["store_hold"], "")
        self.assertEqual(record["store_offer_note"], checks_apple.STORE_OFFERED_NOTE)
        self.assertIn(
            "  OUTDATED Vinegar 3.5.6 < 3.5.7 ({})".format(checks_apple.STORE_OFFERED_NOTE),
            details,
        )
        rows = resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))
        self.assertEqual([(row["count"], row["blocks_light"]) for row in rows], [(1, True)])

    def test_no_row_inside_the_window_is_held(self) -> None:
        self.table([("com.mactrackerapp.Mactracker", None)])
        _, failures, _ = self.vinegar_behind(days_ago=0.5)
        self.assertEqual(failures, [])
        record = self.records()["Vinegar"]
        self.assertEqual(record["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY)
        self.assertNotIn("store_offer_note", record)

    def test_an_installed_row_inside_the_window_is_held(self) -> None:
        self.table([("com.andadinosaur.Vinegar", 816825372.1)])
        _, failures, _ = self.vinegar_behind(days_ago=0.5)
        self.assertEqual(failures, [])
        self.assertEqual(
            self.records()["Vinegar"]["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY
        )

    def test_a_table_that_does_not_read_falls_back_to_the_window(self) -> None:
        # Unreadable says nothing about an offer, so the window decides; a pending row in a
        # schema this does not know is not believed.
        for schema in (None, ("app_updates", 28000)):
            if schema is not None:
                self.table([("com.andadinosaur.Vinegar", None)], schema=schema)
            _, failures, _ = self.vinegar_behind(days_ago=0.5)
            self.assertEqual(failures, [], schema)
            self.assertEqual(
                self.records()["Vinegar"]["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY
            )
            shutil.rmtree(os.path.join(self.apps, "Vinegar.app"))
            os.remove(os.path.join(self.support, checks_apple.STORE_VERSION_CACHE_NAME))

    def test_a_pending_row_overrides_needs_newer_macos(self) -> None:
        # The row is the App Store offering this Mac an update, which is the resolution the
        # macOS hold says is missing.
        self.table([("com.andadinosaur.Vinegar", None)])
        _, failures, _ = self.vinegar_behind(days_ago=30, minimum_os="28.0", kind="mac-software")
        self.assertEqual([entry["reason"] for entry in failures], ["store_apps_outdated"])
        self.assertEqual(self.records()["Vinegar"]["store_hold"], "")

    def test_the_table_is_keyed_by_the_installed_bundle_id(self) -> None:
        # A classic iWork app's store identifier reaches the Creator Studio edition's row, which
        # is not an offer for it, so it is judged by the window.
        self.receipted("15.4", "Docs", "com.apple.iWork.Pages", PAGES_BUNDLED_SKU)
        self.by_bundle["com.apple.Pages"] = dict(
            listing("15.4.2", days_ago=0.5), trackId=int(PAGES_ADAM)
        )
        self.table([("com.apple.Pages", None)])
        _, failures, _ = self.check({})
        self.assertEqual(failures, [])
        self.assertEqual(self.records()["Docs"]["store_hold"], checks_apple.HOLD_RELEASED_RECENTLY)


class AStoreVersionWithATrailingZeroIsTheSameRelease(StoreAppsFixture):
    """`14.5` installed against a listed `14.5.0` is current, on both routes and on a re-check.

    `version_tuple` does not pad and `(14, 5) < (14, 5, 0)` is true in Python, so an unpadded
    compare files a current app as behind and fails light 1 for an update that does not exist.
    """

    def test_the_adam_id_route_reads_it_as_current(self) -> None:
        self.receipted("14.5")
        details, failures, _ = self.check({VINEGAR_ADAM: "14.5.0"})
        self.assertEqual(failures, [])
        self.assertIn("  Vinegar: 14.5 current", details)

    def test_the_bundle_id_route_reads_it_as_current(self) -> None:
        self.receipted("15.4", "Docs", "com.example.Docs", PAGES_BUNDLED_SKU)
        self.by_bundle["com.example.Docs"] = dict(listing("15.4.0"), trackId=int(PAGES_ADAM))
        details, failures, _ = self.check({})
        self.assertEqual(failures, [])
        self.assertIn("  Docs: 15.4 current (by bundle ID)", details)

    def test_a_recheck_reads_it_as_current(self) -> None:
        self.receipted("14.5")
        self.check({VINEGAR_ADAM: "14.5.0"})
        rows = resolutions.resolve_mac_app_store(os.path.join(self.support, "status.json"))
        self.assertEqual(rows, [])


class StoreBundleAliases(unittest.TestCase):
    """The iWork case: neither the receipt nor the installed identifier reaches the listing."""

    def test_iwork_installed_ids_map_to_their_store_ids(self):
        self.assertEqual(
            checks_apple.store_bundle_identifier("com.apple.iWork.Numbers"), "com.apple.Numbers"
        )
        self.assertEqual(
            checks_apple.store_bundle_identifier("com.apple.iWork.Keynote"), "com.apple.Keynote"
        )

    def test_everything_else_passes_through_unchanged(self):
        # iMovie, GarageBand, Xcode and Apple Configurator all resolve from their installed
        # identifiers, so this is specific to iWork rather than to Apple or to being bundled.
        for bundle_id in (
            "com.apple.iMovieApp",
            "com.apple.dt.Xcode",
            "com.daisydiskapp.DaisyDisk",
        ):
            self.assertEqual(checks_apple.store_bundle_identifier(bundle_id), bundle_id)

    def test_the_lookup_asks_for_mac_software_explicitly(self):
        seen = []

        def runner(
            argv: Sequence[str],
            timeout: int = 0,
            cwd: Optional[str] = None,
            stdin_text: Optional[str] = None,
            extra_env: Optional[Dict[str, str]] = None,
        ) -> Tuple[int, str, str]:
            seen.append(" ".join(argv))
            return 0, '{"resultCount":1,"results":[{"version":"15.3","trackId":361309726}]}', ""

        with unittest.mock.patch.object(checks_apple.dtcommon, "run", runner):
            listing, adam = checks_apple.lookup_by_bundle_id("com.apple.iWork.Pages", "us", {})
        self.assertEqual(listing["version"], "15.3")
        # The adam ID is the contract's other half: without it there is no per-app store link,
        # and for an app-bundle member that link is the only route to an update.
        self.assertEqual(adam, "361309726")
        # Without entity=macSoftware the endpoint answers about the iOS listing where one
        # exists, which for a universal app is a different version entirely.
        self.assertIn("entity=macSoftware", seen[0])
        self.assertIn("bundleId=com.apple.Pages", seen[0], "the alias was applied")

    def test_an_empty_result_set_yields_no_version(self):
        empty = (0, '{"resultCount":0,"results":[]}', "")
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", return_value=empty):
            listing, adam = checks_apple.lookup_by_bundle_id("com.example.thing", "us", {})
        self.assertEqual((listing["version"], adam), ("", ""))


class BehindIsNotStuck(unittest.TestCase):
    """XProtect data arrives in the background, so being a revision behind is not a finding.

    Apple publishes config data and pushes it on its own schedule, `softwareupdate --list`
    offers nothing, and every Mac in the world is behind for some window after a release. A
    light that fails over that means "wait", which is the one meaning a light may not have, so
    the lag is reported, and only a lag too old to be ordinary delivery fails, because only then
    is there something to do about it.
    """

    def feed(self, published_days_ago: float, payload_days_ago: Optional[float] = None) -> dict:
        when = dtcommon.utc_now() - datetime.timedelta(days=published_days_ago)
        payloads = {"com.apple.XProtectFramework.XProtect": "157"}
        if payload_days_ago is not None:
            payloads["ReleaseDate"] = (
                dtcommon.utc_now() - datetime.timedelta(days=payload_days_ago)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "XProtectPlistConfigData": {
                "com.apple.XProtect": "5360",
                "ReleaseDate": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "XProtectPayloads": payloads,
        }

    def test_the_age_comes_from_the_feed_rather_than_being_guessed(self):
        age = checks_apple.feed_release_age_days(self.feed(2.5), "XProtectPlistConfigData")
        self.assertIsNotNone(age)
        self.assertAlmostEqual(age or 0.0, 2.5, delta=0.1)

    def test_a_feed_that_gives_no_date_says_so_rather_than_assuming_now(self):
        self.assertIsNone(
            checks_apple.feed_release_age_days({"XProtectPayloads": {}}, "XProtectPayloads")
        )

    def test_each_block_is_dated_by_its_own_release_date(self):
        # The two move on their own schedules. Reading whichever came first and applying it to
        # both would judge the payload's lag by the config data's publication date - invisible
        # while the dates match, wrong the first time only one of them moves.
        both = self.feed(40, payload_days_ago=0.5)
        config_age = checks_apple.feed_release_age_days(both, "XProtectPlistConfigData")
        payload_age = checks_apple.feed_release_age_days(both, "XProtectPayloads")
        self.assertAlmostEqual(config_age or 0.0, 40, delta=0.1)
        self.assertAlmostEqual(payload_age or 0.0, 0.5, delta=0.1)

    def test_an_old_config_block_does_not_condemn_a_freshly_published_payload(self):
        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", return_value="1"),
            unittest.mock.patch.object(
                checks_apple,
                "fetch_sofa_feed",
                return_value=(self.feed(40, payload_days_ago=0.5), None, "hit"),
            ),
        ):
            _, failures, _ = checks_apple.check_xprotect("url", "/cache", {})
        reasons = [(entry["reason"], entry["text"]) for entry in failures]
        self.assertEqual(
            len(reasons), 1, "only the config block is genuinely stuck: {}".format(reasons)
        )
        self.assertIn("XProtect config", reasons[0][1])

    def test_a_fresh_release_is_reported_and_does_not_fail_the_light(self):
        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", return_value="5358"),
            unittest.mock.patch.object(
                checks_apple, "fetch_sofa_feed", return_value=(self.feed(0.4), None, "hit")
            ),
        ):
            details, failures, _ = checks_apple.check_xprotect("url", "/cache", {})
        self.assertEqual(failures, [], "one day behind is Apple's schedule, not this Mac's fault")
        self.assertTrue(
            any("pushes these in the background" in line for line in details),
            "and the detail says why it fails nothing",
        )

    def test_a_long_lag_fails_and_names_the_setting_that_explains_it(self):
        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", return_value="5358"),
            unittest.mock.patch.object(
                checks_apple, "fetch_sofa_feed", return_value=(self.feed(40), None, "hit")
            ),
        ):
            details, failures, _ = checks_apple.check_xprotect("url", "/cache", {})
        # One, not two: the fixture's local 5358 is behind the config data's 5360 and ahead of
        # the payload's 157, which is what the two numbering schemes actually look like.
        self.assertEqual([entry["reason"] for entry in failures], ["signal_delivery_stalled"])
        self.assertTrue(any("ConfigDataInstall" in line for line in details))

    def test_a_feed_with_no_date_reports_the_lag_without_calling_delivery_stuck(self):
        # "Stuck" is a claim about elapsed time, and the feed did not say when Apple published.
        undated = {
            "XProtectPlistConfigData": {"com.apple.XProtect": "5360"},
            "XProtectPayloads": {"com.apple.XProtectFramework.XProtect": "157"},
        }
        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", return_value="5358"),
            unittest.mock.patch.object(
                checks_apple, "fetch_sofa_feed", return_value=(undated, None, "hit")
            ),
        ):
            details, failures, _ = checks_apple.check_xprotect("url", "/cache", {})
        self.assertEqual(failures, [], "an unmeasured lag may not fail a light")
        self.assertTrue(
            any("cannot be told from here" in line for line in details),
            "and it says the age is unknown rather than staying silent",
        )

    def test_a_current_machine_reports_neither(self):
        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", return_value="9999"),
            unittest.mock.patch.object(
                checks_apple, "fetch_sofa_feed", return_value=(self.feed(40), None, "hit")
            ),
        ):
            _, failures, _ = checks_apple.check_xprotect("url", "/cache", {})
        self.assertEqual(failures, [])


# The XProtect halves of a clean macOS 27.3.1 VM's first check on 2026-12-26: the IPSW's 5287 and
# 159 against SOFA's 5380 and 171, which this host received on 2026-12-18. The light failed as
# `signal_delivery_stalled` minutes after macOS was installed.
CLEAN_VM_LOCAL = {"config": "5287", "payload": "159"}
CLEAN_VM_FEED_RELEASED = "2026-12-18T00:00:00Z"


class AMacIsBehindOnlySinceItWasFirstSeenBehind(unittest.TestCase):
    """The grace runs from the later of Apple's release and this Mac's first sighting behind it."""

    def setUp(self) -> None:
        self.support = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.support)
        self.record = os.path.join(self.support, checks_apple.XPROTECT_FIRST_BEHIND_NAME)

    def feed(self) -> Dict[str, Any]:
        return {
            "XProtectPlistConfigData": {
                "com.apple.XProtect": "5380",
                "ReleaseDate": CLEAN_VM_FEED_RELEASED,
            },
            "XProtectPayloads": {
                "com.apple.XProtectFramework.XProtect": "171",
                "ReleaseDate": CLEAN_VM_FEED_RELEASED,
            },
        }

    def check(
        self, now: str, local: Optional[Dict[str, str]] = None, tool: bool = True
    ) -> Tuple[List[str], List[Any]]:
        versions = local or CLEAN_VM_LOCAL
        moment = dtcommon.parse_utc_stamp(now)
        assert moment is not None

        def bundle_version(path: str) -> str:
            return versions["config" if path == checks_apple.XPROTECT_CONFIG_PLIST else "payload"]

        with (
            unittest.mock.patch.object(checks_apple, "read_bundle_version", bundle_version),
            unittest.mock.patch.object(
                checks_apple, "fetch_sofa_feed", return_value=(self.feed(), None, "hit")
            ),
            unittest.mock.patch.object(checks_apple.dtcommon, "utc_now", return_value=moment),
            unittest.mock.patch.object(
                checks_apple,
                "XPROTECT_TOOL",
                "/bin/sh" if tool else os.path.join(self.support, "no-xprotect"),
            ),
        ):
            details, failures, _ = checks_apple.check_xprotect("url", self.support, {})
        return details, failures

    def test_the_clean_vms_first_check_fails_nothing(self) -> None:
        details, failures = self.check("2026-12-26T10:12:01Z")
        self.assertEqual(failures, [], "minutes after install is no stalled delivery")
        self.assertTrue(any("seen behind it for 0.0 days" in line for line in details), details)
        self.assertTrue(
            any("`sudo xprotect update`" in line for line in details),
            "and it names Apple's command for fetching it now",
        )
        document, error = artifacts.load(self.record, checks_apple.XPROTECT_FIRST_BEHIND_SCHEMA)
        self.assertEqual(error, "")
        self.assertEqual(
            document["blocks"]["XProtectPlistConfigData"],
            {"local": "5287", "first_behind_utc": "2026-12-26T10:12:01Z"},
        )

    def test_still_behind_a_week_after_the_first_sighting_fails(self) -> None:
        self.check("2026-12-26T10:12:01Z")
        _, failures = self.check("2027-01-01T10:00:00Z")
        self.assertEqual(failures, [], "6 days seen is inside the grace")
        details, failures = self.check("2027-01-02T10:13:00Z")
        self.assertEqual(
            [entry["text"] for entry in failures],
            ["XProtect config 5287 < 5380 for over 7d", "XProtect payload 159 < 171 for over 7d"],
        )
        self.assertTrue(any("`sudo xprotect update`" in line for line in details))

    def test_a_local_version_that_moved_starts_the_grace_again(self) -> None:
        # Delivery worked, so whatever lag remains began when the new version was seen behind.
        self.check("2026-12-26T10:12:01Z")
        _, failures = self.check("2027-01-03T00:00:00Z", local={"config": "5300", "payload": "159"})
        self.assertEqual(
            [entry["text"] for entry in failures], ["XProtect payload 159 < 171 for over 7d"]
        )

    def test_catching_up_drops_the_record(self) -> None:
        self.check("2026-12-26T10:12:01Z")
        self.check("2026-12-27T00:00:00Z", local={"config": "5380", "payload": "171"})
        document, _ = artifacts.load(self.record, checks_apple.XPROTECT_FIRST_BEHIND_SCHEMA)
        self.assertEqual(document["blocks"], {})

    def test_a_record_that_cannot_be_kept_falls_back_to_the_feeds_date(self) -> None:
        # Unwritten, every run would be a first sighting and the light could never fail.
        os.chmod(self.support, 0o500)
        self.addCleanup(os.chmod, self.support, 0o700)
        _, failures = self.check("2026-12-26T10:12:01Z")
        self.assertEqual(len(failures), 2)

    def test_a_macos_without_the_command_is_not_told_to_run_it(self) -> None:
        details, _ = self.check("2026-12-26T10:12:01Z", tool=False)
        self.assertFalse(any("xprotect update" in line for line in details))


# `softwareupdate --list` in the shape macOS 11 and later print: a `* Label:` line per
# recommended update, then one tab-indented attribute line ending in a comma and a space.
LIST_HEADER = (
    "Software Update Tool\n\nFinding available software\n"
    "Software Update found the following new or updated software:\n"
)
MACOS_UPDATE = (
    "* Label: macOS 27.2-26B123\n"
    "\tTitle: macOS 27.2, Version: 27.2, Size: 7071928KiB, Recommended: YES, Action: restart, \n"
)
SAFARI_UPDATE = (
    "* Label: Safari27.1GoldenGateAuto-27.1\n"
    "\tTitle: Safari, Version: 27.1, Size: 159110KiB, Recommended: YES, \n"
)
# The label a macOS 27.3.1 VM listed on 2026-12-27 while `xcode-select --install` ran; the
# attribute line is illustrative.
CLT_UPDATE = (
    "* Label: Command Line Tools for Xcode 27.3-27.3\n"
    "\tTitle: Command Line Tools for Xcode 27.3, Version: 27.3, Size: 912345KiB, "
    "Recommended: YES, \n"
)
# A `-` line: offered, not recommended. The shape is the `*` one's; no `-` line has been seen
# on this Mac, so the content is illustrative.
OPTIONAL_UPDATE = (
    "- Label: macOS 26.7.2-25H40\n"
    "\tTitle: macOS Tahoe 26.7.2, Version: 26.7.2, Size: 5123456KiB, Recommended: NO, "
    "Action: restart, \n"
)
# A `RecommendedUpdates` entry. `Display Name` and `Product Key` are as measured 2026-10-27 for
# 26B123; `Display Version` and `Identifier` are the keys earlier macOS releases write.
MACOS_RECOMMENDED = {
    "Display Name": "macOS 27.2",
    "Display Version": "27.2",
    "Identifier": "MSU_UPDATE_26B123_patch_27.2_minor",
    "MobileSoftwareUpdate": True,
    "Product Key": "MSU_UPDATE_26B123_patch_27.2_minor",
}
SETTINGS_URL = "x-apple.systempreferences:com.apple.Software-Update-Settings.extension"


class OfferedAppleUpdates(unittest.TestCase):
    """Light 1 failed for `1 Apple update offered` and the window had no row for it.

    Measured 2026-10-27: the reason named no category, softwareupdate's list reached only the
    light's details, and resolutions.json contained nothing under light 1 that blocked, so the one
    thing failing the light had no row and no button. The light now names `apple-updates` and
    publishes what it parsed; the row is built from that, only while the light fails for it.
    """

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.support = temporary.name
        self.status_path = os.path.join(self.support, "status.json")
        # Not the host's Software Update preferences; absent unless a test writes one.
        self.preferences = os.path.join(self.support, "com.apple.SoftwareUpdate.plist")
        patcher = unittest.mock.patch.object(
            checks_apple, "SOFTWAREUPDATE_PREFERENCES", self.preferences
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # Nor the host's Command Line Tools: no marker and no receipt unless a test writes one.
        self.clt_marker = os.path.join(self.support, "installondemand.in-progress")
        self.clt_receipt = os.path.join(self.support, "com.apple.pkg.CLTools_Executables.plist")
        for name, path in (
            ("CLT_INSTALL_MARKER", self.clt_marker),
            ("CLT_RECEIPT", self.clt_receipt),
        ):
            clt_patcher = unittest.mock.patch.object(checks_apple, name, path)
            clt_patcher.start()
            self.addCleanup(clt_patcher.stop)

    def install_clt(self, version: str) -> None:
        with open(self.clt_receipt, "wb") as handle:
            plistlib.dump({"PackageVersion": version}, handle)

    def scan(self, stdout: str, code: int = 0) -> Tuple[List[str], List[Any]]:
        fake, _ = scripted_run([(code, stdout, "")])
        with unittest.mock.patch.object(checks_apple.dtcommon, "run", fake):
            return checks_apple.check_softwareupdate(
                NO_RETRY, self.support, "27.0.1", SOFA_FEED_URL_FIXTURE
            )

    def publish_light(self, failures: List[Any]) -> List[Dict[str, Any]]:
        """Light 1 into status.json, as the orchestrator writes it, built from these reasons."""
        light = dtcommon.make_light(
            checks_apple.LIGHT_KEY,
            checks_apple.LIGHT_LABEL,
            not failures,
            dtcommon.failure_summary(failures),
            [],
            failures,
        )
        with open(self.status_path, "w") as handle:
            json.dump({"schema": resolutions.STATUS_SCHEMA, "lights": [light]}, handle)
        return [dict(light)]

    def rows(self) -> List[Any]:
        return resolutions.resolve_apple_updates(self.status_path)

    def published(self) -> Dict[str, Any]:
        document, error = artifacts.load(
            os.path.join(self.support, checks_apple.OFFERED_UPDATES_NAME),
            checks_apple.OFFERED_UPDATES_SCHEMA,
        )
        self.assertEqual(error, "")
        return document

    def cache_sofa(self, latest: str, age_seconds: int = 0) -> None:
        """SOFA's feed in the cache, with the sidecar saying it was fetched `age_seconds` ago."""
        cache_path = os.path.join(self.support, checks_apple.SOFA_CACHE_NAME)
        with open(cache_path, "w") as handle:
            json.dump(
                {
                    "OSVersions": [
                        {"OSVersion": "Golden Gate 27", "Latest": {"ProductVersion": latest}},
                        {"OSVersion": "Tahoe 26", "Latest": {"ProductVersion": "26.7.1"}},
                    ]
                },
                handle,
            )
        with open(cache_path + checks_apple.CACHE_META_SUFFIX, "w") as handle:
            json.dump(
                {
                    "schema": checks_apple.CACHE_META_SCHEMA,
                    "fetched_epoch": int(time.time()) - age_seconds,
                    "source": SOFA_FEED_URL_FIXTURE,
                    "etag": "",
                    "revalidated": False,
                    "body_identity": artifacts.file_identity(cache_path),
                },
                handle,
            )

    def test_the_reason_names_the_category_a_row_closes(self) -> None:
        details, failures = self.scan(LIST_HEADER + MACOS_UPDATE)
        self.assertEqual(
            failures,
            [
                dtcommon.failure(
                    "apple_updates_offered",
                    "1 Apple update offered",
                    "apple-updates",
                    1,
                )
            ],
        )
        self.assertEqual(details[0], "softwareupdate offers: macOS 27.2-26B123")
        self.assertTrue(details[1].startswith("softwareupdate preferences not used: unreadable"))

    def test_the_artifact_holds_one_record_per_offered_update(self) -> None:
        self.scan(LIST_HEADER + MACOS_UPDATE + SAFARI_UPDATE)
        document = self.published()
        self.assertTrue(document["scanned"])
        self.assertEqual(document["running_macos"], "27.0.1")
        self.assertEqual(
            [
                (entry["label"], entry["title"], entry["version"], entry["action"])
                for entry in document["updates"]
            ],
            [
                ("macOS 27.2-26B123", "macOS 27.2", "27.2", "restart"),
                ("Safari27.1GoldenGateAuto-27.1", "Safari", "27.1", ""),
            ],
        )

    def test_the_row_is_built_from_the_artifact_one_item_per_update(self) -> None:
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE + SAFARI_UPDATE)
        self.publish_light(failures)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["category"], row["light"], row["blocks_light"], row["count"]),
            ("apple-updates", "apple", True, 2),
        )
        self.assertEqual(row["title"], "2 Apple updates are offered by Software Update")
        self.assertEqual(
            [(entry["name"], entry["path"], entry["command"]) for entry in row["items"]],
            [
                ("macOS 27.2, restarts the Mac", "macOS 27.2-26B123", ""),
                ("Safari 27.1", "Safari27.1GoldenGateAuto-27.1", ""),
            ],
        )
        self.assertIn("This Mac runs macOS 27.0.1.", row["detail"])

    def test_one_update_is_named_in_the_title(self) -> None:
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE)
        self.publish_light(failures)
        self.assertEqual(self.rows()[0]["title"], "macOS 27.2 is offered by Software Update")

    def test_the_command_opens_software_update_and_the_note_quotes_each_label(self) -> None:
        hostile = "* Label: macOS 27.2 $(touch x)-26B123\n\tTitle: macOS 27.2, Version: 27.2, \n"
        _, failures = self.scan(LIST_HEADER + hostile + SAFARI_UPDATE)
        self.publish_light(failures)
        row = self.rows()[0]
        # The button needs the URL as the one argument of a bare `open`, and a shell needs it
        # to survive splitting unchanged, which it does because nothing in it needs quoting.
        self.assertEqual(row["command"], resolutions.SOFTWARE_UPDATE_URL)
        self.assertEqual(shlex.split(row["command"]), ["open", SETTINGS_URL])
        self.assertEqual(resolution_model.shell_argument(SETTINGS_URL), SETTINGS_URL)
        expected = resolution_model.shell_command(
            "softwareupdate",
            "--install",
            "--restart",
            "'macOS 27.2 $(touch x)-26B123'",
            "Safari27.1GoldenGateAuto-27.1",
        )
        self.assertIn(expected, row["command_note"])
        self.assertIn("administrator", row["command_note"])
        self.assertIn("restarts the Mac", row["command_note"])

    def test_the_light_and_the_window_agree_whatever_the_scan_found(self) -> None:
        for output, code in (
            (LIST_HEADER + MACOS_UPDATE, 0),
            ("Software Update Tool\n\nFinding available software\nNo new software available.\n", 0),
            ("", 124),
        ):
            with self.subTest(output=output[-40:], code=code):
                _, failures = self.scan(output, code)
                lights = self.publish_light(failures)
                self.assertEqual(test_light_promise.disagreements(lights, self.rows()), [])
        # A passing light owns no row even while an older list of updates is still on disk.
        self.scan(LIST_HEADER + MACOS_UPDATE)
        lights = self.publish_light([])
        self.assertEqual(self.rows(), [])
        self.assertEqual(test_light_promise.disagreements(lights, self.rows()), [])

    def test_a_list_the_artifact_cannot_supply_still_gets_a_blocking_row(self) -> None:
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE)
        os.remove(os.path.join(self.support, checks_apple.OFFERED_UPDATES_NAME))
        lights = self.publish_light(failures)
        rows = self.rows()
        self.assertEqual(
            [(row["blocks_light"], row["count"], row["items"]) for row in rows], [(True, 1, [])]
        )
        self.assertIn("apple-updates.json (it is missing)", rows[0]["detail"])
        self.assertEqual(rows[0]["command"], resolutions.SOFTWARE_UPDATE_URL)
        self.assertEqual(test_light_promise.disagreements(lights, rows), [])

    def test_an_update_newer_than_sofa_says_so_and_still_blocks(self) -> None:
        # The decision: an update Software Update offers beyond SOFA's newest release fails
        # light 1, measured 2026-10-27 as macOS 27.2 (26B123) against SOFA's 27.0.1.
        self.cache_sofa("27.0.1")
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE)
        self.assertEqual(
            [(entry["reason"], entry["count"]) for entry in failures],
            [("apple_updates_offered", 1)],
        )
        record = self.published()["updates"][0]
        self.assertEqual((record["sofa_latest"], record["beyond_sofa"]), ("27.0.1", True))
        self.publish_light(failures)
        row = self.rows()[0]
        self.assertEqual((row["blocks_light"], row["count"]), (True, 1))
        self.assertIn(
            "SOFA lists 27.0.1 as the newest release, older than the 27.2 Software Update "
            "offers: 27.2 may be a beta or seed offered because this Mac is enrolled, or a "
            "release SOFA has not caught up with. Light 1 fails for it either way, because "
            "installing it closes the gap whichever it is.",
            row["detail"],
        )

    def test_sofa_is_not_quoted_where_it_agrees_is_absent_or_does_not_apply(self) -> None:
        # Level with SOFA; then no feed on disk; then Safari, whose version is on no macOS train.
        cases = (("27.2", MACOS_UPDATE), ("", MACOS_UPDATE), ("27.0.1", SAFARI_UPDATE))
        for latest, output in cases:
            with self.subTest(latest=latest, output=output[:30]):
                feed = os.path.join(self.support, checks_apple.SOFA_CACHE_NAME)
                if latest:
                    self.cache_sofa(latest)
                elif os.path.exists(feed):
                    os.remove(feed)
                _, failures = self.scan(LIST_HEADER + output)
                self.assertFalse(self.published()["updates"][0]["beyond_sofa"])
                self.publish_light(failures)
                self.assertNotIn("SOFA", self.rows()[0]["detail"])

    def test_a_feed_past_the_age_limit_is_not_compared(self) -> None:
        self.cache_sofa("27.0.1", checks_apple.STALE_FEED_LIMIT_SECONDS + 3600)
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE)
        record = self.published()["updates"][0]
        self.assertEqual((record["sofa_latest"], record["beyond_sofa"]), ("", False))
        self.publish_light(failures)
        self.assertNotIn("SOFA", self.rows()[0]["detail"])

    def test_a_scan_that_did_not_run_says_so_and_examined_nothing(self) -> None:
        self.scan(LIST_HEADER + MACOS_UPDATE)
        _, failures = self.scan("", 124)
        self.assertEqual([entry["reason"] for entry in failures], ["softwareupdate_unavailable"])
        document = self.published()
        self.assertEqual((document["scanned"], document["updates"]), (False, []))
        self.assertIn("timed out", document["error"])
        self.publish_light(failures)
        self.assertEqual(self.rows(), [])
        self.assertNotIn("apple-updates", resolutions.checked_categories({}, self.status_path))

    def test_an_updates_list_with_a_member_that_is_not_an_object_is_unchecked(self) -> None:
        self.scan(LIST_HEADER + "No new software available.\n")
        path = os.path.join(self.support, checks_apple.OFFERED_UPDATES_NAME)
        document = self.published()
        document["updates"] = [None]
        artifacts.publish(path, checks_apple.OFFERED_UPDATES_SCHEMA, document)
        self.assertNotIn("apple-updates", resolutions.checked_categories({}, self.status_path))
        _, _, why = resolutions.read_offered_updates(self.status_path)
        self.assertIn("not an object", why)

    def test_checked_only_while_the_scan_is_on_and_last_ran(self) -> None:
        self.assertNotIn("apple-updates", resolutions.checked_categories({}, self.status_path))
        self.scan(LIST_HEADER + "No new software available.\n")
        self.assertIn("apple-updates", resolutions.checked_categories({}, self.status_path))
        switched_off = {"apple": {"scan_softwareupdate": False}}
        self.assertNotIn(
            "apple-updates", resolutions.checked_categories(switched_off, self.status_path)
        )

    def test_a_non_recommended_line_is_its_own_record_and_lends_nothing(self) -> None:
        output = (
            LIST_HEADER + "* Label: Bare-1.0\n"
            "- Label: Optional-2.0\n\tTitle: Optional, Version: 2.0, Action: restart, \n"
        )
        updates = checks_apple.parse_offered_updates(output)
        self.assertEqual(
            [
                (entry["label"], entry["listed_as"], entry["title"], entry["action"])
                for entry in updates
            ],
            [
                ("Bare-1.0", "recommended", "", ""),
                ("Optional-2.0", "not recommended", "Optional", "restart"),
            ],
        )

    def test_output_holding_only_non_recommended_lines_is_offered_and_blocks(self) -> None:
        details, failures = self.scan(LIST_HEADER + OPTIONAL_UPDATE)
        self.assertEqual(
            failures,
            [
                dtcommon.failure(
                    "apple_updates_offered",
                    "1 Apple update offered, 1 not recommended",
                    "apple-updates",
                    1,
                )
            ],
        )
        self.assertEqual(details[0], "softwareupdate offers (not recommended): macOS 26.7.2-25H40")
        document = self.published()
        self.assertTrue(document["scanned"])
        self.assertEqual(
            [(entry["listed_as"], entry["title"]) for entry in document["updates"]],
            [("not recommended", "macOS Tahoe 26.7.2")],
        )
        lights = self.publish_light(failures)
        row = self.rows()[0]
        self.assertEqual((row["blocks_light"], row["count"]), (True, 1))
        self.assertEqual(
            row["items"][0]["name"],
            "macOS Tahoe 26.7.2, not recommended by Apple, restarts the Mac",
        )
        self.assertIn(
            "Apple lists macOS Tahoe 26.7.2 as not recommended, and gives no reason; light 1 "
            "fails for it too, because each installs from Software Update the same way.",
            row["detail"],
        )
        self.assertIn("25H40", row["command_note"])
        self.assertEqual(test_light_promise.disagreements(lights, self.rows()), [])

    def test_recommended_and_not_recommended_are_counted_together(self) -> None:
        _, failures = self.scan(LIST_HEADER + MACOS_UPDATE + OPTIONAL_UPDATE)
        self.assertEqual(
            [(entry["text"], entry["count"]) for entry in failures],
            [("2 Apple updates offered, 1 not recommended", 2)],
        )
        self.publish_light(failures)
        self.assertEqual(self.rows()[0]["count"], 2)

    def write_preferences(self, scanned: datetime.datetime, entries: List[Any]) -> None:
        """The plist as softwareupdated leaves it: scan dates naive in UTC, as plistlib reads."""
        with open(self.preferences, "wb") as handle:
            plistlib.dump(
                {
                    "LastSuccessfulDate": scanned.replace(tzinfo=None),
                    "LastFullSuccessfulDate": scanned.replace(tzinfo=None),
                    "RecommendedUpdates": entries,
                },
                handle,
            )

    def test_the_preferences_name_the_update_where_the_prose_is_unread(self) -> None:
        # An attribute line in a shape the text parser does not know, beside a plist written by
        # this scan: the record takes its title and version from the plist.
        unknown = "* Label: macOS 27.2-26B123\n\tmacOS 27.2 | 27.2 | 7071928KiB | restart\n"
        after = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=1)
        self.write_preferences(after, [MACOS_RECOMMENDED, {"Display Name": "Safari"}])
        details, _ = self.scan(LIST_HEADER + unknown)
        document = self.published()
        record = document["updates"][0]
        self.assertEqual(
            (record["title"], record["version"], record["product_key"], record["attributes_from"]),
            ("macOS 27.2", "27.2", "MSU_UPDATE_26B123_patch_27.2_minor", "preferences"),
        )
        self.assertEqual(record["unparsed"], ["macOS 27.2 | 27.2 | 7071928KiB | restart"])
        self.assertEqual(document["preferences_not_used"], "")
        # A recommendation no listed label names is reported, not dropped.
        self.assertEqual(document["preferences_unmatched"], ["Safari"])
        self.assertIn(
            "softwareupdate preferences recommend, unmatched to any listed label: Safari", details
        )

    def test_preferences_from_an_earlier_scan_are_not_this_scans_answer(self) -> None:
        before = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)
        self.write_preferences(before, [{**MACOS_RECOMMENDED, "Display Version": "27.9"}])
        self.scan(LIST_HEADER + MACOS_UPDATE)
        document = self.published()
        record = document["updates"][0]
        self.assertEqual((record["version"], record["attributes_from"]), ("27.2", "text"))
        self.assertIn("is older than this one", document["preferences_not_used"])

    def test_a_label_two_entries_could_name_keeps_the_text(self) -> None:
        after = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=1)
        self.write_preferences(
            after, [MACOS_RECOMMENDED, {**MACOS_RECOMMENDED, "Display Version": "27.9"}]
        )
        self.scan(LIST_HEADER + MACOS_UPDATE)
        self.assertEqual(self.published()["updates"][0]["attributes_from"], "text")

    def test_an_unknown_attribute_shape_says_what_was_not_parsed(self) -> None:
        # The pre-macOS 11 shape, and one nobody has seen: neither invents a title or version.
        for attribute in ("Safari (12.1.1), 67140K [recommended]", "title=Safari;version=27.1"):
            with self.subTest(attribute=attribute):
                _, failures = self.scan(LIST_HEADER + "* Label: Safari-27.1\n\t" + attribute + "\n")
                record = self.published()["updates"][0]
                self.assertEqual(
                    (record["title"], record["version"], record["attributes_from"]), ("", "", "")
                )
                self.assertEqual(record["unparsed"], [attribute])
                self.publish_light(failures)
                row = self.rows()[0]
                self.assertTrue(row["blocks_light"])
                self.assertEqual(row["title"], "Safari-27.1 is offered by Software Update")
                self.assertIn(
                    "softwareupdate described Safari-27.1 in a shape this check does not read "
                    "({}), so its title and version are not known here.".format(attribute),
                    row["detail"],
                )

    def test_the_macos_11_shape_is_read_from_the_text(self) -> None:
        self.scan(LIST_HEADER + MACOS_UPDATE)
        record = self.published()["updates"][0]
        self.assertEqual(
            (record["title"], record["version"], record["action"], record["recommended"]),
            ("macOS 27.2", "27.2", "restart", "YES"),
        )
        self.assertEqual((record["attributes_from"], record["unparsed"]), ("text", []))

    def test_a_title_holding_a_comma_is_kept_whole(self) -> None:
        output = "* Label: Tools-1\n\tTitle: Command Line Tools, beta 2, Version: 27.1, \n"
        updates = checks_apple.parse_offered_updates(output)
        self.assertEqual(
            (updates[0]["title"], updates[0]["version"]), ("Command Line Tools, beta 2", "27.1")
        )

    def test_the_command_line_tools_being_installed_fail_nothing(self) -> None:
        # The VM of 2026-12-27: Setup's first step was installing them when the light scanned.
        with open(self.clt_marker, "w"):
            pass
        details, failures = self.scan(LIST_HEADER + CLT_UPDATE)
        self.assertEqual(failures, [])
        self.assertEqual(
            details[0],
            "softwareupdate offers: Command Line Tools for Xcode 27.3-27.3, not counted: "
            "the Command Line Tools are being installed",
        )
        self.assertEqual(
            self.published()["updates"][0]["installing"],
            "the Command Line Tools are being installed",
        )
        self.publish_light(failures)
        self.assertEqual(self.rows(), [], "a passing light owns no row")

    def test_an_offer_of_the_installed_version_is_the_install_that_just_landed(self) -> None:
        self.install_clt("27.3.0.0.1796019205")
        details, failures = self.scan(LIST_HEADER + CLT_UPDATE)
        self.assertEqual(failures, [])
        self.assertTrue(
            details[0].endswith("the Command Line Tools 27.3.0.0.1796019205 are installed")
        )

    def test_with_no_tools_installed_the_offer_installs_them(self) -> None:
        _, failures = self.scan(LIST_HEADER + CLT_UPDATE)
        self.assertEqual(failures, [])

    def test_a_newer_command_line_tools_update_still_fails_the_light(self) -> None:
        # Decision 54 unchanged: installed tools older than the offer are an update to install.
        self.install_clt("27.2.0.0.1")
        _, failures = self.scan(LIST_HEADER + CLT_UPDATE + SAFARI_UPDATE)
        self.assertEqual(failures[0]["count"], 2)

    def test_the_row_leaves_out_an_install_in_progress_beside_a_real_update(self) -> None:
        with open(self.clt_marker, "w"):
            pass
        _, failures = self.scan(LIST_HEADER + CLT_UPDATE + SAFARI_UPDATE)
        self.assertEqual(failures[0]["count"], 1)
        self.publish_light(failures)
        rows = self.rows()
        self.assertEqual(
            [entry["path"] for entry in rows[0]["items"]], ["Safari27.1GoldenGateAuto-27.1"]
        )

    def test_a_recheck_cannot_answer_and_says_the_light_must_run(self) -> None:
        self.assertEqual(
            resolutions.RECHECK_KINDS["apple-updates"], resolutions.RECHECK_NEEDS_LIGHT
        )
        rows, note, verified = resolutions.recheck_category("apple-updates", {}, self.status_path)
        self.assertEqual((rows, verified), ([], False))
        self.assertIn("needs a full light run", note)


class ARecheckBesideAnOfferedUpdateLeavesItsReasonOpen(unittest.TestCase):
    """The false green this category could cause if its rows ever went missing.

    `dependencies` is filed under light 1, so re-checking it reconciles light 1, and the report
    lists `apple-updates` as examined. A reason is closed when its category has no blocking
    row, so the offered update's row is all that keeps light 1 failing for it.
    """

    def test_a_dependency_recheck_leaves_the_offered_update_failing_light_1(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        scene = recheck_scenes.Scene(temporary.name)
        with scene.isolated():
            fake, _ = scripted_run([(0, LIST_HEADER + MACOS_UPDATE, "")])
            with unittest.mock.patch.object(checks_apple.dtcommon, "run", fake):
                _, failures = checks_apple.check_softwareupdate(NO_RETRY, scene.support, "27.0.1")
            scene.fail("apple", *[dict(entry) for entry in failures])
            scene.publish_light_view()
            self.assertEqual(len(scene.rows("apple-updates")), 1)
            answered = {}
            for category in ("apple-updates", "dependencies"):
                with self.subTest(category=category):
                    code, outcome, output = scene.recheck(category)
                    answered[category] = (code, outcome["outcome"])
                    apple = scene.light("apple")
                    self.assertFalse(apple["passed"], output)
                    self.assertEqual(
                        [reason["reason"] for reason in apple["failures"]],
                        ["apple_updates_offered"],
                        output,
                    )
                    self.assertEqual(len(scene.rows("apple-updates")), 1, output)
            # Read from what each pass recorded, not the loop's last names, which mypy's
            # possibly-undefined check rightly cannot prove were bound.
            self.assertEqual(answered["dependencies"], (0, resolutions.RECHECK_CLEARED))


if __name__ == "__main__":
    unittest.main()
