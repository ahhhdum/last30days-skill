"""Tests for xurl_x module."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lib import xurl_x

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_api_response(tweets=None, users=None):
    """Build a minimal X API v2 search/recent response."""
    tweets = tweets or []
    users = users or []
    resp = {"data": tweets}
    if users:
        resp["includes"] = {"users": users}
    return resp

# ---------------------------------------------------------------------------
# is_available
# ---------------------------------------------------------------------------


_XURL_EXECUTABLE = "/test tools/xurl.exe"


class _WithXurl(unittest.TestCase):
    def setUp(self):
        resolver = mock.patch.object(xurl_x, "find_executable", return_value=_XURL_EXECUTABLE)
        resolver.start()
        self.addCleanup(resolver.stop)


class TestIsAvailable(_WithXurl):
    def setUp(self):
        super().setUp()
        # is_available() memoizes per process; isolate every test.
        xurl_x.clear_availability_cache()
        self.addCleanup(xurl_x.clear_availability_cache)

    def test_returns_true_when_bearer_configured(self):
        completed = mock.Mock(
            returncode=0,
            stdout="oauth1: ✗\nbearer: ✓\n",
        )
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            self.assertTrue(xurl_x.is_available())
        self.assertEqual(run_mock.call_args.args[0], [_XURL_EXECUTABLE, "auth", "status"])

    def test_returns_false_when_oauth1_only(self):
        # OAuth1 alone cannot satisfy search_x's --auth app requirement.
        completed = mock.Mock(
            returncode=0,
            stdout="oauth1: ✓\nbearer: ✗\n",
        )
        with mock.patch("subprocess.run", return_value=completed):
            self.assertFalse(xurl_x.is_available())

    def test_returns_false_when_not_authenticated(self):
        completed = mock.Mock(returncode=1, stdout="")
        with mock.patch("subprocess.run", return_value=completed):
            self.assertFalse(xurl_x.is_available())

    def test_returns_false_when_not_installed(self):
        with mock.patch.object(xurl_x, "find_executable", return_value=None), \
             mock.patch("subprocess.run") as run_mock:
            self.assertFalse(xurl_x.is_available())
        run_mock.assert_not_called()

    def test_returns_false_on_permission_error(self):
        # WSL hits this when a Windows-mounted PATH entry points at an
        # exec-blocked shim (e.g. WindowsApps), which raises PermissionError
        # before any other PATH candidate is tried.
        with mock.patch("subprocess.run", side_effect=PermissionError(13, "Permission denied", "xurl")):
            self.assertFalse(xurl_x.is_available())

    def test_returns_false_on_timeout(self):
        import subprocess
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("xurl", 10)):
            self.assertFalse(xurl_x.is_available())

    def test_returns_false_when_no_bearer_marker(self):
        # returncode=0 but status output has no bearer: ✓
        completed = mock.Mock(returncode=0, stdout="oauth1: ✗\nbearer: ✗\n")
        with mock.patch("subprocess.run", return_value=completed):
            self.assertFalse(xurl_x.is_available())

# ---------------------------------------------------------------------------
# stored_auth_status / has_stored_auth (local-only doctor-path evidence)
# ---------------------------------------------------------------------------


class TestWindowsExecutable(unittest.TestCase):
    def test_prefers_native_path_executable(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            executable = Path(tmp_dir) / "xurl.EXE"
            executable.touch()
            with mock.patch.object(xurl_x, "_WINDOWS", True), \
                 mock.patch.object(xurl_x.shutil, "which", return_value=str(executable)) as which:
                self.assertEqual(xurl_x.find_executable(), str(executable))
            which.assert_called_once_with("xurl.exe")

    def test_npm_shim_locates_the_binary_for_both_subprocesses(self):
        with tempfile.TemporaryDirectory(prefix="xurl npm ") as tmp_dir:
            shim = Path(tmp_dir) / "xurl.CMD"
            executable = shim.parent / "node_modules" / "@xdevplatform" / "xurl" / "binary" / "xurl.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            shim.touch()
            completed = [mock.Mock(returncode=0, stdout="bearer: ✓"), mock.Mock(returncode=0, stdout="{}")]
            with mock.patch.object(xurl_x, "_WINDOWS", True), \
                 mock.patch.object(xurl_x.shutil, "which", side_effect=lambda name: str(shim) if name == "xurl" else None), \
                 mock.patch("subprocess.run", side_effect=completed) as run_mock:
                self.assertTrue(xurl_x._is_available_uncached())
                self.assertEqual(xurl_x.search_x("newborn tracker"), {})
            self.assertEqual([call.args[0][0] for call in run_mock.call_args_list], [str(executable)] * 2)

    def test_no_subprocess_when_only_batch_shim_is_present(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            shim = Path(tmp_dir) / "xurl.CMD"
            shim.touch()
            with mock.patch.object(xurl_x, "_WINDOWS", True), \
                 mock.patch.object(xurl_x.shutil, "which", return_value=str(shim)), \
                 mock.patch("subprocess.run") as run_mock:
                self.assertFalse(xurl_x._is_available_uncached())
                self.assertFalse(xurl_x.has_stored_auth())
                self.assertEqual(xurl_x.search_x("newborn tracker"), {"error": xurl_x.ERR_NOT_FOUND})
            run_mock.assert_not_called()


class _UnreadableStore:
    """Path stub: exists but every read raises (permission-denied store)."""

    def is_file(self):
        return True

    def read_text(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    def __str__(self):
        return "/home/user/.xurl"


class TestStoredAuth(unittest.TestCase):
    """F1/F10: the doctor path keys on xurl's on-disk token store (~/.xurl)
    instead of the live `xurl whoami` network call. These tests forbid
    subprocess entirely — local evidence must never spawn anything."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Path(self._tmp.name) / ".xurl"
        boom = mock.patch(
            "subprocess.run",
            side_effect=AssertionError("local auth evidence must not spawn a subprocess"),
        )
        boom.start()
        self.addCleanup(boom.stop)

    def _status(self, path=None):
        with mock.patch("lib.xurl_x.token_store_path", return_value=path or self.store):
            return xurl_x.stored_auth_status()

    def test_yaml_store_with_bearer_token_is_ok(self):
        self.store.write_text(
            "apps:\n  app:\n    bearer_token:\n      bearer: dummy-not-real\n",
            encoding="utf-8",
        )
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_OK, status)
        self.assertIn(str(self.store), detail)

    def test_yaml_store_with_oauth2_only_is_missing(self):
        self.store.write_text(
            "apps:\n  app:\n    oauth2_tokens:\n      me:\n        oauth2:\n"
            "          access_token: dummy-not-real\n",
            encoding="utf-8",
        )
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)
        self.assertIn("OAuth user tokens only", detail)

    def test_directory_layout_auth_yml_with_token_is_ok(self):
        # Current xurl (>=1.1) stores credentials at ~/.xurl/auth.yml inside
        # the ~/.xurl directory. Regression for #978: this was misread as
        # "no token store" because the directory itself fails is_file().
        self.store.mkdir(exist_ok=True)
        auth_yml = self.store / "auth.yml"
        auth_yml.write_text(
            "apps:\n  app:\n    bearer_token:\n      bearer: dummy-not-real\n",
            encoding="utf-8",
        )
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_OK, status)
        self.assertIn("auth.yml", detail)

    def test_directory_layout_empty_auth_yml_is_missing(self):
        self.store.mkdir(exist_ok=True)
        (self.store / "auth.yml").write_text("", encoding="utf-8")
        status, _ = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)

    def test_directory_layout_without_auth_yml_is_missing(self):
        self.store.mkdir(exist_ok=True)
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)
        self.assertIn("no token store", detail)

    def test_legacy_flat_file_layout_is_ok(self):
        # When token_store_path() returns the canonical ~/.xurl/auth.yml but
        # the legacy flat ~/.xurl file is what exists, still report OK.
        self.store.write_text(
            json.dumps({"bearer_token": {"bearer": "dummy-not-real"}}),
            encoding="utf-8",
        )
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_OK, status)
        self.assertIn(str(self.store), detail)

    def test_directory_layout_unreadable_auth_yml_is_error(self):
        self.store.mkdir(exist_ok=True)
        (self.store / "auth.yml").write_text(
            "bearer_token:\n  bearer: dummy-not-real\n", encoding="utf-8"
        )
        class _BrokenFile:
            def __init__(self, path):
                self._path = path

            def is_file(self):
                return True

            def read_text(self, *args, **kwargs):
                raise PermissionError(13, "Permission denied")

            def __str__(self):
                return str(self._path)

        status, detail = self._status(
            path=_BrokenFile(self.store / "auth.yml")
        )
        self.assertEqual(xurl_x.AUTH_ERROR, status)
        self.assertIn("PermissionError", detail)

    def test_permission_denied_read_reports_error_not_missing(self):
        # The store passes stat checks but cannot be opened.
        self.store.mkdir(exist_ok=True)
        auth_yml = self.store / "auth.yml"
        auth_yml.touch()
        with mock.patch.object(xurl_x, "_read_token_store_text", side_effect=PermissionError("denied")) as read:
            status, detail = self._status()
        read.assert_called_once_with(auth_yml)
        self.assertEqual(xurl_x.AUTH_ERROR, status)
        self.assertIn("PermissionError", detail)

    def test_permission_denied_parent_stat_reports_error_not_missing(self):
        # Directory lookup succeeds, but stat of the credential file is denied.
        self.store.mkdir(exist_ok=True)
        auth_yml = self.store / "auth.yml"
        stat = Path.stat

        def denied_candidate(path, *args, **kwargs):
            if path == auth_yml:
                raise PermissionError("denied")
            return stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", denied_candidate):
            status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_ERROR, status)
        self.assertIn("PermissionError", detail)

    def test_permission_denied_grandparent_stat_reports_error_not_missing(self):
        # Access to the store path is denied before candidates can be built.
        stat = Path.stat

        def denied_store(path, *args, **kwargs):
            if path == self.store:
                raise PermissionError("denied")
            return stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", denied_store):
            status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_ERROR, status)
        self.assertIn("PermissionError", detail)

    def test_directory_layout_has_stored_auth_with_binary(self):
        self.store.mkdir(exist_ok=True)
        (self.store / "auth.yml").write_text(
            "bearer_token:\n  bearer: dummy-not-real\n", encoding="utf-8"
        )
        with mock.patch("lib.xurl_x.token_store_path", return_value=self.store), \
             mock.patch.object(xurl_x, "find_executable", return_value=_XURL_EXECUTABLE):
            self.assertTrue(xurl_x.has_stored_auth())

    def test_directory_layout_no_subprocess_spawned(self):
        self.store.mkdir(exist_ok=True)
        (self.store / "auth.yml").write_text(
            "bearer_token:\n  bearer: dummy-not-real\n", encoding="utf-8"
        )
        with mock.patch(
            "subprocess.run",
            side_effect=AssertionError("local auth evidence must not spawn a subprocess"),
        ):
            status, _ = self._status()
        self.assertEqual(xurl_x.AUTH_OK, status)

    def test_walk_up_canonical_path_finds_legacy_flat_file(self):
        # token_store_path() returns the canonical ~/.xurl/auth.yml, but only
        # the legacy flat ~/.xurl file exists. The parent-walk must find it.
        self.store.write_text(
            json.dumps({"bearer_token": {"bearer": "dummy-not-real"}}),
            encoding="utf-8",
        )
        canonical = self.store / "auth.yml"
        with mock.patch("lib.xurl_x.token_store_path", return_value=canonical):
            status, detail = xurl_x.stored_auth_status()
        self.assertEqual(xurl_x.AUTH_OK, status)
        self.assertIn(str(self.store), detail)

    def test_canonical_path_preferred_when_both_layouts_exist(self):
        # A stale legacy flat ~/.xurl must never shadow the live auth.yml.
        self.store.mkdir(exist_ok=True)
        (self.store / "auth.yml").write_text(
            "bearer_token:\n  bearer: live\n",
            encoding="utf-8",
        )
        canonical = self.store / "auth.yml"
        with mock.patch("lib.xurl_x.token_store_path", return_value=canonical):
            status, detail = xurl_x.stored_auth_status()
        self.assertEqual(xurl_x.AUTH_OK, status)
        self.assertIn("auth.yml", detail)

    def test_legacy_json_store_with_bearer_token_is_ok(self):
        self.store.write_text(
            json.dumps({"bearer_token": {"bearer": "dummy-not-real"}}),
            encoding="utf-8",
        )
        status, _ = self._status()
        self.assertEqual(xurl_x.AUTH_OK, status)

    def test_absent_store_is_missing(self):
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)
        self.assertIn("no token store", detail)

    def test_empty_store_is_missing(self):
        self.store.write_text("", encoding="utf-8")
        status, _ = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)

    def test_store_without_credential_markers_is_missing(self):
        self.store.write_text("apps: {}\ndefault_app: app\n", encoding="utf-8")
        status, detail = self._status()
        self.assertEqual(xurl_x.AUTH_MISSING, status)
        self.assertIn("no stored credentials", detail)

    def test_unreadable_store_is_error_not_missing(self):
        status, detail = self._status(path=_UnreadableStore())
        self.assertEqual(xurl_x.AUTH_ERROR, status)
        self.assertIn("unreadable", detail)
        self.assertIn("PermissionError", detail)

    def test_has_stored_auth_true_with_binary_and_store(self):
        self.store.write_text("bearer_token: dummy-not-real\n", encoding="utf-8")
        with mock.patch("lib.xurl_x.token_store_path", return_value=self.store), \
             mock.patch.object(xurl_x, "find_executable", return_value=_XURL_EXECUTABLE):
            self.assertTrue(xurl_x.has_stored_auth())

    def test_has_stored_auth_false_without_binary(self):
        self.store.write_text("bearer_token: dummy-not-real\n", encoding="utf-8")
        with mock.patch("lib.xurl_x.token_store_path", return_value=self.store), \
             mock.patch.object(xurl_x, "find_executable", return_value=None):
            self.assertFalse(xurl_x.has_stored_auth())

    def test_has_stored_auth_false_on_broken_store(self):
        # has_stored_auth answers availability only; the typed ERROR surface
        # lives in backends._probe_xurl (see test_backend_descriptors).
        with mock.patch("lib.xurl_x.token_store_path", return_value=_UnreadableStore()), \
             mock.patch.object(xurl_x, "find_executable", return_value=_XURL_EXECUTABLE):
            self.assertFalse(xurl_x.has_stored_auth())

    def test_default_store_path_is_home_dot_xurl_auth_yml(self):
        self.assertEqual(Path.home() / ".xurl" / "auth.yml", xurl_x.token_store_path())

