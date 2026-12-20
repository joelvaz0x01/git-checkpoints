#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""`checkpoint.py commit`: message gate, hygiene, passthrough options and repository config."""
import os
import shutil
import tempfile
import unittest

from support import Repo, cp, git


class Commit(Repo):
    def staged(self, name="a.txt", text="1\n"):
        self.write(name, text)
        git(self.tmp, "add", name)

    def log_count(self):
        r = git(self.tmp, "rev-list", "--count", "HEAD")
        return int(r.stdout.strip()) if r.returncode == 0 else 0

    def test_good_message_from_file_removes_draft(self):
        self.staged()
        path = git(self.tmp, "rev-parse", "--git-path", "CHECKPOINT_MSG").stdout.strip()
        self.write(path, "docs: add the first file\n\nWhy.\n")
        r = cp(self.tmp, "commit", "-F", path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.log_count(), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, path)))
        self.assertIn("a.txt", r.stdout)

    def test_message_file_outside_draft_path_warns_and_is_preserved(self):
        self.staged()
        path = os.path.join(self.tmp, "draft-outside.txt")
        self.write("draft-outside.txt", "docs: add the first file\n\nWhy: outside draft path.\n")
        r = cp(self.tmp, "commit", "-F", path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not the draft path", r.stdout)
        self.assertIn("checkpoint.py draft-path", r.stdout)
        self.assertIn("left in place", r.stdout)
        self.assertTrue(os.path.isfile(path))

    def test_message_file_inside_git_but_not_the_draft_path_is_preserved(self):
        self.staged()
        path = os.path.join(self.tmp, ".git", "USER_MESSAGE")
        with open(path, "w") as fh:
            fh.write("docs: add the first file\n\nWhy: user file inside git dir.\n")
        r = cp(self.tmp, "commit", "-F", path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("not the draft path", r.stdout)
        self.assertTrue(os.path.isfile(path))

    def test_bad_message_commits_nothing(self):
        self.staged()
        r = cp(self.tmp, "commit", "-m", "Added a file.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rejected", r.stdout)
        self.assertEqual(self.log_count(), 0)

    def test_warning_blocks_because_strict(self):
        self.staged()
        r = cp(self.tmp, "commit", "-m", "feat: add file")           # LK08: no body
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.log_count(), 0)

    def test_stdin_message(self):
        self.staged()
        r = cp(self.tmp, "commit", "-F", "-", input_text="docs: add the first file\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_blocked_git_options(self):
        self.staged()
        for opt in (["--no-verify"], ["-n"], ["-s"], ["--signoff"], ["-sn"], ["--no-gpg-sign"],
                    ["--trailer", "X: y"], ["-m", "other"]):
            r = cp(self.tmp, "commit", "-m", "docs: add the first file", "--", *opt)
            self.assertEqual(r.returncode, 2, opt)
            self.assertIn("refusing", r.stderr)
        self.assertEqual(self.log_count(), 0)

    def test_options_that_could_change_what_was_scanned_are_refused(self):
        self.staged()
        self.write("spec", "a.txt\n")
        # --dry-run would "verify" the previous commit; pathspecs/patches would commit unscanned content;
        # an abbreviated long option must not slip through an allowlist.
        for opt in (["--dry-run"], ["--pathspec-from-file=spec"], ["--pathspec-file-nul=spec"],
                    ["-p"], ["--patch"], ["--interactive"], ["--no-verif"]):
            r = cp(self.tmp, "commit", "-m", "docs: add the first file", "--", *opt)
            self.assertEqual(r.returncode, 2, opt)
            self.assertIn("refusing", r.stderr)
        self.assertEqual(self.log_count(), 0)

    @unittest.skipUnless(os.name == "posix", "fake git wrapper is a POSIX script")
    def test_a_commit_that_does_not_move_head_is_not_reported_as_success(self):
        self.write("a.txt", "1\n")
        self.commit_all()
        before = self.head()
        self.write("a.txt", "2\n")
        git(self.tmp, "add", "a.txt")
        real = shutil.which("git")
        fake_bin = tempfile.mkdtemp()
        try:
            fake = os.path.join(fake_bin, "git")
            with open(fake, "w") as fh:
                fh.write('#!/bin/sh\nif [ "$1" = commit ]; then exit 0; fi\nexec "%s" "$@"\n' % real)
            os.chmod(fake, 0o755)
            r = cp(self.tmp, "commit", "-m", "docs: change a line", env={"PATH": fake_bin + os.pathsep
                                                                        + os.environ.get("PATH", "")})
        finally:
            shutil.rmtree(fake_bin, ignore_errors=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HEAD did not move", r.stdout)
        self.assertEqual(self.head(), before)

    def test_allowed_passthrough(self):
        r = cp(self.tmp, "commit", "-m", "docs: record an empty checkpoint", "--", "--allow-empty")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_amend_of_tagged_commit_refused(self):
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "docs: add the first file").returncode, 0)
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        before = self.head()
        r = cp(self.tmp, "commit", "-m", "docs: reword the first file", "--", "--amend")
        self.assertEqual(r.returncode, 2)
        self.assertIn("tag", r.stderr)
        self.assertEqual(self.head(), before)

    def test_fixes_trailer_is_verified(self):
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "feat: add the flag\n\nWhy.\nTested.").returncode, 0)
        sha = git(self.tmp, "rev-parse", "--short=12", "HEAD").stdout.strip()
        self.staged("b.txt")
        bad = 'fix(io): stop the leak\n\nWhy.\n\nFixes: %s ("feat: another subject")' % sha
        self.assertEqual(cp(self.tmp, "commit", "-m", bad).returncode, 1)
        good = 'fix(io): stop the leak\n\nWhy.\n\nFixes: %s ("feat: add the flag")' % sha
        r = cp(self.tmp, "commit", "-m", good)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_repo_config_is_honoured(self):
        self.write(".commit-lint.json", '{"types": ["chore"]}')
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "docs: add the first file").returncode, 1)
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: add the first file").returncode, 0)

    def test_windows_style_message_files_commit_without_bom_or_nuls(self):
        for name, data in (("bom", b"\xef\xbb\xbfdocs: add the first file\r\n\r\nWhy: bom.\r\n"),
                           ("utf16", "docs: add the first file\n\nWhy: utf16.\n".encode("utf-16"))):
            self.staged("%s.txt" % name, name)
            path = os.path.join(self.tmp, "draft-%s.txt" % name)
            with open(path, "wb") as fh:
                fh.write(data)
            r = cp(self.tmp, "commit", "-F", path)
            self.assertEqual(r.returncode, 0, "%s: %s%s" % (name, r.stdout, r.stderr))
            raw = git(self.tmp, "log", "-1", "--format=%B").stdout
            self.assertTrue(raw.startswith("docs: add the first file"), repr(raw))
            self.assertNotIn("\ufeff", raw)
            self.assertNotIn("\x00", raw)

    def test_hook_rejection_reported(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "commit-msg")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        self.staged()
        r = cp(self.tmp, "commit", "-m", "docs: add the first file")
        self.assertEqual(r.returncode, 1)
        self.assertIn("hook", r.stdout)

    @unittest.skipUnless(os.name == "posix", "hook is a POSIX script")
    def test_a_hook_that_adds_a_credential_file_is_not_trusted(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "pre-commit")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nprintf 'TOKEN=x\\n' > .env\ngit add .env\n")
        os.chmod(hook, 0o755)
        self.staged()
        r = cp(self.tmp, "commit", "-m", "docs: add the first file")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("the commit EXISTS", r.stdout)
        self.assertIn("environment file", r.stdout)
        tree = git(self.tmp, "ls-tree", "-r", "--name-only", "HEAD").stdout
        self.assertIn(".env", tree)  # the hook really changed what was committed
