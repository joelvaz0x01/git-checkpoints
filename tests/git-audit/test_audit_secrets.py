#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Explicit, optional secret scanning: mandatory preflight, selected scanner, no fallback."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

from support import Repo, make_token, run

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
AUDIT = os.path.join(ROOT, "skills", "git-audit", "scripts", "audit.py")


SCANNER_STUB = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args and args[0] in ("version", "--version", "-V"):
    print(os.environ.get("STUB_VERSION", "8.30.1"))
    sys.exit(0)
if args and args[-1] == "--help":
    if args[0] in ("git", "protect", "detect"):
        print("--baseline-path --log-opts --no-banner --no-color --exit-code --redact")
    else:
        print("--config --ignore-file --output --no-banner --no-color --exit-code --redact")
    sys.exit(0)
if args and args[0] == "stdin":
    data = sys.stdin.buffer.read()
    log = os.environ.get("STUB_STDIN_LOG")
    if log:
        with open(log, "wb") as fh:
            fh.write(data)
if os.environ.get("STUB_LOG"):
    with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\n")
report = None
for flag in ("-o", "--output", "-r", "--report-path"):
    if flag in args:
        report = args[args.index(flag) + 1]
mode = os.environ.get("STUB_MODE", "clean")
scanner = os.environ.get("STUB_SCANNER", "gitleaks")
if mode == "error":
    print("FTL scanner error", file=sys.stderr)
    sys.exit(1)
if scanner == "betterleaks":
    findings = []
    if mode == "leaks":
        findings.append({
            "rule_id": "github-pat",
            "description": "GitHub token",
            "confidence": "high",
            "match": {"full": "SENTINEL-SECRET-VALUE", "value": "SENTINEL-SECRET-VALUE",
                      "fingerprint": "fp-better-1"},
            "attributes": {"git.message": "", "git.sha": "abcdef1234567890", "resource": "git.patch_content"},
            "location": {"path": "leak.txt", "start_line": 3, "end_line": 3},
        })
    payload = {"schema_version": "1", "findings": findings}
    code = 99 if mode == "leaks" else 0
else:
    findings = []
    if mode == "leaks":
        findings.append({
            "RuleID": "github-pat", "Description": "GitHub token", "StartLine": 3,
            "File": "leak.txt", "Commit": "abcdef1234567890", "Fingerprint": "fp-gitleaks-1",
            "Secret": "SENTINEL-SECRET-VALUE", "Match": "SENTINEL-SECRET-VALUE",
        })
    payload = findings
    code = 99 if mode == "leaks" else 0
