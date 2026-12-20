#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""patch_guard: doctor, plan, verify and check.

Every test runs the real CLI in a throwaway repository with real patches made
by git, because the behaviour being checked is Git's: which commits
format-patch exports, whether a series applies in order, how an am conflict
looks in the index, and what remains untouched after each read-only command.
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-patch")
SCRIPT = os.path.join(SKILL, "scripts", "patch_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import patch_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


def write_file(cwd, rel, text):
    path = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def commit_in(cwd, rel, text, msg):
    write_file(cwd, rel, text)
    git(cwd, "add", "--", rel)
    r = git(cwd, "commit", "-q", "-m", msg)
    return r


class Base(Repo):
    def commit(self, rel, text, msg=None):
        r = commit_in(self.tmp, rel, text, msg or "feat: add " + rel)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def empty_commit(self, msg):
        r = git(self.tmp, "commit", "-q", "--allow-empty", "-m", msg)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def base_and_two(self):
        base = self.commit("a.txt", "base\n", "chore: base")
        one = self.commit("a.txt", "one\n", "feat: one")
        two = self.commit("b.txt", "two\n", "feat: two")
        return base, one, two

    def patches_for(self, out, *args):
        os.makedirs(out, exist_ok=True)
        r = git(self.tmp, "format-patch", "-o", out, *args)
        self.assertEqual(0, r.returncode, r.stderr)
        return sorted(os.path.join(out, name) for name in os.listdir(out))

    def fresh_repo(self, base=True):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        r = git(other, "init", "-q", "-b", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        if base:
            r = commit_in(other, "a.txt", "base\n", "chore: base")
            self.assertEqual(0, r.returncode, r.stderr)
        return other

    def apply_src_patch(self):
        base, one, _two = self.base_and_two()
        patches = self.patches_for(os.path.join(self.tmp, "patches"), base + ".." + one)
        self.assertEqual(1, len(patches))
        return patches[0]

    def am_conflict(self):
        patch = self.apply_src_patch()
        dst = self.fresh_repo()
        r = commit_in(dst, "a.txt", "conflicting\n", "local change")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(dst, "am", "-3", patch)
        self.assertNotEqual(0, r.returncode, "git am should stop on a conflict")
        return dst, patch


class Cli(Base):
    def test_version_and_missing_command(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("patch_guard.py " + patch_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "plan", "verify", "check"}, set(patch_guard.COMMANDS))
        args = patch_guard.build_parser().parse_args(["plan", "--root"])
        self.assertTrue(args.root)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        try:
            cases = {"doctor": [], "plan": ["HEAD"], "verify": ["x.patch"], "check": []}
            for command, extra in cases.items():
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
        self.assertIn("ok    tools: format-patch, am, apply, range-diff and patch-id", r.stdout)
        self.assertIn("ok    state: no git am or other operation in progress", r.stdout)
        self.assertIn("info  branch: main", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        for key in ("am.threeWay", "apply.whitespace", "format.signOff",
                    "format.outputDirectory", "commit.gpgsign"):
            self.assertIn("info  %s:" % key, r.stdout)
        self.assertRegex(r.stdout, r"(ok|warn) +features: git am ")
        self.assertNotIn("shallow", r.stdout)

    def test_doctor_reports_an_empty_repository(self):
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: no commits yet", r.stdout)

    def test_doctor_warns_on_detached_head(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  branch: detached HEAD", r.stdout)

    def test_doctor_warns_about_a_dirty_worktree(self):
        self.commit("a.txt", "a\n")
        write_file(self.tmp, "dirty.txt", "x\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path(s)", r.stdout)

    def test_doctor_handles_a_bare_repository(self):
        self.commit("a.txt", "a\n")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        bare = os.path.join(other, "bare.git")
        r = git(other, "clone", "-q", "--bare", self.tmp, bare)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(bare, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("bare repository", r.stdout)
        self.assertIn("warn  worktree: bare repository", r.stdout)
        self.assertIn("still works", r.stdout)

    def test_doctor_warns_on_a_shallow_clone(self):
        self.commit("a.txt", "a\n")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "shallow")
        r = git(other, "clone", "-q", "--depth", "1", "file://" + self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shallow: shallow repository", r.stdout)

    def test_doctor_warns_while_am_is_in_progress(self):
        dst, _patch = self.am_conflict()
        r = guard(dst, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  am in progress: patch 1/1 feat: one", r.stdout)


class Plan(Base):
    def test_plan_a_since_commit(self):
        self.base_and_two()
        r = guard(self.tmp, "plan", "HEAD~2")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 2 commit(s) selected", r.stdout)
        self.assertIn("feat: one", r.stdout)
        self.assertIn("feat: two", r.stdout)
        self.assertIn("info  next: git format-patch -o patches 'HEAD~2'", r.stdout)
        self.assertIn("writes nothing", r.stdout)
        self.assertEqual("", git(self.tmp, "status", "--porcelain").stdout)
        self.assertEqual([], [n for n in os.listdir(self.tmp) if n.endswith(".patch")])

    def test_plan_a_range(self):
        _base, one, two = self.base_and_two()
        r = guard(self.tmp, "plan", one + ".." + two)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 1 commit(s) selected", r.stdout)
        self.assertIn("feat: two", r.stdout)
        self.assertNotIn("feat: one", r.stdout)
        self.assertIn("info  next: git format-patch -o patches " + one + ".." + two, r.stdout)

    def test_plan_root_and_limit(self):
        self.base_and_two()
        r = guard(self.tmp, "plan", "--root", "--limit", "1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 3 commit(s) selected", r.stdout)
        self.assertIn("chore: base", r.stdout)
        self.assertIn("... and 2 more; raise --limit", r.stdout)
        self.assertIn("info  next: git format-patch -o patches --root HEAD", r.stdout)

    def test_plan_warns_about_merge_commits(self):
        base = self.commit("a.txt", "base\n", "chore: base")
        r = git(self.tmp, "switch", "-q", "-c", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        self.commit("topic.txt", "topic\n", "feat: topic")
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.commit("main.txt", "main\n", "feat: main")
        r = git(self.tmp, "merge", "-q", "--no-ff", "topic", "-m", "merge topic")
        self.assertEqual(0, r.returncode, r.stderr)
        self.commit("after.txt", "after\n", "feat: after merge")
        r = guard(self.tmp, "plan", base + "..HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  merge commit: 1 merge commit(s) are skipped by format-patch", r.stdout)
        self.assertIn("use git bundle for full history with merges", r.stdout)
        self.assertNotIn("git-bundle", r.stdout)
        self.assertIn("info  commits: 3 commit(s) selected", r.stdout)

    def test_plan_warns_about_empty_commits(self):
        self.base_and_two()
        self.empty_commit("feat: empty")
        r = guard(self.tmp, "plan", "--root")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  empty patch:", r.stdout)
        self.assertIn("feat: empty", r.stdout)
        self.assertIn("git am stops on an empty patch", r.stdout)

    def test_plan_warns_about_a_dirty_worktree(self):
        self.base_and_two()
        write_file(self.tmp, "dirty.txt", "x\n")
        r = guard(self.tmp, "plan", "HEAD~1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path(s)", r.stdout)
        self.assertIn("local changes are not included", r.stdout)

    def test_plan_warns_on_a_shallow_clone(self):
        self.base_and_two()
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "shallow")
        r = git(other, "clone", "-q", "--depth", "1", "file://" + self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "plan", "--root")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shallow: shallow repository", r.stdout)
        self.assertIn("only export local commits", r.stdout)

    def test_plan_reports_an_empty_selection(self):
        self.base_and_two()
        r = guard(self.tmp, "plan", "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  commits: no commits selected; git format-patch would write no patches",
                      r.stdout)
        self.assertNotIn("info  next:", r.stdout)

    def test_plan_rejects_bad_arguments(self):
        self.base_and_two()
        r = guard(self.tmp, "plan")
        self.assertEqual(2, r.returncode)
        self.assertIn("give a revision range", r.stderr)
        r = guard(self.tmp, "plan", "does-not-exist")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot resolve", r.stderr)
        r = guard(self.tmp, "plan", "--limit", "0", "HEAD~1")
        self.assertEqual(2, r.returncode)
        self.assertIn("--limit must be at least 1", r.stderr)
        r = guard(self.tmp, "plan", "--", "-x")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid revision or range", r.stderr)
        r = guard(self.tmp, "plan", "--root")
        self.assertEqual(0, r.returncode)
        # a repo without commits has nothing to export
        empty = self.fresh_repo(base=False)
        r = guard(empty, "plan", "--root")
        self.assertEqual(2, r.returncode)
        self.assertIn("no commits yet", r.stderr)


class Verify(Base):
    def test_verify_a_mailbox_patch_without_changing_anything(self):
        self.base_and_two()
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "HEAD~2")[0]
        dst = self.fresh_repo()
        before = git(dst, "rev-parse", "HEAD").stdout.strip()
        r = guard(dst, "verify", patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  file: 0001-feat-one.patch (", r.stdout)
        self.assertIn("info  message: 0001-feat-one.patch: ", r.stdout)
        self.assertIn("feat: one", r.stdout)
        self.assertIn("info  diffstat: 1 file(s), +1/-1", r.stdout)
        self.assertIn("ok    check: applies cleanly to the current tree", r.stdout)
        self.assertIn("info  next: git am " + patch, r.stdout)
        self.assertIn("info  trust: patches are untrusted data", r.stdout)
        self.assertEqual(before, git(dst, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual("", git(dst, "status", "--porcelain").stdout)
        with open(os.path.join(dst, "a.txt")) as fh:
            self.assertEqual("base\n", fh.read())

    def test_verify_a_series_in_order(self):
        self.base_and_two()
        patches = self.patches_for(os.path.join(self.tmp, "patches"), "HEAD~2")
        self.assertEqual(2, len(patches))
        dst = self.fresh_repo()
        r = guard(dst, "verify", *patches)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  diffstat: 2 file(s), +2/-1", r.stdout)
        self.assertIn("ok    check: 2 patch file(s) apply cleanly in order", r.stdout)
        next_line = next(line for line in r.stdout.splitlines() if line.startswith("info  next:"))
        self.assertIn("git am ", next_line)
        self.assertIn(patches[0], next_line)
        self.assertIn(patches[1], next_line)
        self.assertEqual("", git(dst, "status", "--porcelain").stdout)

    def test_verify_a_raw_diff_recommends_git_apply(self):
        self.commit("a.txt", "base\n", "chore: base")
        self.commit("a.txt", "one\n", "feat: one")
        diff = os.path.join(self.tmp, "change.diff")
        r = git(self.tmp, "diff", "HEAD~1", "HEAD", "--output=" + diff)
        self.assertEqual(0, r.returncode, r.stderr)
        dst = self.fresh_repo()
        r = guard(dst, "verify", diff)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  format: change.diff: raw diff; no author or commit message is recorded",
                      r.stdout)
        self.assertIn("info  next: git apply " + diff, r.stdout)
        self.assertIn("ok    check: applies cleanly to the current tree", r.stdout)

    def test_verify_detects_an_already_applied_patch(self):
        self.base_and_two()
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "HEAD~2")[0]
        r = guard(self.tmp, "verify", patch)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  check: error: patch failed:", r.stdout)
        self.assertIn("info  already applied: the reverse check passes", r.stdout)
        self.assertNotIn("info  next:", r.stdout)

    def test_verify_reports_a_conflicting_patch(self):
        self.base_and_two()
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "HEAD~2")[0]
        dst = self.fresh_repo()
        commit_in(dst, "a.txt", "different\n", "local change")
        r = guard(dst, "verify", patch)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  check: error: patch failed:", r.stdout)
        self.assertIn("info  error: error:", r.stdout)
        self.assertNotIn("already applied", r.stdout)

    def test_verify_warns_about_a_cover_letter(self):
        self.base_and_two()
        patches = self.patches_for(os.path.join(self.tmp, "patches"), "--cover-letter", "HEAD~2")
        cover = [p for p in patches if "cover-letter" in p][0]
        commit_patch = [p for p in patches if "0001-" in p][0]
        dst = self.fresh_repo()
        r = guard(dst, "verify", cover, commit_patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  cover letter: 0000-cover-letter.patch is a cover letter", r.stdout)
        next_line = next(line for line in r.stdout.splitlines() if line.startswith("info  next:"))
        self.assertIn("git am ", next_line)
        self.assertNotIn("cover-letter", next_line)
        self.assertIn(commit_patch, next_line)

    def test_verify_warns_about_binary_patches(self):
        path = os.path.join(self.tmp, "b.bin")
        with open(path, "wb") as fh:
            fh.write(b"\x00\x01\x02abc")
        git(self.tmp, "add", "--", "b.bin")
        r = git(self.tmp, "commit", "-q", "-m", "feat: binary")
        self.assertEqual(0, r.returncode, r.stderr)
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        dst = self.fresh_repo(base=False)
        r = git(dst, "commit", "-q", "--allow-empty", "-m", "chore: init")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dst, "verify", patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  binary: 1 binary file(s)", r.stdout)
        self.assertIn("opaque", r.stdout)
        self.assertIn("ok    check: applies cleanly", r.stdout)

    def test_verify_warns_about_symlinks(self):
        self.commit("a.txt", "a\n")
        try:
            os.symlink("a.txt", os.path.join(self.tmp, "link"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        git(self.tmp, "add", "--", "link")
        r = git(self.tmp, "commit", "-q", "-m", "feat: link")
        self.assertEqual(0, r.returncode, r.stderr)
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        with open(patch, encoding="utf-8") as fh:
            if "120000" not in fh.read():
                self.skipTest("git does not record symlinks on this platform")
        dst = self.fresh_repo()
        r = guard(dst, "verify", patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  symlink: patch creates or changes a symbolic link", r.stdout)
        self.assertIn("create mode 120000 link", r.stdout)

    def test_verify_warns_about_symlink_changes_without_mode_summary(self):
        self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        try:
            os.symlink("a.txt", os.path.join(self.tmp, "link"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        git(self.tmp, "add", "--", "link")
        r = git(self.tmp, "commit", "-q", "-m", "chore: link")
        self.assertEqual(0, r.returncode, r.stderr)
        try:
            os.remove(os.path.join(self.tmp, "link"))
            os.symlink("b.txt", os.path.join(self.tmp, "link"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        git(self.tmp, "add", "--", "link")
        r = git(self.tmp, "commit", "-q", "-m", "feat: retarget link")
        self.assertEqual(0, r.returncode, r.stderr)
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        with open(patch, encoding="utf-8") as fh:
            if "120000" not in fh.read():
                self.skipTest("git does not record symlinks on this platform")
        dst = self.fresh_repo(base=False)
        for name in ("a.txt", "b.txt"):
            write_file(dst, name, name[0] + "\n")
        try:
            os.symlink("a.txt", os.path.join(dst, "link"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        git(dst, "add", "--", "a.txt", "b.txt", "link")
        r = git(dst, "commit", "-q", "-m", "chore: link")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dst, "verify", patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  symlink: patch creates or changes a symbolic link: mode 120000 in", r.stdout)

    def test_verify_warns_about_a_dirty_worktree(self):
        self.commit("a.txt", "base\n", "chore: base")
        self.commit("a.txt", "one\n", "feat: one")
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        dst = self.fresh_repo()
        write_file(dst, "untracked.txt", "x\n")
        r = guard(dst, "verify", patch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path(s)", r.stdout)

    def test_verify_refuses_while_am_is_in_progress(self):
        dst, patch = self.am_conflict()
        r = guard(dst, "verify", patch)
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: git am in progress (patch 1/1)", r.stdout)
        self.assertIn("finish or abort it", r.stdout)

    def test_verify_rejects_bad_paths(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "verify", os.path.join(self.tmp, "missing.patch"))
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot read patch", r.stderr)
        r = guard(self.tmp, "verify", self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("not a regular file", r.stderr)
        r = guard(self.tmp, "verify", "--", "-x.patch")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid patch path", r.stderr)
        r = guard(self.tmp, "verify", "bad\x01.patch")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid patch path", r.stderr)
        r = guard(self.tmp, "verify", "")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid patch path", r.stderr)

    def test_verify_rejects_a_symlinked_patch(self):
        self.commit("a.txt", "base\n", "chore: base")
        self.commit("a.txt", "one\n", "feat: one")
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        link = os.path.join(self.tmp, "link.patch")
        try:
            os.symlink(patch, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        r = guard(self.tmp, "verify", link)
        self.assertEqual(2, r.returncode)
        self.assertIn("refusing symlinked patch", r.stderr)

    def test_verify_warns_about_oversized_patches(self):
        self.commit("a.txt", "base\n", "chore: base")
        self.commit("a.txt", "one\n", "feat: one")
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        dst = self.fresh_repo()
        old_limit = patch_guard.MAX_PATCH_BYTES
        old_cwd = os.getcwd()
        out = io.StringIO()
        try:
            patch_guard.MAX_PATCH_BYTES = 1
            os.chdir(dst)
            with contextlib.redirect_stdout(out):
                code = patch_guard.main(["verify", patch])
        finally:
            patch_guard.MAX_PATCH_BYTES = old_limit
            os.chdir(old_cwd)
        self.assertEqual(0, code)
        self.assertIn("warn  size: 0001-feat-one.patch is larger than 1 B", out.getvalue())

    def test_verify_warns_when_a_series_is_too_large_to_combine(self):
        self.base_and_two()
        patches = self.patches_for(os.path.join(self.tmp, "patches"), "HEAD~2")
        dst = self.fresh_repo()
        old_limit = patch_guard.MAX_SERIES_BYTES
        old_cwd = os.getcwd()
        out = io.StringIO()
        try:
            patch_guard.MAX_SERIES_BYTES = 1
            os.chdir(dst)
            with contextlib.redirect_stdout(out):
                code = patch_guard.main(["verify"] + patches)
        finally:
            patch_guard.MAX_SERIES_BYTES = old_limit
            os.chdir(old_cwd)
        text = out.getvalue()
        self.assertEqual(0, code)
        self.assertIn("warn  size: the series is larger than 1 B", text)
        self.assertIn("may fail for dependent patches", text)
        self.assertIn("apply cleanly on their own", text)


class Check(Base):
    def test_check_fails_when_no_am_is_in_progress(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: no git am in progress", r.stdout)

    def test_check_fails_on_unmerged_paths(self):
        dst, _patch = self.am_conflict()
        r = guard(dst, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("ok    state: git am in progress", r.stdout)
        self.assertIn("info  patch: 1/1 feat: one", r.stdout)
        self.assertIn("info  inspect: git am --show-current-patch=diff", r.stdout)
        self.assertIn("FAIL  conflicts: 1 unmerged path(s)", r.stdout)
        self.assertIn("info  conflict: a.txt (both modified)", r.stdout)

    def test_check_fails_on_staged_conflict_markers(self):
        dst, _patch = self.am_conflict()
        git(dst, "add", "--", "a.txt")
        r = guard(dst, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("ok    conflicts: none unmerged", r.stdout)
        self.assertIn("FAIL  markers: 2 conflict marker line(s) staged", r.stdout)
        self.assertIn("info  marker: a.txt:1:<<<<<<< HEAD", r.stdout)
        self.assertIn("info  marker: a.txt:5:>>>>>>> feat: one", r.stdout)

    def test_check_passes_once_resolved_and_staged(self):
        dst, _patch = self.am_conflict()
        before = git(dst, "rev-parse", "HEAD").stdout.strip()
        write_file(dst, "a.txt", "one\n")
        git(dst, "add", "--", "a.txt")
        r = guard(dst, "check")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    conflicts: none unmerged", r.stdout)
        self.assertIn("ok    markers: none staged", r.stdout)
        self.assertIn("info  next: GIT_EDITOR=true git am --continue", r.stdout)
        # the gate itself never commits or removes the am state
        self.assertEqual(before, git(dst, "rev-parse", "HEAD").stdout.strip())
        self.assertTrue(os.path.isfile(os.path.join(dst, ".git", "rebase-apply", "applying")))
        r = run(["git", "am", "--continue"], dst, env={"GIT_EDITOR": "true"})
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(dst, "log", "-1", "--format=%an|%s")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("T|feat: one", r.stdout.strip())

    def test_check_warns_when_am_stopped_without_conflicts(self):
        patch = self.apply_src_patch()
        dst = self.fresh_repo()
        commit_in(dst, "a.txt", "conflicting\n", "local change")
        r = git(dst, "am", patch)
        self.assertNotEqual(0, r.returncode, "plain git am should fail on a context mismatch")
        r = guard(dst, "check")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    conflicts: none unmerged", r.stdout)
        self.assertIn("warn  staged changes: none; git am --continue fails", r.stdout)
        self.assertIn("git am --allow-empty", r.stdout)
        self.assertIn("git am --skip", r.stdout)
        self.assertIn("git am --abort", r.stdout)
        r = guard(dst, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  am in progress: patch 1/1 feat: one", r.stdout)

    def test_check_warns_on_an_empty_patch(self):
        self.empty_commit("feat: empty")
        patch = self.patches_for(os.path.join(self.tmp, "patches"), "-1")[0]
        dst = self.fresh_repo(base=False)
        git(dst, "commit", "-q", "--allow-empty", "-m", "chore: init")
        r = git(dst, "am", patch)
        self.assertNotEqual(0, r.returncode, "git am should stop on an empty patch")
        r = guard(dst, "check")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  patch: 1/1 feat: empty", r.stdout)
        self.assertIn("warn  staged changes: none", r.stdout)
        self.assertIn("git am --allow-empty", r.stdout)

    def test_check_does_not_mistake_rebase_apply_for_am(self):
        self.commit("a.txt", "base\n", "chore: base")
        r = git(self.tmp, "switch", "-q", "-c", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        self.commit("a.txt", "topic\n", "topic change")
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.commit("a.txt", "main\n", "main change")
        r = git(self.tmp, "rebase", "--apply", "topic")
        self.assertNotEqual(0, r.returncode, "rebase should stop on a conflict")
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, ".git", "rebase-apply")))
        r = guard(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  state: no git am in progress; rebase is in progress", r.stdout)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  operation in progress: rebase", r.stdout)
        git(self.tmp, "rebase", "--abort")


class Parsing(unittest.TestCase):
    def test_patch_kind_distinguishes_mailbox_diff_and_unknown(self):
        mailbox = (b"From abcdef1234567 Mon Sep 17 00:00:00 2001\n"
                   b"From: T <t@example.com>\nSubject: [PATCH] x\n\n---\n")
        self.assertEqual("mailbox", patch_guard.patch_kind(mailbox))
        self.assertEqual("diff", patch_guard.patch_kind(b"diff --git a/a b/a\n"))
        self.assertEqual("diff", patch_guard.patch_kind(b"--- a/a\n+++ b/a\n@@ -1 +1 @@\n"))
        self.assertEqual("unknown", patch_guard.patch_kind(b"just text\n"))

    def test_parse_mailbox_reads_subjects_authors_and_folded_headers(self):
        text = (
            "From abcdef1234567 Mon Sep 17 00:00:00 2001\r\n"
            "From: Ada Lovelace <ada@example.com>\r\n"
            "Subject: [PATCH 1/2] feat: long\r\n"
            " subject\r\n"
            "\r\n"
            "body\r\n"
            "-- \r\n"
            "2.56.1\r\n"
            "From 1234567abcdef Mon Sep 17 00:00:00 2001\n"
            "From: Bob <bob@example.com>\n"
            "Subject: [PATCH 2/2] fix: two\n"
            "\n"
            "body\n"
        )
        messages = patch_guard.parse_mailbox(text)
        self.assertEqual(2, len(messages))
        self.assertEqual("abcdef1234567", messages[0][0])
        self.assertEqual("[PATCH 1/2] feat: long subject", messages[0][1])
        self.assertEqual("Ada Lovelace <ada@example.com>", messages[0][2])
        self.assertEqual("1234567abcdef", messages[1][0])
        self.assertEqual("[PATCH 2/2] fix: two", messages[1][1])
        self.assertEqual("Bob <bob@example.com>", messages[1][2])

    def test_parse_mailbox_handles_a_missing_subject(self):
        text = ("From abcdef1234567 Mon Sep 17 00:00:00 2001\n"
                "From: T <t@example.com>\n\nbody\n")
        self.assertEqual([("abcdef1234567", "(no subject)", "T <t@example.com>")],
                         patch_guard.parse_mailbox(text))

    def test_parse_numstat_and_error_lines(self):
        rows = patch_guard.parse_numstat("1\t1\ta.txt\n-\t-\tb.bin\nbad line\n")
        self.assertEqual([("1", "1", "a.txt"), ("-", "-", "b.bin")], rows)
        self.assertEqual(["error: a: patch does not apply"],
                         patch_guard.error_lines("warning: x\nerror: a: patch does not apply\n\r\n"))
        self.assertEqual(["error: one", "error: two"],
                         patch_guard.error_lines("error: one\nerror: two\nerror: three\n", 2))
        self.assertEqual(["plain failure"], patch_guard.error_lines("\nplain failure\nmore\n"))
        self.assertEqual([], patch_guard.error_lines(""))
        self.assertEqual("error: one", patch_guard.first_error("error: one\nerror: two\n"))
        self.assertEqual("", patch_guard.first_error(""))

    def test_classify_stages(self):
        self.assertEqual("both modified", patch_guard.classify_stages({1: "100644", 2: "100644",
                                                                      3: "100644"}))
        self.assertEqual("added by both", patch_guard.classify_stages({2: "100644", 3: "100644"}))
        self.assertEqual("deleted by them", patch_guard.classify_stages({1: "100644", 2: "100644"}))
        self.assertEqual("deleted by us", patch_guard.classify_stages({1: "100644", 3: "100644"}))
        self.assertEqual("unmerged", patch_guard.classify_stages({2: "100644"}))

    def test_human_size_formats_boundaries(self):
        self.assertEqual("0 B", patch_guard.human_size(0))
        self.assertEqual("1023 B", patch_guard.human_size(1023))
        self.assertEqual("1.0 KiB", patch_guard.human_size(1024))
        self.assertEqual("1.0 MiB", patch_guard.human_size(1024 * 1024))
        self.assertEqual("1.0 GiB", patch_guard.human_size(1024 ** 3))

    def test_combined_patch_bytes_adds_a_final_newline(self):
        tmp = tempfile.mkdtemp()
        try:
            one = os.path.join(tmp, "one.patch")
            two = os.path.join(tmp, "two.patch")
            with open(one, "wb") as fh:
                fh.write(b"one")
            with open(two, "wb") as fh:
                fh.write(b"two\n")
            self.assertEqual(b"one\ntwo\n", patch_guard.combined_patch_bytes([one, two]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
