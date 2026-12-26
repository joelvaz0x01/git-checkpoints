#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""pick_guard: doctor, plan, check and verify.

Every test runs the real CLI in a throwaway repository, because the state this
helper reads is Git's own: CHERRY_PICK_HEAD, REVERT_HEAD, the sequencer todo,
unmerged index stages and the patch-id of real commits.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds the skill's scripts directory to sys.path

SKILL = skill("git-cherry-pick")
SCRIPT = os.path.join(SKILL, "scripts", "pick_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import pick_guard  # noqa: E402


def pick(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, rel, text, msg=None):
        self.write(rel, text)
        git(self.tmp, "add", "--", rel)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + rel)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()

    def switch(self, name, create=False):
        args = ["switch", "-q"]
        if create:
            args.append("-c")
        r = git(self.tmp, *(args + [name]))
        self.assertEqual(0, r.returncode, r.stderr)

    def resolve(self, rel, text):
        self.write(rel, text)
        r = git(self.tmp, "add", "--", rel)
        self.assertEqual(0, r.returncode, r.stderr)

    def pick_cherry(self, *args):
        return run(["git", "cherry-pick"] + list(args), self.tmp, env={"GIT_EDITOR": "true"})

    def pick_revert(self, *args):
        return run(["git", "revert", "--no-edit"] + list(args), self.tmp,
                   env={"GIT_EDITOR": "true"})

    def conflict(self):
        """main and topic both edit app.txt; cherry-picking topic stops."""
        self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        sha = self.commit("app.txt", "one\ntopic\n", "feat(topic): topic line")
        self.switch("main")
        self.commit("app.txt", "one\nmain\n", "fix(main): main line")
        r = self.pick_cherry(sha)
        self.assertNotEqual(0, r.returncode, "the cherry-pick was supposed to conflict")
        return sha


