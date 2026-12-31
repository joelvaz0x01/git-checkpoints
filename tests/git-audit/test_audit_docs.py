#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation contracts for the published git-audit skill."""
import os
import re
import sys
import unittest

from support import SKILLS

SKILL = os.path.join(SKILLS, "git-audit")
SCRIPTS = os.path.join(SKILL, "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

import audit_preflight  # noqa: E402


def read(rel):
    with open(os.path.join(SKILL, rel), encoding="utf-8") as fh:
        return fh.read()


class Docs(unittest.TestCase):
    def test_frontmatter_names_the_skill_and_when_to_use_it(self):
        text = read("SKILL.md")
        self.assertTrue(text.startswith("---\nname: git-audit\n"))
        self.assertIn("use whenever", text.split("---", 2)[1].lower())

    def test_preflight_and_explicit_scanner_rules_are_documented(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("Mandatory preflight before any Git command",
                       "never starts a process",
                       "never runs `git`",
                       "optional and disabled by default",
                       "never auto-detects a scanner or silently falls back",
                       "secrets --scanner betterleaks",
                       "secrets --scanner gitleaks",
                       ".git/git-audit/config.json",
                       "explicit `--scanner` always overrides",
                       "failing repository is never scanned",
                       "bypass the scan",
                       "Betterleaks 2.x",
                       "Gitleaks 8.x",
                       "Finding the scripts.",
                       "Standalone folder"):
            self.assertIn(phrase, text, phrase)

    def test_attack_vector_table_matches_the_helper_catalog(self):
        text = read(os.path.join("references", "attack-vectors.md"))
        rows = re.findall(r"(?m)^\|\s*(V\d+)\s*\|\s*`([a-z0-9-]+)`\s*\|", text)
        self.assertEqual([(vector, name) for vector, name in
                          sorted(audit_preflight.VECTORS.items(), key=lambda item: int(item[0][1:]))],
                         rows)
        for vector, name in audit_preflight.VECTORS.items():
            self.assertIn("`%s`" % name, text, vector)
            self.assertIn(vector, text)

    def test_fixed_versions_are_documented(self):
        text = read(os.path.join("references", "attack-vectors.md"))
        for version in audit_preflight._FIXED_2025.values():
            self.assertIn(".".join(str(part) for part in version), text)
        for version in audit_preflight._FIXED_2026.values():
            self.assertIn(".".join(str(part) for part in version), text)
        self.assertIn("CVE-2025-48384", text)
        self.assertIn("CVE-2025-48385", text)
        self.assertIn("CVE-2026-111760", text)
        self.assertIn("GHSA-vp2w-7xxj-jvxr", text)

    def test_portable_rules_are_present(self):
        text = read(os.path.join("agents", "portable-rules.md"))
        for phrase in ("AUDIT preflight", "AUDIT run", "AUDIT secrets",
                       "--scanner betterleaks|gitleaks", ".git/git-audit/config.json",
                       "never runs git", "no auto-detection"):
            self.assertIn(phrase, text, phrase)


if __name__ == "__main__":
    unittest.main()
