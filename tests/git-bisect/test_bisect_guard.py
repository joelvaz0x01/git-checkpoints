#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""bisect_guard: doctor, plan, check and verify.

Every test runs the real CLI in a throwaway repository, because the state this
helper reads is Git's own: BISECT_* files in the per-worktree git directory,
refs/bisect, HEAD, the expected candidate revision, the index and dirty paths.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-bisect")
SCRIPT = os.path.join(SKILL, "scripts", "bisect_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import bisect_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, rel, text, msg=None):
        self.write(rel, text)
        git(self.tmp, "add", "--", rel)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + rel)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def linear(self, count):
        shas = []
        for index in range(1, count + 1):
            shas.append(self.commit("f.txt", "v%d\n" % index, "commit %d" % index))
        return shas

    def regression(self, count=6):
        """Linear history where `bad` enters at commit 4; returns (shas, bad)."""
        shas = []
        for index in range(1, count + 1):
            text = ("bad %d\n" if index >= 4 else "good %d\n") % index
            shas.append(self.commit("f.txt", text, "commit %d" % index))
        return shas, shas[3]

    def start(self, *args):
        r = git(self.tmp, "bisect", "start", *args)
        self.assertEqual(0, r.returncode, r.stderr)
        return r

    def reset(self):
        git(self.tmp, "bisect", "reset")

    def switch(self, name, create=False):
        args = ["switch", "-q"]
        if create:
            args.append("-c")
        r = git(self.tmp, *(args + [name]))
        self.assertEqual(0, r.returncode, r.stderr)

    def run_bisect(self, *command):
        return run(["git", "bisect", "run"] + list(command), self.tmp)