class Doctor(Base):
    def test_doctor_reports_a_clean_repository(self):
        self.commit("a.txt", "a\n")
        r = pick(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    git:", r.stdout)
        self.assertIn("no cherry-pick or revert in progress", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("merge.conflictStyle", r.stdout)

    def test_doctor_warns_about_dirty_worktree_and_operation(self):
        self.conflict()
        self.write("dirty.txt", "x\n")
        r = pick(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("operation in progress", r.stdout)
        self.assertIn("cherry-pick", r.stdout)
        self.assertIn("uncommitted path", r.stdout)

    def test_doctor_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        try:
            r = pick(outside, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)
            self.assertNotIn("Traceback", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class Plan(Base):
    def test_plan_lists_one_commit_and_the_next_command(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n", "feat: add b")
        self.switch("main")
        r = pick(self.tmp, "plan", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  operation: git cherry-pick", r.stdout)
        self.assertIn("info  commit: %s" % sha[:12], r.stdout)
        self.assertIn("feat: add b", r.stdout)
        self.assertIn("info  next: git cherry-pick " + sha, r.stdout)
        self.assertIn("-x", r.stdout)

    def test_plan_quotes_revision_names_in_the_next_command(self):
        base = self.commit("a.txt", "a\n")
        r = git(self.tmp, "branch", "topic;echo", base)
        self.assertEqual(0, r.returncode, r.stderr)
        r = pick(self.tmp, "plan", "topic;echo")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("info  next: git cherry-pick 'topic;echo'", r.stdout)

    def test_plan_lists_a_range_oldest_first(self):
        sha = self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        first = self.commit("b.txt", "b\n", "feat: first")
        second = self.commit("c.txt", "c\n", "feat: second")
        self.switch("main")
        r = pick(self.tmp, "plan", "%s..%s" % (sha, second))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertLess(r.stdout.index("feat: first"), r.stdout.index("feat: second"))
        self.assertNotIn("feat: add a", r.stdout)
        self.assertIn(first[:12], r.stdout)

    def test_plan_warns_when_the_commit_is_already_an_ancestor(self):
        first = self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        r = pick(self.tmp, "plan", first)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  already in HEAD", r.stdout)
        self.assertIn("duplicates it", r.stdout)

    def test_plan_warns_when_the_patch_is_already_applied(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n", "feat: add b")
        self.switch("main")
        self.commit("c.txt", "c\n")
        r = self.pick_cherry(sha)
        self.assertEqual(0, r.returncode, r.stderr)
        r = pick(self.tmp, "plan", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  already applied", r.stdout)
        self.assertIn("already in HEAD", r.stdout)

    def test_plan_warns_for_a_merge_commit_and_names_parents(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        self.commit("b.txt", "b\n", "feat(topic): b")
        self.switch("main")
        self.commit("m.txt", "m\n", "fix(main): m")
        r = git(self.tmp, "merge", "-q", "--no-ff", "-m", "merge: topic", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        merge = self.head()
        r = pick(self.tmp, "plan", merge)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  merge commit", r.stdout)
        self.assertIn("1=", r.stdout)
        self.assertIn("2=", r.stdout)
        self.assertIn("-m <parent>", r.stdout)

    def test_plan_warns_for_an_empty_commit_and_local_overlap(self):
        base = self.commit("a.txt", "a\n")
        r = git(self.tmp, "commit", "-q", "--allow-empty", "-m", "chore: empty")
        self.assertEqual(0, r.returncode, r.stderr)
        empty = self.head()
        self.write("a.txt", "changed\n")
        r = pick(self.tmp, "plan", empty, base)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  empty patch", r.stdout)
        self.assertIn("--empty=drop", r.stdout)
        self.assertIn("warn  worktree", r.stdout)
        self.assertIn("warn  local overlap", r.stdout)
        self.assertIn("a.txt", r.stdout)

    def test_plan_for_revert_states_the_order(self):
        first = self.commit("a.txt", "a\n")
        second = self.commit("b.txt", "b\n")
        r = pick(self.tmp, "plan", "--revert", "%s..%s" % (first, second))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  operation: git revert", r.stdout)
        self.assertIn("newest commit first", r.stdout)
        self.assertIn("info  next: git revert", r.stdout)

    def test_plan_warns_on_a_detached_head(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n")
        self.switch("main")
        r = git(self.tmp, "checkout", "-q", "--detach", "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        r = pick(self.tmp, "plan", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: detached", r.stdout)
        self.assertIn("belong to no branch", r.stdout)
        r = pick(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  branch: detached HEAD", r.stdout)

    def test_plan_warns_about_duplicate_revisions(self):
        first = self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n")
        self.switch("main")
        r = pick(self.tmp, "plan", sha, sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  duplicates", r.stdout)

    def test_plan_rejects_bad_revisions_and_limits(self):
        self.commit("a.txt", "a\n")
        r = pick(self.tmp, "plan", "does-not-exist")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot resolve", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        r = pick(self.tmp, "plan", "--", "-n")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid revision", r.stderr)
        r = pick(self.tmp, "plan", "--limit", "0", "HEAD")
        self.assertEqual(2, r.returncode)
        self.assertIn("--limit must be at least 1", r.stderr)

    def test_plan_from_a_subdirectory_covers_the_whole_worktree(self):
        self.commit("app.txt", "a\n")
        self.commit("nested/b.txt", "b\n")
        self.write("app.txt", "changed\n")
        nested = os.path.join(self.tmp, "nested")
        r = pick(nested, "plan", "HEAD~1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree", r.stdout)
        self.assertIn("warn  local overlap", r.stdout)
        self.assertIn("app.txt", r.stdout)


class Check(Base):
    def test_check_fails_when_no_operation_is_in_progress(self):
        self.commit("a.txt", "a\n")
        r = pick(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("no cherry-pick or revert in progress", r.stdout)

    def test_check_fails_on_unmerged_paths_then_passes_after_resolve(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("a.txt", "topic\n", "feat: topic")
        self.switch("main")
        self.commit("a.txt", "main\n", "fix: main")
        r = self.pick_cherry(sha)
        self.assertNotEqual(0, r.returncode)
        r = pick(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("state: cherry-pick in progress", r.stdout)
        self.assertIn("stopped at", r.stdout)
        self.assertIn("FAIL  conflicts", r.stdout)
        self.assertIn("a.txt (both modified)", r.stdout)
        self.resolve("a.txt", "topic\n")
        r = pick(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    conflicts", r.stdout)
        self.assertIn("GIT_EDITOR=true git cherry-pick --continue", r.stdout)

    def test_check_fails_on_staged_conflict_markers(self):
        self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        sha = self.commit("app.txt", "one\ntopic\n", "feat: topic")
        self.switch("main")
        self.commit("app.txt", "one\nmain\n", "fix: main")
        self.assertNotEqual(0, self.pick_cherry(sha).returncode)
        self.resolve("app.txt", "one\n<<<<<<< HEAD\nmain\n=======\ntopic\n>>>>>>> x\n")
        r = pick(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("ok    conflicts", r.stdout)
        self.assertIn("FAIL  markers", r.stdout)

    def test_check_reports_sequence_todo_and_revert_state(self):
        self.commit("app.txt", "one\ntwo\n", "feat: base")
        self.switch("topic", create=True)
        first = self.commit("app.txt", "one\ntopic\n", "feat(topic): topic line")
        second = self.commit("extra.txt", "extra\n", "feat(topic): extra")
        self.switch("main")
        self.commit("app.txt", "one\nmain\n", "fix(main): main line")
        r = self.pick_cherry("%s^..%s" % (first, second))
        self.assertNotEqual(0, r.returncode)
        r = pick(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("queued sequence entries", r.stdout)
        self.assertIn("feat(topic): extra", r.stdout)
        self.assertIn("feat(topic): topic line", r.stdout)

    def test_check_reports_a_revert_and_its_continue_command(self):
        self.commit("f", "one\n", "feat: base")
        sha = self.commit("f", "two\n", "feat: change")
        self.commit("f", "three\n", "fix: later change")
        self.assertNotEqual(0, self.pick_revert(sha).returncode)
        r = pick(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("state: revert in progress", r.stdout)
        self.assertIn("stopped at", r.stdout)
        self.resolve("f", "one\n")
        r = pick(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("GIT_EDITOR=true git revert --continue", r.stdout)

    def test_check_warns_when_an_empty_pick_has_nothing_staged(self):
        self.commit("f", "a\n", "feat: base")
        self.switch("topic", create=True)
        sha = self.commit("f", "a\nb\n", "feat: add b")
        self.switch("main")
        self.assertEqual(0, self.pick_cherry(sha).returncode)
        r = self.pick_cherry(sha)
        self.assertNotEqual(0, r.returncode)
        r = pick(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  staged changes", r.stdout)
        self.assertIn("--skip", r.stdout)
        self.assertIn("--allow-empty", r.stdout)
        self.assertNotIn("--continue", r.stdout)


class Verify(Base):
    def test_verify_proves_a_picked_patch_is_in_head(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n", "feat: add b")
        self.switch("main")
        self.commit("c.txt", "c\n")
        r = pick(self.tmp, "verify", sha)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  missing", r.stdout)
        self.assertEqual(0, self.pick_cherry(sha).returncode)
        r = pick(self.tmp, "verify", sha)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    applied", r.stdout)
        self.assertIn("patch is in HEAD", r.stdout)

    def test_verify_proves_a_revert_and_its_inverse(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n", "feat: add b")
        self.switch("main")
        self.commit("c.txt", "c\n")
        self.assertEqual(0, self.pick_cherry(sha).returncode)
        r = pick(self.tmp, "verify", "--revert", sha)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  missing", r.stdout)
        self.assertEqual(0, self.pick_revert("HEAD").returncode)
        r = pick(self.tmp, "verify", "--revert", sha)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    applied", r.stdout)
        self.assertIn("reversed patch is in HEAD", r.stdout)
        self.assertEqual(0, pick(self.tmp, "verify", sha).returncode)

    def test_verify_refuses_while_an_operation_is_in_progress(self):
        sha = self.conflict()
        r = pick(self.tmp, "verify", sha)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state", r.stdout)
        self.assertIn("in progress", r.stdout)

    def test_verify_warns_for_merge_and_empty_commits(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        self.commit("b.txt", "b\n", "feat(topic): b")
        self.switch("main")
        self.commit("m.txt", "m\n", "fix(main): m")
        r = git(self.tmp, "merge", "-q", "--no-ff", "-m", "merge: topic", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        merge = self.head()
        r = pick(self.tmp, "verify", merge)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  merge commit", r.stdout)
        self.assertIn("git show -m", r.stdout)
        r = git(self.tmp, "commit", "-q", "--allow-empty", "-m", "chore: empty")
        self.assertEqual(0, r.returncode, r.stderr)
        empty = self.head()
        r = pick(self.tmp, "verify", empty)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  empty patch", r.stdout)

    def test_verify_handles_a_root_commit(self):
        root = self.commit("a.txt", "a\n")
        r = pick(self.tmp, "verify", root)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  source in HEAD", r.stdout)
        self.assertNotIn("empty patch", r.stdout)

    def test_verify_does_not_run_a_textconv_helper(self):
        first = self.commit("a.txt", "a\n")
        self.commit(".gitattributes", "* diff=foo\n", "chore: add attributes")
        marker = os.path.join(self.tmp, "textconv-ran")
        git(self.tmp, "config", "set", "diff.foo.textconv", "sh -c 'touch %s; cat'" % marker)
        r = pick(self.tmp, "plan", first)
        self.assertEqual(0, r.returncode, r.stderr)
        r = pick(self.tmp, "verify", first)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertFalse(os.path.exists(marker), "the helper ran the repository's textconv")

    def test_verify_depth_limit_is_reported(self):
        self.commit("a.txt", "a\n")
        self.switch("topic", create=True)
        sha = self.commit("b.txt", "b\n")
        self.switch("main")
        self.commit("c.txt", "c\n")
        self.assertEqual(0, self.pick_cherry(sha).returncode)
        self.commit("d.txt", "d\n")
        r = pick(self.tmp, "verify", "--depth", "1", sha)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  missing", r.stdout)
        self.assertIn("raise --depth", r.stdout)
        r = pick(self.tmp, "verify", "--depth", "0", sha)
        self.assertEqual(2, r.returncode)
        self.assertIn("--depth must be at least 1", r.stderr)

    def test_version_and_help_work(self):
        r = pick(self.tmp, "--version")
        self.assertEqual(0, r.returncode)
        self.assertIn(pick_guard.VERSION, r.stdout)


if __name__ == "__main__":
    unittest.main()
