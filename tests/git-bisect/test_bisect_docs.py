#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code contracts for the git-bisect skill.

Every documented helper command must parse, every referenced file must exist,
and the text must keep the rules the helper enforces: the helper is read-only
and never runs test commands, the worktree and candidate are gated, results
are verified before reset, and untrusted history is never handed to
`git bisect run` without isolation.
"""
import contextlib
import glob
import io
import os
import re
import shlex
import sys
import textwrap
import unittest

from support import skill  # adds the shared scripts directory to sys.path

SKILL = skill("git-bisect")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import bisect_guard  # noqa: E402

DOC_FILES = ([os.path.join(SKILL, "SKILL.md")]
             + sorted(glob.glob(os.path.join(SKILL, "references", "*.md"))))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fenced_blocks(text):
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)```(\w*)\s*$", lines[i])
        if m:
            j, body = i + 1, []
            while j < len(lines) and not re.match(r"^\s*```\s*$", lines[j]):
                body.append(lines[j])
                j += 1
            yield m.group(2), textwrap.dedent("\n".join(body))
            i = j
        i += 1


def documented_commands():
    found = []
    for path in DOC_FILES:
        for _lang, body in fenced_blocks(read(path)):
            for line in body.splitlines():
                line = re.sub(r"\s+#.*$", "", line.strip())
                m = re.match(r"^python3? [^\s]*bisect_guard\.py\s+(.*)$", line)
                if not m:
                    continue
                argv = shlex.split(re.sub(r"<[^>]+>", "main", m.group(1)))
                found.append((os.path.basename(path), tuple(argv)))
    return sorted(set(found))


def parser():
    return bisect_guard.build_parser()


class Commands(unittest.TestCase):
    def test_commands_were_found(self):
        self.assertGreaterEqual(len(documented_commands()), 4)

    def test_every_documented_command_parses(self):
        for path, argv in documented_commands():
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    parser().parse_args(list(argv))
                except SystemExit:
                    self.fail("%s documents an invalid command: bisect_guard.py %s\n%s"
                              % (path, " ".join(argv), err.getvalue().strip()))

    def test_every_documented_flag_exists(self):
        choices = parser()._subparsers._group_actions[0].choices
        for path, argv in documented_commands():
            for arg in argv:
                if arg.startswith("-"):
                    self.assertIn(arg, choices[argv[0]]._option_string_actions,
                                  "%s documents unknown flag %s for `bisect_guard.py %s`"
                                  % (path, arg, argv[0]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for name in bisect_guard.COMMANDS:
            self.assertRegex(text, r"bisect_guard\.py\s+%s\b|`%s`"
                             % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        for path in DOC_FILES:
            for _lang, body in fenced_blocks(read(path)):
                for line in body.splitlines():
                    if "bisect_guard.py" not in line or line.lstrip().startswith("#"):
                        continue
                    for bad in (" | ", "&&", "<<", "$(", "`"):
                        self.assertNotIn(bad, line, "%s: shell feature %r in: %s"
                                         % (os.path.basename(path), bad, line))

    def test_no_documented_run_subcommand(self):
        choices = parser()._subparsers._group_actions[0].choices
        self.assertNotIn("run", choices)


class Files(unittest.TestCase):
    def test_front_matter(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertEqual("git-bisect", re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip())
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertGreater(len(desc), 100)
        self.assertLessEqual(len(desc), 1024)
        for word in ("bisect", "regression", "first bad commit", "good", "bad",
                     "git bisect run", "skip"):
            self.assertIn(word, desc.lower())

    def test_referenced_files_exist(self):
        for path in DOC_FILES:
            for ref in re.findall(r"`((?:references|scripts)/[\w./-]+)`", read(path)):
                self.assertTrue(os.path.exists(os.path.join(SKILL, ref.rstrip("."))),
                                "%s mentions missing %s" % (os.path.basename(path), ref))

    def test_every_reference_is_linked_from_skill_md(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        for path in glob.glob(os.path.join(SKILL, "references", "*.md")):
            self.assertIn("references/%s" % os.path.basename(path), text,
                          "SKILL.md never links %s" % path)

    def test_relative_links_resolve(self):
        for path in DOC_FILES:
            for link in re.findall(r"\]\(([^)#]+\.md)\)", read(path)):
                if link.startswith("http"):
                    continue
                target = os.path.normpath(os.path.join(os.path.dirname(path), link))
                self.assertTrue(os.path.exists(target), "%s links missing %s" % (path, link))

    def test_skill_md_stays_lean(self):
        self.assertLess(len(read(os.path.join(SKILL, "SKILL.md")).splitlines()), 300)

    def test_the_skill_has_no_forge_dependency(self):
        for path in DOC_FILES:
            text = read(path).lower()
            for host in ("github.com", "gitlab", "bitbucket", "gh pr", "pull-request", "api."):
                self.assertNotIn(host, text, "%s depends on a forge: %s" % (os.path.basename(path), host))

    def test_the_helper_states_the_same_version(self):
        self.assertRegex(read(os.path.join(SKILL, "scripts", "bisect_guard.py")),
                         re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M))

    def test_skill_keeps_the_safety_rules(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        self.assertIn("never pushes", text)
        self.assertIn("never fetches", text)
        self.assertIn("read-only", text)
        self.assertIn("never runs your test command", text)
        self.assertIn("BISECT_EXPECTED_REV", text)
        self.assertIn("git bisect reset", text)
        self.assertIn("untrusted history", text)
        self.assertIn("git-recover", text)
        self.assertIn("tests", text)
        self.assertIn("last candidate tested", text)
        self.assertIn("reported first bad", text)

    def test_layout_reference_covers_state_and_per_worktree_scope(self):
        text = read(os.path.join(SKILL, "references", "layout.md"))
        for phrase in ("BISECT_START", "BISECT_NAMES", "BISECT_TERMS", "BISECT_LOG",
                       "BISECT_EXPECTED_REV", "BISECT_HEAD", "BISECT_ANCESTORS_OK",
                       "BISECT_RUN", "worktrees/<id>/", "refs/bisect/", "per-worktree",
                       "shas", "--first-parent", "--no-checkout",
                       "git bisect reset", "BISECT_TERMS"):
            self.assertIn(phrase, text, phrase)

    def test_automation_reference_covers_exit_codes_and_replay(self):
        text = read(os.path.join(SKILL, "references", "automation.md"))
        for phrase in ("git bisect run", "125", "126", "127", "128",
                       "We cannot bisect more!", "git bisect log", "git bisect replay",
                       "no shell", "bisect_guard.py"):
            self.assertIn(phrase, text, phrase)

    def test_safety_reference_covers_gates_and_cleanup(self):
        text = read(os.path.join(SKILL, "references", "safety.md"))
        for phrase in ("untracked", "unmerged", "merge", "rebase", "cherry-pick",
                       "revert", "detached", "--first-parent", "git bisect reset",
                       "refs/bisect", "git-recover", "untrusted", "network",
                       "last candidate tested"):
            self.assertIn(phrase, text, phrase)

    def test_no_placeholder_text(self):
        for path in DOC_FILES:
            self.assertNotRegex(read(path), r"\b(TODO|TBD|FIXME|XXX)\b", os.path.basename(path))

    def test_headings_start_at_level_one(self):
        for path in DOC_FILES:
            first = next(line for line in read(path).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), path)


class Helper(unittest.TestCase):
    def test_the_helper_is_standard_library_only(self):
        text = read(os.path.join(SKILL, "scripts", "bisect_guard.py"))
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
        self.assertLessEqual(imports, {"__future__", "argparse", "os", "re", "shlex",
                                       "subprocess", "sys", "typing"})

    def test_the_helper_never_runs_a_shell_or_network(self):
        text = read(os.path.join(SKILL, "scripts", "bisect_guard.py"))
        for forbidden in ("shell=True", "os.system", "urllib", "socket", "http"):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
