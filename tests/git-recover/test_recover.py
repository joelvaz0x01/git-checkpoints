#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""recover: doctor, lost, blobs, find, show, rescue, file, blob and verify.

Every test runs the real CLI in a throwaway repository, because recovery is
about what Git actually keeps: an in-process test would not exercise the
reflog, fsck or the object database.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds the skill's scripts directory to sys.path

SKILL = skill("git-recover")
SCRIPT = os.path.join(SKILL, "scripts", "recover.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import recover  # noqa: E402


def rec(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, name, text, msg=None):
        self.write(name, text)
        git(self.tmp, "add", "--", name)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + name)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()

    def remove(self, name):
        git(self.tmp, "rm", "-q", "--", name)
        r = git(self.tmp, "commit", "-q", "-m", "refactor: drop " + name)
        self.assertEqual(0, r.returncode, r.stderr)

    def reset_hard(self, ref="HEAD~1"):
        r = git(self.tmp, "reset", "-q", "--hard", ref)
        self.assertEqual(0, r.returncode, r.stderr)


class Lost(Base):
    def test_lost_finds_the_commit_a_reset_removed(self):
        self.commit("a.txt", "a\n")
        lost = self.commit("b.txt", "b\n", "feat: work worth keeping")
        self.reset_hard()
        r = rec(self.tmp, "lost")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn(lost[:12], r.stdout)
        self.assertIn("work worth keeping", r.stdout)

    def test_lost_ignores_reachable_commits(self):
        self.commit("a.txt", "a\n")
        r = rec(self.tmp, "lost")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no lost commits", r.stdout)

    def test_lost_limit_and_remainder(self):
        self.commit("a.txt", "a\n")
        for n in range(3):
            self.commit("f%d.txt" % n, "x\n", "feat: change %d" % n)
        self.reset_hard("HEAD~3")
        r = rec(self.tmp, "lost", "--limit", "1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("3 lost commits", r.stdout)
        self.assertIn("2 more", r.stdout)


class Find(Base):
    def test_find_names_the_deleting_commit_and_the_parent(self):
        self.commit("doomed.txt", "alpha\nbeta\n")
        self.remove("doomed.txt")
        r = rec(self.tmp, "find", "doomed.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refactor: drop doomed.txt", r.stdout)
        self.assertIn("^:doomed.txt", r.stdout)

    def test_find_unknown_path_fails_without_a_traceback(self):
        self.commit("a.txt", "a\n")
        r = rec(self.tmp, "find", "never-existed.txt")
        self.assertEqual(1, r.returncode)
        self.assertIn("ever touched", r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    def test_find_quotes_paths_in_next_commands(self):
        self.commit("notes;touch marker.txt", "x\n")
        self.remove("notes;touch marker.txt")
        r = rec(self.tmp, "find", "notes;touch marker.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("'notes;touch marker.txt'", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "marker.txt")))


class Show(Base):
    def test_show_does_not_run_a_textconv_helper(self):
        self.commit("a.txt", "a\n")
        self.write(".gitattributes", "* diff=foo\n")
        self.commit(".gitattributes", "* diff=foo\n", "chore: add attributes")
        marker = os.path.join(self.tmp, "textconv-ran")
        git(self.tmp, "config", "set", "diff.foo.textconv", "sh -c 'touch %s; cat'" % marker)
        r = rec(self.tmp, "show", "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertFalse(os.path.exists(marker), "show ran the repository's textconv helper")

    def test_show_reports_refs_and_the_reflog(self):
        sha = self.commit("a.txt", "a\n")
        r = rec(self.tmp, "show", sha[:8])
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refs: main", r.stdout)
        self.assertIn("reflog: an entry still names it", r.stdout)

    def test_show_rejects_a_non_commit(self):
        self.commit("a.txt", "a\n")
        blob = git(self.tmp, "rev-parse", "HEAD:a.txt").stdout.strip()
        r = rec(self.tmp, "show", blob)
        self.assertEqual(1, r.returncode)
        self.assertIn("is not a commit", r.stderr)


class Rescue(Base):
    def test_rescue_creates_a_branch_without_checking_it_out(self):
        self.commit("a.txt", "a\n")
        lost = self.commit("b.txt", "b\n")
        self.reset_hard()
        r = rec(self.tmp, "rescue", lost)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("created recover/", r.stdout)
        tip = git(self.tmp, "rev-parse", "recover/" + lost[:12]).stdout.strip()
        self.assertEqual(lost, tip)
        head = git(self.tmp, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.assertEqual("main", head)

    def test_rescue_refuses_an_existing_branch(self):
        sha = self.commit("a.txt", "a\n")
        git(self.tmp, "branch", "kept", sha)
        r = rec(self.tmp, "rescue", sha, "--branch", "kept")
        self.assertEqual(1, r.returncode)
        self.assertIn("already exists", r.stderr)

    def test_rescue_rejects_an_invalid_branch_name(self):
        sha = self.commit("a.txt", "a\n")
        r = rec(self.tmp, "rescue", sha, "--branch", "bad..name")
        self.assertEqual(2, r.returncode)
        self.assertIn("not a valid branch name", r.stderr)

    def test_rescue_says_when_nothing_was_lost(self):
        sha = self.commit("a.txt", "a\n")
        r = rec(self.tmp, "rescue", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("HEAD already reaches", r.stdout)

    def test_rescue_quotes_branch_names_in_next_commands(self):
        sha = self.commit("a.txt", "a\n")
        r = rec(self.tmp, "rescue", sha, "--branch", "keep;x")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("git switch 'keep;x'", r.stdout)
        self.assertIn("git branch -D 'keep;x'", r.stdout)


class Files(Base):
    def test_file_restores_a_deleted_path_from_its_parent(self):
        self.commit("doomed.txt", "alpha\nbeta\n")
        self.remove("doomed.txt")
        r = rec(self.tmp, "file", "HEAD~1", "doomed.txt", "--to", "recovered/doomed.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        with open(os.path.join(self.tmp, "recovered", "doomed.txt")) as fh:
            self.assertEqual("alpha\nbeta\n", fh.read())

    def test_file_refuses_to_overwrite(self):
        self.commit("a.txt", "a\n")
        self.write("taken.txt", "mine\n")
        r = rec(self.tmp, "file", "HEAD", "a.txt", "--to", "taken.txt")
        self.assertEqual(1, r.returncode)
        self.assertIn("refusing to overwrite", r.stderr)
        with open(os.path.join(self.tmp, "taken.txt")) as fh:
            self.assertEqual("mine\n", fh.read())

    def test_file_rejects_a_symlink_entry(self):
        os.symlink("a.txt", os.path.join(self.tmp, "link.txt"))
        git(self.tmp, "add", "link.txt")
        git(self.tmp, "commit", "-q", "-m", "chore: add a link")
        r = rec(self.tmp, "file", "HEAD", "link.txt", "--to", "recovered/link.txt")
        self.assertEqual(1, r.returncode)
        self.assertIn("symlink", r.stderr)

    def test_file_refuses_to_write_through_a_symlinked_directory(self):
        self.commit("a.txt", "a\n")
        outside = tempfile.mkdtemp()
        try:
            os.symlink(outside, os.path.join(self.tmp, "out"))
            r = rec(self.tmp, "file", "HEAD", "a.txt", "--to", "out/a.txt")
            self.assertEqual(2, r.returncode)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(outside, "a.txt")))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_file_rejects_a_destination_outside_the_repository(self):
        self.commit("a.txt", "a\n")
        r = rec(self.tmp, "file", "HEAD", "a.txt", "--to", "../escape.txt")
        self.assertEqual(2, r.returncode)
        self.assertIn("outside the repository", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "..", "escape.txt")))

    def test_file_restores_a_non_ascii_path_without_ls_tree_quoting(self):
        name = "caf\u00e9 notes.txt"
        self.commit(name, "content\n")
        self.remove(name)
        r = rec(self.tmp, "file", "HEAD~1", name)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        target = os.path.join(self.tmp, "recovered", name)
        with open(target, encoding="utf-8") as fh:
            self.assertEqual("content\n", fh.read())
        self.assertIn(name, r.stdout)

    @unittest.skipUnless(os.name == "posix", "newlines in filenames are POSIX-only")
    def test_file_restores_a_path_containing_a_newline(self):
        name = "line\nbreak.txt"
        self.commit(name, "newline\n")
        self.remove(name)
        r = rec(self.tmp, "file", "HEAD~1", name)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        target = os.path.join(self.tmp, "recovered", name)
        with open(target, encoding="utf-8") as fh:
            self.assertEqual("newline\n", fh.read())

    def test_file_rejects_destinations_inside_git(self):
        self.commit("a.txt", "a\n")
        gitdir = git(self.tmp, "rev-parse", "--absolute-git-dir").stdout.strip()
        for dest in (".git/restored.txt", os.path.join(gitdir, "restored.txt"), ".GIT/restored.txt"):
            r = rec(self.tmp, "file", "HEAD", "a.txt", "--to", dest)
            self.assertEqual(2, r.returncode, dest + ": " + r.stderr)
            self.assertIn("git", r.stderr)
        self.assertFalse(os.path.lexists(os.path.join(gitdir, "restored.txt")))

    def test_file_rejects_the_actual_git_directory_of_a_linked_worktree(self):
        self.commit("a.txt", "a\n")
        linked = os.path.join(self.tmp, "linked")
        r = git(self.tmp, "worktree", "add", "-q", linked, "-b", "linked")
        self.assertEqual(0, r.returncode, r.stderr)
        actual = git(linked, "rev-parse", "--absolute-git-dir").stdout.strip()
        dest = os.path.join(actual, "restored.txt")
        r = rec(linked, "file", "HEAD", "a.txt", "--to", dest)
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(dest))

    def test_file_refuses_a_symlinked_destination_existing_or_dangling(self):
        self.commit("a.txt", "a\n")
        outside = tempfile.mkdtemp()
        try:
            for target_name in ("existing.txt", "missing.txt"):
                target = os.path.join(outside, target_name)
                if target_name == "existing.txt":
                    with open(target, "w", encoding="utf-8") as fh:
                        fh.write("keep\n")
                link = os.path.join(self.tmp, "taken-" + target_name)
                try:
                    os.symlink(target, link)
                except (OSError, NotImplementedError):
                    self.skipTest("symlinks are not available")
                r = rec(self.tmp, "file", "HEAD", "a.txt", "--to", os.path.basename(link))
                self.assertEqual(2, r.returncode, r.stdout + r.stderr)
                self.assertIn("symlink", r.stderr)
                if target_name == "existing.txt":
                    with open(target, encoding="utf-8") as fh:
                        self.assertEqual("keep\n", fh.read())
                else:
                    self.assertFalse(os.path.exists(target))
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class Blobs(Base):
    def test_blobs_lists_content_that_was_staged_then_discarded(self):
        self.commit("a.txt", "a\n")
        self.write("scratch.txt", "staged but never committed\n")
        git(self.tmp, "add", "scratch.txt")
        self.reset_hard("HEAD")
        r = rec(self.tmp, "blobs")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("staged but never committed", r.stdout)

    def test_blob_writes_the_content_and_refuses_a_second_copy(self):
        self.commit("a.txt", "a\n")
        self.write("scratch.txt", "hello from the index\n")
        git(self.tmp, "add", "scratch.txt")
        self.reset_hard("HEAD")
        sha = rec(self.tmp, "blobs").stdout.splitlines()[1].split()[0]
        full = git(self.tmp, "rev-parse", sha).stdout.strip()
        r = rec(self.tmp, "blob", full, "--to", "recovered/scratch.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        with open(os.path.join(self.tmp, "recovered", "scratch.txt")) as fh:
            self.assertEqual("hello from the index\n", fh.read())
        again = rec(self.tmp, "blob", full, "--to", "recovered/scratch.txt")
        self.assertEqual(1, again.returncode)
        self.assertIn("refusing to overwrite", again.stderr)

    def test_blob_refuses_to_write_through_a_symlinked_directory(self):
        self.commit("a.txt", "a\n")
        self.write("scratch.txt", "staged\n")
        git(self.tmp, "add", "scratch.txt")
        self.reset_hard("HEAD")
        sha = rec(self.tmp, "blobs").stdout.splitlines()[1].split()[0]
        full = git(self.tmp, "rev-parse", sha).stdout.strip()
        outside = tempfile.mkdtemp()
        try:
            os.symlink(outside, os.path.join(self.tmp, "out"))
            r = rec(self.tmp, "blob", full, "--to", "out/scratch.txt")
            self.assertEqual(2, r.returncode)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(outside, "scratch.txt")))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_blob_rejects_an_object_over_the_size_limit(self):
        big = os.path.join(self.tmp, "big.bin")
        with open(big, "wb") as fh:
            fh.write(b"x" * (recover.MAX_BLOB_BYTES + 1))
        sha = git(self.tmp, "hash-object", "-w", "big.bin").stdout.strip()
        r = rec(self.tmp, "blob", sha, "--to", "recovered/big.bin")
        self.assertEqual(1, r.returncode)
        self.assertIn("over the", r.stderr)

    def test_blob_rejects_git_directory_and_symlink_destinations(self):
        self.commit("a.txt", "a\n")
        self.write("scratch.txt", "staged\n")
        git(self.tmp, "add", "scratch.txt")
        self.reset_hard("HEAD")
        sha = rec(self.tmp, "blobs").stdout.splitlines()[1].split()[0]
        full = git(self.tmp, "rev-parse", sha).stdout.strip()
        r = rec(self.tmp, "blob", full, "--to", ".git/restored.txt")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("inside .git", r.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, ".git", "restored.txt")))

        outside = tempfile.mkdtemp()
        try:
            victim = os.path.join(outside, "created.txt")
            link = os.path.join(self.tmp, "taken.bin")
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            r = rec(self.tmp, "blob", full, "--to", "taken.bin")
            self.assertEqual(2, r.returncode, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(victim))
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class Verify(Base):
    def test_verify_passes_for_a_matching_tree(self):
        sha = self.commit("a.txt", "a\n")
        git(self.tmp, "branch", "kept", sha)
        r = rec(self.tmp, "verify", "kept", "--branch", "kept", "--matches", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("identical trees", r.stdout)

    def test_verify_fails_when_the_branch_moved(self):
        first = self.commit("a.txt", "a\n")
        second = self.commit("b.txt", "b\n")
        git(self.tmp, "branch", "kept", first)
        r = rec(self.tmp, "verify", "kept", "--branch", "kept", "--matches", second)
        self.assertEqual(1, r.returncode)
        self.assertIn("differ", r.stdout)


class Doctor(Base):
    def test_doctor_reports_the_reflog_and_gc_settings(self):
        self.commit("a.txt", "a\n")
        r = rec(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("reflog", r.stdout)
        self.assertIn("gc.reflogExpire", r.stdout)
        self.assertIn("gc.pruneExpire", r.stdout)

    def test_doctor_in_a_linked_worktree_finds_its_head_reflog(self):
        self.commit("a.txt", "a\n")
        linked = os.path.join(self.tmp, "linked")
        r = git(self.tmp, "worktree", "add", "-q", linked, "-b", "linked")
        self.assertEqual(0, r.returncode, r.stderr)
        r = rec(linked, "doctor")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("FAIL", r.stdout)
        self.assertIn("entries;", r.stdout)


class Cli(Base):
    def test_version_and_help(self):
        r = rec(self.tmp, "--version")
        self.assertEqual(0, r.returncode)
        self.assertIn("recover.py " + recover.VERSION, r.stdout)
        r = rec(self.tmp, "--help")
        self.assertEqual(0, r.returncode)
        self.assertIn("rescue", r.stdout)

    def test_no_command_prints_help_and_exits_2(self):
        r = rec(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_unknown_command_exits_2(self):
        r = rec(self.tmp, "resurrect")
        self.assertEqual(2, r.returncode)
        self.assertNotIn("Traceback", r.stderr)

    def test_outside_a_repository_exits_2(self):
        outside = tempfile.mkdtemp()
        try:
            r = rec(outside, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