class Cli(Base):
    def test_version_and_missing_command(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("bisect_guard.py " + bisect_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "plan", "check", "verify"},
                         set(bisect_guard.COMMANDS))
        args = bisect_guard.build_parser().parse_args(
            ["plan", "--first-parent", "HEAD~1", "HEAD"])
        self.assertTrue(args.first_parent)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        try:
            for command in ("doctor", "plan", "check", "verify"):
                extra = ["HEAD"] if command == "plan" else []
                r = guard(outside, command, *extra)
                self.assertEqual(2, r.returncode, command)
                self.assertIn("not inside a git repository", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class Doctor(Base):
    def test_doctor_reports_a_clean_repository(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    git:", r.stdout)
        self.assertIn("no bisect in progress", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("no merge, rebase, cherry-pick or revert", r.stdout)

    def test_doctor_reports_active_bisect(self):
        shas, _bad = self.regression(5)
        self.start(shas[-1], shas[1])
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  bisect: in progress at", r.stdout)
        self.assertIn("terms: good/bad", r.stdout)
        self.assertIn("branch main", r.stdout)
        self.assertIn("refs/bisect/bad", r.stdout)
        self.assertIn("detached at", r.stdout)

    def test_doctor_reports_finished_bisect_and_start(self):
        shas, bad = self.regression(5)
        self.start(shas[-1], shas[0])
        script = os.path.join(self.tmp, "check.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("import sys\n"
                     "sys.exit(1 if open('f.txt').read().startswith('bad') else 0)\n")
        r = self.run_bisect(sys.executable, script)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    result: first bad commit %s" % bad[:12], r.stdout)
        self.assertIn("git bisect reset returns here", r.stdout)

    def test_doctor_reports_custom_terms_and_dirty_tree(self):
        shas, _bad = self.regression(4)
        r = git(self.tmp, "bisect", "start", "--term-old=fast",
                "--term-new=slow", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        self.write("f.txt", "edited\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("terms: fast/slow", r.stdout)
        self.assertIn("uncommitted path", r.stdout)
        self.assertIn("refs/bisect/slow", r.stdout)

    def test_doctor_refuses_a_symlinked_state_file(self):
        self.commit("a.txt", "a\n")
        os.symlink("/dev/null", os.path.join(self.tmp, ".git", "BISECT_START"))
        r = guard(self.tmp, "doctor")
        self.assertEqual(2, r.returncode)
        self.assertIn("refusing symlinked bisect state file", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_doctor_reports_operations_in_progress(self):
        self.commit("a.txt", "one\n")
        self.switch("topic", create=True)
        self.commit("a.txt", "topic\n")
        self.switch("main")
        self.commit("a.txt", "main\n")
        r = git(self.tmp, "merge", "topic")
        self.assertNotEqual(0, r.returncode)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("merge in progress", r.stdout)
        self.assertIn("uncommitted path", r.stdout)


class Plan(Base):
    def test_plan_counts_range_and_prints_next_command(self):
        shas, _bad = self.regression(6)
        r = guard(self.tmp, "plan", shas[-1], shas[1])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  bad: %s commit 6" % shas[-1][:12], r.stdout)
        self.assertIn("info  good: %s commit 2" % shas[1][:12], r.stdout)
        self.assertIn("info  candidates: 4 commit(s) in the range", r.stdout)
        self.assertIn("info  next: git bisect start %s %s"
                      % (shas[-1], shas[1]), r.stdout)

    def test_plan_warns_when_bad_and_good_are_the_same(self):
        shas = self.linear(3)
        r = guard(self.tmp, "plan", shas[-1], shas[-1])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  same commit", r.stdout)
        self.assertIn("blocked:", r.stdout)
        self.assertNotIn("warn  good:", r.stdout)

    def test_plan_warns_about_duplicate_goods_and_non_ancestors(self):
        shas = self.linear(3)
        self.switch("side", create=True)
        side = self.commit("side.txt", "side\n", "side commit")
        self.switch("main")
        r = guard(self.tmp, "plan", shas[-1], shas[0], shas[0], side)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  duplicates", r.stdout)
        self.assertIn("warn  ancestry", r.stdout)
        self.assertIn("merge base", r.stdout)

    def test_plan_warns_about_merges_and_first_parent_restricts_them(self):
        base = self.commit("a.txt", "one\n", "base")
        self.switch("topic", create=True)
        self.commit("topic.txt", "topic\n", "topic")
        self.switch("main")
        self.commit("main.txt", "main\n", "main")
        r = git(self.tmp, "merge", "-q", "--no-ff", "-m", "merge topic", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        merge = self.head()
        r = guard(self.tmp, "plan", merge, base)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  merges: 1 merge commit(s)", r.stdout)
        self.assertIn("--first-parent", r.stdout)
        r = guard(self.tmp, "plan", "--first-parent", merge, base)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertNotIn("warn  merges", r.stdout)
        self.assertIn("first-parent commit(s) in the range", r.stdout)
        self.assertIn("git bisect start --first-parent", r.stdout)

    def test_plan_warns_about_dirty_and_untracked_paths(self):
        shas = self.linear(4)
        self.write("f.txt", "dirty\n")
        self.write("scratch.tmp", "x\n")
        r = guard(self.tmp, "plan", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree", r.stdout)
        self.assertIn("f.txt", r.stdout)
        self.assertIn("warn  untracked", r.stdout)
        self.assertIn("scratch.tmp", r.stdout)

    def test_plan_warns_about_an_active_bisect_and_unmerged_paths(self):
        shas = self.linear(4)
        self.start(shas[-1], shas[0])
        r = guard(self.tmp, "plan", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  state: a bisect is already in progress", r.stdout)
        self.reset()
        self.switch("topic", create=True)
        self.commit("f.txt", "topic\n", "topic")
        self.switch("main")
        self.commit("f.txt", "main\n", "main")
        self.assertNotEqual(0, git(self.tmp, "merge", "topic").returncode)
        r = guard(self.tmp, "plan", self.head(), shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  conflicts", r.stdout)
        self.assertIn("blocked:", r.stdout)

    def test_plan_waits_for_a_good_commit_when_none_is_given(self):
        shas = self.linear(2)
        r = guard(self.tmp, "plan", shas[-1])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  good: none given", r.stdout)
        self.assertIn("git bisect good <good>", r.stdout)

    def test_plan_rejects_invalid_and_unresolvable_commitish(self):
        self.commit("a.txt", "a\n")
        for value in ("does-not-exist", "", "-n", "HEAD\nnext"):
            r = guard(self.tmp, "plan", "--", value)
            self.assertEqual(2, r.returncode, repr(value))
            self.assertTrue("commit-ish" in r.stderr or "cannot resolve" in r.stderr,
                            r.stderr)
            self.assertNotIn("Traceback", r.stderr)
        r = guard(self.tmp, "plan", "--", "-n")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid bad commit-ish", r.stderr)

    def test_plan_reports_detached_head_and_bare_repository(self):
        shas = self.linear(3)
        r = git(self.tmp, "checkout", "-q", "--detach", "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "plan", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  HEAD: detached at", r.stdout)
        bare = tempfile.mkdtemp()
        try:
            self.assertEqual(0, run(["git", "init", "-q", "--bare", bare], bare).returncode)
            r = guard(bare, "doctor")
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertIn("bare repository", r.stdout)
        finally:
            shutil.rmtree(bare, ignore_errors=True)


class Check(Base):
    def test_check_fails_when_no_bisect_is_active(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: no bisect in progress", r.stdout)

    def test_check_passes_on_a_clean_candidate_and_is_read_only(self):
        shas, _bad = self.regression(6)
        self.start(shas[-1], shas[0])
        before = (
            self.head(),
            git(self.tmp, "status", "--porcelain").stdout,
            git(self.tmp, "for-each-ref", "refs/bisect").stdout,
        )
        r = guard(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    state: bisect in progress; terms good/bad", r.stdout)
        self.assertIn("info  candidate:", r.stdout)
        self.assertIn("git bisect good (pass)", r.stdout)
        after = (
            self.head(),
            git(self.tmp, "status", "--porcelain").stdout,
            git(self.tmp, "for-each-ref", "refs/bisect").stdout,
        )
        self.assertEqual(before, after)

    def test_check_fails_on_tracked_changes_and_warns_untracked(self):
        shas, _bad = self.regression(5)
        self.start(shas[-1], shas[0])
        self.write("f.txt", "changed\n")
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  worktree", r.stdout)
        self.assertIn("f.txt", r.stdout)
        git(self.tmp, "checkout", "--", "f.txt")
        self.write("untracked.txt", "x\n")
        r = guard(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  untracked", r.stdout)
        self.assertIn("untracked.txt", r.stdout)

    def test_check_warns_when_no_checkout_left_the_expected_revision(self):
        shas, _bad = self.regression(6)
        self.start(shas[-1], shas[0])
        git(self.tmp, "checkout", "-q", "HEAD~1")
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  expected", r.stdout)
        self.assertIn("BISECT_EXPECTED_REV", r.stdout)

    def test_check_fails_on_unmerged_index_paths(self):
        shas = self.linear(4)
        self.start(shas[-1], shas[0])
        self.switch("topic", create=True)
        self.commit("f.txt", "topic\n", "topic")
        self.switch("main")
        self.commit("f.txt", "main\n", "main")
        r = git(self.tmp, "merge", "topic")
        self.assertNotEqual(0, r.returncode, "the merge was supposed to conflict")
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("FAIL  conflicts", r.stdout)
        self.assertIn("f.txt", r.stdout)

    def test_check_reports_no_checkout_mode(self):
        shas, _bad = self.regression(5)
        r = git(self.tmp, "bisect", "start", "--no-checkout", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("info  mode: --no-checkout", r.stdout)
        self.assertIn("BISECT_HEAD", r.stdout)

    def test_check_and_verify_report_a_finished_bisect(self):
        shas, bad = self.regression(6)
        self.start(shas[-1], shas[0])
        script = os.path.join(self.tmp, "check.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("import sys\n"
                     "sys.exit(1 if open('f.txt').read().startswith('bad') else 0)\n")
        r = self.run_bisect(sys.executable, script)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    state: bisect finished", r.stdout)
        self.assertIn(bad[:12], r.stdout)
        self.assertIn("verify", r.stdout)
        self.reset()

    def test_only_skipped_result_is_not_a_pass(self):
        shas, _bad = self.regression(5)
        self.start(shas[-1], shas[0])
        r = self.run_bisect(sys.executable, "-c", "import sys; sys.exit(125)")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        for command in ("check", "verify"):
            r = guard(self.tmp, command)
            self.assertEqual(1, r.returncode, command)
            self.assertIn("only skipped commits left", r.stdout)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("only skipped commits left", r.stdout)
        self.reset()


class Verify(Base):
    def finish_regression(self):
        shas, bad = self.regression(6)
        self.start(shas[-1], shas[0])
        script = os.path.join(self.tmp, "check.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("import sys\n"
                     "sys.exit(1 if open('f.txt').read().startswith('bad') else 0)\n")
        r = self.run_bisect(sys.executable, script)
        self.assertEqual(0, r.returncode, r.stderr)
        return shas, bad

    def test_verify_fails_without_an_active_bisect(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "verify")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: no bisect in progress", r.stdout)

    def test_verify_fails_while_the_bisect_is_unfinished(self):
        shas, _bad = self.regression(6)
        self.start(shas[-1], shas[0])
        r = guard(self.tmp, "verify")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: bisect is not finished yet", r.stdout)
        self.reset()

    def test_verify_confirms_the_first_bad_commit_and_expected_sha(self):
        shas, bad = self.finish_regression()
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    result: first bad commit %s" % bad[:12], r.stdout)
        self.assertIn("git bisect reset returns to branch main", r.stdout)
        r = guard(self.tmp, "verify", bad)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    expected: matches", r.stdout)
        r = guard(self.tmp, "verify", shas[-1])
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  expected", r.stdout)
        self.assertIn("is %s" % bad[:12], r.stdout)
        self.reset()
        r = guard(self.tmp, "verify")
        self.assertEqual(1, r.returncode)
        self.assertIn("no bisect in progress", r.stdout)

    def test_verify_handles_custom_terms(self):
        shas = self.linear(3)
        r = git(self.tmp, "bisect", "start", "--term-old=fast",
                "--term-new=slow", shas[-1], shas[0])
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("terms fast/slow", r.stdout)
        self.assertEqual(0, git(self.tmp, "bisect", "slow").returncode)
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("first slow commit %s" % shas[1][:12], r.stdout)
        self.assertIn("fast", r.stdout)
        self.reset()

    def test_verify_fails_when_expected_cannot_be_resolved(self):
        self.finish_regression()
        r = guard(self.tmp, "verify", "does-not-exist")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot resolve expected", r.stderr)
        r = guard(self.tmp, "verify", "--", "-n")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid expected commit-ish", r.stderr)
        self.reset()

    def test_state_is_per_worktree(self):
        shas, _bad = self.regression(4)
        outer = tempfile.mkdtemp()
        try:
            wt = os.path.join(outer, "wt")
            r = git(self.tmp, "worktree", "add", "-q", "-b", "wt", wt, "main")
            self.assertEqual(0, r.returncode, r.stderr)
            r = run(["git", "bisect", "start", shas[-1], shas[0]], wt)
            self.assertEqual(0, r.returncode, r.stderr)
            r = guard(self.tmp, "doctor")
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertIn("no bisect in progress", r.stdout)
            r = guard(wt, "check")
            self.assertEqual(0, r.returncode, r.stdout)
            self.assertIn("bisect in progress", r.stdout)
            run(["git", "bisect", "reset"], wt)
        finally:
            shutil.rmtree(outer, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
