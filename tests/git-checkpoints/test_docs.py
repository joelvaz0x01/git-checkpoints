#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Documentation <-> code consistency tests.

Keeps SKILL.md, references/*.md and agents/*.md honest: every documented command is accepted by the real
argument parsers, every file they point at exists, every commit message they show passes the linter, and the
"no pipes / heredocs / && in agent-facing commands" portability promise holds.

Run from the repository root:  python3 -m unittest discover -s tests -p "test_*.py"
"""
import contextlib
import glob
import io
import os
import re
import shlex
import textwrap
import unittest

from support import SKILL  # adds the skill's scripts directory to sys.path

import checkpoint  # noqa: E402
import commit_lint  # noqa: E402

DOC_FILES = ([os.path.join(SKILL, "SKILL.md")] + sorted(glob.glob(os.path.join(SKILL, "references", "*.md")))
             + sorted(glob.glob(os.path.join(SKILL, "agents", "*.md"))))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fenced_blocks(text):
    """Yield (language, dedented body) for every fenced code block (also inside list items)."""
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
    """Return [(file, tool, argv, complete)] for every mention of our scripts in the docs.

    `complete` is True for full invocations (`python3 .../checkpoint.py ...`), False for shorthand such as
    `checkpoint.py commit -F <draft>` inside a sentence."""
    found = []
    for path in DOC_FILES:
        text = read(path)
        candidates = re.findall(r"`([^`\n]*(?:checkpoint|commit_lint)\.py[^`\n]*)`", text)
        for lang, body in fenced_blocks(text):
            candidates += [ln for ln in body.splitlines() if re.search(r"(checkpoint|commit_lint)\.py", ln)]
        for c in candidates:
            c = re.sub(r"\s+#.*$", "", c.strip())
            m = re.search(r"(?:(python3?|py -3)\s+)?\"?[^\s\"`]*?(checkpoint|commit_lint)\.py\"?(?:\s+(.*))?$", c)
            if not m or not m.group(3):
                continue  # bare mentions such as the `CP` definition carry no arguments
            rest = m.group(3).split("&&")[0].split(" | ")[0]
            rest = rest.replace("<draft path>", "DRAFT").replace("<base>", "main")
            rest = re.sub(r"<[^>]+>", "X", rest)
            try:
                argv = shlex.split(rest)
            except ValueError:
                continue
            found.append((os.path.relpath(path, SKILL), m.group(2), tuple(argv), bool(m.group(1))))
    return sorted(set(found))


def checkpoint_options(sub):
    choices = checkpoint.build_parser()._subparsers._group_actions[0].choices
    return choices[sub], set(choices[sub]._option_string_actions)


def commit_lint_help():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            commit_lint.main(["--help"])
        except SystemExit:
            pass
    return out.getvalue()


class Commands(unittest.TestCase):
    def test_commands_were_found(self):
        cmds = documented_commands()
        self.assertGreater(len(cmds), 30)
        self.assertTrue(any(not complete for *_, complete in cmds), "shorthand mentions are being checked too")

    def test_every_documented_flag_and_subcommand_exists(self):
        # exact option names only: argparse would also accept abbreviations, which docs must not rely on
        help_text = commit_lint_help()
        names = set(checkpoint.build_parser()._subparsers._group_actions[0].choices)
        for path, tool, argv, _ in documented_commands():
            flags = [a.split("=")[0] for a in (argv[:argv.index("--")] if "--" in argv else argv) if a.startswith("-")]
            if tool == "checkpoint":
                self.assertTrue(argv and argv[0] in names, "%s: unknown subcommand in %s" % (path, argv))
                _, options = checkpoint_options(argv[0])
                for f in flags:
                    self.assertIn(f, options, "%s documents unknown flag %s for `checkpoint.py %s`" % (path, f, argv[0]))
            else:
                for f in flags:
                    self.assertTrue(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(f), help_text),
                                    "%s documents unknown commit_lint flag %s" % (path, f))

    def test_every_complete_documented_command_parses(self):
        for path, tool, argv, complete in documented_commands():
            if not complete:
                continue
            err, out = io.StringIO(), io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                try:
                    if tool == "checkpoint":
                        checkpoint.build_parser().parse_args(list(argv[:argv.index("--")] if "--" in argv else argv))
                    else:
                        commit_lint.main(list(argv) + ["--list-rules"])  # parses every flag, then stops
                except SystemExit:
                    self.fail("%s documents an invalid command: %s.py %s\n%s" % (
                        path, tool, " ".join(argv), err.getvalue().strip()[-300:]))

    def test_every_subcommand_is_documented(self):
        text = "\n".join(read(p) for p in DOC_FILES)
        names = list(checkpoint.build_parser()._subparsers._group_actions[0].choices)
        self.assertGreaterEqual(len(names), 7)
        for name in names:
            self.assertRegex(text, r"checkpoint\.py\s+%s\b|`%s`" % (re.escape(name), re.escape(name)), name)

    def test_agent_facing_commands_need_no_shell_features(self):
        # promise in SKILL.md: every command is a single invocation (no pipes, heredocs, &&, command substitution)
        for path in DOC_FILES:
            for lang, body in fenced_blocks(read(path)):
                for ln in body.splitlines():
                    if re.search(r"(checkpoint|commit_lint)\.py", ln) and not ln.lstrip().startswith("#"):
                        for bad in (" | ", "&&", "<<", "$(", "`"):
                            self.assertNotIn(bad, ln, "%s: shell feature %r in: %s" % (os.path.basename(path), bad, ln))


class Files(unittest.TestCase):
    def test_front_matter(self):
        text = read(os.path.join(SKILL, "SKILL.md"))
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertEqual(re.search(r"^name:\s*(.+)$", fm, re.M).group(1).strip(), "git-checkpoints")
        desc = re.search(r"^description:\s*(.+)$", fm, re.M).group(1)
        self.assertLessEqual(len(desc), 1024)
        self.assertGreater(len(desc), 100)

    def test_referenced_files_exist(self):
        for path in DOC_FILES:
            for ref in re.findall(r"`((?:references|agents|scripts)/[\w./-]+)`", read(path)):
                ref = ref.rstrip(".")
                self.assertTrue(os.path.exists(os.path.join(SKILL, ref)), "%s mentions missing %s" % (
                    os.path.basename(path), ref))

    def test_every_reference_and_agent_file_is_linked_from_skill_md(self):
        skill = read(os.path.join(SKILL, "SKILL.md"))
        for sub in ("references", "agents"):
            for f in glob.glob(os.path.join(SKILL, sub, "*.md")):
                self.assertIn("%s/%s" % (sub, os.path.basename(f)), skill, "SKILL.md never mentions %s" % f)

    def test_skill_md_stays_lean(self):
        self.assertLess(len(read(os.path.join(SKILL, "SKILL.md")).splitlines()), 300)

    def test_skill_mandates_the_draft_path_and_warns_otherwise(self):
        skill = read(os.path.join(SKILL, "SKILL.md"))
        for phrase in ("checkpoint.py draft-path", "commit -F", "warns on any other file",
                       "keeps it"):
            self.assertIn(phrase, skill)
        rules = read(os.path.join(SKILL, "agents", "portable-rules.md"))
        self.assertIn("draft-path", rules)
        self.assertIn("warns", rules)

    def test_secret_scan_guidance_keeps_output_redacted(self):
        for rel in ("SKILL.md", os.path.join("references", "release.md"),
                    os.path.join("agents", "portable-rules.md")):
            text = " ".join(read(os.path.join(SKILL, rel)).split())
            self.assertIn("scan output redacted", text.lower(), rel)
            self.assertIn("secret value" if rel != os.path.join("agents", "portable-rules.md")
                          else "secret values", text, rel)

    def test_why_label_is_documented_as_optional_house_style(self):
        skill = read(os.path.join(SKILL, "SKILL.md"))
        rules = read(os.path.join(SKILL, "references", "commit-rules.md"))
        portable = read(os.path.join(SKILL, "agents", "portable-rules.md"))
        for text in (skill, rules):
            self.assertIn("Why: ", text)
            self.assertIn("plain body", text)
        self.assertIn("plain bodies are valid", portable)

    def test_commit_docs_require_human_readable_paragraphs(self):
        for rel in ("SKILL.md", os.path.join("references", "commit-rules.md"),
                    os.path.join("agents", "portable-rules.md")):
            text = " ".join(read(os.path.join(SKILL, rel)).split())
            self.assertIn("human-readable", text.lower(), rel)
            self.assertIn("paragraphs", text.lower(), rel)
            self.assertRegex(text.lower(), r"blank[ -]line", rel)
            self.assertIn("README", text, rel)
            self.assertIn("CHANGELOG", text, rel)
            self.assertIn("Conventional Commits 1.0.0", text, rel)
        release = " ".join(read(os.path.join(SKILL, "references", "release.md")).split())
        self.assertIn("human-readable paragraphs separated by blank lines", release)
        self.assertIn("Conventional Commits 1.0.0", release)

    def test_no_stale_names(self):
        for path in DOC_FILES:
            text = read(path)
            for stale in ("install_hook.sh", "$SKILL_DIR", "mktemp", "tests/git_", "tests/test_powershell"):
                self.assertNotIn(stale, text, "%s still mentions %s" % (os.path.basename(path), stale))

    def test_release_docs_require_human_readable_notes_and_readme_docs(self):
        release = read(os.path.join(SKILL, "references", "release.md"))
        for phrase in ("Writing release notes and user docs",
                       "raw commit subjects", "placeholders", "duplicate entries",
                       "600 characters", "READMEs concise"):
            self.assertIn(phrase, release)
        portable = read(os.path.join(SKILL, "agents", "portable-rules.md"))
        for phrase in ("concise", "user-facing", "placeholders", "duplicates"):
            self.assertIn(phrase, portable)

    def test_release_docs_classify_semver_and_challenge_mismatches(self):
        release = " ".join(read(os.path.join(SKILL, "references", "release.md")).split())
        for phrase in ("MAJOR `X`", "MINOR `Y`", "PATCH `Z`",
                       "recommend the correct `X.Y.Z`", "Challenge the version"):
            self.assertIn(phrase, release)
        skill = " ".join(read(os.path.join(SKILL, "SKILL.md")).split())
        for phrase in ("MAJOR", "MINOR", "PATCH",
                       "challenge it and recommend `X.Y.Z`"):
            self.assertIn(phrase, skill)
        portable = " ".join(read(os.path.join(SKILL, "agents", "portable-rules.md")).split())
        for phrase in ("SemVer", "MAJOR", "MINOR", "PATCH", "challenge it"):
            self.assertIn(phrase, portable)

    def test_portable_rules_template_has_the_placeholder(self):
        self.assertIn("{{SKILL}}", read(os.path.join(SKILL, "agents", "portable-rules.md")))
        self.assertLess(len(read(os.path.join(SKILL, "agents", "portable-rules.md")).splitlines()), 60)


class Examples(unittest.TestCase):
    HEADER = re.compile(r"^(feat|fix|docs|chore|perf|test|refactor|security)(\([^)]*\))?!?: ")

    def test_every_documented_commit_message_passes_the_linter(self):
        checked = 0
        for path in DOC_FILES:
            for lang, body in fenced_blocks(read(path)):
                if lang or not body.strip() or not self.HEADER.match(body.splitlines()[0]):
                    continue
                checked += 1
                res = commit_lint.lint_message(body, commit_lint.Options(ignore=("LK07",)))
                self.assertEqual([(f.rule, f.message) for f in res.findings], [],
                                 "%s: example '%s' fails the linter" % (os.path.basename(path), body.splitlines()[0]))
        self.assertGreaterEqual(checked, 2)

    def test_json_config_example_loads(self):
        text = read(os.path.join(SKILL, "references", "commit-rules.md"))
        import tempfile
        for lang, body in fenced_blocks(text):
            if lang == "json":
                with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                    fh.write(body)
                try:
                    commit_lint.load_config(fh.name)
                finally:
                    os.unlink(fh.name)


if __name__ == "__main__":
    unittest.main(verbosity=1)
