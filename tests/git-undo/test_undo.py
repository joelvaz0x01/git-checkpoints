#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""undo: doctor, snapshot, snapshots, check and verify.

Every test runs the real CLI in a throwaway repository, because the helper
reads worktree status, refs, tags and in-progress operation files.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds the skill's scripts directory to sys.path

SKILL = skill("git-undo")
SCRIPT = os.path.join(SKILL, "scripts", "undo_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import undo_guard  # noqa: E402


def undo(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, name, text, msg=None):
        self.write(name, text)
        git(self.tmp, "add", "--", name)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + name)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()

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
    def test_doctor_reports_a_clean_local_repository(self):
        sha = self.commit("a.txt", "a\n")
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main at " + sha[:12], r.stdout)
        self.assertIn("none in progress", r.stdout)
        self.assertIn("local-only", r.stdout)
        self.assertIn("0 safety refs under refs/undo/", r.stdout)

    def test_doctor_reports_staged_unstaged_untracked_and_ignored(self):
        self.write(".gitignore", "ignored.log\n")
        self.commit(".gitignore", "ignored.log\n", "chore: ignore logs")
        self.write("staged.txt", "s\n")
        git(self.tmp, "add", "staged.txt")
        self.write(".gitignore", "ignored.log\nlocal.tmp\n")
        self.write("untracked.txt", "u\n")
        self.write("ignored.log", "i\n")
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("1 staged path", r.stdout)
        self.assertIn("1 unstaged path", r.stdout)
        self.assertIn("untracked: 1 path", r.stdout)
        self.assertIn("1 path; git clean -x", r.stdout)

    def test_doctor_warns_about_an_operation_in_progress(self):
        self.start_conflict()
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("merge in progress", r.stdout)

    def test_doctor_reports_published_head_from_a_remote_ref_or_tag(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "update-ref", "refs/remotes/origin/main", "HEAD")
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refs/remotes/origin/main", r.stdout)
        self.assertIn("revert instead", r.stdout)
        git(self.tmp, "update-ref", "-d", "refs/remotes/origin/main")
        git(self.tmp, "tag", "v1.0")
        r = undo(self.tmp, "doctor")
        self.assertIn("refs/tags/v1.0", r.stdout)

    def test_doctor_reports_detached_head(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "checkout", "-q", "--detach", "HEAD")
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("detached HEAD", r.stdout)

    def test_doctor_warns_on_an_unborn_branch(self):
        r = undo(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("unborn branch", r.stdout)


class Snapshot(Base):
    def test_snapshot_records_work_without_touching_it(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("new.txt", "staged\n")
        git(self.tmp, "add", "new.txt")
        status_before = git(self.tmp, "status", "--porcelain").stdout
        r = undo(self.tmp, "snapshot", "--name", "before-reset")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("created refs/undo/before-reset", r.stdout)
        self.assertEqual(status_before, git(self.tmp, "status", "--porcelain").stdout)
        with open(os.path.join(self.tmp, "a.txt")) as fh:
            self.assertEqual("changed\n", fh.read())
        ref = git(self.tmp, "rev-parse", "refs/undo/before-reset").stdout.strip()
        self.assertIn(ref, r.stdout)

    def test_snapshot_can_be_restored_after_a_hard_reset(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("new.txt", "staged\n")
        git(self.tmp, "add", "new.txt")
        r = undo(self.tmp, "snapshot", "--name", "s")
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "reset", "-q", "--hard", "HEAD")
        git(self.tmp, "clean", "-qfd")
        self.assertEqual("", git(self.tmp, "status", "--porcelain").stdout)
        r = git(self.tmp, "stash", "apply", "--index", "refs/undo/s")
        self.assertEqual(0, r.returncode, r.stderr)
        with open(os.path.join(self.tmp, "a.txt")) as fh:
            self.assertEqual("changed\n", fh.read())
        with open(os.path.join(self.tmp, "new.txt")) as fh:
            self.assertEqual("staged\n", fh.read())
        self.assertIn("A  new.txt", git(self.tmp, "status", "--porcelain").stdout)

    def test_snapshot_refuses_to_overwrite_an_existing_name(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "one\n")
        self.assertEqual(0, undo(self.tmp, "snapshot", "--name", "keep").returncode)
        first = git(self.tmp, "rev-parse", "refs/undo/keep").stdout.strip()
        self.write("a.txt", "two\n")
        r = undo(self.tmp, "snapshot", "--name", "keep")
        self.assertEqual(1, r.returncode)
        self.assertIn("already exists", r.stderr)
        self.assertEqual(first, git(self.tmp, "rev-parse", "refs/undo/keep").stdout.strip())

    def test_snapshot_with_nothing_to_save_is_not_an_error(self):
        self.commit("a.txt", "a\n")
        r = undo(self.tmp, "snapshot")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("nothing to snapshot", r.stdout)
        self.assertEqual("", git(self.tmp, "for-each-ref", "refs/undo").stdout)

    def test_snapshot_uses_a_timestamped_default_name(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        r = undo(self.tmp, "snapshot")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("created refs/undo/undo/", r.stdout)

    def test_snapshot_reports_untracked_and_ignored_limits(self):
        self.write(".gitignore", "ignored.log\n")
        self.commit(".gitignore", "ignored.log\n")
        self.write("a.txt", "tracked change\n")
        self.commit("a.txt", "base\n")
        self.write("a.txt", "changed\n")
        self.write("untracked.txt", "u\n")
        self.write("ignored.log", "i\n")
        r = undo(self.tmp, "snapshot", "--name", "s")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("untracked", r.stdout)
        self.assertIn("not captured", r.stdout)

    def test_snapshot_rejects_an_invalid_name(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        r = undo(self.tmp, "snapshot", "--name", "bad..name")
        self.assertEqual(2, r.returncode)
        self.assertIn("not a valid snapshot name", r.stderr)
        self.assertEqual("", git(self.tmp, "for-each-ref", "refs/undo").stdout)


class Snapshots(Base):
    def test_snapshots_lists_restore_and_delete_commands(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.assertEqual(0, undo(self.tmp, "snapshot", "--name", "s").returncode)
        r = undo(self.tmp, "snapshots")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refs/undo/s", r.stdout)
        self.assertIn("git stash apply --index refs/undo/s", r.stdout)
        self.assertIn("git update-ref -d refs/undo/s", r.stdout)

    def test_snapshots_reports_an_empty_set(self):
        r = undo(self.tmp, "snapshots")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no snapshots", r.stdout)


class CheckRewrite(Base):
    def test_local_commit_passes(self):
        self.commit("a.txt", "a\n")
        r = undo(self.tmp, "check", "--rewrite", "HEAD")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("local-only", r.stdout)

    def test_published_commit_fails_and_points_at_revert(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "update-ref", "refs/remotes/origin/main", "HEAD")
        r = undo(self.tmp, "check", "--rewrite", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("git revert", r.stdout)
        self.assertIn("refs/remotes/origin/main", r.stdout)

    def test_tagged_commit_fails(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "tag", "v1.0")
        r = undo(self.tmp, "check", "--rewrite", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("refs/tags/v1.0", r.stdout)

    def test_unresolvable_revision_fails_without_a_traceback(self):
        r = undo(self.tmp, "check", "--rewrite", "nope")
        self.assertEqual(1, r.returncode)
        self.assertIn("does not resolve", r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    def test_operation_in_progress_fails(self):
        self.start_conflict()
        r = undo(self.tmp, "check", "--rewrite", "HEAD")
        self.assertEqual(1, r.returncode)
        self.assertIn("merge in progress", r.stdout)

    def test_dirty_worktree_is_a_warning_not_a_failure(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        r = undo(self.tmp, "check", "--rewrite", "HEAD")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("warn", r.stdout)
        self.assertIn("snapshot first", r.stdout)


class CheckDiscard(Base):
    def test_clean_tree_passes(self):
        self.commit("a.txt", "a\n")
        r = undo(self.tmp, "check", "--discard")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_dirty_tree_fails_and_lists_counts(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        self.write("staged.txt", "s\n")
        git(self.tmp, "add", "staged.txt")
        self.write("untracked.txt", "u\n")
        r = undo(self.tmp, "check", "--discard")
        self.assertEqual(1, r.returncode)
        self.assertIn("1 staged, 1 unstaged, 1 untracked", r.stdout)
        self.assertIn("snapshot", r.stdout)

    def test_ignored_files_are_a_warning_not_a_failure(self):
        self.write(".gitignore", "ignored.log\n")
        self.commit(".gitignore", "ignored.log\n")
        self.write("ignored.log", "i\n")
        r = undo(self.tmp, "check", "--discard")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("git clean -x", r.stdout)

    def test_operation_in_progress_fails(self):
        self.start_conflict()
        r = undo(self.tmp, "check", "--discard")
        self.assertEqual(1, r.returncode)
        self.assertIn("merge in progress", r.stdout)


class Verify(Base):
    def test_head_check_passes_and_fails(self):
        first = self.commit("a.txt", "a\n")
        second = self.commit("b.txt", "b\n")
        r = undo(self.tmp, "verify", "--head", second)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("HEAD is at", r.stdout)
        r = undo(self.tmp, "verify", "--head", first)
        self.assertEqual(1, r.returncode)
        self.assertIn("not " + first[:12], r.stdout)

    def test_clean_check_reports_untracked_separately(self):
        self.commit("a.txt", "a\n")
        self.write("a.txt", "changed\n")
        r = undo(self.tmp, "verify", "--clean")
        self.assertEqual(1, r.returncode)
        self.assertIn("1 unstaged", r.stdout)
        git(self.tmp, "restore", "--", "a.txt")
        self.write("untracked.txt", "u\n")
        r = undo(self.tmp, "verify", "--clean")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("untracked", r.stdout)

    def test_contains_check_distinguishes_ancestors(self):
        first = self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        r = undo(self.tmp, "verify", "--contains", first)
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "checkout", "-q", "--orphan", "orphan")
        for path in ("a.txt", "b.txt"):
            os.remove(os.path.join(self.tmp, path))
        git(self.tmp, "add", "-A")
        self.commit("c.txt", "c\n", "feat: orphan")
        r = undo(self.tmp, "verify", "--contains", first)
        self.assertEqual(1, r.returncode)
        self.assertIn("no longer reaches", r.stdout)

    def test_requires_at_least_one_check(self):
        self.commit("a.txt", "a\n")
        r = undo(self.tmp, "verify")
        self.assertEqual(2, r.returncode)
        self.assertIn("--head", r.stderr)


class Cli(Base):
    def test_version_and_help(self):
        r = undo(self.tmp, "--version")
        self.assertEqual(0, r.returncode)
        self.assertIn("undo_guard.py " + undo_guard.VERSION, r.stdout)
        r = undo(self.tmp, "--help")
        self.assertEqual(0, r.returncode)
        self.assertIn("snapshot", r.stdout)

    def test_no_command_prints_help_and_exits_2(self):
        r = undo(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_unknown_command_exits_2(self):
        r = undo(self.tmp, "revert-everything")
        self.assertEqual(2, r.returncode)
        self.assertNotIn("Traceback", r.stderr)

    def test_outside_a_repository_exits_2(self):
        outside = tempfile.mkdtemp()
        try:
            r = undo(outside, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_check_requires_one_mode(self):
        r = undo(self.tmp, "check")
        self.assertEqual(2, r.returncode)
        self.assertIn("required", r.stderr.lower())


if __name__ == "__main__":
    unittest.main()
