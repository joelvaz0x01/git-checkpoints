#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""`checkpoint.py doctor`, `install-hook` and `agent-rules`."""
import json
import os
import shutil
import sys
import tempfile
import unittest

from support import STUB, Repo, SKILL, cp, git, run


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Doctor(Repo):
    def doctor(self, **env):
        r = cp(self.tmp, "doctor", "--json", env=env)
        return r, {c["check"]: c for c in json.loads(r.stdout)["checks"]}

    CLEARED = {k: "" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}

    def test_identity_missing_then_present(self):
        r, checks = self.doctor(**self.CLEARED)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(checks["git identity"]["level"], "FAIL")
        git(self.tmp, "config", "set", "user.name", "T")
        git(self.tmp, "config", "set", "user.email", "t@example.com")
        r, checks = self.doctor(**self.CLEARED)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(checks["git identity"]["level"], "ok")

    def test_identity_from_the_environment_is_accepted(self):
        r, checks = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(checks["git identity"]["level"], "ok")
        self.assertIn("environment", checks["git identity"]["detail"])

    def test_signing_warning(self):
        git(self.tmp, "config", "set", "commit.gpgsign", "true")
        _, checks = self.doctor()
        self.assertEqual(checks["signing"]["level"], "warn")
        self.assertIn("non-interactive", checks["signing"]["detail"])

    def test_reports_scanner_config_and_hook(self):
        self.write(".commit-lint.json", "{}")
        _, checks = self.doctor()
        self.assertIn("not installed", checks["secrets scanner"]["detail"])
        self.assertEqual(checks["commit-lint config"]["level"], "ok")
        self.assertIn("none", checks["commit-msg hook"]["detail"])
        self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
        _, checks = self.doctor()
        self.assertIn("installed by git-checkpoints", checks["commit-msg hook"]["detail"])

    @unittest.skipUnless(os.name == "posix", "stub scanner is a POSIX script")
    def test_reports_installed_scanner(self):
        d = tempfile.mkdtemp()
        try:
            stub = os.path.join(d, "gitleaks")
            with open(stub, "w") as fh:
                fh.write("#!%s\n%s" % (sys.executable, STUB))
            os.chmod(stub, 0o755)
            _, checks = self.doctor(GITLEAKS_BIN=stub, STUB_VERSION="8.30.1")
            self.assertEqual(checks["secrets scanner"]["level"], "ok")
            self.assertIn("gitleaks 8.30.1", checks["secrets scanner"]["detail"])
            _, checks = self.doctor(GITLEAKS_BIN=stub, STUB_VERSION="8.18.4")
            self.assertIn("legacy", checks["secrets scanner"]["detail"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            r = cp(d, "doctor")
            self.assertEqual(r.returncode, 0)
            self.assertIn("not inside a git repository", r.stdout)


class AgentRules(Repo):
    def test_stdout_block_has_real_paths(self):
        r = cp(self.tmp, "agent-rules")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("git-checkpoints:begin", r.stdout)
        self.assertIn("git-checkpoints:end", r.stdout)
        self.assertNotIn("{{SKILL}}", r.stdout)
        self.assertIn('"' + SKILL.replace(os.sep, "/") + '/scripts/checkpoint.py"', r.stdout)

    def test_write_is_idempotent_and_preserves_other_content(self):
        target = os.path.join(self.tmp, "AGENTS.md")
        with open(target, "w") as fh:
            fh.write("# Project rules\n\nBe nice.\n")
        self.assertIn("appended", cp(self.tmp, "agent-rules", "--target", "agents").stdout)
        first = read(target)
        self.assertIn("Be nice.", first)
        self.assertIn("git-checkpoints:begin", first)
        self.assertIn("updated", cp(self.tmp, "agent-rules", "--target", "agents").stdout)
        self.assertEqual(read(target), first)                     # second run changes nothing
        with open(target, "a") as fh:
            fh.write("\nTrailing section.\n")
        cp(self.tmp, "agent-rules", "--target", "agents")
        text = read(target)
        self.assertEqual(text.count("git-checkpoints:begin"), 1)
        self.assertIn("Trailing section.", text)
        self.assertIn("Be nice.", text)

    def test_write_rejects_stray_or_ambiguous_markers(self):
        target = os.path.join(self.tmp, "AGENTS.md")
        cases = (
            "# Project\n\n<!-- git-checkpoints:end -->\n\n"
            "<!-- git-checkpoints:begin (old) -->\nold\n<!-- git-checkpoints:end -->\n",
            "<!-- git-checkpoints:begin (old) -->\nold\n",
            "<!-- git-checkpoints:begin (old) -->\na\n<!-- git-checkpoints:end -->\n"
            "<!-- git-checkpoints:begin (old) -->\nb\n<!-- git-checkpoints:end -->\n",
        )
        for original in cases:
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(original)
            r = cp(self.tmp, "agent-rules", "--target", "agents")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("marker", r.stderr)
            self.assertEqual(read(target), original)

    def test_cursor_file_gets_frontmatter_once(self):
        cp(self.tmp, "agent-rules", "--target", "cursor")
        cp(self.tmp, "agent-rules", "--target", "cursor")
        text = read(os.path.join(self.tmp, ".cursor", "rules", "git-checkpoints.mdc"))
        self.assertTrue(text.startswith("---\n"))
        self.assertEqual(text.count("alwaysApply: true"), 1)
        self.assertEqual(text.count("git-checkpoints:begin"), 1)

    def test_all_targets_land_in_their_files(self):
        expected = {"agents": "AGENTS.md", "claude": "CLAUDE.md", "gemini": "GEMINI.md",
                    "copilot": ".github/copilot-instructions.md", "aider": "CONVENTIONS.md"}
        for target, rel in expected.items():
            self.assertEqual(cp(self.tmp, "agent-rules", "--target", target).returncode, 0)
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), rel)

    def test_write_to_a_user_level_file_outside_any_repository(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "sub", "GLOBAL.md")
            r = cp(d, "agent-rules", "--write", target)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("git-checkpoints:begin", read(target))

    def test_write_refuses_a_symlink_target(self):
        outside = tempfile.mkdtemp()
        try:
            victim = os.path.join(outside, "victim.md")
            with open(victim, "w", encoding="utf-8") as fh:
                fh.write("original\n")
            link = os.path.join(self.tmp, "link.md")
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            r = cp(self.tmp, "agent-rules", "--write", link)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertEqual("original\n", read(victim))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_target_refuses_symlinked_files_and_directories(self):
        outside = tempfile.mkdtemp()
        try:
            victim = os.path.join(outside, "victim.md")
            with open(victim, "w", encoding="utf-8") as fh:
                fh.write("original\n")
            try:
                os.symlink(victim, os.path.join(self.tmp, "AGENTS.md"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            r = cp(self.tmp, "agent-rules", "--target", "agents")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertEqual("original\n", read(victim))

            os.symlink(outside, os.path.join(self.tmp, ".cursor"))
            r = cp(self.tmp, "agent-rules", "--target", "cursor")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(outside, "rules", "git-checkpoints.mdc")))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_vendor_makes_the_repo_self_sufficient(self):
        r = cp(self.tmp, "agent-rules", "--vendor", "tools/gc", "--target", "agents")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        vendored = os.path.join(self.tmp, "tools", "gc")
        self.assertTrue(os.path.isfile(os.path.join(vendored, "scripts", "checkpoint.py")))
        self.assertTrue(os.path.isfile(os.path.join(vendored, "references", "release.md")))
        self.assertFalse([n for n in os.listdir(os.path.join(vendored, "scripts")) if n.startswith("test_")])
        rules = read(os.path.join(self.tmp, "AGENTS.md"))
        self.assertIn('python3 "tools/gc/scripts/checkpoint.py"', rules)
        self.assertNotIn(SKILL.replace(os.sep, "/"), rules)
        ok = run([sys.executable, os.path.join(vendored, "scripts", "checkpoint.py"), "doctor"], self.tmp)
        self.assertIn("python", ok.stdout)

    def test_vendor_cannot_write_outside_the_repository(self):
        outside = os.path.join(os.path.dirname(self.tmp), "escaped-vendor")
        shutil.rmtree(outside, ignore_errors=True)
        try:
            for dest in ("../escaped-vendor", outside):
                r = cp(self.tmp, "agent-rules", "--vendor", dest, "--target", "agents")
                self.assertEqual(r.returncode, 2, dest)
                self.assertIn("inside the repository", r.stderr)
                self.assertFalse(os.path.exists(outside), dest)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_vendor_refuses_symlinked_directories_inside_the_repository(self):
        outside = tempfile.mkdtemp()
        try:
            tools_dir = os.path.join(self.tmp, "tools")
            os.makedirs(os.path.join(tools_dir, "real-target"))
            try:
                os.symlink(os.path.join(tools_dir, "real-target"), os.path.join(tools_dir, "linked"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            r = cp(self.tmp, "agent-rules", "--vendor", "tools/linked", "--target", "agents")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(
                os.path.join(tools_dir, "real-target", "scripts", "checkpoint.py")))

            existing = os.path.join(tools_dir, "existing")
            os.makedirs(existing)
            os.symlink(outside, os.path.join(existing, "scripts"))
            r = cp(self.tmp, "agent-rules", "--vendor", "tools/existing", "--target", "agents")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(outside, "checkpoint.py")))
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "AGENTS.md")))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_write_rejects_an_empty_path_or_a_directory(self):
        for value in ("", "."):
            r = cp(self.tmp, "agent-rules", "--write", value)
            self.assertEqual(r.returncode, 2, value)
            self.assertIn("checkpoint:", r.stderr)

    def test_write_and_target_are_mutually_exclusive(self):
        r = cp(self.tmp, "agent-rules", "--target", "agents", "--write", "X.md")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not allowed with argument", r.stderr)

    def test_vendor_refuses_a_file(self):
        with open(os.path.join(self.tmp, "vendor-file"), "w") as fh:
            fh.write("x\n")
        r = cp(self.tmp, "agent-rules", "--vendor", "vendor-file", "--target", "agents")
        self.assertEqual(r.returncode, 2)
        self.assertIn("not a directory", r.stderr)
        r = cp(self.tmp, "agent-rules", "--vendor", "", "--target", "agents")
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs a directory", r.stderr)

    def test_vendored_copy_cannot_vendor_into_itself(self):
        self.assertEqual(cp(self.tmp, "agent-rules", "--vendor", "tools/gc").returncode, 0)
        script = os.path.join(self.tmp, "tools", "gc", "scripts", "checkpoint.py")
        for dest in ("tools/gc/vendor", "tools"):
            r = run([sys.executable, script, "agent-rules", "--vendor", dest], self.tmp)
            self.assertEqual(r.returncode, 2, dest)
            self.assertIn("overlaps the skill folder", r.stderr)

    def test_target_needs_a_repository_or_write(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cp(d, "agent-rules", "--target", "agents").returncode, 2)


