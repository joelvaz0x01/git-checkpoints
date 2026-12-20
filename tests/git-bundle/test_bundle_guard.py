#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""bundle_guard: doctor, plan and verify.

Every test runs the real CLI in a throwaway repository with real bundles made
by git, because the behaviour being checked is Git's: which refs a create
exports, how prerequisites are reported, and what verify prints in a
repository that lacks them.
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-bundle")
SCRIPT = os.path.join(SKILL, "scripts", "bundle_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import bundle_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, rel, text, msg=None):
        self.write(rel, text)
        git(self.tmp, "add", "--", rel)
        r = git(self.tmp, "commit", "-q", "-m", msg or "feat: add " + rel)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def two_commits(self):
        first = self.commit("f.txt", "one\n", "commit one")
        second = self.commit("f.txt", "two\n", "commit two")
        return first, second

    def make_bundle(self, name, *args):
        path = os.path.join(self.tmp, name)
        r = git(self.tmp, "bundle", "create", path, *args)
        self.assertEqual(0, r.returncode, r.stderr)
        return path

    def fresh_repo(self):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        r = git(other, "init", "-q", "-b", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        return other


class Cli(Base):
    def test_version_and_missing_command(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("bundle_guard.py " + bundle_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "plan", "verify"}, set(bundle_guard.COMMANDS))
        args = bundle_guard.build_parser().parse_args(["plan", "--all"])
        self.assertTrue(args.all)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        try:
            for command in ("doctor", "plan", "verify"):
                extra = {"doctor": [], "plan": ["--all"], "verify": ["x.bundle"]}[command]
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
        self.assertIn("ok    bundle: git bundle supports", r.stdout)
        self.assertIn("on main", r.stdout)
        self.assertIn("ok    shallow: no", r.stdout)
        self.assertIn("1 branch(es), 0 tag(s)", r.stdout)
        self.assertIn("no *.bundle files", r.stdout)
        self.assertIn("objects and refs only", r.stdout)

    def test_doctor_reports_an_empty_repository(self):
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: no commits yet", r.stdout)

    def test_doctor_warns_on_detached_head(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: detached at", r.stdout)
        self.assertIn("export a branch or tag, not HEAD", r.stdout)

    def test_doctor_lists_existing_bundles_and_skips_symlinks(self):
        self.commit("a.txt", "a\n")
        self.make_bundle("backup.bundle", "--all")
        try:
            os.symlink("backup.bundle", os.path.join(self.tmp, "link.bundle"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  bundle: backup.bundle (", r.stdout)
        self.assertIn("warn  bundle: link.bundle is a symlink; skipped", r.stdout)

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

    def test_doctor_counts_remote_and_other_refs(self):
        self.commit("a.txt", "a\n")
        git(self.tmp, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.tmp, "update-ref", "refs/custom/x", "HEAD")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("1 branch(es), 0 tag(s), 1 remote-tracking, 1 other", r.stdout)


class Plan(Base):
    def test_plan_a_branch(self):
        first, second = self.two_commits()
        r = guard(self.tmp, "plan", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 2 commit(s),", r.stdout)
        self.assertIn("complete history", r.stdout)
        self.assertIn("refs/heads/main", r.stdout)
        self.assertIn("info  next: git bundle create repo.bundle main", r.stdout)
        self.assertIn("replace repo.bundle", r.stdout)

    def test_plan_reports_counts_and_no_warnings(self):
        self.two_commits()
        r = guard(self.tmp, "plan", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("RESULT: ok (0 failed, 0 warnings)", r.stdout)

    def test_plan_all_warns_about_hidden_refs(self):
        self.commit("f.txt", "one\n")
        self.write("f.txt", "dirty\n")
        r = git(self.tmp, "stash", "push", "-q", "-m", "s1")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "notes", "add", "-m", "a note")
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.tmp, "update-ref", "refs/custom/x", "HEAD")
        r = guard(self.tmp, "plan", "--all")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refs/remotes/origin/main is a remote-tracking ref", r.stdout)
        self.assertIn("refs/stash is a stash ref", r.stdout)
        self.assertIn("refs/notes/commits is a notes ref", r.stdout)
        self.assertIn("refs/custom/x is a ref outside refs/heads and refs/tags", r.stdout)
        self.assertIn("is included by --all", r.stdout)
        self.assertIn("info  next: git bundle create repo.bundle --all", r.stdout)

    def test_plan_range_reports_the_prerequisite(self):
        first, second = self.two_commits()
        r = guard(self.tmp, "plan", "main~1..main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 1 commit(s),", r.stdout)
        self.assertIn("1 commit(s): " + first[:12], r.stdout)
        self.assertIn("must already have them", r.stdout)
        self.assertIn("refs/heads/main", r.stdout)
        self.assertIn("git bundle create repo.bundle 'main~1..main'", r.stdout)

    def test_plan_bare_commit_is_blocked(self):
        sha = self.commit("a.txt", "a\n")
        r = guard(self.tmp, "plan", sha)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("names no ref", r.stdout)
        self.assertIn("no ref would be exported", r.stdout)
        self.assertIn("info  blocked:", r.stdout)
        self.assertNotIn("info  next:", r.stdout)

    def test_plan_nothing_is_a_usage_error(self):
        r = guard(self.tmp, "plan")
        self.assertEqual(2, r.returncode)
        self.assertIn("nothing to export", r.stderr)

    def test_plan_bad_revision_is_a_usage_error(self):
        r = guard(self.tmp, "plan", "does-not-exist")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot resolve these rev-list arguments", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_plan_option_like_and_control_arguments_are_rejected(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "plan", "--", "-main")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid revision", r.stderr)
        r = guard(self.tmp, "plan", "main\x01")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid revision", r.stderr)

    def test_plan_notes_a_detached_head(self):
        self.two_commits()
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "plan", "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("detached at", r.stdout)
        self.assertIn("name a branch or tag to export it", r.stdout)
        self.assertIn("ref: ", r.stdout)
        self.assertIn("HEAD", r.stdout)

    def test_plan_warns_on_a_shallow_clone(self):
        self.commit("a.txt", "a\n")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "shallow")
        r = git(other, "clone", "-q", "--depth", "1", "file://" + self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "plan", "--all")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shallow: shallow repository", r.stdout)

    def test_plan_exclusion_is_reported(self):
        self.two_commits()
        r = guard(self.tmp, "plan", "main", "^HEAD~1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  excluded: HEAD~1", r.stdout)


class Verify(Base):
    def test_verify_a_complete_bundle(self):
        self.two_commits()
        path = self.make_bundle("full.bundle", "--all")
        r = guard(self.tmp, "verify", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  file: ", r.stdout)
        self.assertIn("info  tip: ", r.stdout)
        self.assertIn("ok    verify: full.bundle is okay", r.stdout)
        self.assertIn("ok    history: complete; no prerequisite commits", r.stdout)
        self.assertIn("info  hash: sha1", r.stdout)
        self.assertIn("info  trust:", r.stdout)
        self.assertIn("info  next: git clone ", r.stdout)

    def test_verify_an_incremental_bundle_suggests_fetch_not_clone(self):
        self.two_commits()
        path = self.make_bundle("update.bundle", "HEAD~1..main")
        r = guard(self.tmp, "verify", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  prerequisites: 1 commit(s):", r.stdout)
        self.assertIn("info  next: git fetch ", r.stdout)
        self.assertIn("refs/heads/main:refs/heads/imported", r.stdout)
        self.assertNotIn("git clone", r.stdout)

    def test_verify_names_missing_prerequisites(self):
        first, _second = self.two_commits()
        path = self.make_bundle("update.bundle", "HEAD~1..HEAD")
        other = self.fresh_repo()
        r = guard(other, "verify", path)
        self.assertEqual(1, r.returncode, r.stderr)
        self.assertIn("FAIL  verify: error: Repository lacks these prerequisite commits:", r.stdout)
        self.assertIn("info  missing: " + first, r.stdout)
        self.assertIn("info  hint:", r.stdout)
        self.assertIn("info  tip: ", r.stdout)

    def test_verify_a_complete_bundle_in_an_empty_repository(self):
        self.two_commits()
        path = self.make_bundle("full.bundle", "main")
        other = self.fresh_repo()
        r = guard(other, "verify", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    verify: full.bundle is okay", r.stdout)

    def test_verify_rejects_a_corrupt_bundle(self):
        self.commit("a.txt", "a\n")
        self.write("bad.bundle", "this is not a bundle\n")
        r = guard(self.tmp, "verify", "bad.bundle")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  verify:", r.stdout)
        self.assertIn("does not look like a v2 or v3 bundle file", r.stdout)
        self.assertNotIn("Traceback", r.stdout)

    def test_verify_warns_about_a_custom_ref_tip(self):
        self.two_commits()
        git(self.tmp, "update-ref", "refs/custom/x", "HEAD")
        path = self.make_bundle("custom.bundle", "refs/custom/x")
        r = guard(self.tmp, "verify", path)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("refs/custom/x is a ref outside refs/heads and refs/tags", r.stdout)

    def test_verify_refuses_a_symlinked_bundle(self):
        self.commit("a.txt", "a\n")
        target = self.make_bundle("full.bundle", "--all")
        link = os.path.join(self.tmp, "link.bundle")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        r = guard(self.tmp, "verify", link)
        self.assertEqual(2, r.returncode)
        self.assertIn("refusing symlinked bundle", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_verify_rejects_a_directory(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "verify", self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("not a regular file", r.stderr)

    def test_verify_rejects_a_missing_file(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "verify", "missing.bundle")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot read bundle", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_verify_rejects_option_like_and_control_paths(self):
        self.commit("a.txt", "a\n")
        r = guard(self.tmp, "verify", "--", "-x.bundle")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid bundle path", r.stderr)
        r = guard(self.tmp, "verify", "bad\x01.bundle")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid bundle path", r.stderr)

    def test_verify_warns_about_oversized_files(self):
        self.commit("a.txt", "a\n")
        self.write("big.bundle", "not a bundle\n")
        old_limit = bundle_guard.MAX_BUNDLE_BYTES
        old_cwd = os.getcwd()
        out = io.StringIO()
        try:
            bundle_guard.MAX_BUNDLE_BYTES = 1
            os.chdir(self.tmp)
            with contextlib.redirect_stdout(out):
                code = bundle_guard.main(["verify", "big.bundle"])
        finally:
            bundle_guard.MAX_BUNDLE_BYTES = old_limit
            os.chdir(old_cwd)
        self.assertEqual(1, code)
        self.assertIn("warn  size: bundle is larger than 1 B", out.getvalue())


class Parsing(unittest.TestCase):
    def test_parse_verify_reads_prerequisites_and_algorithm(self):
        text = (
            "repo.bundle is okay\n"
            "The bundle contains this ref:\n"
            "0ac398edaa7f3237d540706abe4a7508ae95c028 refs/heads/main\n"
            "The bundle requires this ref:\n"
            "2e1ad7352c618c3523e09ea05a746956b4b6c820 \n"
            "The bundle uses this hash algorithm: sha1\n"
        )
        prereqs, complete, algorithm = bundle_guard.parse_verify(text)
        self.assertEqual(["2e1ad7352c618c3523e09ea05a746956b4b6c820"], prereqs)
        self.assertFalse(complete)
        self.assertEqual("sha1", algorithm)

    def test_parse_verify_reads_a_complete_history(self):
        text = ("The bundle records a complete history.\n"
                "The bundle uses this hash algorithm: sha256\n")
        prereqs, complete, algorithm = bundle_guard.parse_verify(text)
        self.assertEqual([], prereqs)
        self.assertTrue(complete)
        self.assertEqual("sha256", algorithm)

    def test_split_range_returns_the_positive_sides(self):
        self.assertEqual(["b"], bundle_guard.split_range("a..b"))
        self.assertEqual(["HEAD"], bundle_guard.split_range("a.."))
        self.assertEqual(["a", "b"], bundle_guard.split_range("a...b"))
        self.assertEqual(["main"], bundle_guard.split_range("main"))

    def test_classify_ref_flags_hidden_refs(self):
        self.assertIsNone(bundle_guard.classify_ref("refs/heads/main"))
        self.assertIsNone(bundle_guard.classify_ref("refs/tags/v1"))
        self.assertIsNone(bundle_guard.classify_ref("HEAD"))
        self.assertEqual("remote-tracking ref",
                         bundle_guard.classify_ref("refs/remotes/origin/main"))
        self.assertEqual("stash ref", bundle_guard.classify_ref("refs/stash"))
        self.assertEqual("notes ref", bundle_guard.classify_ref("refs/notes/commits"))
        self.assertEqual("bisect ref", bundle_guard.classify_ref("refs/bisect/bad"))
        self.assertEqual("ref outside refs/heads and refs/tags",
                         bundle_guard.classify_ref("refs/custom/x"))

    def test_human_size_formats_boundaries(self):
        self.assertEqual("0 B", bundle_guard.human_size(0))
        self.assertEqual("1023 B", bundle_guard.human_size(1023))
        self.assertEqual("1.0 KiB", bundle_guard.human_size(1024))
        self.assertEqual("1.0 MiB", bundle_guard.human_size(1024 * 1024))
        self.assertEqual("1.0 GiB", bundle_guard.human_size(1024 ** 3))


if __name__ == "__main__":
    unittest.main()
