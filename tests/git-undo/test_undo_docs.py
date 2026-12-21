#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation contracts for git-undo: the text and the helper agree."""
import os
import re
import sys
import unittest

from support import skill  # adds the shared scripts directory to sys.path

SKILL = skill("git-undo")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import undo_guard  # noqa: E402


def read(rel):
    with open(os.path.join(SKILL, rel), encoding="utf-8") as fh:
        return fh.read()


class Docs(unittest.TestCase):
    def test_frontmatter_names_the_skill_and_its_triggers(self):
        text = read("SKILL.md")
        self.assertTrue(text.startswith("---\nname: git-undo\n"))
        description = text.split("description:", 1)[1].split("\n", 1)[0]
        for word in ("undo", "unstage", "reset", "restore", "clean", "revert"):
            self.assertIn(word, description.lower())

    def test_every_helper_command_is_documented(self):
        text = read("SKILL.md")
        for command in undo_guard.COMMANDS:
            self.assertIn("undo_guard.py %s" % command, text,
                          "SKILL.md never mentions %s" % command)

    def test_references_are_linked_and_present(self):
        text = read("SKILL.md")
        links = re.findall(r"\]\((references/[^)]+)\)", text)
        self.assertGreaterEqual(len(links), 2)
        for link in links:
            self.assertTrue(os.path.isfile(os.path.join(SKILL, link)), link)

    def test_relative_links_resolve(self):
        text = read("SKILL.md")
        for link in re.findall(r"\]\(([^)#]+\.md)\)", text):
            if link.startswith("http"):
                continue
            self.assertTrue(os.path.isfile(os.path.join(SKILL, link)), link)

    def test_skill_states_its_destructive_and_network_boundaries(self):
        text = " ".join(read("SKILL.md").split())
        self.assertIn("never runs a destructive command", text)
        self.assertIn("never fetches, pushes or reaches the network", text)

    def test_version_gate_for_restore_and_switch_is_documented(self):
        text = read("SKILL.md")
        self.assertIn("Git 2.23+", text)
        self.assertIn("git restore", text)
        self.assertIn("git switch", text)

    def test_matrix_covers_each_undo_layer(self):
        text = read(os.path.join("references", "undo-matrix.md"))
        for phrase in ("git restore --staged", "git reset --soft", "git reset --mixed",
                       "git reset --hard", "git revert", "git clean -n", "git branch -f"):
            self.assertIn(phrase, text)

    def test_safety_reference_covers_snapshots_clean_and_recovery(self):
        text = read(os.path.join("references", "safety.md"))
        for phrase in ("refs/undo", "git stash create", "git clean -n",
                       "git clean -fdx", "git-recover", "Remote-tracking refs"):
            self.assertIn(phrase, text)

    def test_no_placeholder_text(self):
        for rel in ("SKILL.md", os.path.join("references", "undo-matrix.md"),
                    os.path.join("references", "safety.md")):
            self.assertNotRegex(read(rel), r"\b(TODO|TBD|FIXME|XXX)\b", rel)

    def test_headings_start_at_level_one(self):
        for rel in ("SKILL.md", os.path.join("references", "undo-matrix.md"),
                    os.path.join("references", "safety.md")):
            first = next(line for line in read(rel).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), rel)


if __name__ == "__main__":
    unittest.main()
