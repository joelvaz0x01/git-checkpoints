#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""worktree_guard: doctor, plan, verify, remove and prune.

Every test runs the real CLI in a throwaway repository with linked worktrees
outside it, because the state this helper reads is Git's own: the worktrees
registry, per-worktree git directories, locks, index state and refs.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-worktree")
SCRIPT = os.path.join(SKILL, "scripts", "worktree_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import worktree_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def setUp(self):
        super().setUp()
        self.outer = tempfile.mkdtemp()

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.outer, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.outer, name)

    def commit(self, rel, text, msg=None):
        self.write(rel, text)
        git(self.tmp, "add", "--", rel)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + rel)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def commit_in(self, cwd, rel, text, msg="feat: change"):
        path = os.path.join(cwd, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        r = git(cwd, "add", "--", rel)
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(cwd, "commit", "-q", "-m", msg)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(cwd, "rev-parse", "HEAD").stdout.strip()

    def base(self):
        return self.commit("a.txt", "one\n", "feat: base")

    def add(self, path, *options, commitish=None):
        command = ["worktree", "add", "-q"] + list(options) + [path]
        if commitish is not None:
            command.append(commitish)
        r = git(self.tmp, *command)
        self.assertEqual(0, r.returncode, r.stderr)
        return path

    def conflict_worktree(self):
        self.base()
        path = self.add(self.path("topic"), "-b", "topic")
        self.commit_in(path, "a.txt", "topic\n")
        self.commit("a.txt", "main\n", "fix: main")
        r = git(path, "merge", "main")
        self.assertNotEqual(0, r.returncode, "the merge was supposed to conflict")
        return path


class Cli(Base):
    def test_version_and_missing_command(self):
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("worktree_guard.py " + worktree_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "plan", "verify", "remove", "prune"},
                         set(worktree_guard.COMMANDS))
        args = worktree_guard.build_parser().parse_args(["prune", "--apply"])
        self.assertTrue(args.apply)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = os.path.join(self.outer, "outside")
        os.makedirs(outside)
        for command in ("doctor", "verify", "prune", "remove", "plan"):
            extra = [outside] if command in ("remove", "plan") else []
            r = guard(outside, command, *extra)
            self.assertEqual(2, r.returncode, command)
            self.assertIn("not inside a git repository", r.stderr)
            self.assertNotIn("Traceback", r.stderr)


