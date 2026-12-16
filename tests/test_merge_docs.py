#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code consistency tests for the git-merge skill.

Same contract as test_docs.py for git-checkpoints: every documented command is
accepted by the real parser, every bundled file exists and is linked, and the
docs never contain a line that would look like an unresolved conflict marker.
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

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "skills", "git-merge")
SCRIPTS = os.path.join(SKILL, "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

import merge_guard  # noqa: E402

DOC_FILES = ([os.path.join(SKILL, "SKILL.md")]
             + sorted(glob.glob(os.path.join(SKILL, "references", "*.md")))
             + sorted(glob.glob(os.path.join(SKILL, "agents", "*.md"))))
MARKERS = ("<<<<<<< ", ">>>>>>> ", "||||||| ")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fenced_blocks(text):
    """Yield (language, dedented body) for every fenced code block."""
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
    """Return [(file, argv)] for every full merge_guard.py invocation in a fence."""
    found = []
    for path in DOC_FILES:
        for _lang, body in fenced_blocks(read(path)):
            for line in body.splitlines():
                line = re.sub(r"\s+#.*$", "", line.strip())
                m = re.match(r"^python3? [^\s]*merge_guard\.py\s+(.*)$", line)
                if not m:
                    continue
                argv = shlex.split(re.sub(r"<[^>]+>", "HEAD", m.group(1)))
                found.append((os.path.basename(path), tuple(argv)))
    return sorted(set(found))


def parser():
    return merge_guard.build_parser()


class Commands(unittest.TestCase):
    def test_commands_were_found(self):
        self.assertGreaterEqual(len(documented_commands()), 6)

    def test_every_documented_command_parses(self):
        for path, argv in documented_commands():
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    parser().parse_args(list(argv))
                except SystemExit:
                    self.fail("%s documents an invalid command: merge_guard.py %s\n%s"
                              % (path, " ".join(argv), err.getvalue().strip()))

    def test_every_documented_flag_exists(self):
        choices = parser()._subparsers._group_actions[0].choices
        for path, argv in documented_commands():
            for arg in argv:
                if arg.startswith("-"):
                    self.assertIn(arg, choices[argv[0]]._option_string_actions,
                                  "%s documents unknown flag %s for `merge_guard.py %s`"
                                  % (path, arg, argv[0]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for name in merge_guard.COMMANDS:
            self.assertRegex(text, r"merge_guard\.py\s+%s\b|`%s`" % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        for path in DOC_FILES:
            for _lang, body in fenced_blocks(read(path)):
                for line in body.splitlines():
                    if "merge_guard.py" not in line or line.lstrip().startswith("#"):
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
        self.assertEqual("git-merge", re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip())
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertGreater(len(desc), 100)
        self.assertLessEqual(len(desc), 1024)

    def test_referenced_files_exist(self):
        for path in DOC_FILES:
            for ref in re.findall(r"`((?:references|agents|scripts)/[\w./-]+)`", read(path)):
                self.assertTrue(os.path.exists(os.path.join(SKILL, ref.rstrip("."))),
                                "%s mentions missing %s" % (os.path.basename(path), ref))

    def test_every_bundled_file_is_linked_from_skill_md(self):
        skill = read(os.path.join(SKILL, "SKILL.md"))
        for sub in ("references", "agents"):
            for path in glob.glob(os.path.join(SKILL, sub, "*.md")):
                self.assertIn("%s/%s" % (sub, os.path.basename(path)), skill,
                              "SKILL.md never mentions %s" % path)

    def test_skill_md_stays_lean(self):
        self.assertLess(len(read(os.path.join(SKILL, "SKILL.md")).splitlines()), 300)

    def test_the_skill_has_no_forge_dependency(self):
        for path in DOC_FILES:
            text = read(path).lower()
            for host in ("github.com", "gitlab", "bitbucket", "gh pr", "pull-request"):
                self.assertNotIn(host, text, "%s depends on a forge: %s" % (os.path.basename(path), host))

    def test_no_line_looks_like_an_unresolved_conflict(self):
        for path in DOC_FILES:
            for number, line in enumerate(read(path).splitlines(), 1):
                for marker in MARKERS:
                    self.assertFalse(line.startswith(marker),
                                     "%s:%d would fail merge_guard.py check" % (os.path.basename(path), number))

    def test_the_helper_states_the_same_version(self):
        self.assertRegex(read(os.path.join(SKILL, "scripts", "merge_guard.py")),
                         re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M))


class Helper(unittest.TestCase):
    def test_the_helper_is_standard_library_only(self):
        text = read(os.path.join(SKILL, "scripts", "merge_guard.py"))
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
        self.assertLessEqual(imports, {"__future__", "argparse", "os", "re", "subprocess", "sys", "typing"})


if __name__ == "__main__":
    unittest.main()