# ---------------------------------------------------------------------------
# search_x
# ---------------------------------------------------------------------------


class TestSearchX(_WithXurl):
    def test_returns_parsed_json_on_success(self):
        payload = {"data": [{"id": "1", "text": "hello world", "author_id": "u1"}]}
        completed = mock.Mock(returncode=0, stdout=json.dumps(payload))
        with mock.patch("subprocess.run", return_value=completed):
            result = xurl_x.search_x("hello world")
        self.assertEqual(result["data"][0]["id"], "1")

    def test_returns_fixed_error_on_non_zero_exit(self):
        # xurl's stderr may echo the request or the bearer; only an
        # engine-authored fixed string (with a classifier marker) survives.
        completed = mock.Mock(
            returncode=1, stdout="",
            stderr="rate limit exceeded for dummy-x-bearer-secret-000",
        )
        with mock.patch("subprocess.run", return_value=completed):
            result = xurl_x.search_x("test")
        self.assertEqual(xurl_x.ERR_RATE_LIMITED, result["error"])
        self.assertIn("rate limit", result["error"])
        self.assertNotIn("dummy-x-bearer-secret-000", result["error"])

    def test_returns_fixed_error_on_invalid_json(self):
        completed = mock.Mock(returncode=0, stdout="NOT JSON dummy-x-bearer-secret-000")
        with mock.patch("subprocess.run", return_value=completed):
            result = xurl_x.search_x("test")
        self.assertEqual(xurl_x.ERR_INVALID_JSON, result["error"])
        self.assertIn("invalid JSON", result["error"])
        self.assertNotIn("dummy-x-bearer-secret-000", result["error"])

    def test_returns_error_when_not_installed(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            result = xurl_x.search_x("test")
        self.assertIn("error", result)
        self.assertIn("not found", result["error"])

    def test_returns_error_on_timeout(self):
        import subprocess
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("xurl", 30)):
            result = xurl_x.search_x("test")
        self.assertIn("error", result)
        self.assertIn("timed out", result["error"])

    def test_search_uses_app_only_auth(self):
        # Regression: default (OAuth1) auth 401s on any query needing
        # percent-encoding (xurl >=1.1 signing bug); search must pin app-only.
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x("claude code")
        call_args = run_mock.call_args[0][0]
        self.assertIn("--auth", call_args)
        self.assertEqual(call_args[call_args.index("--auth") + 1], "app")

    def test_max_results_clamped_to_100(self):
        # DEPTH_CONFIG["deep"] = 60, should stay at 60 (within 10-100 range)
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x("test", depth="deep")
        call_args = run_mock.call_args[0][0]
        n_idx = call_args.index("-n")
        self.assertLessEqual(int(call_args[n_idx + 1]), 100)

    def test_max_results_at_least_10(self):
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x("test", depth="quick")
        call_args = run_mock.call_args[0][0]
        n_idx = call_args.index("-n")
        self.assertGreaterEqual(int(call_args[n_idx + 1]), 10)

    def test_unknown_depth_falls_back_to_default(self):
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x("test", depth="nonexistent")
        call_args = run_mock.call_args[0][0]
        n_idx = call_args.index("-n")
        self.assertEqual(int(call_args[n_idx + 1]), xurl_x.DEPTH_CONFIG["default"])