if report:
    with open(report, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
else:
    print(json.dumps(payload))
sys.exit(code)
'''


class SecretsBase(Repo):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.stub = os.path.join(self.bin, "scanner-stub")
        with open(self.stub, "w", encoding="utf-8") as fh:
            fh.write(SCANNER_STUB)
        os.chmod(self.stub, stat.S_IRWXU)
        self.log = os.path.join(self.tmp, "scanner.log")
        self.stdin_log = os.path.join(self.tmp, "stdin.log")

    def audit(self, *args, env=None, input_text=None):
        merged = {"BETTERLEAKS_BIN": "/nonexistent/betterleaks",
                  "GITLEAKS_BIN": "/nonexistent/gitleaks"}
        merged.update(env or {})
        return run([sys.executable, AUDIT] + list(args), self.tmp, input_text=input_text, env=merged)

    def stub_env(self, scanner, mode="clean", version="8.30.1"):
        return {"STUB_LOG": self.log, "STUB_STDIN_LOG": self.stdin_log,
                "STUB_MODE": mode, "STUB_SCANNER": scanner,
                "STUB_VERSION": version}

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def stage_leak(self):
        self.write("leak.txt", "token: %s\n" % make_token())
        r = self.run_git("add", "leak.txt")
        self.assertEqual(0, r.returncode, r.stderr)

    def write_config(self, text):
        path = os.path.join(self.tmp, ".git", "git-audit", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def run_git(self, *args):
        from support import git
        return git(self.tmp, *args)


class ScannerSelection(SecretsBase):
    def test_scanner_must_be_explicit(self):
        r = self.audit("secrets")
        self.assertEqual(2, r.returncode)
        self.assertIn("--scanner", r.stderr)
        self.assertFalse(os.path.exists(self.log))

    def test_no_auto_detection_or_silent_fallback(self):
        self.stage_leak()
        # A working gitleaks stub exists, but betterleaks was requested explicitly.
        r = self.audit("secrets", "--scanner", "betterleaks",
                       "--binary", "/nonexistent/betterleaks",
                       env={"GITLEAKS_BIN": self.stub, "STUB_LOG": self.log,
                            "STUB_SCANNER": "gitleaks"})
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("unavailable", r.stdout)
        self.assertIn("betterleaks", r.stdout)
        self.assertEqual([], self.calls(), "gitleaks was invoked as a silent fallback")

    def test_missing_betterleaks_reports_unavailable(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "betterleaks")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("unavailable", r.stdout)

    def test_local_config_selects_default_scanner(self):
        self.write_config('{"scanner": "gitleaks"}\n')
        self.stage_leak()
        r = self.audit("secrets", "--binary", self.stub,
                       env=self.stub_env("gitleaks"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("no leaks in staged", r.stdout)
        calls = self.calls()
        self.assertEqual(1, len(calls))
        self.assertEqual("git", calls[0][0])
        self.assertIn("--staged", calls[0])

    def test_explicit_scanner_overrides_local_config(self):
        self.write_config('{"scanner": "gitleaks"}\n')
        self.stage_leak()
        env = self.stub_env("betterleaks", version="2.0.3")
        r = self.audit("secrets", "--scanner", "betterleaks", "--binary", self.stub, env=env)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(["stdin", "--git-diff"], self.calls()[0][:2])

    def test_invalid_local_config_is_a_usage_error(self):
        cases = (("{", "invalid JSON"),
                 ('{"scanner": "other"}', '"betterleaks" or "gitleaks"'),
                 ('{"scanner": "gitleaks", "extra": 1}', "unknown key"))
        for text, needle in cases:
            with self.subTest(text=text):
                self.write_config(text)
                r = self.audit("secrets")
                self.assertEqual(2, r.returncode, r.stdout + r.stderr)
                self.assertIn(needle, r.stderr)
                self.assertEqual([], self.calls())

    def test_symlinked_local_config_is_rejected(self):
        outside = os.path.join(self.tmp, "config.json")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write('{"scanner": "gitleaks"}\n')
        path = os.path.join(self.tmp, ".git", "git-audit", "config.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.symlink(outside, path)
        except (AttributeError, OSError) as exc:
            self.skipTest("symlinks unavailable: %s" % exc)
        r = self.audit("secrets")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("regular file", r.stderr)

    def test_scanner_specific_options_are_rejected(self):
        r = self.audit("secrets", "--scanner", "gitleaks", "--ignore-file", "x")
        self.assertEqual(2, r.returncode)
        self.assertIn("betterleaks option", r.stderr)
        r = self.audit("secrets", "--scanner", "betterleaks", "--baseline", "x")
        self.assertEqual(2, r.returncode)
        self.assertIn("gitleaks option", r.stderr)

    def test_empty_values_and_bad_timeout_are_usage_errors(self):
        for args in (("--scanner", "gitleaks", "--range", ""),
                     ("--scanner", "gitleaks", "--config", " "),
                     ("--scanner", "gitleaks", "--timeout", "0")):
            with self.subTest(args=args):
                r = self.audit("secrets", *args)
                self.assertEqual(2, r.returncode, r.stdout + r.stderr)


class ScannerExecution(SecretsBase):
    def test_gitleaks_staged_is_clean_and_command_is_correct(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       env=self.stub_env("gitleaks"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("no leaks in staged", r.stdout)
        calls = self.calls()
        self.assertEqual(1, len(calls))
        call = calls[0]
        self.assertEqual("git", call[0])
        self.assertIn("--staged", call)
        self.assertIn("--redact", call)
        self.assertIn("--exit-code", call)
        self.assertIn("json", call)

    def test_betterleaks_staged_pipes_hardened_diff_to_stdin(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "betterleaks", "--binary", self.stub,
                       env=self.stub_env("betterleaks", version="2.0.3"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("no leaks in staged", r.stdout)
        call = self.calls()[0]
        self.assertEqual(["stdin", "--git-diff"], call[:2])
        self.assertIn("--redact", call)
        self.assertIn("--validate=false", call)
        self.assertIn("--analyze=false", call)
        self.assertNotIn("-v", call)
        self.assertNotIn("--staged", call)
        with open(self.stdin_log, "rb") as fh:
            diff = fh.read()
        self.assertIn(b"diff --git", diff)
        self.assertIn(b"token:", diff)

    def test_gitleaks_leaks_are_redacted_and_compact(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       env=self.stub_env("gitleaks", "leaks"))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("github-pat", r.stdout)
        self.assertIn("leak.txt:3", r.stdout)
        self.assertIn("commit abcdef1234", r.stdout)
        self.assertIn("fp-gitleaks-1", r.stdout)
        self.assertNotIn("SENTINEL-SECRET-VALUE", r.stdout + r.stderr)

    def test_betterleaks_leaks_are_redacted_and_compact(self):
        self.stage_leak()
        env = self.stub_env("betterleaks", "leaks", version="2.0.3")
        r = self.audit("secrets", "--scanner", "betterleaks", "--binary", self.stub, env=env)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("github-pat", r.stdout)
        self.assertIn("leak.txt:3", r.stdout)
        self.assertIn("commit abcdef1234", r.stdout)
        self.assertIn("fp-better-1", r.stdout)
        self.assertNotIn("SENTINEL-SECRET-VALUE", r.stdout + r.stderr)

    def test_since_last_tag_and_range_pass_revisions(self):
        self.write("a.txt", "a\n")
        self.commit_all("chore: init")
        self.assertEqual(0, self.run_git("tag", "v1.0.0").returncode)
        self.write("b.txt", "b\n")
        self.commit_all("chore: next")
        r = self.audit("secrets", "--scanner", "betterleaks", "--binary", self.stub,
                       "--since-last-tag", env=self.stub_env("betterleaks", version="2.0.3"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        call = self.calls()[-1]
        self.assertIn("--revision=v1.0.0..HEAD", call)
        os.remove(self.log)
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       "--range", "v1.0.0..HEAD", env=self.stub_env("gitleaks"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        call = self.calls()[-1]
        self.assertTrue(any("--log-opts" in arg and "v1.0.0..HEAD" in arg for arg in call), call)

    def test_scan_error_exits_one_and_does_not_claim_clean(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       env=self.stub_env("gitleaks", "error"))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("scan error", r.stdout)
        self.assertIn("scanner error", r.stdout)

    def test_cache_skips_identical_clean_content_and_invalidates_on_change(self):
        self.stage_leak()
        env = self.stub_env("gitleaks")
        first = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub, env=env)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        self.assertEqual(1, len(self.calls()))
        second = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub, env=env)
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertIn("cached", second.stdout)
        self.assertEqual(1, len(self.calls()))
        self.write("leak.txt", "different: %s\n" % make_token())
        self.assertEqual(0, self.run_git("add", "leak.txt").returncode)
        third = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub, env=env)
        self.assertEqual(0, third.returncode, third.stdout + third.stderr)
        self.assertEqual(2, len(self.calls()))
        cache = self.run_git("rev-parse", "--git-path", "git-audit-secrets-cache.json").stdout.strip()
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, cache)))


class PreflightBlocksScan(SecretsBase):
    def test_preflight_failure_blocks_scanner_and_git(self):
        self.stage_leak()
        marker = os.path.join(self.tmp, "fsmonitor-ran")
        script = os.path.join(self.tmp, "fsmonitor.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker.replace("\\", "/"))
        os.chmod(script, stat.S_IRWXU)
        with open(os.path.join(self.tmp, ".git", "config"), "a", encoding="utf-8") as fh:
            fh.write("\n[core]\n\tfsmonitor = %s\n" % script)
        self.dummy = None
        for scanner in ("betterleaks", "gitleaks"):
            with self.subTest(scanner=scanner):
                if os.path.exists(self.log):
                    os.remove(self.log)
                r = self.audit("secrets", "--scanner", scanner, "--binary", self.stub,
                               env=self.stub_env(scanner, version="2.0.3" if scanner == "betterleaks" else "8.30.1"))
                self.assertEqual(1, r.returncode, r.stdout + r.stderr)
                self.assertIn("repository preflight failed", r.stdout)
                self.assertIn("core.fsmonitor", r.stdout)
                self.assertEqual([], self.calls(), "scanner ran despite failing preflight")
                self.assertFalse(os.path.exists(marker), "fsmonitor script executed")

    def test_version_gate_failure_blocks_scan(self):
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       "--git-version", "2.56.0", env=self.stub_env("gitleaks"))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("CVE-2026-111760", r.stdout)
        self.assertEqual([], self.calls())

    def test_no_staged_changes_is_skipped_even_with_scanner_selected(self):
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", self.stub,
                       env=self.stub_env("gitleaks"))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("skipped: nothing staged", r.stdout)


SCANNER_TEST_BIN = "SCANNER_TEST_BIN"


def real_scanner_path(name, env=None):
    """Resolve a real scanner from the general test override, PATH or /usr/bin."""
    env = os.environ if env is None else env
    override = env.get(SCANNER_TEST_BIN)
    if override:
        base = os.path.expanduser(override)
        if os.path.isdir(base):
            candidates = [os.path.join(base, name)]
        elif os.path.basename(base) == name:
            candidates = [base]
        else:
            candidates = []
        for candidate in candidates:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    exe = shutil.which(name, path=env.get("PATH"))
    if exe:
        return exe
    fallback = os.path.join(os.sep, "usr", "bin", name)
    if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
        return fallback
    return None


class ScannerDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scanner_test_bin_accepts_a_directory_or_matching_binary(self):
        for name in ("betterleaks", "gitleaks"):
            path = os.path.join(self.tmp, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(path, stat.S_IRWXU)
        for name in ("betterleaks", "gitleaks"):
            expected = os.path.join(self.tmp, name)
            self.assertEqual(expected, real_scanner_path(
                name, {SCANNER_TEST_BIN: self.tmp, "PATH": ""}))
            self.assertEqual(expected, real_scanner_path(
                name, {SCANNER_TEST_BIN: expected, "PATH": ""}))


@unittest.skipUnless(os.environ.get("REAL_SCANNER_TEST", "1") == "1", "real scanner tests disabled")
class RealScannerIntegration(SecretsBase):
    def _real(self, name):
        exe = real_scanner_path(name)
        if not exe:
            self.skipTest("%s is not installed" % name)
        return exe

    def test_real_betterleaks_finds_staged_token_and_redacts(self):
        exe = self._real("betterleaks")
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "betterleaks", "--binary", exe,
                       "--no-cache")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertNotIn(make_token(), r.stdout + r.stderr)

    def test_real_gitleaks_finds_staged_token_and_redacts(self):
        exe = self._real("gitleaks")
        self.stage_leak()
        r = self.audit("secrets", "--scanner", "gitleaks", "--binary", exe,
                       "--no-cache")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertNotIn(make_token(), r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
