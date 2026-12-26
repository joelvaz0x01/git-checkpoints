#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Realistic setups: odd paths, subdirectories, worktrees, hooks, signing and encodings."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from support import CP, ENV, MSG, Repo, SCRIPTS, SKILL, cp, git, run


class Environments(Repo):
    """Awkward but realistic setups: odd paths, subdirectories, worktrees, hooks, signing, encodings."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "set", "user.name", "T")
        git(self.tmp, "config", "set", "user.email", "t@example.com")

    def test_skill_and_repo_paths_with_spaces_and_non_ascii(self):
        skill = os.path.join(tempfile.mkdtemp(), "dir with spaces \u00fcn\u00ef", "git-checkpoints")
        try:
            shutil.copytree(SKILL, skill, ignore=shutil.ignore_patterns("__pycache__"))
            script = os.path.join(skill, "scripts", "checkpoint.py")
            weird = os.path.join(self.tmp, "r\u00e9po with spaces")
            os.makedirs(weird)
            git(weird, "init", "-q", "-b", "main")
            self.write("r\u00e9po with spaces/caf\u00e9 \u65e5\u672c.py", "x = 1\n")
            git(weird, "add", "-A")
            r = run([sys.executable, script, "commit", "-m", MSG], weird)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            rules = run([sys.executable, script, "agent-rules"], weird).stdout
            self.assertIn('python3 "%s/scripts/checkpoint.py"' % skill.replace(os.sep, "/"), rules)
        finally:
            shutil.rmtree(os.path.dirname(os.path.dirname(skill)), ignore_errors=True)

    def test_everything_works_from_a_subdirectory(self):
        self.write("a/b/f.py", "x = 1\n")
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        git(self.tmp, "add", "-A")
        sub = os.path.join(self.tmp, "a", "b")
        r = cp(sub, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(self.tmp, "show", "--name-only", "--format=", "HEAD").stdout.split(),
                         ["CMakeLists.txt", "a/b/f.py"])
        for cmd in (["gates"], ["doctor"], ["secrets"], ["release-check", "1.1.0", "--tag-only"]):
            r = cp(sub, *cmd)
            self.assertEqual(r.returncode, 0, "%s: %s%s" % (cmd, r.stdout, r.stderr))

    def test_linked_worktree(self):
        self.write("a.txt", "1")
        self.commit_all()
        wt = os.path.join(tempfile.mkdtemp(), "wt")
        try:
            self.assertEqual(git(self.tmp, "worktree", "add", "-q", wt, "-b", "wt").returncode, 0)
            with open(os.path.join(wt, "w.py"), "w") as fh:
                fh.write("w = 1\n")
            git(wt, "add", "w.py")
            draft = git(wt, "rev-parse", "--git-path", "CHECKPOINT_MSG").stdout.strip()
            full = draft if os.path.isabs(draft) else os.path.join(wt, draft)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write("chore(wt): add the worktree file\n\nWhy: test.\n")
            r = cp(wt, "commit", "-F", draft)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(full))
            self.assertEqual(cp(wt, "install-hook").returncode, 0)
        finally:
            shutil.rmtree(os.path.dirname(wt), ignore_errors=True)

    def test_custom_hooks_path(self):
        hooks = os.path.join(tempfile.mkdtemp(), "my hooks")
        try:
            git(self.tmp, "config", "set", "core.hooksPath", hooks)
            self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
            self.assertTrue(os.path.isfile(os.path.join(hooks, "commit-msg")))
            self.write("a.txt", "1")
            git(self.tmp, "add", "a.txt")
            r = git(self.tmp, "commit", "-q", "-m", "Added a thing.")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("CC01", r.stdout + r.stderr)
        finally:
            shutil.rmtree(os.path.dirname(hooks), ignore_errors=True)

    def test_unborn_branch_and_detached_head(self):
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", MSG).returncode, 0)          # very first commit
        git(self.tmp, "checkout", "-q", "--detach")
        self.write("b.py", "b = 1\n")
        git(self.tmp, "add", "b.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", MSG.replace("first", "second")).returncode, 0)
        r = cp(self.tmp, "release-check", "1.0.0", "--tag-only")
        self.assertEqual(r.returncode, 1)
        self.assertIn("detached", r.stdout)

    def test_failing_signing_fails_cleanly_and_doctor_warned(self):
        git(self.tmp, "config", "set", "commit.gpgsign", "true")
        git(self.tmp, "config", "set", "gpg.program", "/nonexistent/gpg")
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        self.assertIn("signing", cp(self.tmp, "doctor").stdout)
        r = cp(self.tmp, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotEqual(git(self.tmp, "rev-list", "--count", "HEAD").returncode, 0)   # nothing committed

    def test_message_files_from_every_kind_of_editor(self):
        def commit(data, name):
            self.write(name, name)
            git(self.tmp, "add", name)
            path = os.path.join(self.tmp, "draft.txt")
            with open(path, "wb") as fh:
                fh.write(data)
            return cp(self.tmp, "commit", "-F", path)
        self.assertEqual(commit(b"docs: add one\r\n\r\nWhy: crlf.\r\n", "one.txt").returncode, 0)
        for data in (b"", b"# only a comment\n", b"\n\n"):
            r = commit(data, "x%d.txt" % len(data))
            self.assertEqual(r.returncode, 1, data)
            self.assertNotIn("Traceback", r.stderr)
        big = ("feat(big): add a huge body\n\nWhy: stress.\n" + ("word " * 10 + "\n") * 20000).encode()
        r = commit(big, "big.txt")                                                   # ~1 MB: must not hang or crash
        self.assertIn(r.returncode, (0, 1))
        self.assertNotIn("Traceback", r.stderr)

    def test_states_other_than_plain_additions(self):
        self.write("a.py", "a = 1\n")
        self.commit_all()
        git(self.tmp, "rm", "-q", "a.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: remove the module").returncode, 0)
        with open(os.path.join(self.tmp, "bin.dat"), "wb") as fh:
            fh.write(bytes(range(256)) * 400)
        git(self.tmp, "add", "bin.dat")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: add a binary blob").returncode, 0)
        git(self.tmp, "mv", "bin.dat", "blob.dat")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: rename the blob").returncode, 0)
        r = cp(self.tmp, "commit", "-m", "docs: record nothing at all")               # nothing staged
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_project_pre_commit_hook_rejection_is_reported(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "pre-commit")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\necho 'lint failed' >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        r = cp(self.tmp, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("hook", r.stdout)
        self.assertNotEqual(git(self.tmp, "rev-list", "--count", "HEAD").returncode, 0)

    def test_hostile_locale_and_ascii_console(self):
        self.write("\u00fcber.py", "x = 1\n")
        git(self.tmp, "add", "-A")
        subject = "feat(app): add \u00fcber module \u2014 with a dash"
        r = cp(self.tmp, "commit", "-m", subject + "\n\nWhy: unicode.\nTested.\n",
               env={"LC_ALL": "C", "LANG": "C", "PYTHONIOENCODING": "ascii"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(git(self.tmp, "log", "-1", "--format=%s").stdout.strip(), subject)

    @unittest.skipUnless(os.name == "posix", "pipe semantics")
    def test_a_reader_that_closes_the_pipe_early_gets_no_traceback(self):
        self.write("a.py", "a = 1\n")
        self.commit_all()
        for script, args in ((CP, ["gates"]), (CP, ["doctor"]),
                            (os.path.join(SCRIPTS, "commit_lint.py"), ["--list-rules"])):
            proc = subprocess.Popen([sys.executable, script] + args, cwd=self.tmp, env=dict(ENV),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            proc.stdout.readline()
            proc.stdout.close()                                  # like `| head -1`
            with proc.stderr:
                err = proc.stderr.read()
            proc.wait()
            self.assertNotIn("Traceback", err, "%s %s" % (os.path.basename(script), args))
            self.assertNotIn("BrokenPipe", err)

    def test_empty_repositories_do_not_crash(self):
        self.assertEqual(cp(self.tmp, "gates", "--json").returncode, 0)
        r = cp(self.tmp, "release-check", "1.0.0")
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