class Doctor(Base):
    def test_doctor_reports_a_clean_repository(self):
        self.base()
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    git:", r.stdout)
        self.assertIn("main worktree", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("ok    prune: no stale worktree entries", r.stdout)
        self.assertIn("worktree.guessRemote:", r.stdout)
        self.assertIn("worktree.useRelativePaths:", r.stdout)
        self.assertIn("extensions.worktreeConfig:", r.stdout)
        self.assertIn("gc.worktreePruneExpire:", r.stdout)
        self.assertIn("ok    features:", r.stdout)

    def test_doctor_warns_about_dirty_tree_and_stale_entries(self):
        self.base()
        path = self.add(self.path("feature"), "-b", "feature")
        os.remove(os.path.join(path, ".git"))
        self.write("dirty.txt", "x\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("uncommitted path", r.stdout)
        self.assertIn("prunable", r.stdout)
        self.assertIn("stale", r.stdout)

    def test_doctor_reports_configuration(self):
        self.base()
        git(self.tmp, "config", "set", "worktree.guessRemote", "true")
        git(self.tmp, "config", "set", "worktree.useRelativePaths", "true")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("worktree.guessRemote: true", r.stdout)
        self.assertIn("worktree.useRelativePaths: true", r.stdout)

    def test_doctor_works_in_a_bare_repository(self):
        bare = self.path("bare.git")
        r = run(["git", "init", "-q", "--bare", bare], self.outer)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(bare, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("bare repository", r.stdout)
        self.assertIn("1 registered: main + 0 linked", r.stdout)


class Plan(Base):
    def test_plan_creates_a_branch_named_after_the_path(self):
        self.base()
        target = self.path("feature")
        r = guard(self.tmp, "plan", target)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  branch: creates new branch feature from HEAD", r.stdout)
        self.assertIn("info  next: git worktree add " + target, r.stdout)
        self.assertNotIn("blocked", r.stdout)
        self.assertFalse(os.path.exists(target))

    def test_plan_reports_existing_empty_and_invalid_paths(self):
        self.base()
        empty = self.path("empty")
        os.makedirs(empty)
        r = guard(self.tmp, "plan", empty)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("existing empty directory", r.stdout)
        self.assertIn("info  next:", r.stdout)

        full = self.path("full")
        os.makedirs(full)
        with open(os.path.join(full, "x"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        r = guard(self.tmp, "plan", full)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("not empty", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

        plain = self.path("plain")
        with open(plain, "w", encoding="utf-8") as fh:
            fh.write("x\n")
        r = guard(self.tmp, "plan", plain)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("exists and is not a directory", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

    def test_plan_warns_about_symlinks_registered_paths_and_the_git_dir(self):
        self.base()
        real = self.path("real")
        os.makedirs(real)
        link = self.path("link")
        os.symlink(real, link)
        r = guard(self.tmp, "plan", link)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("is a symlink", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

        target = self.add(self.path("feature"), "-b", "feature")
        r = guard(self.tmp, "plan", target)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("already registered", r.stdout)

        inside = os.path.join(self.tmp, ".git", "wt")
        r = guard(self.tmp, "plan", inside)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("inside the git directory", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

    def test_plan_blocks_a_branch_checked_out_elsewhere(self):
        self.base()
        self.add(self.path("one"), "-b", "taken")
        r = guard(self.tmp, "plan", self.path("two"), "taken")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("branch in use", r.stdout)
        self.assertIn("already checked out at", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

        r = guard(self.tmp, "plan", "-b", "taken", self.path("two"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("branch exists", r.stdout)
        self.assertIn("branch in use", r.stdout)

    def test_plan_warns_about_resetting_a_branch_with_reset_branch(self):
        self.base()
        self.add(self.path("one"), "-b", "taken")
        r = guard(self.tmp, "plan", "-B", "taken", self.path("two"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("reset branch", r.stdout)
        self.assertIn("resets it", r.stdout)
        self.assertIn("branch in use", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

    def test_plan_reports_existing_detached_tag_and_orphan_forms(self):
        sha = self.base()
        git(self.tmp, "branch", "existing")
        r = guard(self.tmp, "plan", self.path("one"), "existing")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("checks out existing branch existing", r.stdout)

        r = guard(self.tmp, "plan", "--detach", self.path("two"), sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  detach:", r.stdout)
        self.assertIn("warn  detached HEAD:", r.stdout)

        git(self.tmp, "tag", "v1", sha)
        r = guard(self.tmp, "plan", self.path("three"), "v1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  detached HEAD:", r.stdout)
        self.assertIn("not a local branch", r.stdout)

        r = guard(self.tmp, "plan", self.path("four"), sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  detached HEAD:", r.stdout)

        r = guard(self.tmp, "plan", "--orphan", "-b", "fresh", self.path("five"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("unborn branch fresh", r.stdout)
        self.assertIn("Git 2.42+", r.stdout)

        r = guard(self.tmp, "plan", "--orphan", "-b", "existing", self.path("six"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("orphan", r.stdout)
        self.assertIn("already exists", r.stdout)
        self.assertIn("info  blocked:", r.stdout)

    def test_plan_reports_no_checkout_and_guess_remote(self):
        self.base()
        target = self.path("feature")
        r = guard(self.tmp, "plan", "--no-checkout", "-b", "feature", target)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("checkout: skipped (--no-checkout)", r.stdout)
        self.assertIn("--no-checkout", r.stdout.split("info  next:", 1)[1])

        git(self.tmp, "config", "set", "worktree.guessRemote", "true")
        r = guard(self.tmp, "plan", self.path("guessed"))
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("guessRemote", r.stdout)
        self.assertIn("worktree.guessRemote is enabled", r.stdout)

    def test_plan_resolves_relative_paths_from_the_current_directory(self):
        self.base()
        deep = os.path.join(self.tmp, "sub", "deep")
        os.makedirs(deep)
        target = self.path("sibling")
        rel = os.path.relpath(target, deep)
        r = guard(deep, "plan", rel)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("path: " + target, r.stdout)
        self.assertIn("does not exist", r.stdout)

    def test_plan_warns_when_the_basename_is_not_a_valid_branch(self):
        self.base()
        target = self.path("name with spaces")
        r = guard(self.tmp, "plan", target)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("derived branch name", r.stdout)
        self.assertIn("is not valid", r.stdout)
        self.assertIn("info  blocked:", r.stdout)
        r = guard(self.tmp, "plan", "-b", "safe", target)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("creates new branch safe from HEAD", r.stdout)
        self.assertNotIn("info  blocked:", r.stdout)

    def test_plan_rejects_conflicting_options_and_option_like_inputs(self):
        self.base()
        target = self.path("feature")
        bad = [
            ("plan", "-b", "x", "-B", "y", target),
            ("plan", "-b", "x", "--detach", target),
            ("plan", "--orphan", "--detach", target),
            ("plan", "--orphan", "-B", "x", target),
            ("plan", "--orphan", target, "HEAD"),
            ("plan", "-b", "bad..name", target),
            ("plan", ""),
            ("plan", "--", "-starts-with-dash"),
            ("plan", "--", target, "--not-a-commitish"),
            ("plan", target, "no-such-revision"),
        ]
        for argv in bad:
            r = guard(self.tmp, *argv)
            self.assertEqual(2, r.returncode, argv)
            self.assertIn("error:", r.stderr)
            self.assertNotIn("Traceback", r.stderr)


class Verify(Base):
    def test_verify_accepts_consistent_worktrees(self):
        self.base()
        path = self.add(self.path("feature"), "-b", "feature")
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    worktree: " + path, r.stdout)
        self.assertIn("ok    registry:", r.stdout)

    def test_verify_reports_locked_and_merged_operation(self):
        conflict = self.conflict_worktree()
        path = self.add(self.path("feature"), "-b", "feature")
        git(self.tmp, "worktree", "lock", "--reason", "usb drive", path)
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  locked: " + path + " (usb drive)", r.stdout)
        self.assertIn("warn  operation:", r.stdout)
        self.assertIn(conflict, r.stdout)
        self.assertIn("merge in progress", r.stdout)

    def test_verify_warns_about_unreachable_detached_commits(self):
        sha = self.base()
        path = self.add(self.path("probe"), "--detach", commitish=sha)
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    detached:", r.stdout)
        self.assertIn("reachable from", r.stdout)

        detached = self.commit_in(path, "d.txt", "d\n", "feat: detached")
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  detached:", r.stdout)
        self.assertIn(detached[:12], r.stdout)
        self.assertIn("not reachable from any branch or tag", r.stdout)

    def test_verify_fails_a_prunable_entry_and_warns_duplicate_branches(self):
        self.base()
        path = self.add(self.path("one"), "-b", "dup")
        self.add(self.path("two"), "--force", commitish="dup")
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shared branch:", r.stdout)
        self.assertIn("dup is checked out in 2 worktrees", r.stdout)

        shutil.rmtree(path)
        r = guard(self.tmp, "verify")
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertIn("FAIL  worktree:", r.stdout)
        self.assertIn("prunable", r.stdout)
        self.assertIn("git worktree repair", r.stdout)
        self.assertIn("prune --apply", r.stdout)


class Remove(Base):
    def test_remove_deletes_a_clean_linked_worktree_and_keeps_the_branch(self):
        self.base()
        path = self.add(self.path("feature"), "-b", "feature")
        r = guard(self.tmp, "remove", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    worktree:", r.stdout)
        self.assertIn("ok    removed: " + path, r.stdout)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(0, git(self.tmp, "show-ref", "--verify", "--quiet",
                               "refs/heads/feature").returncode)

    def test_remove_refuses_the_main_worktree_unregistered_paths_and_symlinks(self):
        self.base()
        r = guard(self.tmp, "remove", self.tmp)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  main worktree:", r.stdout)
        self.assertTrue(os.path.isdir(self.tmp))

        free = self.path("free")
        os.makedirs(free)
        r = guard(self.tmp, "remove", free)
        self.assertEqual(1, r.returncode)
        self.assertIn("not a registered worktree", r.stdout)
        self.assertTrue(os.path.isdir(free))

        path = self.add(self.path("feature"), "-b", "feature")
        link = self.path("link")
        os.symlink(path, link)
        r = guard(self.tmp, "remove", link)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  symlink:", r.stdout)
        self.assertTrue(os.path.isdir(path))

    def test_remove_refuses_locked_worktrees_even_with_force(self):
        self.base()
        path = self.add(self.path("locked"), "-b", "locked")
        git(self.tmp, "worktree", "lock", "--reason", "usb drive", path)
        r = guard(self.tmp, "remove", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  locked:", r.stdout)
        self.assertIn("usb drive", r.stdout)
        self.assertIn("unlock", r.stdout)
        r = guard(self.tmp, "remove", "--force", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  locked:", r.stdout)
        self.assertTrue(os.path.isdir(path))
        git(self.tmp, "worktree", "unlock", path)
        r = guard(self.tmp, "remove", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(os.path.exists(path))

    def test_remove_refuses_dirty_and_untracked_files_unless_forced(self):
        self.base()
        dirty = self.add(self.path("dirty"), "-b", "dirty")
        with open(os.path.join(dirty, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("changed\n")
        r = guard(self.tmp, "remove", dirty)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  dirty:", r.stdout)
        self.assertIn("a.txt", r.stdout)
        self.assertIn("--force", r.stdout)
        self.assertTrue(os.path.isdir(dirty))
        r = guard(self.tmp, "remove", "--force", dirty)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  dirty:", r.stdout)
        self.assertIn("ok    removed:", r.stdout)
        self.assertFalse(os.path.exists(dirty))

        untracked = self.add(self.path("untracked"), "-b", "untracked")
        with open(os.path.join(untracked, "new.txt"), "w", encoding="utf-8") as fh:
            fh.write("new\n")
        r = guard(self.tmp, "remove", untracked)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  dirty:", r.stdout)
        self.assertIn("new.txt", r.stdout)
        r = guard(self.tmp, "remove", "--force", untracked)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(os.path.exists(untracked))

    def test_remove_refuses_an_operation_in_progress(self):
        path = self.conflict_worktree()
        r = guard(self.tmp, "remove", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  operation:", r.stdout)
        self.assertIn("merge in progress", r.stdout)
        r = guard(self.tmp, "remove", "--force", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  operation:", r.stdout)
        self.assertTrue(os.path.isdir(path))

    def test_remove_gates_a_detached_head_on_reachability(self):
        sha = self.base()
        path = self.add(self.path("probe"), "--detach", commitish=sha)
        r = guard(self.tmp, "remove", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    detached:", r.stdout)
        self.assertFalse(os.path.exists(path))

        path = self.add(self.path("probe2"), "--detach", commitish=sha)
        detached = self.commit_in(path, "d.txt", "d\n", "feat: detached")
        r = guard(self.tmp, "remove", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  detached:", r.stdout)
        self.assertIn(detached[:12], r.stdout)
        self.assertIn("--allow-detached", r.stdout)
        self.assertTrue(os.path.isdir(path))
        r = guard(self.tmp, "remove", "--allow-detached", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  detached:", r.stdout)
        self.assertIn("will become unreachable", r.stdout)
        self.assertNotIn("git-recover", r.stdout)
        self.assertFalse(os.path.exists(path))

    def test_remove_refuses_prunable_entries(self):
        self.base()
        path = self.add(self.path("gone"), "-b", "gone")
        shutil.rmtree(path)
        r = guard(self.tmp, "remove", path)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  missing:", r.stdout)
        self.assertIn("prunable", r.stdout)
        self.assertIn("repair", r.stdout)
        self.assertIn("prune --apply", r.stdout)

    def test_remove_from_inside_the_worktree_and_with_a_relative_path(self):
        self.base()
        path = self.add(self.path("inside"), "-b", "inside")
        r = guard(path, "remove", ".")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    removed: " + path, r.stdout)
        self.assertFalse(os.path.exists(path))

        path = self.add(self.path("relative"), "-b", "relative")
        rel = os.path.relpath(path, self.tmp)
        r = guard(self.tmp, "remove", rel)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(os.path.exists(path))

    def test_remove_handles_spaces_and_shell_characters_as_data(self):
        self.base()
        path = self.path("wt $(touch sentinel)")
        r = git(self.tmp, "worktree", "add", "-q", "-b", "safe", path)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "remove", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(os.path.join(self.outer, "sentinel")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sentinel")))

    def test_remove_rejects_option_like_and_empty_paths(self):
        self.base()
        for argv in (("remove", "--", "-looks-like-an-option"), ("remove", "")):
            r = guard(self.tmp, *argv)
            self.assertEqual(2, r.returncode, argv)
            self.assertIn("error:", r.stderr)
            self.assertNotIn("Traceback", r.stderr)


class Prune(Base):
    def test_prune_dry_run_reports_stale_entries_and_changes_nothing(self):
        self.base()
        path = self.add(self.path("gone"), "-b", "gone")
        shutil.rmtree(path)
        r = guard(self.tmp, "prune")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("would be removed (dry run; nothing changed)", r.stdout)
        self.assertIn("info  would prune: Removing worktrees/", r.stdout)
        self.assertIn("moved?", r.stdout)
        self.assertIn("git worktree repair", r.stdout)
        self.assertIn("prune --apply", r.stdout)
        self.assertIn("worktree " + path, git(self.tmp, "worktree", "list", "--porcelain").stdout)

    def test_prune_apply_removes_stale_entries(self):
        self.base()
        path = self.add(self.path("gone"), "-b", "gone")
        shutil.rmtree(path)
        r = guard(self.tmp, "prune", "--apply")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    prune: removed 1 stale worktree entry", r.stdout)
        self.assertIn("info  pruned: Removing worktrees/", r.stdout)
        self.assertIn("ok    remaining: no prunable worktree metadata left", r.stdout)
        self.assertNotIn("worktree " + path,
                         git(self.tmp, "worktree", "list", "--porcelain").stdout)

    def test_prune_expire_skips_fresh_missing_entries(self):
        self.base()
        path = self.add(self.path("gone"), "-b", "gone")
        shutil.rmtree(path)
        r = guard(self.tmp, "prune", "--apply", "--expire", "3.months.ago")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no stale worktree metadata to remove", r.stdout)
        self.assertIn("1 prunable entry remains with this --expire value", r.stdout)
        self.assertIn("worktree " + path, git(self.tmp, "worktree", "list", "--porcelain").stdout)

        r = guard(self.tmp, "prune", "--expire", "3.months.ago")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    prune: nothing to prune (dry run; nothing changed)", r.stdout)

    def test_prune_retains_locked_missing_worktrees(self):
        self.base()
        path = self.add(self.path("locked"), "-b", "locked")
        git(self.tmp, "worktree", "lock", "--reason", "usb", path)
        shutil.rmtree(path)
        r = guard(self.tmp, "prune", "--apply")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("locked: 1 locked worktree(s) are never pruned", r.stdout)
        self.assertIn("locked usb", git(self.tmp, "worktree", "list", "--porcelain").stdout)

    def test_prune_dry_run_and_apply_can_report_nothing_to_do(self):
        self.base()
        r = guard(self.tmp, "prune")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    prune: nothing to prune (dry run; nothing changed)", r.stdout)
        r = guard(self.tmp, "prune", "--apply")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    prune: no stale worktree metadata to remove", r.stdout)

    def test_prune_rejects_empty_or_control_character_expire(self):
        self.base()
        for value in ("", "a\nb"):
            r = guard(self.tmp, "prune", "--expire", value)
            self.assertEqual(2, r.returncode, repr(value))
            self.assertIn("--expire needs a time", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_repair_reconnects_a_moved_worktree_before_pruning(self):
        self.base()
        old = self.add(self.path("moved"), "-b", "moved")
        new = self.path("moved-new")
        os.rename(old, new)
        r = guard(self.tmp, "prune")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("moved?", r.stdout)
        self.assertIn("repair", r.stdout)
        r = git(new, "worktree", "repair")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "verify")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    worktree: " + new, r.stdout)


if __name__ == "__main__":
    unittest.main()
