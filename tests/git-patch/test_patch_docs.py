#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code contracts for the git-patch skill.

Every documented helper command must parse, every referenced file must exist,
and the text must keep the rules the helper enforces: the helper is read-only
and never runs format-patch, am or apply, mailbox patches stay distinct from
raw diffs, am conflicts are gated, and every patch file is untrusted data.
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

SKILL = skill("git-patch")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import patch_guard  # noqa: E402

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
                m = re.match(r"^python3? [^\s]*patch_guard\.py\s+(.*)$", line)
                if not m:
                    continue
                argv = shlex.split(re.sub(r"<[^>]+>", "main", m.group(1)))
                found.append((os.path.basename(path), tuple(argv)))
    return sorted(set(found))


def parser():
    return patch_guard.build_parser()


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
                    self.fail("%s documents an invalid command: patch_guard.py %s\n%s"
                              % (path, " ".join(argv), err.getvalue().strip()))

    def test_every_documented_flag_exists(self):
        choices = parser()._subparsers._group_actions[0].choices
        for path, argv in documented_commands():
            for arg in argv:
                if arg.startswith("-"):
                    self.assertIn(arg, choices[argv[0]]._option_string_actions,
                                  "%s documents unknown flag %s for `patch_guard.py %s`"
                                  % (path, arg, argv[0]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(path) for path in DOC_FILES)
        for name in patch_guard.COMMANDS:
            self.assertRegex(text, r"patch_guard\.py\s+%s\b|`%s`"
                             % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        for path in DOC_FILES:
            for _lang, body in fenced_blocks(read(path)):
                for line in body.splitlines():
                    if "patch_guard.py" not in line or line.lstrip().startswith("#"):
                        continue
                    for bad in (" | ", "&&", "<<", "$(", "`", ">"):
                        self.assertNotIn(bad, line, "%s: shell feature %r in: %s"
                                         % (os.path.basename(path), bad, line))

    def test_no_documented_write_subcommand(self):
        choices = parser()._subparsers._group_actions[0].choices
        for name in ("export", "format-patch", "am", "apply", "send-email",
                     "continue", "abort", "skip", "commit", "push"):
            self.assertNotIn(name, choices)


class Files(unittest.TestCase):
    def test_front_matter(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertEqual("git-patch", re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip())
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertGreater(len(desc), 100)
        self.assertLessEqual(len(desc), 1024)
        for word in ("patch", "series", "format-patch", "am", "apply", "mailbox",
                     "untrusted", "verify", "offline", "network", "forge",
                     "conflict", "empty", "use whenever", "export commits as patch files",
                     "apply a patch series", "resolve a git am conflict"):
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
        self.assertRegex(read(os.path.join(SKILL, "scripts", "patch_guard.py")),
                         re.compile(r'^VERSION = "\d+\.\d+\.\d+"$', re.M))

    def test_skill_keeps_the_safety_rules(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        for phrase in ("read-only", "never runs", "never writes", "never reaches the network",
                       "untrusted", "mailbox", "raw diff", "git format-patch", "git am",
                       "git apply", "git am --continue", "git am --abort",
                       "git am --skip", "git-bundle", "git-cherry-pick", "git-rebase",
                       "--unsafe-paths", "--empty=drop", "--allow-empty",
                       "git apply --check", "already applied", "cover letter"):
            self.assertIn(phrase, text, phrase)

    def test_format_reference_covers_formats_and_headers(self):
        text = read(os.path.join(SKILL, "references", "format.md"))
        for phrase in ("[PATCH 1/2]", "From <sha>", "From:", "Date:", "Subject:",
                       "diff --git", "GIT binary patch", "120000", "160000",
                       "--cover-letter", "[PATCH 0/N]", "--root", "--stdout",
                       "raw diff", "mailbox", "empty patch", "merge"):
            self.assertIn(phrase, text, phrase)

    def test_workflows_reference_covers_local_commands(self):
        text = read(os.path.join(SKILL, "references", "workflows.md"))
        for phrase in ("git format-patch -o", "git am ", "git apply",
                       "git apply --check", "--output=change.diff",
                       "git am --continue", "git am --abort", "git am --skip",
                       "git am -3", "git am --show-current-patch=diff",
                       "git range-diff", "--range-diff", "--cover-letter", "--root",
                       "git log", "git-bundle", "git-checkpoints", "already applied"):
            self.assertIn(phrase, text, phrase)

    def test_safety_reference_covers_boundaries_and_limits(self):
        text = read(os.path.join(SKILL, "references", "safety.md"))
        for phrase in ("untrusted", "--unsafe-paths", "symlink", "submodule", "binary",
                       "GIT binary patch", "applypatch-msg", "pre-applypatch",
                       "post-applypatch", "not authenticated", "network", "forge",
                       "git-bundle", "git-recover", "64 MiB", "4 MiB",
                       ".git/rebase-apply", "conflict markers", "container",
                       "credentials", "git am --continue", "git am --abort"):
            self.assertIn(phrase, text, phrase)

    def test_no_placeholder_text(self):
        for path in DOC_FILES:
            self.assertNotRegex(read(path), r"\b(TODO|TBD|FIXME|XXX)\b", os.path.basename(path))

    def test_headings_start_at_level_one(self):
        for path in DOC_FILES:
            first = next(line for line in read(path).splitlines() if line.startswith("#"))
            self.assertTrue(first.startswith("# "), path)

    def test_merge_limits_are_named(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        self.assertIn("merge commits are in the range", text)
        self.assertIn("git format-patch` for merges or full history", text)


class Helper(unittest.TestCase):
    def test_the_helper_is_standard_library_only(self):
        text = read(os.path.join(SKILL, "scripts", "patch_guard.py"))
        imports = set(re.findall(r"^(?:import|from)\s+(\w+)", text, re.M))
        self.assertLessEqual(imports, {"__future__", "argparse", "os", "re", "shlex",
                                       "stat", "subprocess", "sys", "typing"})

    def test_the_helper_never_runs_a_shell_or_network(self):
        text = read(os.path.join(SKILL, "scripts", "patch_guard.py"))
        for forbidden in ("shell=True", "os.system", "urllib", "socket", "http"):
            self.assertNotIn(forbidden, text)

    def test_the_helper_never_writes_files(self):
        text = read(os.path.join(SKILL, "scripts", "patch_guard.py"))
        for forbidden in ('"w"', "'w'", '"wb"', "'wb'", "os.mkdir", "os.makedirs",
                          "os.remove", "os.replace", "shutil", "tempfile"):
            self.assertNotIn(forbidden, text)

    def test_the_helper_runs_git_only_through_the_git_wrapper(self):
        text = read(os.path.join(SKILL, "scripts", "patch_guard.py"))
        self.assertEqual(1, text.count("subprocess.run("))
        for forbidden in ('"send-email"', '"push"', '"commit-tree"', '"commit"\b'):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
