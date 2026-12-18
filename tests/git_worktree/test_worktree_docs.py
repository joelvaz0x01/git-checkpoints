#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code contracts for the git-worktree skill.

Every documented helper command must parse, every referenced file must exist,
and the text must keep the rules the helper enforces: linked worktrees share
refs, a branch is not checked out twice by force, locks and dirty trees gate
removal, detached commits are checked before removal, and repair comes before
pruning a moved tree.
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

SKILL = skill("git-worktree")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import worktree_guard  # noqa: E402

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
                m = re.match(r"^python3? [^\s]*worktree_guard\.py\s+(.*)$", line)
                if not m:
                    continue
                argv = shlex.split(re.sub(r"<[^>]+>", "main", m.group(1)))
                found.append((os.path.basename(path), tuple(argv)))
    return sorted(set(found))


def parser():
    return worktree_guard.build_parser()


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
                    self.fail("%s documents an invalid command: worktree_guard.py %s\n%s"
                              % (path, " ".join(argv), err.getvalue().strip()))

    def test_every_documented_flag_exists(self):
        choices = parser()._subparsers._group_actions[0].choices
        for path, argv in documented_commands():
            for arg in argv:
                if arg.startswith("-"):
                    self.assertIn(arg, choices[argv[0]]._option_string_actions,
                                  "%s documents unknown flag %s for `worktree_guard.py %s`"
                                  % (path, arg, argv[0]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for name in worktree_guard.COMMANDS:
            self.assertRegex(text, r"worktree_guard\.py\s+%s\b|`%s`"
                             % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        for path in DOC_FILES:
            for _lang, body in fenced_blocks(read(path)):
                for line in body.splitlines():
                    if "worktree_guard.py" not in line or line.lstrip().startswith("#"):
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
        self.assertEqual("git-worktree", re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip())
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertGreater(len(desc), 100)
        self.assertLessEqual(len(desc), 1024)
        for word in ("worktree", "linked", "parallel", "prune", "remove", "detached"):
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
                                     "%s:%d would fail a conflict gate"
                                     % (os.path.basename(path), number))

    def test_the_helper_states_the_same_version(self):
        self.assertRegex(read(os.path.join(SKILL, "scripts", "worktree_guard.py")),
                         re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M))

    def test_skill_keeps_the_safety_rules(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        self.assertIn("never pushes", text)
        self.assertIn("Never force a second checkout", text)
        self.assertIn("detached", text)
        self.assertIn("git worktree repair", text)
        self.assertIn("git worktree prune", text)
        self.assertIn("git-recover", text)
        self.assertIn("tests", text)

    def test_layout_reference_covers_shared_state_and_configuration(self):
        text = read(os.path.join(SKILL, "references", "layout.md"))
        for phrase in ("$GIT_COMMON_DIR", "$GIT_DIR", "worktrees/<id>", "gitdir:",
                       "extensions.worktreeConfig", "extensions.relativeWorktrees",
                       "worktree.guessRemote", "worktree.useRelativePaths",
                       "Git 2.48+", "Git 2.20+", "locked", "submodules", "bare"):
            self.assertIn(phrase, text, phrase)

    def test_creation_reference_covers_add_modes_and_repair(self):
        text = read(os.path.join(SKILL, "references", "creation.md"))
        for phrase in ("basename", "-B", "--detach", "--orphan", "--no-checkout",
                       "--force", "Git 2.42+", "Git 2.29+", "git worktree move",
                       "git worktree repair", "worktree.guessRemote", "relative paths"):
            self.assertIn(phrase, text)

    def test_removal_reference_covers_gates_and_prune(self):
        text = read(os.path.join(SKILL, "references", "removal.md"))
        for phrase in ("--force", "locked", "unmerged", "detached", "--allow-detached",
                       "gc.worktreePruneExpire", "3.months.ago", "--expire",
                       "git worktree repair", "--dry-run", "git-recover"):
            self.assertIn(phrase, text)

    def test_version_gates_are_listed(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for feature in ("Git 2.20+", "Git 2.29+", "Git 2.42+", "Git 2.48+"):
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
        text = read(os.path.join(SKILL, "scripts", "worktree_guard.py"))
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
        self.assertLessEqual(imports, {"__future__", "argparse", "os", "re", "shlex",
                                       "subprocess", "sys", "typing"})

    def test_the_helper_runs_no_shell_and_no_network(self):
        text = read(os.path.join(SKILL, "scripts", "worktree_guard.py"))
        for banned in ("shell=True", "os.system", "urllib", "socket", "http"):
            self.assertNotIn(banned, text, banned)


if __name__ == "__main__":
    unittest.main()
