#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation contracts for git-recover: the text and the helper agree."""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKILLS = os.path.join(ROOT, "skills")
SKILL = os.path.join(SKILLS, "git-recover")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import recover  # noqa: E402


def read(rel):
    with open(os.path.join(SKILL, rel), encoding="utf-8") as fh:
        return fh.read()


class Docs(unittest.TestCase):
    def test_frontmatter_names_the_skill_and_its_triggers(self):
        text = read("SKILL.md")
        self.assertTrue(text.startswith("---\nname: git-recover\n"))
        description = text.split("description:", 1)[1].split("\n", 1)[0]
        for word in ("recover", "lost", "reset", "stash", "deleted"):
            self.assertIn(word, description.lower())

    def test_every_helper_command_is_documented(self):
        text = read("SKILL.md")
        for command in recover.COMMANDS:
            self.assertIn("recover.py %s" % command, text, "SKILL.md never mentions %s" % command)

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

    def test_skill_bans_the_commands_that_destroy_evidence(self):
        text = read("SKILL.md")
        for phrase in ("git gc --prune=now", "git reflog expire", "git prune"):
            self.assertIn(phrase, text)

    def test_rescue_before_reset_is_stated(self):
        text = read("SKILL.md")
        self.assertIn("Never `git reset --hard` to", text)
        self.assertIn("Rescue to a branch", text)

    def test_reflog_reference_has_the_undo_table(self):
        text = read(os.path.join("references", "reflog.md"))
        for row in ("git commit --amend", "git reset --hard <ref>", "git rebase",
                    "git stash drop", "ORIG_HEAD", "gc.reflogExpire"):
            self.assertIn(row, text)

    def test_lost_objects_reference_covers_stash_and_index(self):
        text = read(os.path.join("references", "lost-objects.md"))
        for phrase in ("dangling blob", "refs/stash", "git write-tree", "gc.pruneExpire"):
            self.assertIn(phrase, text)

    def test_no_placeholder_text(self):
        for rel in ("SKILL.md", os.path.join("references", "reflog.md"),
                    os.path.join("references", "lost-objects.md")):
            self.assertNotRegex(read(rel), r"\b(TODO|TBD|FIXME|XXX)\b", rel)

    def test_headings_start_at_level_one(self):
        for rel in ("SKILL.md", os.path.join("references", "reflog.md"),
                    os.path.join("references", "lost-objects.md")):
            first = next(line for line in read(rel).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), rel)


if __name__ == "__main__":
    unittest.main()
