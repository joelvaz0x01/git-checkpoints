#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code contracts for the git-cherry-pick skill.

Every documented command must parse, every referenced file must exist, and
the text must keep the rules the helper enforces: published history is never
rewritten, a merge needs its mainline parent, a conflict is resolved before
`--continue`, and the result is verified with patch-id.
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

SKILL = skill("git-cherry-pick")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import pick_guard  # noqa: E402

DOC_FILES = ([os.path.join(SKILL, "SKILL.md")]
             + sorted(glob.glob(os.path.join(SKILL, "references", "*.md"))))
MARKERS = ("<<<<<<< ", ">>>>>>> ", "||||||| ")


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
                m = re.match(r"^python3? [^\s]*pick_guard\.py\s+(.*)$", line)
                if not m:
                    continue
                argv = shlex.split(re.sub(r"<[^>]+>", "main", m.group(1)))
                found.append((os.path.basename(path), tuple(argv)))
    return sorted(set(found))


def parser():
    return pick_guard.build_parser()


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
                    self.fail("%s documents an invalid command: pick_guard.py %s\n%s"
                              % (path, " ".join(argv), err.getvalue().strip()))

    def test_every_documented_flag_exists(self):
        choices = parser()._subparsers._group_actions[0].choices
        for path, argv in documented_commands():
            for arg in argv:
                if arg.startswith("-"):
                    self.assertIn(arg, choices[argv[0]]._option_string_actions,
                                  "%s documents unknown flag %s for `pick_guard.py %s`"
                                  % (path, arg, argv[0]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for name in pick_guard.COMMANDS:
            self.assertRegex(text, r"pick_guard\.py\s+%s\b|`%s`"
                             % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        for path in DOC_FILES:
            for _lang, body in fenced_blocks(read(path)):
                for line in body.splitlines():
                    if "pick_guard.py" not in line or line.lstrip().startswith("#"):
                        continue
                    for bad in (" | ", "&&", "<<", "$(", "`"):
                        self.assertNotIn(bad, line, "%s: shell feature %r in: %s"
                                         % (os.path.basename(path), bad, line))


class Files(unittest.TestCase):
    def test_front_matter(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertEqual("git-cherry-pick", re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip())
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertGreater(len(desc), 100)
        self.assertLessEqual(len(desc), 1024)
        for word in ("cherry-pick", "backport", "revert", "conflict", "patch-id"):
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

    def test_no_line_looks_like_an_unresolved_conflict(self):
        for path in DOC_FILES:
            for number, line in enumerate(read(path).splitlines(), 1):
                for marker in MARKERS:
                    self.assertFalse(line.startswith(marker),
                                     "%s:%d would fail pick_guard.py check"
                                     % (os.path.basename(path), number))

    def test_the_helper_states_the_same_version(self):
        self.assertRegex(read(os.path.join(SKILL, "scripts", "pick_guard.py")),
                         re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M))

    def test_skill_keeps_the_safety_rules(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        self.assertIn("Never rewrite published history", text)
        self.assertIn("Never force-push", text)
        self.assertIn("-m", text)
        self.assertIn("--continue", text)
        self.assertIn("--abort", text)
        self.assertIn("patch-id", text)
        self.assertIn("tests", text)

    def test_skip_and_abort_are_documented_as_destructive(self):
        text = read(os.path.join(SKILL, "references", "conflicts.md"))
        self.assertIn("`--skip`", text)
        self.assertIn("Dropping a commit", text)
        self.assertIn("`--abort`", text)
        self.assertIn("`--quit`", text)

    def test_conflicts_reference_covers_state_and_conflict_handling(self):
        text = read(os.path.join(SKILL, "references", "conflicts.md"))
        for phrase in ("CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer/todo", "MERGE_MSG",
                       "rerere", "--empty=drop|keep|stop", "-x", "git add"):
            self.assertIn(phrase, text)

    def test_reverts_reference_covers_merges_and_published_history(self):
        text = read(os.path.join(SKILL, "references", "reverts.md"))
        for phrase in ("-m 1", "-m 2", "Parents are numbered", "Reverting a revert",
                       "git revert", "handling-regressions.rst", "force-push"):
            self.assertIn(phrase, text)

    def test_version_gates_are_listed(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for feature in ("--empty", "rerere.enabled", "--rerere-autoupdate"):
            self.assertIn(feature, text)

    def test_no_placeholder_text(self):
        for path in DOC_FILES:
            self.assertNotRegex(read(path), r"\b(TODO|TBD|FIXME|XXX)\b", os.path.basename(path))

    def test_headings_start_at_level_one(self):
        for path in DOC_FILES:
            first = next(line for line in read(path).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), path)


class Helper(unittest.TestCase):
    def test_the_helper_is_standard_library_only(self):
        text = read(os.path.join(SKILL, "scripts", "pick_guard.py"))
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
        self.assertLessEqual(imports, {"__future__", "argparse", "os", "re", "shlex",
                                       "subprocess", "sys", "typing"})


if __name__ == "__main__":
    unittest.main()
