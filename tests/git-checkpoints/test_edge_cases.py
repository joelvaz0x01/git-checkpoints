#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Awkward paths and failure messages that must stay actionable."""
import os
import shutil
import sys
import tempfile

from support import STUB, OK_MSG, Repo, SCRIPTS, cp, git, run  # first: adds the scripts directory

import checkpoint_release  # noqa: E402


class EdgePaths(Repo):
    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "set", "user.name", "T")
        git(self.tmp, "config", "set", "user.email", "t@example.com")

    def test_uninstall_without_a_hook_and_unexpected_arguments(self):
        r = cp(self.tmp, "install-hook", "--uninstall")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no commit-msg hook", r.stdout)
        r = cp(self.tmp, "gates", "--", "--anything")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unexpected arguments", r.stderr)

    def test_release_check_stages_without_version_files_and_with_stale_locks(self):
        self.write("main.go", "package main\n")
        self.commit_all()
        r = cp(self.tmp, "release-check", "1.0.0", "--stage", "bump")
        self.assertIn("none detected", r.stdout)
        self.assertEqual(r.returncode, 1)                                  # no tracked changes: bump never happened
        self.write("package.json", '{"version": "1.0.0"}')
        self.write("package-lock.json", '{"version": "0.9.0"}')
        self.write("CHANGELOG.md", "## 1.0.0\n- thing\n")
        self.commit_all("chore: add node files\n")
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        r = cp(self.tmp, "release-check", "1.0.0", "--stage", "final")
        self.assertIn("lockfile was not refreshed", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_untracked_files_are_a_warning_not_a_failure(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all()
        for i in range(10):
            self.write("scratch%d.tmp" % i, "x")
        r = cp(self.tmp, "release-check", "1.1.0")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("untracked files", r.stdout)
        self.assertIn("...", r.stdout)

    def test_status_reads_unicode_paths_and_renames(self):
        # git quotes non-ASCII names unless -z is used; a release check must see the real path on every OS.
        self.write("café.txt", "1\n")
        self.write("old name.txt", "1\n")
        self.commit_all()
        self.write("café.txt", "2\n")
        git(self.tmp, "mv", "old name.txt", "new name.txt")
        tracked, untracked = checkpoint_release._status(self.tmp)
        self.assertIn("café.txt", tracked)
        self.assertIn("new name.txt", tracked)
        self.assertNotIn("old name.txt", tracked)
        self.write("scratØ.txt", "x")
        tracked, untracked = checkpoint_release._status(self.tmp)
        self.assertIn("scratØ.txt", untracked)

    def test_hygiene_output_is_capped_for_big_mistakes(self):
        for i in range(20):
            self.write("node_modules/p%d/index.js" % i, "x")
        git(self.tmp, "add", "-f", "node_modules")
        r = cp(self.tmp, "commit", "-m", OK_MSG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("and 5 more", r.stdout)

    def test_an_invalid_repo_config_is_reported_not_crashed(self):
        self.write(".commit-lint.json", "{not json")
        self.write("a.txt", "x")
        git(self.tmp, "add", "a.txt")
        r = cp(self.tmp, "commit", "-m", OK_MSG)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("linter could not run", r.stdout)            # not "message rejected": that is a different problem
        self.assertNotIn("message rejected", r.stdout)
        self.assertNotIn("== hygiene ==", r.stdout)                # and nothing after it ran


class VisibleMessages(Repo):
    """User-visible warnings and failures that must stay accurate."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "set", "user.name", "T")
        git(self.tmp, "config", "set", "user.email", "t@example.com")

    def test_release_check_pre_warns_about_disagreeing_versions_and_existing_entries_and_extra_changes(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.write("package.json", '{"version": "1.1.0"}')
        self.write("CHANGELOG.md", "## 2.0.0\n- already here\n")
        self.commit_all()
        r = cp(self.tmp, "release-check", "2.0.0")
        self.assertIn("current versions differ", r.stdout)
        self.assertIn("already has an entry for 2.0.0", r.stdout)
        self.write("CMakeLists.txt", "project(x VERSION 2.0.0)\n")
        self.write("package.json", '{"version": "2.0.0"}')
        self.write("unrelated.txt", "x")
        git(self.tmp, "add", "-A")
        r = cp(self.tmp, "release-check", "2.0.0", "--stage", "bump")
        self.assertIn("also modified: unrelated.txt", r.stdout)

    def test_release_check_final_reports_a_wrong_version_and_a_bad_commit_message(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all("Release stuff.\n")                       # message that fails the linter
        git(self.tmp, "tag", "-a", "v2.0.0", "-m", "r")
        r = cp(self.tmp, "release-check", "2.0.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("version in CMakeLists.txt: is 1.0.0, expected 2.0.0", r.stdout)
        self.assertIn("commit message lint", r.stdout)
        self.assertIn("CC01", r.stdout)

    def test_doctor_notes_project_hooks_docs_and_an_ancient_scanner(self):
        self.write(".pre-commit-config.yaml", "repos: []")
        self.write("CONTRIBUTING.md", "rules")
        d = tempfile.mkdtemp()
        try:
            stub = os.path.join(d, "gitleaks")
            with open(stub, "w") as fh:
                fh.write("#!%s\n%s" % (sys.executable, STUB))
            os.chmod(stub, 0o755)
            r = cp(self.tmp, "doctor", env={"GITLEAKS_BIN": stub, "STUB_VERSION": "7.6.1"})
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertIn("too old", r.stdout)
        self.assertIn(".pre-commit-config.yaml present", r.stdout)
        self.assertIn("CONTRIBUTING.md", r.stdout)

    def test_plain_uninstall_removes_the_hook_and_its_copy_of_the_linter(self):
        self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
        r = cp(self.tmp, "install-hook", "--uninstall")
        self.assertIn("removed hook", r.stdout)
        hooks = os.path.join(self.tmp, ".git", "hooks")
        self.assertFalse(os.path.exists(os.path.join(hooks, "commit-msg")))
        self.assertFalse(os.path.exists(os.path.join(hooks, "commit_lint.py")))

    def test_linter_input_errors_exit_2_with_a_clear_message(self):
        self.write("a.txt", "x")
        self.commit_all("docs: add a\n")
        lint = os.path.join(SCRIPTS, "commit_lint.py")
        for args in (["--commit", "no-such-revision"], ["--range", "nope..alsonope"]):
            r = run([sys.executable, lint] + args, self.tmp)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("git log failed", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_linter_quiet_mode_prints_only_failures(self):
        self.write("a.txt", "x")
        self.commit_all("docs: add a\n")
        lint = os.path.join(SCRIPTS, "commit_lint.py")
        ok = run([sys.executable, lint, "--commit", "HEAD", "-q"], self.tmp)
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(len(ok.stdout.strip().splitlines()), 1)           # just the summary
        git(self.tmp, "commit", "-q", "--allow-empty", "-m", "Bad message.")
        bad = run([sys.executable, lint, "--commit", "HEAD", "-q"], self.tmp)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("FAIL", bad.stdout)
