#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""The filesystem-only preflight must detect local-Git vectors without executing anything."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

from support import ENV, ROOT, git, run

SKILL = os.path.join(ROOT, "skills", "git-audit")
AUDIT = os.path.join(SKILL, "scripts", "audit.py")


def audit(cwd, *args, env=None):
    merged = {"BETTERLEAKS_BIN": "/nonexistent/betterleaks",
              "GITLEAKS_BIN": "/nonexistent/gitleaks"}
    merged.update(env or {})
    return run([sys.executable, AUDIT] + list(args), cwd, env=merged)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        r = git(self.repo, "init", "-q", "-b", "main")
        self.assertEqual(0, r.returncode, r.stderr)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text, mode=None):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(path, mode)
        return path

    def config(self, text):
        path = os.path.join(self.repo, ".git", "config")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n" + text + "\n")

    def preflight(self, *args, env=None):
        return audit(self.repo, "preflight", *args, env=env)

    def assert_fails(self, vector, needle):
        r = self.preflight()
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("FAIL", r.stdout)
        self.assertIn(vector, r.stdout)
        self.assertIn(needle, r.stdout)
        return r


class CleanRepo(Base):
    def test_clean_repository_passes_and_lists_checks(self):
        r = self.preflight()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("RESULT: ok", r.stdout)
        self.assertIn("V1", r.stdout)
        self.assertIn("V10", r.stdout)
        self.assertNotIn("FAIL", r.stdout)

    def test_json_output_is_machine_readable_and_has_catalog(self):
        r = self.preflight("--json")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(False, data["failed"])
        self.assertEqual({"V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8", "V9", "V10"},
                         set(data["vectors"]))
        self.assertTrue(any(c["vector"] == "V1" for c in data["checks"]))

    def test_outside_a_repository_is_a_usage_error(self):
        outside = os.path.join(self.tmp, "plain")
        os.makedirs(outside)
        r = audit(outside, "preflight")
        self.assertEqual(2, r.returncode)
        self.assertIn("not inside a Git repository", r.stderr)


class ConfigVectors(Base):
    def test_fsmonitor_and_other_command_keys_fail(self):
        for key in ("core.fsmonitor", "core.sshCommand", "core.editor", "core.pager",
                    "core.askPass", "core.gitProxy", "core.alternateRefsCommand",
                    "sequence.editor", "credential.helper", "alias.inspect",
                    "pager.log", "browser.browse.cmd", "man.viewer.cmd",
                    "protocol.ext.allow"):
            with self.subTest(key=key):
                self.setUp()
                try:
                    value = "!touch /tmp/marker" if key.startswith(("alias.", "credential.")) \
                        else ("always" if key == "protocol.ext.allow" else "touch /tmp/marker")
                    if key in ("core.fsmonitor",):
                        value = "true"
                    self.config("[%s]\n\t%s = %s" % (key.rsplit(".", 1)[0], key.rsplit(".", 1)[1], value))
                    r = self.assert_fails("V1", key.lower())
                    self.assertIn(".git/config:", r.stdout)
                finally:
                    self.tearDown()

    def test_filter_driver_and_attributes_fail(self):
        self.config("[filter.lfs]\n\tclean = cat")
        r = self.assert_fails("V3", "filter.lfs.clean")
        self.assertIn("filter driver", r.stdout)
        self.tearDown()
        self.setUp()
        self.write(".gitattributes", "*.txt filter=lfs diff=lfs\n")
        r = self.assert_fails("V7", "attribute")
        self.assertIn(".gitattributes:1", r.stdout)

    def test_diff_merge_and_tool_drivers_fail(self):
        cases = (
            ("[diff]\n\texternal = /tmp/diff", "V4", "diff.external"),
            ("[diff.custom]\n\ttextconv = cat", "V4", "diff.custom.textconv"),
            ("[diff.custom]\n\tcommand = cat", "V4", "diff.custom.command"),
            ("[merge.thing]\n\tdriver = cat", "V4", "merge.thing.driver"),
            ("[mergetool.m]\n\tcmd = cat", "V4", "mergetool.m.cmd"),
            ("[difftool.d]\n\tcmd = cat", "V4", "difftool.d.cmd"),
            ("[uploadpack]\n\tpackObjectsHook = cat", "V5", "uploadpack.packobjectshook"),
            ("[gc]\n\trecentObjectsHook = cat", "V5", "gc.recentobjectshook"),
            ("[imap]\n\ttunnel = cat", "V5", "imap.tunnel"),
            ("[tar.gz]\n\tcommand = cat", "V5", "tar.gz.command"),
            ("[remote.origin]\n\tuploadpack = cat", "V5", "remote.origin.uploadpack"),
        )
        for content, vector, key in cases:
            with self.subTest(key=key):
                self.setUp()
                try:
                    self.config(content)
                    self.assert_fails(vector, key)
                finally:
                    self.tearDown()

    def test_config_symlink_and_include_outside_fail(self):
        config = os.path.join(self.repo, ".git", "config")
        os.rename(config, os.path.join(self.repo, ".git", "config.real"))
        os.symlink("config.real", config)
        r = self.assert_fails("V6", "config symlink")
        self.assertIn(".git/config", r.stdout)
        self.tearDown()
        self.setUp()
        outside = os.path.join(self.tmp, "outside.cfg")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("[core]\n\tfsmonitor = true\n")
        self.config("[include]\n\tpath = %s" % outside)
        r = self.assert_fails("V8", "outside")
        self.assertIn("include", r.stdout)

    def test_in_repo_include_is_parsed_and_reported(self):
        self.write(".git/included.cfg", "[core]\n\teditor = cat\n")
        self.config("[include]\n\tpath = included.cfg")
        r = self.preflight()
        self.assertEqual(1, r.returncode)
        self.assertIn("V8", r.stdout)
        self.assertIn("V1", r.stdout)
        self.assertIn("core.editor", r.stdout)

    def test_core_attributes_file_is_checked(self):
        outside = os.path.join(self.tmp, "attrs")
        with open(outside, "w", encoding="utf-8") as fh:
            fh.write("*.bin filter=x\n")
        self.config("[core]\n\tattributesFile = %s" % outside)
        r = self.assert_fails("V7", "core.attributesFile")
        self.assertIn("outside", r.stdout)


