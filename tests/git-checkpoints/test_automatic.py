#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Commit hygiene for automatic checkpoints: size, dependency directories and credentials."""
import os
import shutil
import tempfile
import time

from support import OK_MSG, Repo, cp, git


class AutomaticCheckpoints(Repo):
    """What an unattended agent needs: idempotent no-ops, hygiene guard, absolute draft path."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "set", "user.name", "T")
        git(self.tmp, "config", "set", "user.email", "t@example.com")

    def stage_bytes(self, rel, data=b"x\n"):
        path = os.path.join(self.tmp, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        git(self.tmp, "add", "-f", rel)

    def count(self):
        r = git(self.tmp, "rev-list", "--count", "HEAD")
        return int(r.stdout.strip()) if r.returncode == 0 else 0

    def commit(self, *extra):
        return cp(self.tmp, "commit", "-m", OK_MSG, *extra)

    # --- nothing to checkpoint ------------------------------------------------------
    def test_nothing_staged_is_clear_and_if_changes_makes_it_a_noop(self):
        self.stage_bytes("a.txt")
        self.assertEqual(self.commit().returncode, 0)
        r = self.commit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing is staged", r.stdout)
        self.assertNotIn("hook", r.stdout)                       # the old message blamed a hook
        r = cp(self.tmp, "commit", "-m", OK_MSG, "--if-changes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("no checkpoint needed", r.stdout)
        self.assertEqual(self.count(), 1)

    def test_if_changes_still_commits_when_there_are_changes_and_allow_empty_still_works(self):
        self.stage_bytes("a.txt")
        self.assertEqual(cp(self.tmp, "commit", "-m", OK_MSG, "--if-changes").returncode, 0)
        self.assertEqual(self.count(), 1)
        self.assertEqual(cp(self.tmp, "commit", "-m", OK_MSG, "--", "--allow-empty").returncode, 0)
        self.assertEqual(self.count(), 2)

    # --- hygiene guard ----------------------------------------------------------------
    def refused(self, rel, data=b"x\n"):
        before = self.count()
        self.stage_bytes(rel, data)
        r = self.commit()
        self.assertEqual(r.returncode, 1, "%s was committed: %s" % (rel, r.stdout))
        self.assertIn("hygiene", r.stdout)
        self.assertIn("nothing was committed", r.stdout)
        self.assertEqual(self.count(), before)
        git(self.tmp, "reset", "-q")
        return r.stdout

    def test_dependency_and_cache_directories_are_refused(self):
        for rel in ("node_modules/left-pad/index.js", "pkg/__pycache__/m.cpython-312.pyc", ".venv/bin/python",
                    "venv/lib/x.py", ".tox/py/log.txt", "a/b/node_modules/x.js"):
            self.refused(rel)

    def test_credential_like_files_are_refused_but_examples_are_fine(self):
        for rel in (".env", ".env.local", ".env.production", "config/.env", "id_rsa", "keys/id_ed25519", "x.p12",
                    "x.pfx", "release.jks", "app.keystore", ".netrc", ".pgpass", "terraform.tfstate",
                    "terraform.tfstate.backup", "m.pyc", ".DS_Store", "docs/Thumbs.db"):
            self.refused(rel)
        for rel in (".env.example", ".env.sample", ".env.template", ".env.dist", "id_rsa.pub", "certs/ca.pem"):
            self.stage_bytes(rel)
            r = self.commit()
            self.assertEqual(r.returncode, 0, "%s should be allowed: %s" % (rel, r.stdout))

    def test_oversized_files_are_refused_and_the_limit_is_configurable(self):
        out = self.refused("dump.bin", os.urandom(1024) * 6 * 1024)          # ~6 MB
        self.assertIn("MB", out)
        self.write(".commit-lint.json", '{"max_file_mb": 10}')
        self.stage_bytes("dump.bin", os.urandom(1024) * 6 * 1024)
        self.assertEqual(self.commit().returncode, 0)

    def test_size_limit_covers_paths_with_unusual_characters(self):
        self.write(".commit-lint.json", '{"max_file_mb": 1}')
        self.stage_bytes("big\nname.bin", b"x" * (2 * 1024 * 1024))
        r = self.commit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("over the 1 MB limit", r.stdout)

    def test_a_large_checkpoint_warns_but_still_commits(self):
        for i in range(21):
            self.stage_bytes("f%02d.txt" % i)
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("21 files", r.stdout)
        self.assertIn("review warning", r.stdout)
        self.assertIn("split it into a series", r.stdout)

    def test_review_limits_are_configurable_and_zero_disables_the_warning(self):
        self.write(".commit-lint.json", '{"max_files_per_commit": 50, "max_lines_per_commit": 0}')
        for i in range(21):
            self.stage_bytes("f%02d.txt" % i)
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("review warning", r.stdout)

    def test_allow_and_block_paths_in_the_repo_config(self):
        self.write(".commit-lint.json", '{"allow_paths": ["vendor/node_modules/*", "fixtures/*.pyc"],'
                                        ' "block_paths": ["*.secret"]}')
        self.stage_bytes("vendor/node_modules/x.js")
        self.stage_bytes("fixtures/a.pyc")
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)
        out = self.refused("prod.secret")
        self.assertIn("block_paths", out)

    def test_removing_such_files_is_always_allowed(self):
        self.stage_bytes("node_modules/x.js")
        git(self.tmp, "commit", "-q", "-m", "chore: oops")               # it got in somehow
        git(self.tmp, "rm", "-q", "-r", "--cached", "node_modules")
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_hygiene_scales_to_thousands_of_files(self):
        for i in range(2000):
            path = os.path.join(self.tmp, "gen", "d%d" % (i % 20), "f%d.txt" % i)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("x%d\n" % i)
        git(self.tmp, "add", "-A")
        started = time.time()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout[-300:])
        self.assertLess(time.time() - started, 30)

    # --- the draft path -----------------------------------------------------------------
    def test_draft_path_is_absolute_inside_the_git_dir_and_usable(self):
        out = cp(self.tmp, "draft-path")
        self.assertEqual(out.returncode, 0, out.stderr)
        path = out.stdout.strip()
        self.assertTrue(os.path.isabs(path), path)
        self.assertTrue(path.endswith("CHECKPOINT_MSG"))
        self.assertTrue(os.path.isdir(os.path.dirname(path)))
        self.assertEqual(os.path.realpath(os.path.dirname(path)), os.path.realpath(os.path.join(self.tmp, ".git")))
        sub = os.path.join(self.tmp, "a", "b")
        os.makedirs(sub)
        self.assertEqual(cp(sub, "draft-path").stdout.strip(), path)     # same from a subdirectory
        self.stage_bytes("a.txt")
        with open(path, "w") as fh:
            fh.write(OK_MSG)
        r = cp(sub, "commit", "-F", path)                                # absolute path works from anywhere
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("not the draft path", r.stdout)
        self.assertFalse(os.path.exists(path))

    def test_draft_path_differs_per_linked_worktree(self):
        self.stage_bytes("a.txt")
        self.assertEqual(self.commit().returncode, 0)
        wt = os.path.join(tempfile.mkdtemp(), "wt")
        try:
            git(self.tmp, "worktree", "add", "-q", wt, "-b", "wt")
            main_path = cp(self.tmp, "draft-path").stdout.strip()
            wt_path = cp(wt, "draft-path").stdout.strip()
            self.assertNotEqual(main_path, wt_path)
            self.assertTrue(os.path.isabs(wt_path))
            self.assertTrue(os.path.isdir(os.path.dirname(wt_path)))
        finally:
            shutil.rmtree(os.path.dirname(wt), ignore_errors=True)
