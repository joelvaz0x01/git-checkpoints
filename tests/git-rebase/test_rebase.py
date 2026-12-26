#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""rebase_guard: doctor, plan, status, check, continue, skip, abort, quit, verify.

Each test drives the real CLI in a throwaway repository, because a rebase test
has to leave a genuine rebase state directory behind: a mocked one would not
prove that `status` reads what Git wrote.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds the skill's scripts directory to sys.path

SKILL = skill("git-rebase")
SCRIPT = os.path.join(SKILL, "scripts", "rebase_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import rebase_guard  # noqa: E402


def rg(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, rel, text, msg):
        self.write(rel, text)
        git(self.tmp, "add", "--", rel)
        r = git(self.tmp, "commit", "-q", "-m", msg)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()

    def switch(self, name, create=False):
        args = ["switch", "-q"]
        if create:
            args.append("-c")
        r = git(self.tmp, *(args + [name]))
        self.assertEqual(0, r.returncode, r.stderr)

    def set_upstream(self, branch):
        r = git(self.tmp, "branch", "-q", "--set-upstream-to=main", branch)
        self.assertEqual(0, r.returncode, r.stderr)

    def diverged(self):
        """main and topic both edit app.txt, so rebasing topic onto main stops."""
        self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("app.txt", "one\ntwo\ntopic\n", "feat(topic): add a line")
        self.commit("extra.txt", "extra\n", "feat(topic): add extra")
        self.switch("main")
        self.commit("app.txt", "one\ntwo\nmain\n", "fix(main): edit app")
        self.switch("topic")
        self.set_upstream("topic")
        r = git(self.tmp, "rebase", "main")
        self.assertNotEqual(0, r.returncode, "the rebase was supposed to stop on a conflict")

    def resolve(self, rel, text):
        self.write(rel, text)
        r = git(self.tmp, "add", "--", rel)
        self.assertEqual(0, r.returncode, r.stderr)


class Plan(Base):
    def test_plan_lists_the_commits_and_the_conflict_hint(self):
        self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("app.txt", "one\ntwo\ntopic\n", "feat(topic): add a line")
        self.switch("main")
        self.commit("app.txt", "one\ntwo\nmain\n", "fix(main): edit app")
        self.switch("topic")
        self.set_upstream("topic")
        r = rg(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("feat(topic): add a line", r.stdout)
        self.assertIn("commits to replay: 1", r.stdout)
        self.assertIn("likely conflicts", r.stdout)
        self.assertIn("app.txt", r.stdout)
        self.assertIn("git rebase main topic", r.stdout)

    def test_plan_quotes_branch_and_upstream_names_in_the_next_command(self):
        self.commit("a.txt", "a\n", "feat: base")
        self.switch("base&y", create=True)
        self.switch("topic;x", create=True)
        self.commit("b.txt", "b\n", "feat(topic): b")
        r = git(self.tmp, "branch", "--set-upstream-to=base&y", "topic;x")
        self.assertEqual(0, r.returncode, r.stderr)
        r = rg(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("info  next: git rebase 'base&y' 'topic;x'", r.stdout)

    def test_plan_names_commits_already_upstream(self):
        self.commit("app.txt", "one\n", "feat: base")
        self.switch("topic", create=True)
        sha = self.commit("fix.txt", "fix\n", "fix: a thing")
        self.switch("main")
        self.commit("other.txt", "other\n", "feat: another change")
        r = git(self.tmp, "cherry-pick", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.switch("topic")
        self.set_upstream("topic")
        r = rg(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("already upstream", r.stdout)

    def test_plan_without_an_upstream_exits_2(self):
        self.commit("a.txt", "a\n", "feat: base")
        r = rg(self.tmp, "plan")
        self.assertEqual(2, r.returncode)
        self.assertIn("no upstream", r.stderr)

    def test_plan_does_not_touch_head_or_start_a_rebase(self):
        self.commit("a.txt", "a\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("b.txt", "b\n", "feat: second")
        self.switch("main")
        self.commit("c.txt", "c\n", "feat: third")
        self.switch("topic")
        self.set_upstream("topic")
        before = self.head()
        r = rg(self.tmp, "plan", "--limit", "1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(before, self.head())
        self.assertEqual("", git(self.tmp, "status", "--porcelain").stdout)


class Status(Base):
    def test_status_says_when_no_rebase_is_running(self):
        self.commit("a.txt", "a\n", "feat: base")
        r = rg(self.tmp, "status")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no rebase in progress", r.stdout)

    def test_status_names_the_step_and_the_conflict(self):
        self.diverged()
        r = rg(self.tmp, "status")
        self.assertEqual(1, r.returncode)
        self.assertIn("rebase-merge", r.stdout)
        self.assertIn("1/2", r.stdout)
        self.assertIn("feat(topic): add a line", r.stdout)
        self.assertIn("app.txt (both modified)", r.stdout)
        self.assertIn("FAIL  conflicts", r.stdout)


class Gate(Base):
    def test_check_fails_while_the_path_is_unmerged(self):
        self.diverged()
        r = rg(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("unmerged", r.stdout)

    def test_check_fails_on_staged_markers(self):
        self.diverged()
        # Stage the conflicted file as-is, markers included.
        git(self.tmp, "add", "app.txt")
        r = rg(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("markers", r.stdout)

    def test_check_passes_on_a_resolved_path(self):
        self.diverged()
        self.resolve("app.txt", "one\ntwo\nmain\ntopic\n")
        r = rg(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)

    def test_check_from_a_subdirectory_still_finds_conflicts_at_the_root(self):
        self.diverged()
        sub = os.path.join(self.tmp, "sub")
        os.makedirs(sub)
        r = rg(sub, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("1 unmerged path", r.stdout)

    def test_check_from_a_subdirectory_still_finds_markers_at_the_root(self):
        self.diverged()
        sub = os.path.join(self.tmp, "sub")
        os.makedirs(sub)
        self.assertEqual(0, git(self.tmp, "add", "app.txt").returncode)
        r = rg(sub, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("2 conflict marker", r.stdout)

    def test_check_refuses_outside_a_rebase(self):
        self.commit("a.txt", "a\n", "feat: base")
        r = rg(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("none in progress", r.stdout)


class Continue(Base):
    def test_continue_refuses_while_conflicts_remain(self):
        self.diverged()
        r = rg(self.tmp, "continue")
        self.assertEqual(1, r.returncode)
        self.assertIn("refused", r.stdout)
        self.assertNotEqual("", git(self.tmp, "status", "--porcelain").stdout)

    def test_continue_finishes_the_rebase_and_keeps_the_messages(self):
        self.diverged()
        self.resolve("app.txt", "one\ntwo\nmain\ntopic\n")
        r = rg(self.tmp, "continue")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("finished", r.stdout)
        self.assertIn("feat(topic): add extra",
                      git(self.tmp, "log", "-1", "--format=%s").stdout)
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, ".git", "rebase-merge")))

    def test_continue_without_a_rebase_exits_2(self):
        self.commit("a.txt", "a\n", "feat: base")
        r = rg(self.tmp, "continue")
        self.assertEqual(2, r.returncode)
        self.assertIn("no rebase in progress", r.stderr)


class StopAndLeave(Base):
    def test_skip_refuses_while_conflicted(self):
        self.diverged()
        r = rg(self.tmp, "skip")
        self.assertEqual(1, r.returncode)
        self.assertIn("refused", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, ".git", "rebase-merge")))

    def test_skip_forced_drops_the_stopped_commit(self):
        self.diverged()
        r = rg(self.tmp, "skip", "--force")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("dropped", r.stdout)
        self.assertIn("feat(topic): add extra",
                      git(self.tmp, "log", "-1", "--format=%s").stdout)
        self.assertNotIn("feat(topic): add a line",
                         git(self.tmp, "log", "--format=%s", "main..topic").stdout)
        self.assertEqual(0, r.returncode, r.stderr)

    def test_abort_restores_the_pre_rebase_tip(self):
        original = self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        topic_tip = self.commit("app.txt", "one\ntwo\ntopic\n", "feat(topic): add a line")
        self.switch("main")
        self.commit("app.txt", "one\ntwo\nmain\n", "fix(main): edit app")
        self.switch("topic")
        git(self.tmp, "rebase", "main")
        r = rg(self.tmp, "abort")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(topic_tip, self.head())
        self.assertIn("feat(topic): add a line", r.stdout)
        self.assertNotEqual(original, topic_tip)

    def test_quit_keeps_head_and_removes_the_state(self):
        self.diverged()
        before = self.head()
        r = rg(self.tmp, "quit")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(before, self.head())
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, ".git", "rebase-merge")))
        self.assertIn("any unmerged paths stay unmerged, not staged", r.stdout)
        self.assertIn("UU app.txt", git(self.tmp, "status", "--short").stdout)

    def test_abort_without_a_rebase_exits_2(self):
        self.commit("a.txt", "a\n", "feat: base")
        r = rg(self.tmp, "abort")
        self.assertEqual(2, r.returncode)
        self.assertIn("no rebase in progress", r.stderr)


class Verify(Base):
    def linear(self):
        self.commit("app.txt", "one\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("a.txt", "a\n", "feat: first")
        self.commit("b.txt", "b\n", "feat: second")
        self.set_upstream("topic")

    def test_verify_passes_for_a_correct_rebase(self):
        self.linear()
        r = rg(self.tmp, "verify", "--expect", "2")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("containment", r.stdout)
        self.assertIn("2 commit(s), as expected", r.stdout)
        self.assertIn("no patch appears twice", r.stdout)

    def test_verify_does_not_run_a_textconv_helper(self):
        self.linear()
        self.write(".gitattributes", "* diff=foo\n")
        marker = os.path.join(self.tmp, "textconv-ran")
        git(self.tmp, "config", "set", "diff.foo.textconv", "sh -c 'touch %s; cat'" % marker)
        r = rg(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertFalse(os.path.exists(marker), "verify ran the repository's textconv helper")

    def test_verify_fails_on_a_wrong_count(self):
        self.linear()
        r = rg(self.tmp, "verify", "--expect", "3")
        self.assertEqual(1, r.returncode)
        self.assertIn("expected 3", r.stdout)

    def test_verify_fails_when_the_branch_does_not_contain_the_base(self):
        base = self.commit("base.txt", "base\n", "feat: base")
        self.switch("main")
        self.commit("main.txt", "main\n", "feat: main moved on")
        git(self.tmp, "branch", "side", base)
        r = rg(self.tmp, "verify", "--branch", "side", "--upstream", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("does not contain", r.stdout)

    def test_verify_detects_a_patch_applied_twice(self):
        self.commit("f.txt", "a\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("f.txt", "b\n", "feat: forward")
        self.commit("f.txt", "a\n", "revert: undo forward")
        self.commit("f.txt", "b\n", "feat: forward again")
        self.set_upstream("topic")
        r = rg(self.tmp, "verify")
        self.assertEqual(1, r.returncode)
        self.assertIn("applied more than once", r.stdout)

    def test_verify_warns_about_replayed_merge_commits(self):
        self.commit("a.txt", "a\n", "feat: base")
        self.switch("side", create=True)
        self.commit("b.txt", "b\n", "feat: side")
        self.switch("main")
        self.commit("m.txt", "m\n", "feat: main moved on")
        self.switch("topic", create=True)
        self.commit("c.txt", "c\n", "feat: topic")
        r = git(self.tmp, "merge", "-q", "--no-ff", "-m", "merge: side into topic", "side")
        self.assertEqual(0, r.returncode, r.stderr)
        self.set_upstream("topic")
        r = rg(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("merge commits", r.stdout)
        allowed = rg(self.tmp, "verify", "--allow-merges")
        self.assertNotIn("merge commits", allowed.stdout)

    def test_verify_fails_while_a_rebase_state_is_present(self):
        self.diverged()
        tip = git(self.tmp, "rev-parse", "topic").stdout.strip()
        r = rg(self.tmp, "verify", "--branch", tip, "--upstream", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("did not finish", r.stdout)


class Doctor(Base):
    def test_doctor_reports_config_features_and_shape(self):
        self.commit("a.txt", "a\n", "feat: base")
        self.switch("topic", create=True)
        self.commit("b.txt", "b\n", "feat: second")
        self.set_upstream("topic")
        git(self.tmp, "reset", "-q", "--hard", "HEAD~1")
        r = rg(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stdout)
        for needle in ("rebase.autoSquash", "rebase.autostash", "rebase.updateRefs",
                       "pull.rebase", "rerere.enabled", "features", "reflog"):
            self.assertIn(needle, r.stdout)


class Parsers(unittest.TestCase):
    def test_unmerged_output_splits_stages_by_path(self):
        raw = (b"100644 aaaa 1\tf.txt\0"
               b"100644 bbbb 2\tf.txt\0"
               b"100644 cccc 3\tf.txt\0")
        paths = rebase_guard.parse_unmerged(raw)
        self.assertEqual({"f.txt": {1: "100644", 2: "100644", 3: "100644"}}, paths)
        self.assertEqual("both modified", rebase_guard.classify_stages(paths["f.txt"]))

    def test_classify_names_the_delete_cases(self):
        self.assertEqual("deleted by them", rebase_guard.classify_stages({1: "1", 2: "1"}))
        self.assertEqual("deleted by us", rebase_guard.classify_stages({1: "1", 3: "1"}))
        self.assertEqual("added by both", rebase_guard.classify_stages({2: "1", 3: "1"}))

    def test_truncated_unmerged_entry_is_ignored(self):
        self.assertEqual({}, rebase_guard.parse_unmerged(b"not a stage line\0"))


class Cli(Base):
    def test_version_and_help(self):
        r = rg(self.tmp, "--version")
        self.assertEqual(0, r.returncode)
        self.assertIn("rebase_guard.py " + rebase_guard.VERSION, r.stdout)
        r = rg(self.tmp, "--help")
        self.assertEqual(0, r.returncode)
        self.assertIn("verify", r.stdout)

    def test_no_command_prints_help_and_exits_2(self):
        r = rg(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_unknown_command_exits_2(self):
        r = rg(self.tmp, "reparent")
        self.assertEqual(2, r.returncode)
        self.assertNotIn("Traceback", r.stderr)

    def test_outside_a_repository_exits_2(self):
        outside = tempfile.mkdtemp()
        try:
            r = rg(outside, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