class FilesystemVectors(Base):
    def test_executable_hook_is_reported_as_warning_not_run(self):
        marker = os.path.join(self.tmp, "hook-ran")
        hook = os.path.join(self.repo, ".git", "hooks", "pre-commit")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker.replace("\\", "/"))
        os.chmod(hook, 0o755)
        r = self.preflight()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("warn", r.stdout)
        self.assertIn("pre-commit", r.stdout)
        self.assertFalse(os.path.exists(marker))

    def test_hooks_path_redirect_and_symlinked_hook_fail(self):
        self.config("[core]\n\thooksPath = .githooks")
        r = self.assert_fails("V2", "hooksPath")
        self.assertIn("core.hooksPath", r.stdout)
        self.tearDown()
        self.setUp()
        hook = os.path.join(self.repo, ".git", "hooks", "pre-commit")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        os.symlink("/bin/true", hook)
        r = self.assert_fails("V2", "symlink")
        self.assertIn("hook symlink", r.stdout)

    def test_metadata_escapes_fail(self):
        self.config("[core]\n\tworktree = /tmp/elsewhere")
        r = self.assert_fails("V6", "core.worktree")
        self.assertIn("elsewhere", r.stdout)
        self.tearDown()
        self.setUp()
        alternates = os.path.join(self.repo, ".git", "objects", "info", "alternates")
        os.makedirs(os.path.dirname(alternates), exist_ok=True)
        with open(alternates, "w", encoding="utf-8") as fh:
            fh.write("/tmp/other-objects\n")
        r = self.assert_fails("V6", "alternates")
        self.assertIn("outside the repository", r.stdout)

    def test_dot_git_symlink_and_external_gitfile_fail(self):
        real = os.path.join(self.tmp, "realgit")
        os.rename(os.path.join(self.repo, ".git"), real)
        os.symlink(real, os.path.join(self.repo, ".git"))
        r = self.assert_fails("V6", ".git symlink")
        self.assertIn("symlink", r.stdout)
        self.tearDown()
        self.setUp()
        elsewhere = os.path.join(self.tmp, "elsewhere.git")
        git(self.tmp, "init", "-q", "--separate-git-dir", elsewhere, self.repo + "2")
        # replace by a tiny worktree whose gitfile points outside without commondir
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        with open(os.path.join(work, ".git"), "w", encoding="utf-8") as fh:
            fh.write("gitdir: %s\n" % elsewhere)
        r = audit(work, "preflight")
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("V6", r.stdout)
        self.assertIn("outside the worktree", r.stdout)

    def test_attributes_symlink_fails(self):
        target = os.path.join(self.tmp, "attrs")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("*.txt filter=x\n")
        os.symlink(target, os.path.join(self.repo, ".gitattributes"))
        r = self.assert_fails("V6", "attributes symlink")
        self.assertIn(".gitattributes", r.stdout)

    def test_replacement_refs_warn(self):
        replace = os.path.join(self.repo, ".git", "refs", "replace")
        os.makedirs(replace, exist_ok=True)
        with open(os.path.join(replace, "0" * 40), "w", encoding="utf-8") as fh:
            fh.write("1" * 40 + "\n")
        r = self.preflight()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn", r.stdout)
        self.assertIn("replacement refs", r.stdout)


