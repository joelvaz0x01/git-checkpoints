#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""stash: doctor, plan, list, show, check and verify.

Every test runs the real CLI in a throwaway repository, because the helper
reads the stash reflog, parent commits and worktree content.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds the skill's scripts directory to sys.path

SKILL = skill("git-stash")
SCRIPT = os.path.join(SKILL, "scripts", "stash_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import stash_guard  # noqa: E402


def stash(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, name, text, msg=None):
        self.write(name, text)
        git(self.tmp, "add", "--", name)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + name)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()

    def push(self, message="wip", untracked=False):
        args = ["stash", "push", "-q", "-m", message]
        if untracked:
            args.insert(2, "-u")
        r = git(self.tmp, *args)
        self.assertEqual(0, r.returncode, r.stderr)

    def start_conflict(self):
        self.commit("a.txt", "base\n")
        git(self.tmp, "branch", "other")
        self.commit("a.txt", "main\n", "feat: main side")
        git(self.tmp, "checkout", "-q", "other")
        self.commit("a.txt", "other\n", "feat: other side")
        git(self.tmp, "checkout", "-q", "main")
        r = git(self.tmp, "merge", "other")
        self.assertNotEqual(0, r.returncode)


class Doctor(Base):
    def test_doctor_reports_a_clean_repository(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("none in progress", r.stdout)
        self.assertIn("0 entries under refs/stash", r.stdout)
        self.assertIn("stash.showIncludeUntracked", r.stdout)

    def test_doctor_counts_stashes_and_changes(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.push("first", untracked=True)
        r = stash(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("1 entry under refs/stash", r.stdout)
        self.assertIn("first", r.stdout)

    def test_doctor_warns_on_an_unborn_branch(self):
        r = stash(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("unborn branch", r.stdout)

    def test_doctor_warns_about_an_operation_in_progress(self):
        self.start_conflict()
        r = stash(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("merge in progress", r.stdout)


class Plan(Base):
    def test_plan_lists_tracked_staged_and_untracked(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("staged.txt", "s\n")
        git(self.tmp, "add", "staged.txt")
        self.write("u.txt", "u\n")
        r = stash(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("staged: 1 path", r.stdout)
        self.assertIn("unstaged: 1 path", r.stdout)
        self.assertIn("untracked: 1 path", r.stdout)
        self.assertIn("u.txt", r.stdout)
        self.assertIn("--include-untracked", r.stdout)

    def test_plan_include_untracked_and_all(self):
        self.write(".gitignore", "ignored.log\n")
        self.commit(".gitignore", "ignored.log\n")
        self.write("a.txt", "a\n")
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.write("ignored.log", "i\n")
        r = stash(self.tmp, "plan", "--include-untracked")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("--include-untracked also captures 1 untracked", r.stdout)
        self.assertNotIn("ignored.log", r.stdout)
        r = stash(self.tmp, "plan", "--all")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("--all also captures 1 untracked and 1 ignored", r.stdout)
        self.assertIn("ignored.log", r.stdout)

    def test_plan_reports_a_clean_tree(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("nothing to stash", r.stdout)

    def test_plan_fails_on_an_unborn_branch(self):
        r = stash(self.tmp, "plan")
        self.assertEqual(1, r.returncode)
        self.assertIn("unborn branch", r.stderr)

    def test_plan_warns_about_an_operation_in_progress(self):
        self.start_conflict()
        r = stash(self.tmp, "plan")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("merge in progress", r.stdout)


class List(Base):
    def test_list_reports_an_empty_stack(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "list")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no stash entries", r.stdout)

    def test_list_shows_newest_first_and_honours_limit(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "one\n")
        self.push("older")
        self.write("a.txt", "two\n")
        self.push("newer")
        r = stash(self.tmp, "list")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("2 stash entries", r.stdout)
        lines = [line for line in r.stdout.splitlines() if "stash@{" in line]
        self.assertIn("stash@{0}", lines[0])
        self.assertIn("newer", lines[0])
        self.assertIn("stash@{1}", lines[1])
        self.assertIn("older", lines[1])
        r = stash(self.tmp, "list", "--limit", "1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("1 more", r.stdout)


class Show(Base):
    def test_show_describes_base_parents_files_and_apply_state(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.push("with untracked", untracked=True)
        r = stash(self.tmp, "show", "0")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("stash@{0} ->", r.stdout)
        self.assertIn("On main: with untracked", r.stdout)
        self.assertIn("base:", r.stdout)
        self.assertIn("parents: 3 (base, index, untracked)", r.stdout)
        self.assertIn("base is an ancestor of HEAD", r.stdout)
        self.assertIn("already in HEAD: no", r.stdout)
        self.assertIn("currently applied: no", r.stdout)
        self.assertIn("a.txt", r.stdout)
        self.assertIn("u.txt", r.stdout)
        self.assertIn("untracked-files parent", r.stdout)

    def test_show_tracks_applied_and_committed_state(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("wip")
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        r = stash(self.tmp, "show", "stash@{0}")
        self.assertIn("currently applied: yes", r.stdout)
        git(self.tmp, "add", "-A")
        git(self.tmp, "commit", "-q", "-m", "feat: apply stash")
        r = stash(self.tmp, "show", "stash@{0}")
        self.assertIn("already in HEAD: yes", r.stdout)

    def test_show_warns_when_base_is_not_an_ancestor(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("old base")
        git(self.tmp, "checkout", "-q", "--orphan", "orphan")
        os.remove(os.path.join(self.tmp, "a.txt"))
        git(self.tmp, "add", "-A")
        self.commit("c.txt", "c\n", "feat: orphan")
        r = stash(self.tmp, "show", "stash@{0}")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("NOT an ancestor of HEAD", r.stdout)

    def test_show_rejects_a_non_stash_commit(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "show", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("not a stash commit", r.stderr)

    def test_show_rejects_an_unknown_ref(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "show", "stash@{9}")
        self.assertEqual(1, r.returncode)
        self.assertIn("does not resolve", r.stderr)


class CheckDrop(Base):
    def test_drop_fails_before_the_entry_is_applied(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("wip")
        r = stash(self.tmp, "check", "--drop", "0")
        self.assertEqual(1, r.returncode)
        self.assertIn("not applied or committed", r.stdout)
        self.assertIn("git stash apply 'stash@{0}'", r.stdout)

    def test_drop_passes_once_applied(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.push("wip", untracked=True)
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        r = stash(self.tmp, "check", "--drop", "stash@{0}")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("currently applied", r.stdout)

    def test_drop_passes_once_committed(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("wip")
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        git(self.tmp, "add", "-A")
        git(self.tmp, "commit", "-q", "-m", "feat: keep it")
        r = stash(self.tmp, "check", "--drop", "stash@{0}")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("already represented in HEAD", r.stdout)

    def test_drop_fails_for_a_ref_that_is_not_a_stash_entry(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "check", "--drop", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("not a current stash entry", r.stdout)

    def test_clear_checks_every_entry(self):
        self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        self.write("a.txt", "one\n")
        self.push("one")
        self.write("a.txt", "a\n")
        self.write("b.txt", "two\n")
        self.push("two")
        r = stash(self.tmp, "check", "--clear")
        self.assertEqual(1, r.returncode)
        self.assertIn("2 entries are not applied or committed", r.stdout)
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        r = stash(self.tmp, "check", "--clear")
        self.assertEqual(1, r.returncode)
        self.assertIn("1 entry is not applied or committed", r.stdout)
        git(self.tmp, "stash", "apply", "-q", "stash@{1}")
        r = stash(self.tmp, "check", "--clear")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("every entry is applied or committed", r.stdout)

    def test_clear_passes_with_an_empty_stack(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "check", "--clear")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("none to clear", r.stdout)


class Verify(Base):
    def test_verify_fails_before_apply(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("wip")
        r = stash(self.tmp, "verify", "stash@{0}")
        self.assertEqual(1, r.returncode)
        self.assertIn("differ from the stash", r.stdout)
        self.assertIn("a.txt", r.stdout)

    def test_verify_passes_after_apply_including_untracked(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.push("wip", untracked=True)
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        r = stash(self.tmp, "verify", "0")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("1 path(s) match the stash", r.stdout)
        self.assertIn("1 untracked path(s) match the stash", r.stdout)
        self.assertIn("safe to drop", r.stdout)

    def test_verify_fails_when_an_untracked_file_is_missing(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("u.txt", "u\n")
        self.push("wip", untracked=True)
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        os.remove(os.path.join(self.tmp, "u.txt"))
        r = stash(self.tmp, "verify", "stash@{0}")
        self.assertEqual(1, r.returncode)
        self.assertIn("untracked", r.stdout)
        self.assertIn("u.txt", r.stdout)

    def test_verify_fails_after_a_later_edit(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.push("wip")
        git(self.tmp, "stash", "apply", "-q", "stash@{0}")
        self.write("a.txt", "edited again\n")
        r = stash(self.tmp, "verify", "stash@{0}")
        self.assertEqual(1, r.returncode)
        self.assertIn("a.txt", r.stdout)

    def test_verify_rejects_a_non_stash_commit(self):
        self.commit("a.txt", "a\n")
        r = stash(self.tmp, "verify", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("not a stash commit", r.stderr)


class Cli(Base):
    def test_version_and_help(self):
        r = stash(self.tmp, "--version")
        self.assertEqual(0, r.returncode)
        self.assertIn("stash_guard.py " + stash_guard.VERSION, r.stdout)
        r = stash(self.tmp, "--help")
        self.assertEqual(0, r.returncode)
        self.assertIn("plan", r.stdout)

    def test_no_command_prints_help_and_exits_2(self):
        r = stash(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_unknown_command_exits_2(self):
        r = stash(self.tmp, "squash")
        self.assertEqual(2, r.returncode)
        self.assertNotIn("Traceback", r.stderr)

    def test_outside_a_repository_exits_2(self):
        outside = tempfile.mkdtemp()
        try:
            r = stash(outside, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_check_requires_one_mode(self):
        r = stash(self.tmp, "check")
        self.assertEqual(2, r.returncode)
        self.assertIn("required", r.stderr.lower())


if __name__ == "__main__":
    unittest.main()
