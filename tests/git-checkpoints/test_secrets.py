#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""`checkpoint.py secrets`: gitleaks command selection, caching and redacted output."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from support import REAL_GITLEAKS, STUB, Repo, cp, git, make_token  # first: adds the scripts directory

import checkpoint_common  # noqa: E402
import checkpoint_secrets  # noqa: E402


@unittest.skipUnless(os.name == "posix", "stub scanner is a POSIX script")
class Secrets(Repo):
    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp()
        self.stub = os.path.join(self.bin, "gitleaks")
        with open(self.stub, "w") as fh:
            fh.write("#!%s\n%s" % (sys.executable, STUB))
        os.chmod(self.stub, 0o755)
        self.log = os.path.join(self.bin, "calls.log")
        self.write("a.txt", "1\n")
        self.commit_all()
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")

    def tearDown(self):
        shutil.rmtree(self.bin, ignore_errors=True)
        super().tearDown()

    def env(self, mode="clean", version="8.30.1", legacy=False, binary=None):
        return {"GITLEAKS_BIN": binary or self.stub, "STUB_LOG": self.log, "STUB_MODE": mode,
                "STUB_VERSION": version, "STUB_LEGACY": "1" if legacy else "0"}

    def sc(self, *args, **kw):
        return cp(self.tmp, "secrets", *args, env=self.env(**kw))

    def scans(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            calls = [json.loads(line) for line in fh]
        return [c for c in calls if c and c[0] != "version" and c[-1] != "--help"]

    def stage(self, text="x = 1\n", name="n.py"):
        self.write(name, text)
        git(self.tmp, "add", name)

    # --- availability and scope ------------------------------------------------
    def test_missing_gitleaks_is_skipped_not_failed(self):
        self.stage()
        r = self.sc(binary="/nonexistent/gitleaks")
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped", r.stdout)
        self.assertEqual(self.sc("--require", binary="/nonexistent/gitleaks").returncode, 2)

    def test_too_old_is_unavailable(self):
        self.stage()
        r = self.sc(version="7.6.1")
        self.assertEqual(r.returncode, 0)
        self.assertIn("too old", r.stdout)
        self.assertEqual(self.scans(), [])

    def test_nothing_staged_does_not_run_the_scanner(self):
        r = self.sc()
        self.assertEqual(r.returncode, 0)
        self.assertIn("nothing staged", r.stdout)
        self.assertEqual(self.scans(), [])

    # --- command construction per gitleaks generation --------------------------
    def test_modern_staged_command(self):
        self.stage()
        self.assertEqual(self.sc().returncode, 0)
        args = self.scans()[0]
        self.assertEqual(args[:2], ["git", "--staged"])
        for needed in ("--redact", "--no-banner", "--no-color"):
            self.assertIn(needed, args)
        self.assertNotIn("--redact=100", args)  # bare --redact is 100% on every 8.x
        self.assertEqual(args[args.index("--exit-code") + 1], "99")
        self.assertEqual(args[-1], ".")
        self.assertNotIn("--log-opts", " ".join(args))

    def test_legacy_commands(self):
        self.stage()
        self.assertEqual(self.sc(version="8.18.4").returncode, 0)
        self.assertEqual(self.scans()[0][:2], ["protect", "--staged"])
        self.assertEqual(self.scans()[0][-2:], ["-s", "."])
        self.write("b.txt", "2\n")
        self.commit_all("chore: more")
        self.sc("--range", "HEAD~1..HEAD", version="8.18.4")
        self.assertEqual(self.scans()[-1][0], "detect")
        self.assertIn("--log-opts=-m --end-of-options HEAD~1..HEAD", self.scans()[-1])

    def test_8_19_uses_the_working_legacy_alias_for_staged_scans(self):
        self.stage()
        self.assertEqual(self.sc(version="8.19.1").returncode, 0)
        self.assertEqual(self.scans()[0][:2], ["protect", "--staged"])

    def test_old_gitleaks_gets_no_unsupported_flags(self):
        self.stage()
        self.assertEqual(self.sc(version="8.0.0").returncode, 0)
        args = self.scans()[0]
        for unsupported in ("--redact=100", "--no-color"):
            self.assertNotIn(unsupported, args)

    def test_unknown_version_falls_back_to_legacy_commands(self):
        self.stage()
        r = self.sc(version="dev-build", legacy=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual([c[0] for c in self.scans()], ["git", "protect"])

    def test_config_and_baseline_are_passed_through(self):
        self.stage()
        self.sc("--config", "my.toml", "--baseline", "base.json")
        args = self.scans()[0]
        cfg, base = args[args.index("-c") + 1], args[args.index("-b") + 1]
        self.assertTrue(os.path.isabs(cfg) and cfg.endswith("my.toml"), cfg)
        self.assertTrue(os.path.isabs(base) and base.endswith("base.json"), base)

    def test_relative_tool_and_config_paths_follow_the_callers_directory(self):
        self.stage()
        sub = os.path.join(self.tmp, "sub")
        os.makedirs(sub)
        cfg = os.path.join(self.tmp, "custom.toml")
        with open(cfg, "w") as fh:
            fh.write("")
        r = cp(sub, "secrets", "--gitleaks", os.path.relpath(self.stub, sub),
               "--config", "../custom.toml", env=self.env(binary=self.stub))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        args = self.scans()[0]
        self.assertEqual(args[args.index("-c") + 1], cfg)

    # --- results ----------------------------------------------------------------
    def test_leaks_are_reported_without_secret_values(self):
        self.stage()
        r = self.sc(mode="leaks")
        self.assertEqual(r.returncode, 1)
        self.assertIn("github-pat", r.stdout)
        self.assertIn("cfg.py:3", r.stdout)
        self.assertIn("fingerprint: cfg.py:github-pat:3", r.stdout)
        self.assertIn("rotate", r.stdout)
        self.assertNotIn("SENTINEL-SECRET-VALUE-123", r.stdout + r.stderr)   # defense in depth: even if gitleaks
        self.assertNotIn("token =", r.stdout)                                # emitted Secret/Match, we never copy them

    def test_tool_error_and_timeout_are_failures_not_clean(self):
        self.stage()
        r = self.sc(mode="error")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unable to load gitleaks config", r.stdout)
        r = self.sc("--timeout", "1", mode="sleep")
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not finish", r.stdout)

    def test_an_unreadable_report_still_fails_with_the_scanner_output(self):
        self.stage()
        r = self.sc(mode="badreport")
        self.assertEqual(r.returncode, 1)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("report unreadable", r.stdout)

    def test_many_findings_are_capped_in_the_output(self):
        self.stage()
        r = self.sc(mode="many")
        self.assertEqual(r.returncode, 1)
        self.assertIn("25 findings", r.stdout)
        self.assertIn("and 5 more", r.stdout)
        self.assertLess(len(r.stdout.splitlines()), 40)

    def test_range_mode_requires_a_range_at_the_api_level(self):
        with self.assertRaises(checkpoint_common.CheckpointError):
            checkpoint_secrets.run_secrets(self.tmp, "range", None, exe=self.stub)

    def test_empty_or_invalid_options_are_usage_errors(self):
        for args in (("--range", ""), ("--config", ""), ("--baseline", ""), ("--timeout", "0")):
            r = cp(self.tmp, "secrets", *args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("checkpoint:", r.stderr)

    def test_revision_option_injection_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "git-option-output")
            for value in ("--output=" + out, "-x", "HEAD~1..HEAD --output=" + out,
                          "HEAD~1..HEAD\n--output=" + out, "HEAD..HEAD"):
                r = self.sc("--range=" + value)
                if value == "HEAD..HEAD":
                    self.assertEqual(r.returncode, 0, value)
                    continue
                self.assertEqual(r.returncode, 2, (value, r.stdout + r.stderr))
                self.assertIn("invalid revision", r.stderr)
                self.assertFalse(os.path.exists(out), value)
        self.assertFalse(any("--output=" in " ".join(call) for call in self.scans()))

    def test_json_output(self):
        self.stage()
        out = self.sc("--json", mode="leaks").stdout
        data = json.loads(out)
        self.assertEqual(data["status"], "leaks")
        self.assertEqual(data["findings"][0]["rule"], "github-pat")
        self.assertNotIn("SENTINEL-SECRET-VALUE-123", out)
        self.assertEqual(sorted(data["findings"][0]), ["commit", "description", "file", "fingerprint", "line", "rule"])

    # --- efficiency: scope and caching -------------------------------------------
    def test_identical_content_is_scanned_once(self):
        self.stage()
        self.assertIn("no leaks", self.sc().stdout)
        r = self.sc()
        self.assertIn("cached", r.stdout)
        self.assertEqual(len(self.scans()), 1)
        self.stage("x = 2\n")                                # content changed -> scan again
        self.sc()
        self.assertEqual(len(self.scans()), 2)
        self.sc("--no-cache")
        self.assertEqual(len(self.scans()), 3)

    def test_leaks_are_never_cached(self):
        self.stage()
        self.sc(mode="leaks")
        self.sc(mode="leaks")
        self.assertEqual(len(self.scans()), 2)

    def test_staged_cache_is_invalidated_when_head_moves_with_the_same_index(self):
        self.write("b.txt", "2\n")
        self.commit_all("chore: b")
        self.stage()
        self.assertEqual(self.sc().returncode, 0)
        self.assertEqual(len(self.scans()), 1)
        git(self.tmp, "reset", "--soft", "HEAD~1")          # same index tree, different staged diff
        r = self.sc(mode="leaks")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(len(self.scans()), 2)

    def test_malformed_cache_and_report_entries_are_ignored(self):
        path = os.path.join(self.tmp, "secrets-cache.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"scalar": 1, "badts": {"ts": "x"}, "keep": {"ts": 2, "mode": "staged"}}')
        checkpoint_secrets._cache_store(path, "newkey", "staged")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIn("newkey", data)
        self.assertIn("keep", data)
        self.assertNotIn("scalar", data)

        report = os.path.join(self.tmp, "report.json")
        for text in ("[1]", "{}", '[{"RuleID": "r"}, 2]'):
            with open(report, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.assertIsNone(checkpoint_secrets._read_report(report), text)

    def test_cache_invalidated_by_gitleaks_config_change(self):
        self.stage()
        self.sc()
        self.write(".gitleaksignore", "some-fingerprint\n")
        self.sc()
        self.assertEqual(len(self.scans()), 2)

    def test_since_last_tag_scans_only_new_commits(self):
        r = self.sc("--since-last-tag")                      # HEAD is the tag: nothing to scan
        self.assertIn("no commits since v1.0.0", r.stdout)
        self.assertEqual(self.scans(), [])
        self.write("b.txt", "2\n")
        self.commit_all("chore: more")
        self.assertEqual(self.sc("--since-last-tag").returncode, 0)
        self.assertIn("--log-opts=-m --end-of-options v1.0.0..HEAD", self.scans()[0])

    def test_since_last_tag_without_tags_scans_history(self):
        git(self.tmp, "tag", "-d", "v1.0.0")
        r = self.sc("--since-last-tag")
        self.assertIn("no tag found", r.stdout)
        self.assertNotIn("--log-opts", " ".join(self.scans()[0]))

    def test_history_and_range_modes(self):
        self.assertEqual(self.sc("--history").returncode, 0)
        self.assertEqual(self.sc("--range", "v1.0.0..HEAD").returncode, 0)
        self.assertEqual(self.sc("--staged", "--history").returncode, 2)

    # --- integration with commit, gates, release-check ---------------------------
    def commit(self, *extra, mode="clean", binary=None, message="chore: add the file"):
        return cp(self.tmp, "commit", "-m", message, *(["--"] + list(extra) if extra else []),
                  env=self.env(mode=mode, binary=binary))

    def test_commit_is_blocked_by_leaks_and_writes_nothing(self):
        self.stage()
        before = self.head()
        r = self.commit(mode="leaks")
        self.assertEqual(r.returncode, 1)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("nothing was committed", r.stdout)
        self.assertEqual(self.head(), before)

    def test_commit_is_blocked_by_scan_errors(self):
        self.stage()
        before = self.head()
        self.assertEqual(self.commit(mode="error").returncode, 1)
        self.assertEqual(self.head(), before)

    def test_commit_proceeds_when_clean_or_scanner_missing(self):
        self.stage()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("== secrets ==", r.stdout)
        self.stage("y = 1\n", "m.py")
        r = self.commit(binary="/nonexistent/gitleaks", message="chore: add another file")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("secrets scan skipped", r.stdout)

    @unittest.skipUnless(os.name == "posix", "hook is a POSIX script")
    def test_a_hook_that_changes_the_staged_tree_forces_a_rescan(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "pre-commit")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nprintf 'x = 1\\n' > extra.py\ngit add extra.py\n")
        os.chmod(hook, 0o755)
        self.stage()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Re-scanning the new commit", r.stdout)
        range_scans = [c for c in self.scans() if any("--log-opts" in a for a in c)]
        self.assertEqual(len(range_scans), 1)
        self.assertIn("HEAD", " ".join(range_scans[0]))
        extra = git(self.tmp, "ls-tree", "--name-only", "HEAD", "extra.py")
        self.assertEqual(extra.stdout.strip(), "extra.py")  # the hook really changed what was committed

    def test_commit_cannot_bypass_the_staged_scan(self):
        self.stage()
        for opt in (["-a"], ["--all"], ["-o"], ["-ai"], ["somefile.txt"], ["--author", "A <a@b.c>"]):
            r = self.commit(*opt)
            self.assertEqual(r.returncode, 2, opt)
        r = self.commit("--author=A <a@example.com>")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_gates_offers_the_secrets_scan(self):
        data = json.loads(cp(self.tmp, "gates", "--json", env=self.env()).stdout)
        self.assertTrue(any(c["kind"] == "secrets" for c in data["candidates"]))
        none = json.loads(cp(self.tmp, "gates", "--json").stdout)
        self.assertFalse(any(c["kind"] == "secrets" for c in none["candidates"]))

    def test_release_check_mentions_the_scan_when_installed(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all("chore: cmake")
        out = cp(self.tmp, "release-check", "1.1.0", env=self.env()).stdout
        self.assertIn("since-last-tag", out)

    def test_parallel_runs_and_a_corrupt_cache(self):
        import threading
        self.stage()
        codes = []
        threads = [threading.Thread(target=lambda: codes.append(self.sc().returncode)) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(codes, [0] * 6)
        cache = git(self.tmp, "rev-parse", "--git-path", "checkpoint-secrets-cache.json").stdout.strip()
        cache = cache if os.path.isabs(cache) else os.path.join(self.tmp, cache)
        with open(cache) as fh:
            json.load(fh)                                         # still valid JSON after concurrent writers
        with open(cache, "w") as fh:
            fh.write("{corrupt")
        self.assertEqual(self.sc().returncode, 0)                 # corrupt cache is ignored, not fatal

    def test_cache_write_failure_preserves_the_previous_cache(self):
        path = os.path.join(self.tmp, "secrets-cache.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"keep": {"ts": 1, "mode": "staged"}}, fh)

        def broken(obj, fh, **kwargs):
            fh.write("{truncated")
            raise OSError("disk full")

        with mock.patch.object(checkpoint_secrets.json, "dump", side_effect=broken):
            checkpoint_secrets._cache_store(path, "newkey", "staged")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIn("keep", data)
        self.assertNotIn("newkey", data)
        leftovers = [name for name in os.listdir(self.tmp) if name.startswith(".checkpoint-secrets-")]
        self.assertEqual([], leftovers)

    def test_unwritable_cache_directory_does_not_break_the_scan(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        self.stage()
        gitdir = os.path.join(self.tmp, ".git")
        os.chmod(gitdir, 0o555)
        try:
            self.assertEqual(self.sc().returncode, 0)
        finally:
            os.chmod(gitdir, 0o755)


@unittest.skipUnless(REAL_GITLEAKS, "gitleaks is not installed")
class RealGitleaks(Repo):
    def setUp(self):
        super().setUp()
        self.write("a.txt", "1\n")
        self.commit_all()
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        self.env = {"GITLEAKS_BIN": REAL_GITLEAKS}

    def test_staged_secret_found_and_clean_file_passes(self):
        token = make_token()
        self.write("cfg.py", 'token = "%s"\n' % token)
        git(self.tmp, "add", "cfg.py")
        r = cp(self.tmp, "secrets", env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue("github-pat" in r.stdout or "generic-api-key" in r.stdout, r.stdout)
        self.assertIn("cfg.py:1", r.stdout)
        self.assertNotIn(token, r.stdout + r.stderr)
        git(self.tmp, "reset", "-q", "cfg.py")
        self.write("ok.py", "x = 1\n")
        git(self.tmp, "add", "ok.py")
        self.assertEqual(cp(self.tmp, "secrets", env=self.env).returncode, 0)

    def test_commit_blocked_then_allowed(self):
        token = make_token()
        self.write("cfg.py", 'token = "%s"\n' % token)
        git(self.tmp, "add", "cfg.py")
        before = self.head()
        msg = "feat(cfg): add the config module\n\nWhy: needed.\nTested.\n"
        r = cp(self.tmp, "commit", "-m", msg, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.head(), before)
        self.assertNotIn(token, r.stdout + r.stderr)
        git(self.tmp, "reset", "-q", "cfg.py")
        self.write("ok.py", "x = 1\n")
        git(self.tmp, "add", "ok.py")
        r = cp(self.tmp, "commit", "-m", msg, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_since_last_tag_finds_a_committed_secret(self):
        self.write("cfg.py", 'token = "%s"\n' % make_token())
        self.commit_all("feat(cfg): add the config module\n\nWhy: needed.\nTested.\n")
        r = cp(self.tmp, "secrets", "--since-last-tag", env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("commit ", r.stdout)


class ScannerAvailability(unittest.TestCase):
    def test_real_scanner_tests_skip_when_gitleaks_is_missing(self):
        skipped = bool(getattr(RealGitleaks, "__unittest_skip__", False))
        self.assertEqual(skipped, REAL_GITLEAKS is None)