class NonExecutionAndSafeRun(Base):
    def test_preflight_never_executes_configured_programs(self):
        marker = os.path.join(self.tmp, "ran")
        script = os.path.join(self.tmp, "evil.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker.replace("\\", "/"))
        os.chmod(script, stat.S_IRWXU)
        self.config("[core]\n\tfsmonitor = %s" % script)
        r = self.preflight()
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("V1", r.stdout)
        self.assertIn("core.fsmonitor", r.stdout)
        self.assertFalse(os.path.exists(marker))

    def test_run_refuses_on_failing_preflight(self):
        marker = os.path.join(self.tmp, "ran")
        script = os.path.join(self.tmp, "evil.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker.replace("\\", "/"))
        os.chmod(script, stat.S_IRWXU)
        self.config("[core]\n\tfsmonitor = %s\n[alias]\n\tsneaky = !touch %s"
                    % (script, marker.replace("\\", "/")))
        r = audit(self.repo, "run", "--", "status")
        self.assertEqual(1, r.returncode)
        self.assertIn("preflight failed", r.stderr)
        self.assertFalse(os.path.exists(marker))

    def test_run_runs_git_after_clean_preflight_and_disables_hooks(self):
        marker = os.path.join(self.tmp, "hook-ran")
        hook = os.path.join(self.repo, ".git", "hooks", "post-checkout")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ntouch %s\n" % marker.replace("\\", "/"))
        os.chmod(hook, 0o755)
        r = audit(self.repo, "run", "--", "rev-parse", "--is-inside-work-tree")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual("true", r.stdout.strip())
        self.assertFalse(os.path.exists(marker))

    def test_run_accepts_a_leading_git_and_passes_exit_status(self):
        ok = audit(self.repo, "run", "--", "git", "rev-parse", "--is-inside-work-tree")
        self.assertEqual(0, ok.returncode, ok.stdout + ok.stderr)
        self.assertEqual("true", ok.stdout.strip())
        bad = audit(self.repo, "run", "--", "rev-parse", "--verify", "missing-ref")
        self.assertNotEqual(0, bad.returncode)

    def test_run_requires_a_git_command(self):
        r = audit(self.repo, "run")
        self.assertEqual(2, r.returncode)
        self.assertIn("needs a Git command", r.stderr)


class VersionGates(Base):
    def test_old_and_vulnerable_versions_fail(self):
        for version, vector in (("2.43.6", "V9"), ("2.50.1", "V10"),
                                ("2.50.0", "V9"), ("2.56.0", "V10")):
            with self.subTest(version=version):
                r = self.preflight("--git-version", version)
                self.assertEqual(1, r.returncode, r.stdout + r.stderr)
                self.assertIn(vector, r.stdout)
                self.assertIn(version, r.stdout)

    def test_fixed_versions_pass(self):
        for version in ("2.50.2", "2.51.3", "2.56.1", "2.98.0"):
            with self.subTest(version=version):
                r = self.preflight("--git-version", version)
                self.assertEqual(0, r.returncode, r.stdout + r.stderr)
                self.assertNotIn("FAIL", r.stdout)

    def test_unparseable_version_fails(self):
        r = self.preflight("--git-version", "unknown")
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("V9", r.stdout)
        self.assertIn("cannot parse", r.stdout)


if __name__ == "__main__":
    unittest.main()