class InstallHookSymlinks(Repo):
    def test_install_hook_refuses_symlinked_hook_files(self):
        hooks = os.path.join(self.tmp, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        outside = tempfile.mkdtemp()
        try:
            victim = os.path.join(outside, "victim")
            with open(victim, "w", encoding="utf-8") as fh:
                fh.write("original\n")
            try:
                os.symlink(victim, os.path.join(hooks, "probe"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            os.unlink(os.path.join(hooks, "probe"))
            for name in ("commit-msg", "commit_lint.py", "commit-msg.bak"):
                link = os.path.join(hooks, name)
                os.symlink(victim, link)
                try:
                    r = cp(self.tmp, "install-hook")
                    self.assertEqual(r.returncode, 2, name)
                    self.assertIn("symlink", r.stderr)
                    self.assertEqual("original\n", read(victim))
                    if name != "commit-msg":
                        self.assertFalse(os.path.lexists(os.path.join(hooks, "commit-msg")))
                finally:
                    if os.path.lexists(link):
                        os.unlink(link)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_install_hook_refuses_a_symlinked_hooks_directory(self):
        outside = tempfile.mkdtemp()
        try:
            link = os.path.join(self.tmp, "linked-hooks")
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            git(self.tmp, "config", "set", "core.hooksPath", link)
            r = cp(self.tmp, "install-hook")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("symlink", r.stderr)
            self.assertEqual([], os.listdir(outside))
        finally:
            shutil.rmtree(outside, ignore_errors=True)