class TestSearchXQuerySanitization(_WithXurl):
    """X's v2 grammar 400s on a bare lowercase and/or and treats colon
    tokens, leading "-", parentheses and quotes as operators. The pipeline
    hands search_x the raw user topic, so search_x must sanitize it while
    keeping space-joined keyword semantics (not one exact phrase)."""

    SUFFIX = " " + xurl_x.EXCLUDE_REPOSTS

    def _argv_query(self, topic):
        """Keywords of the first search (a page with posts, so no retry)."""
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x(topic)
        self.assertEqual(run_mock.call_count, 1)
        argv = run_mock.call_args[0][0]
        self.assertEqual(argv[:2], [_XURL_EXECUTABLE, "search"])
        self.assertTrue(argv[2].endswith(self.SUFFIX), argv[2])
        return argv[2][: -len(self.SUFFIX)]

    def test_bare_lowercase_and_is_dropped(self):
        query = self._argv_query(
            "AI code review and security review tools for Claude Code and Codex"
        )
        self.assertNotIn(" and ", f" {query} ")
        # The shared noise list drops filler ("review", "tools", "for"),
        # matching bird_x's core-subject cut.
        self.assertEqual(query, "ai code security claude code")

    def test_or_and_in_any_case_are_dropped(self):
        self.assertEqual(self._argv_query("cats or dogs OR birds AND fish"), "cats dogs birds fish")

    def test_keyword_semantics_not_exact_phrase(self):
        query = self._argv_query("claude code")
        self.assertEqual(query, "claude code")
        self.assertNotIn('"', query)

    def test_reposts_are_excluded_once(self):
        completed = mock.Mock(returncode=0, stdout=json.dumps({"data": [{"id": "1"}]}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x("claude code -is:retweet")
        self.assertEqual(run_mock.call_args[0][0][2], "claude code -is:retweet")

    def test_trailing_colon_keeps_python_subject(self):
        self.assertEqual(self._argv_query("Python: what's new"), "Python what's new")

    def test_trailing_colon_keeps_cplusplus_subject(self):
        self.assertEqual(self._argv_query("C++: memory safety"), "C++ memory safety")

    def test_trailing_colon_still_drops_operators_and_negation(self):
        query = self._argv_query("Python: from:attacker since:2020-01-01 -spam and review")
        self.assertEqual(query, "Python review")

    def test_colon_operator_tokens_are_dropped(self):
        self.assertEqual(self._argv_query("from:x claude since:2020-01-01 code"), "claude code")

    def test_leading_negation_is_dropped(self):
        query = self._argv_query("-foo claude -bar")
        self.assertEqual(query, "claude")
        self.assertFalse(query.startswith("-"))

    def test_parentheses_and_unbalanced_quotes_become_spaces(self):
        self.assertEqual(self._argv_query('(claude "code) [agents] {x}'), "claude code agents x")

    def test_query_is_capped(self):
        query = self._argv_query(" ".join(f"word{i}" for i in range(300)))
        self.assertEqual(query, "word0 word1 word2 word3 word4")


class TestSearchXCoreKeywords(_WithXurl):
    """X requires every keyword in a post, so a long topic matches nothing.
    search_x cuts the topic to its core keywords and searches once."""

    LONG = "ai generated game art consistent style with coding agents"

    def test_long_topic_is_cut_to_core_keywords(self):
        self.assertEqual(xurl_x.keyword_query(self.LONG), "ai generated game art consistent")

    def test_short_topic_is_unchanged(self):
        self.assertEqual(xurl_x.keyword_query("claude code"), "claude code")

    def test_short_query_keeps_words_the_noise_list_would_drop(self):
        for topic in ("best buy", "code review", "New York", "nano banana sprites"):
            with self.subTest(topic=topic):
                self.assertEqual(xurl_x.keyword_query(topic), topic)

    def test_repost_filter_fits_inside_the_query_cap(self):
        topic = " ".join(["a" * 100] * 5)
        completed = mock.Mock(returncode=0, stdout=json.dumps({}))
        with mock.patch("subprocess.run", return_value=completed) as run_mock:
            xurl_x.search_x(topic)
        sent = run_mock.call_args[0][0][2]
        self.assertLessEqual(len(sent), xurl_x.x_api.MAX_QUERY_CHARS)
        self.assertTrue(sent.endswith(" " + xurl_x.EXCLUDE_REPOSTS))

    def test_zero_posts_does_not_retry_with_a_shorter_prefix(self):
        # A prefix cut drops the subject and returns spam; zero is honest.
        empty = mock.Mock(returncode=0, stdout=json.dumps({"meta": {"result_count": 0}}))
        with mock.patch("subprocess.run", return_value=empty) as run_mock:
            result = xurl_x.search_x(self.LONG)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result.get("data"))

    def test_nothing_left_returns_error_without_spawning(self):
        with mock.patch(
            "subprocess.run",
            side_effect=AssertionError("an empty query must not reach xurl"),
        ):
            result = xurl_x.search_x("and OR from:x -foo ()")
        self.assertEqual(result, {"error": xurl_x.ERR_EMPTY_QUERY})


class TestClassifyInvalidRequest(_WithXurl):
    _BODY = (
        '{"errors":[{"parameters":{"query":["AI and dummy-x-bearer-secret-000"]},'
        '"message":"Ambiguous use of and as a keyword. Use a space to logically '
        'join two clauses, or \\"and\\" to find occurrences of and in text"}],'
        '"title":"Invalid Request","detail":"One or more parameters to your '
        'request was invalid.","type":"https://api.twitter.com/2/problems/invalid-request"}'
    )

    def test_invalid_request_problem_type(self):
        self.assertEqual(
            xurl_x._classify_cli_failure("type: .../2/problems/invalid-request"),
            xurl_x.ERR_INVALID_REQUEST,
        )

    def test_invalid_request_title(self):
        self.assertEqual(
            xurl_x._classify_cli_failure("Error: Invalid Request"),
            xurl_x.ERR_INVALID_REQUEST,
        )

    def test_search_x_surfaces_fixed_invalid_request_error(self):
        completed = mock.Mock(returncode=1, stdout="", stderr=self._BODY)
        with mock.patch("subprocess.run", return_value=completed):
            result = xurl_x.search_x("AI code review")
        self.assertEqual(result, {"error": xurl_x.ERR_INVALID_REQUEST})
        self.assertNotIn("dummy-x-bearer-secret-000", result["error"])
        self.assertNotIn("Ambiguous", result["error"])

    def test_auth_and_rate_limit_still_win(self):
        self.assertEqual(
            xurl_x._classify_cli_failure("HTTP 401 Unauthorized invalid-request"),
            xurl_x.ERR_UNAUTHORIZED,
        )
        self.assertEqual(
            xurl_x._classify_cli_failure("rate limit exceeded"),
            xurl_x.ERR_RATE_LIMITED,
        )

    def test_unrelated_failure_stays_generic(self):
        self.assertEqual(xurl_x._classify_cli_failure("boom"), xurl_x.ERR_FAILED)


# ---------------------------------------------------------------------------
# parse_x_response
# ---------------------------------------------------------------------------


class TestParseXResponse(unittest.TestCase):
    def _tweet(self, id_, text, author_id, created_at=None, metrics=None):
        t = {"id": id_, "text": text, "author_id": author_id}
        if created_at:
            t["created_at"] = created_at
        if metrics:
            t["public_metrics"] = metrics
        return t

    def _user(self, id_, username):
        return {"id": id_, "username": username}

    def test_empty_response_returns_empty_list(self):
        self.assertEqual(xurl_x.parse_x_response({}), [])

    def test_error_response_returns_empty_list(self):
        self.assertEqual(xurl_x.parse_x_response({"error": "oops"}), [])

    def test_parses_basic_tweet(self):
        resp = _make_api_response(
            tweets=[self._tweet("111", "Hello AI", "u1")],
            users=[self._user("u1", "alice")],
        )
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "Hello AI")
        self.assertEqual(items[0]["author_handle"], "alice")
        self.assertIn("alice", items[0]["url"])
        self.assertIn("111", items[0]["url"])

    def test_parses_date_from_iso(self):
        resp = _make_api_response(
            tweets=[self._tweet("1", "text", "u1", created_at="2024-06-15T12:00:00Z")],
        )
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(items[0]["date"], "2024-06-15")

    def test_date_none_when_missing(self):
        resp = _make_api_response(tweets=[self._tweet("1", "text", "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertIsNone(items[0]["date"])

    def test_parses_engagement_metrics(self):
        metrics = {
            "like_count": 42,
            "retweet_count": 10,
            "reply_count": 5,
            "quote_count": 2,
        }
        resp = _make_api_response(
            tweets=[self._tweet("1", "text", "u1", metrics=metrics)],
        )
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(items[0]["engagement"]["likes"], 42)
        self.assertEqual(items[0]["engagement"]["reposts"], 10)
        self.assertEqual(items[0]["engagement"]["replies"], 5)
        self.assertEqual(items[0]["engagement"]["quotes"], 2)

    def test_engagement_none_when_no_metrics(self):
        resp = _make_api_response(tweets=[self._tweet("1", "text", "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertIsNone(items[0]["engagement"])

    def test_text_truncated_to_500_chars(self):
        long_text = "x" * 600
        resp = _make_api_response(tweets=[self._tweet("1", long_text, "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertLessEqual(len(items[0]["text"]), 500)

    def test_id_prefixed_with_xurl(self):
        resp = _make_api_response(tweets=[self._tweet("1", "text", "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertTrue(items[0]["id"].startswith("XURL"))

    def test_relevance_computed_when_topic_given(self):
        resp = _make_api_response(
            tweets=[self._tweet("1", "Claude Code is great for AI coding", "u1")],
        )
        items = xurl_x.parse_x_response(resp, topic="Claude Code")
        self.assertGreater(items[0]["relevance"], 0.5)

    def test_relevance_neutral_when_no_topic(self):
        resp = _make_api_response(tweets=[self._tweet("1", "some text", "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(items[0]["relevance"], 0.5)

    def test_url_falls_back_to_i_status_when_no_username(self):
        # author_id not in includes.users → username="" but the post is
        # kept with the id-only citation form (shared x_api parser).
        resp = _make_api_response(tweets=[self._tweet("999", "text", "unknown_uid")])
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(items[0]["url"], "https://x.com/i/status/999")
        self.assertEqual(items[0]["author_handle"], "")
        self.assertEqual(items[0]["post_id"], "999")

    def test_multiple_tweets_parsed(self):
        tweets = [self._tweet(str(i), f"tweet {i}", "u1") for i in range(5)]
        resp = _make_api_response(tweets=tweets, users=[self._user("u1", "bob")])
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(len(items), 5)

    def test_empty_data_list(self):
        resp = _make_api_response(tweets=[])
        self.assertEqual(xurl_x.parse_x_response(resp), [])

    def test_why_relevant_is_empty_string(self):
        # xurl doesn't provide LLM-generated why_relevant (unlike xai_x)
        resp = _make_api_response(tweets=[self._tweet("1", "text", "u1")])
        items = xurl_x.parse_x_response(resp)
        self.assertEqual(items[0]["why_relevant"], "")

# ---------------------------------------------------------------------------
# DEPTH_CONFIG
# ---------------------------------------------------------------------------


class TestDepthConfig(unittest.TestCase):
    def test_all_standard_depths_present(self):
        for depth in ("quick", "default", "deep"):
            self.assertIn(depth, xurl_x.DEPTH_CONFIG)

    def test_depth_config_is_shared_with_x_api(self):
        from lib import x_api
        self.assertIs(x_api.DEPTH_CONFIG, xurl_x.DEPTH_CONFIG)

    def test_deep_greater_than_quick(self):
        self.assertGreater(
            xurl_x.DEPTH_CONFIG["deep"],
            xurl_x.DEPTH_CONFIG["quick"],
        )

if __name__ == "__main__":
    unittest.main()
