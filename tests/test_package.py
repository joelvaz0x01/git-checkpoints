#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Release packaging: only skills/ content, deterministic archives and checksums."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)

import package_skills  # noqa: E402


class PackageSkills(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "dist")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def build(self, tag="v1.2.3", name="git-checkpoints"):
        return package_skills.build(self.tmp, self.out, tag, name)

    def test_archive_contains_only_skills_content(self):
        self.write("skills/demo/SKILL.md", "---\nname: demo\n---\n")
        self.write("skills/demo/references/notes.md", "notes\n")
        self.write("skills/demo/__pycache__/junk.pyc", "junk")
        self.write("skills/demo/.DS_Store", "junk")
        self.write("README.md", "not packaged\n")
        self.write("tests/test_demo.py", "not packaged\n")
        self.write("LICENSE", "not packaged\n")

        path = self.build()
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(["demo/SKILL.md", "demo/references/notes.md"], sorted(archive.namelist()))

    def test_checksum_matches_the_archive(self):
        self.write("skills/demo/SKILL.md", "body\n")
        path = self.build()
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        with open(path + ".sha256", encoding="utf-8") as fh:
            self.assertEqual("%s  %s\n" % (digest, os.path.basename(path)), fh.read())

    def test_archive_is_deterministic(self):
        self.write("skills/demo/SKILL.md", "body\n")
        first = self.build()
        with open(first, "rb") as fh:
            before = fh.read()
        first = self.build()
        with open(first, "rb") as fh:
            after = fh.read()
        self.assertEqual(before, after)

    def test_invalid_tag_and_name_are_rejected(self):
        self.write("skills/demo/SKILL.md", "body\n")
        with contextlib.redirect_stderr(io.StringIO()):
            for tag in ("../v1.0.0", "bad tag", ""):
                with self.assertRaises(SystemExit):
                    self.build(tag=tag)
            with self.assertRaises(SystemExit):
                self.build(name="../../escape")

    def test_list_skills_is_machine_readable(self):
        self.write("skills/zeta/SKILL.md", "body\n")
        self.write("skills/alpha/SKILL.md", "body\n")
        self.write("skills/alpha/references/notes.md", "notes\n")
        self.write("skills/skip/notes.md", "not a skill\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, package_skills.main(["--root", self.tmp, "--list-skills"]))
        self.assertEqual(["alpha", "zeta"], json.loads(out.getvalue()))

    def test_missing_skills_is_an_error(self):
        self.write("README.md", "nothing to package\n")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.build()

    def test_symlinks_are_rejected(self):
        self.write("skills/demo/SKILL.md", "body\n")
        try:
            os.symlink("SKILL.md", os.path.join(self.tmp, "skills", "demo", "link.md"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.build()

    def test_release_workflow_uses_the_packager_on_published_releases(self):
        with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("release:", text)
        self.assertIn("types: [published]", text)
        self.assertIn("tools/package_skills.py", text)
        self.assertIn("gh release upload", text)
        self.assertIn("dist/*.zip", text)
        self.assertIn("contents: write", text)

    def test_security_workflow_publishes_badges(self):
        with open(os.path.join(ROOT, ".github", "workflows", "security.yml"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("tools/security_audit.py", text)
        self.assertIn("--request", text)
        self.assertIn("--reports", text)
        self.assertIn("security/badges", text)
        self.assertIn("security/audits", text)
        self.assertIn("contents: write", text)
        self.assertIn("branches: [master]", text)
        # one audit per skill folder, discovered rather than hard-coded
        self.assertIn("tools/package_skills.py --list-skills", text)
        self.assertIn("matrix:", text)
        self.assertIn("fromJSON(needs.skills.outputs.list)", text)
        self.assertIn('--skill "${{ matrix.skill }}"', text)
        self.assertIn("security/badges/${{ matrix.skill }}", text)
        self.assertIn("merge-multiple: true", text)

    def test_security_workflow_prunes_stale_badges(self):
        with open(os.path.join(ROOT, ".github", "workflows", "security.yml"), encoding="utf-8") as fh:
            text = fh.read()
        # The badges branch is generated, so a file this run did not produce is
        # deleted instead of lingering under the old flat layout.
        self.assertIn("git ls-files security/badges security/audits", text)
        self.assertIn('git rm -q -- "$path"', text)

    def test_repository_rules_use_the_local_skill(self):
        with open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("skills/git-checkpoints/scripts/checkpoint.py", text)
        self.assertIn("Commit locally only", text)
        self.assertIn("Never create a merge commit", text)

    def test_every_code_file_starts_with_the_shebang_and_licence_header(self):
        licence = ["# Copyright 2026 Joel Vaz", "# SPDX-License-Identifier: MIT", ""]
        checked = 0
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [name for name in dirs if name not in (".git", "__pycache__")]
            for name in files:
                if not name.endswith((".py", ".ps1", ".sh")):
                    continue
                path = os.path.join(base, name)
                with open(path, encoding="utf-8") as fh:
                    lines = [next(fh, "").rstrip("\n") for _ in range(5)]
                if lines[0].startswith("#!"):
                    self.assertEqual([lines[0], ""] + licence, lines[:5], path)
                else:
                    self.assertEqual(licence, lines[:3], path)
                checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_readme_shows_badges_for_every_skill(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.assertEqual("# git-checkpoints", readme.splitlines()[0])

        skills = package_skills.find_skills(ROOT)
        self.assertGreaterEqual(len(skills), 2)
        for skill in skills:
            self.assertIn("skills/%s/SKILL.md" % skill, readme, "the README never links %s" % skill)
            self.assertIn("### %s" % skill, readme)
            for name in ("gen", "socket", "snyk"):
                self.assertIn("badges/security/badges/%s/%s.json" % (skill, name), readme)
                self.assertIn("blob/badges/security/audits/%s/%s.md" % (skill, name), readme)

    def test_every_skill_folder_has_a_skill_md(self):
        for skill in package_skills.find_skills(ROOT):
            with open(os.path.join(ROOT, "skills", skill, "SKILL.md"), encoding="utf-8") as fh:
                self.assertRegex(fh.read(), r"^---\nname: %s\n" % re.escape(skill))


if __name__ == "__main__":
    unittest.main()
