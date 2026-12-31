#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Offline tests for dead-code scanning, attack-vector checks and Betterleaks tracking."""
import json
import os
import shutil
import sys
import tempfile
import unittest

from support import ROOT, git, run  # noqa: F401  (sets the shared environment)

SCRIPT = os.path.join(ROOT, ".agents", "skills", "git-upstream", "scripts", "upstream.py")
SCRIPTS = os.path.dirname(SCRIPT)
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

import upstream  # noqa: E402


def up(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class DeadCode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.assertEqual(0, git(self.work, "init", "-q").returncode)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reports_unused_definitions_and_counts_test_references(self):
        write(os.path.join(self.tmp, "pkg", "mod.py"),
              "USED = 1\n"
              "UNUSED = 2\n"
              "def used():\n    return USED\n"
              "def test_only():\n    return 1\n"
              "def dead():\n    return 1\n"
              "class Dead:\n    pass\n")
        write(os.path.join(self.tmp, "tests", "test_mod.py"),
              "import sys\nsys.path.insert(0, 'pkg')\nimport mod\n"
              "mod.used()\nmod.test_only()\n")
        issues = upstream.dead_code_issues(self.tmp)
        self.assertEqual(3, len(issues), issues)
        joined = "\n".join(issues)
        self.assertIn("pkg/mod.py:2: unused constant UNUSED", joined)
        self.assertIn("pkg/mod.py:7: unused function dead", joined)
        self.assertIn("pkg/mod.py:9: unused class Dead", joined)
        self.assertNotIn("test_only", joined)
        self.assertNotIn("test_mod.py", joined)

    def test_cli_reports_failure_and_json(self):
        write(os.path.join(self.tmp, "unused.py"), "def orphan():\n    pass\n")
        plain = up(self.work, "dead-code", "--root", self.tmp)
        self.assertEqual(1, plain.returncode, plain.stdout + plain.stderr)
        self.assertIn("FAIL  dead code: unused.py:1: unused function orphan", plain.stdout)
        data = up(self.work, "dead-code", "--root", self.tmp, "--json")
        self.assertEqual(1, data.returncode, data.stdout + data.stderr)
        payload = json.loads(data.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(["unused.py:1: unused function orphan"], payload["issues"])

    def test_repository_itself_has_no_dead_code(self):
        result = up(ROOT, "dead-code", "--root", ROOT)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("no unused top-level Python definitions found", result.stdout)


class Vectors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self.assertEqual(0, git(self.work, "init", "-q").returncode)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_catalog(self, name="demo", fixed_doc=None):
        write(os.path.join(self.tmp, "skills", "git-audit", "scripts", "audit_preflight.py"),
              "VECTORS = {'V1': %r}\n_FIXED_2025 = {}\n_FIXED_2026 = {}\n" % name)
        write(os.path.join(self.tmp, "skills", "git-audit", "references", "attack-vectors.md"),
              "# Vectors\n\n| Id | Name |\n|---|---|\n| V1 | `%s` |\n\n"
              "Fixed releases for V9: none\n\nFixed releases for V10: none\n"
              % (fixed_doc if fixed_doc is not None else name))

    def test_valid_catalog_matches_repository(self):
        result = up(ROOT, "vectors")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("10 vector(s)", result.stdout)
        self.assertIn("V9 fixed releases", result.stdout)

    def test_catalog_mismatch_is_reported(self):
        self.make_catalog(name="demo", fixed_doc="other")
        result = up(self.work, "vectors", "--root", self.tmp)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("FAIL  attack vectors", result.stdout)
        self.assertIn("`demo` in the helper but `other` in the reference", result.stdout)

    def test_release_note_scan_finds_untracked_cve_and_ignores_duplicates(self):
        self.make_catalog()
        notes = (" * Fix CVE-2099-12345 in clone (CVE-2099-12345 again).\n"
                 " * Security hardening for paths.\n")
        lines = upstream.vector_research_lines(notes)
        self.assertEqual(["CVE-2099-12345", "CVE-2099-12345", "security"],
                         [kind for _lineno, kind, _line in lines])
        write(os.path.join(self.tmp, "notes.txt"), notes)
        repo = os.path.join(self.tmp, "notes-repo")
        os.makedirs(repo)
        self.assertEqual(0, git(repo, "init", "-q").returncode)
        write(os.path.join(repo, "Documentation", "RelNotes", "2.60.0.adoc"), notes)
        self.assertEqual(0, git(repo, "add", "-A").returncode)
        self.assertEqual(0, git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com",
                                "commit", "-q", "-m", "notes").returncode)
        self.assertEqual(0, git(repo, "tag", "v2.60.0").returncode)
        result = up(self.work, "vectors", "--root", self.tmp, "--notes", "v2.60.0",
                    "--repo", repo, "--show-lines")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("FAIL  untracked CVE: CVE-2099-12345", result.stdout)
        self.assertIn("1 CVE id(s), 1 generic security line(s)", result.stdout)


BETTERLEAKS_FILES = {
    "README.md": "# Betterleaks\n",
    "docs/config.md": "# Config\n",
    "docs/scanning.md": "# Scanning\n",
    "docs/v2_migration.md": "# Migration\n",
    "docs/schemas/credential.schema.json": "{}\n",
    "docs/schemas/finding.schema.json": "{}\n",
    "docs/schemas/findings.schema.json": "{}\n",
    "version/version.go": "package version\nconst Version = \"2.0.3\"\n",
}


class Betterleaks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.work = os.path.join(self.tmp, "work")
        self.repo = os.path.join(self.tmp, "betterleaks")
        os.makedirs(self.work)
        os.makedirs(self.repo)
        self.assertEqual(0, git(self.work, "init", "-q").returncode)
        self.assertEqual(0, git(self.repo, "init", "-q").returncode)
        for rel, text in BETTERLEAKS_FILES.items():
            write(os.path.join(self.repo, *rel.split("/")), text)
        self.commit_repo("initial")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def commit_repo(self, message):
        self.assertEqual(0, git(self.repo, "add", "-A").returncode)
        result = git(self.repo, "commit", "-q", "-m", message)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_local_repo_snapshot_accept_and_change_detection(self):
        first = up(self.work, "betterleaks", "--repo", self.repo)
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        self.assertIn("no snapshot yet", first.stdout)
        accepted = up(self.work, "betterleaks", "--repo", self.repo, "--accept")
        self.assertEqual(0, accepted.returncode, accepted.stdout + accepted.stderr)
        self.assertIn("snapshot recorded", accepted.stdout)
        same = up(self.work, "betterleaks", "--repo", self.repo)
        self.assertEqual(0, same.returncode, same.stdout + same.stderr)
        self.assertIn("same as the last snapshot", same.stdout)
        write(os.path.join(self.repo, "docs", "scanning.md"), "# Scanning\n\nNew option.\n")
        self.commit_repo("update docs")
        changed = up(self.work, "betterleaks", "--repo", self.repo)
        self.assertEqual(0, changed.returncode, changed.stdout + changed.stderr)
        self.assertIn("changed since the last snapshot", changed.stdout)
        self.assertIn("docs/scanning.md", changed.stdout)

    def test_missing_tracked_file_is_an_error(self):
        os.remove(os.path.join(self.repo, "docs", "schemas", "finding.schema.json"))
        self.commit_repo("remove schema")
        result = up(self.work, "betterleaks", "--repo", self.repo)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("finding.schema.json", result.stderr)


if __name__ == "__main__":
    unittest.main()
