#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation contracts for git-remote: the text and the helper agree."""
import os
import re
import sys
import unittest

from support import skill  # adds the shared scripts directory to sys.path

SKILL = skill("git-remote")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import remote_guard  # noqa: E402


def read(rel):
    with open(os.path.join(SKILL, rel), encoding="utf-8") as fh:
        return fh.read()


class Docs(unittest.TestCase):
    def test_frontmatter_names_the_skill_and_its_triggers(self):
        text = read("SKILL.md")
        self.assertTrue(text.startswith("---\nname: git-remote\n"))
        description = text.split("description:", 1)[1].split("\n", 1)[0]
        for word in ("remote", "fetch", "prune", "pull", "push", "publish",
                     "online", "force-with-lease", "upstream", "fork"):
            self.assertIn(word, description.lower())

    def test_every_helper_command_is_documented(self):
        text = read("SKILL.md")
        for command in remote_guard.COMMANDS:
            self.assertIn("remote_guard.py %s" % command, text,
                          "SKILL.md never mentions %s" % command)
        for subcommand in ("fetch", "pull", "push"):
            self.assertIn("remote_guard.py plan %s" % subcommand, text,
                          "SKILL.md never mentions plan %s" % subcommand)
        for subcommand in ("status", "enable", "disable", "fetch", "pull", "push"):
            self.assertIn("remote_guard.py online %s" % subcommand, text,
                          "SKILL.md never mentions online %s" % subcommand)
        self.assertIn("remote_guard.py inspect", text)
        self.assertIn("remote_guard.py verify", text)
        self.assertIn("verify --rewrite", text)

    def test_references_are_linked_and_present(self):
        text = read("SKILL.md")
        links = re.findall(r"\]\((references/[^)]+)\)", text)
        self.assertGreaterEqual(len(links), 2)
        for link in links:
            self.assertTrue(os.path.isfile(os.path.join(SKILL, link)), link)

    def test_relative_links_resolve(self):
        for name in ("SKILL.md", os.path.join("references", "workflows.md"),
                     os.path.join("references", "safety.md"),
                     os.path.join("references", "online.md")):
            text = read(name)
            base = os.path.dirname(os.path.join(SKILL, name))
            for link in re.findall(r"\]\(([^)#]+\.md)\)", text):
                if link.startswith("http"):
                    continue
                self.assertTrue(os.path.isfile(os.path.join(base, link)),
                                "%s: %s" % (name, link))

    def test_skill_states_its_read_only_and_network_boundaries(self):
        text = " ".join(read("SKILL.md").split())
        self.assertIn("In its default planning commands, `remote_guard.py` is read-only", text)
        self.assertIn("never fetches, pulls, pushes, prunes", text)
        self.assertIn("never reaches the network", text)
        self.assertIn("read-only", text)

    def test_online_mode_is_opt_in_and_stops_on_request(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("Optional online management (opt-in)",
                       "ask the user whether they want git-remote",
                       "Never enable it without an explicit yes",
                       "remote_guard.py online enable",
                       "remote_guard.py online status",
                       "remote_guard.py online fetch",
                       "remote_guard.py online pull",
                       "remote_guard.py online push",
                       "online disable",
                       "until the user asks to stop",
                       "local Git metadata",
                       "never committed",
                       "never write it into `AGENTS.md` or another project file",
                       "standing authorization for all remote management of the user's task",
                       "not only local Git work",
                       "all remote management for the task is authorized",
                       "online status"):
            self.assertIn(phrase, text)
        online = " ".join(read(os.path.join("references", "online.md")).split())
        for phrase in ("only after the user explicitly asks",
                       "online enable", "online disable",
                       "shared by linked worktrees", "until the user asks to stop",
                       "terminal prompts disabled",
                       "same gates as `plan`",
                       "not executed",
                       "untrusted data",
                       "Never write online state into `AGENTS.md`",
                       "authorizes all remote management for the ongoing task the user requested, not only local Git state",
                       "online status"):
            self.assertIn(phrase, online)
        safety = " ".join(read(os.path.join("references", "safety.md")).split())
        self.assertIn("all remote management for the task is authorized, not only local Git work", safety)
        workflows = " ".join(read(os.path.join("references", "workflows.md")).split())
        self.assertIn("manage all remote operations for the task through these commands, not only local Git work", workflows)

    def test_pull_rules_require_explicit_strategy_and_gates(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("--ff-only", "--merge", "--rebase",
                       "requires an explicit strategy", "dirty",
                       "in progress", "detached", "gone", "diverged"):
            self.assertIn(phrase, text)

    def test_publishing_gate_is_controlled_by_the_skill(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("owns the remote publish gate",
                       "A local commit alone is not permission to push",
                       "Publishing is a deliberate remote step",
                       "Push only when the user asked",
                       "other branches, tags or mirrors"):
            self.assertIn(phrase, text)
        safety = " ".join(read(os.path.join("references", "safety.md")).split())
        self.assertIn("Pushing is authorized only by the user's request", safety)

    def test_push_rules_require_explicit_refspec_and_safe_lease(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("explicit refspec", "-u", "never use bare `--force`",
                       "--force-with-lease=<ref>:<expected-oid>",
                       "verify --rewrite", "pinned"):
            self.assertIn(phrase, text)
        self.assertNotIn("git push --force origin", text)
        self.assertNotIn("git push --force ", text)

    def test_fork_tracking_and_cleanup_are_covered(self):
        text = " ".join(read("SKILL.md").split())
        for phrase in ("origin", "upstream", "fork", "set-upstream-to",
                       "gone", "git branch -d", "git branch -D",
                       "fetch --prune", "redacts URL"):
            self.assertIn(phrase, text)

    def test_workflows_reference_covers_walks_and_rewrite(self):
        text = read(os.path.join("references", "workflows.md"))
        for phrase in ("git fetch --prune --atomic", "git pull --ff-only",
                       "git pull --rebase", "git push -u", "upstream",
                       "origin", "git branch --set-upstream-to",
                       "git branch --merged", "git branch -d",
                       "verify --rewrite", "--force-with-lease=",
                       "plan push --rewrite", "<fetched-remote-oid>",
                       "online enable", "online disable", "online fetch"):
            self.assertIn(phrase, text)

    def test_safety_reference_covers_gates_credentials_and_recovery(self):
        text = read(os.path.join("references", "safety.md"))
        for phrase in ("dirty worktree", "--ff-only", "--merge", "--rebase",
                       "never use bare `--force`", "pinned lease",
                       "merge base", "redacts userinfo", "untrusted data",
                       "shallow", "git branch -D", "git-recover",
                       "Online mode opt-in", "online enable", "online disable"):
            self.assertIn(phrase, text)

    def test_remote_inspection_keeps_credentials_redacted(self):
        text = " ".join(read("SKILL.md").split())
        self.assertIn("Shows remotes with redacted URLs", text)
        self.assertIn("do not print raw remote URLs", text)
        self.assertNotIn("git remote -v", text)
        safety = " ".join(read(os.path.join("references", "safety.md")).split())
        self.assertIn("remote_guard.py inspect", safety)
        self.assertNotIn("git remote -v", safety)

    def test_no_placeholder_text(self):
        for rel in ("SKILL.md", os.path.join("references", "workflows.md"),
                    os.path.join("references", "safety.md"),
                    os.path.join("references", "online.md")):
            self.assertNotRegex(read(rel), r"\b(TODO|TBD|FIXME|XXX)\b", rel)

    def test_headings_start_at_level_one(self):
        for rel in ("SKILL.md", os.path.join("references", "workflows.md"),
                    os.path.join("references", "safety.md"),
                    os.path.join("references", "online.md")):
            first = next(line for line in read(rel).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), rel)


if __name__ == "__main__":
    unittest.main()
