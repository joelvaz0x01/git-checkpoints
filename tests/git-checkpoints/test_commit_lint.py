#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Self-tests for commit_lint.py and the commit-msg hook.

Run from the repository root:  python3 -m unittest discover -s tests -p "test_*.py"
Needs only Python 3.8+, git and a POSIX sh. Writes nothing outside temp dirs.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from support import SCRIPTS  # adds the skill's scripts directory to sys.path

import commit_lint as cl  # noqa: E402

LINT = os.path.join(SCRIPTS, "commit_lint.py")
CP = os.path.join(SCRIPTS, "checkpoint.py")
SHA = "54a4f0239f2e"


def rules(msg, **kw):
    """Return the sorted rule ids raised for `msg`."""
    res = cl.lint_message(msg, cl.Options(**kw))
    return sorted(f.rule for f in res.findings)


class ValidMessages(unittest.TestCase):
    def test_skill_example_with_why_paragraph(self):
        msg = ("feat(parser): handle nested quoted fields in CSV import\n\n"
               "Why: quoted newlines silently truncated rows (see #142).\n"
               "Adds fixture with nested quotes; full suite green.\n")
        self.assertEqual(rules(msg), [])

    def test_human_readable_multi_paragraph_body(self):
        msg = ("feat(parser): handle nested quoted fields in CSV import\n\n"
               "Why: quoted newlines silently truncated rows (see #142).\n\n"
               "The parser now tracks quote state across line breaks, so every\n"
               "column survives, and a fixture with nested quotes covers the\n"
               "regression. The full test suite passes.\n")
        self.assertEqual(rules(msg), [])

    def test_header_only_types_need_no_body(self):
        for m in ("docs: update install instructions", "chore: bump ci image",
                  "test(io): cover empty input", "style: reformat headers",
                  "build(cmake): require 3.20", "ci: cache dependencies"):
            self.assertEqual(rules(m), [], m)

    def test_fix_with_kernel_style_fixes_trailer(self):
        msg = ("fix(mm): free pages on the error path\n\n"
               "The error path leaked a page per failed allocation.\n"
               "Add a regression test that fails without the change.\n\n"
               'Fixes: %s ("KVM: MMU: make kvm_mmu_zap_page() return the number of pages")\n' % SHA)
        self.assertEqual(rules(msg), [])

    def test_fix_with_unknown_origin(self):
        msg = ("fix: stop crashing on empty input\n\n"
               "Guard the empty case; introducing commit unknown.\n")
        self.assertEqual(rules(msg), [])

    def test_breaking_change_variants(self):
        self.assertEqual(rules("chore!: drop node 14 support"), [])
        self.assertEqual(rules("feat(api)!: rename endpoint\n\nBREAKING CHANGE: /v1/x is now /v2/x\n"), [])
        self.assertEqual(rules("feat: add flag\n\nExplain why.\n\nBREAKING-CHANGE: flag is mandatory\n"), [])

    def test_release_commit(self):
        msg = ("chore(release): v1.4.0\n\nBump project version to 1.4.0 and update CHANGELOG.\n"
               "Gates: build, ctest, clang-tidy all green.\n")
        self.assertEqual(rules(msg), [])

    def test_trailers_and_links_are_exempt_from_wrapping(self):
        msg = ("docs: link the design record\n\n"
               "See the record.\n\n"
               "Link: https://example.com/a/very/long/path/that/goes/on/and/on/and/on/and/on/and/on/forever\n"
               "Reviewed-by: Some Person <some.person@example.org>\n")
        self.assertEqual(rules(msg), [])

    def test_code_and_quotes_exempt_from_wrapping(self):
        long = "x" * 120
        msg = ("fix: show the failure\n\nOutput before:\n\n    " + long + " y\n\n> " + long + " z\n\n"
               "```\n" + long + " w\n```\n\nFixes: %s (\"bad thing\")\n" % SHA)
        self.assertEqual(rules(msg), [])

    def test_skipped_messages(self):
        for m in ("Merge branch 'x' into main", "fixup! feat: add y", "squash! fix: z"):
            self.assertIsNotNone(cl.lint_message(m).skipped, m)
            self.assertEqual(rules(m), [])

    def test_git_style_revert(self):
        msg = ('Revert "feat: add the thing"\n\nThis reverts commit %s0000000000000000000000000000.\n' % SHA[:10])
        self.assertEqual(rules(msg), [])

    def test_uppercase_acronym_and_proper_noun_ok_as_first_word(self):
        self.assertEqual(rules("docs: CMake presets overview"), [])
        self.assertEqual(rules("feat(lift): SUBS sets NZCV exactly\n\nWhy.\n"), [])


class HeaderRules(unittest.TestCase):
    def test_cc01_bad_shapes(self):
        for m in ("add things", "feat add things", "feat (x): y", "feat(x) y", ": nothing", "feat:"):
            self.assertIn("CC01" if m != "feat:" else "CC04", rules(m), m)

    def test_cc01_empty(self):
        self.assertEqual(rules(""), ["CC01"])
        self.assertEqual(rules("\n\nfeat: x"), ["CC01"])

    def test_cc02_type(self):
        self.assertIn("CC02", rules("feature: add x"))
        self.assertEqual(rules("Docs: add x"), ["LK15"])  # house style, not a spec error
        self.assertEqual(rules("wip: add x", types=("wip",)), [])

    def test_cc03_scope(self):
        self.assertIn("CC03", rules("feat(): add x"))
        self.assertIn("CC03", rules("feat(a b): add x"))
        self.assertIn("CC03", rules("feat: add x", require_scope=True))
        self.assertIn("CC03", rules("feat(zzz): add x", scopes=("api", "cli")))
        self.assertEqual(rules("docs(api/v2): add x"), [])

    def test_cc04_colon_space(self):
        self.assertIn("CC04", rules("feat:add x"))
        self.assertIn("CC04", rules("feat:  add x"))
        self.assertIn("CC04", rules("feat: "))

    def test_cc05_blank_line_after_header(self):
        self.assertIn("CC05", rules("feat: add x\nbody right away\n"))

    def test_lk01_length(self):
        ok = "docs: " + "a" * 66      # 72
        bad = "docs: " + "a" * 67     # 73
        self.assertEqual(rules(ok), [])
        self.assertEqual(rules(bad), ["LK01"])
        self.assertEqual(rules(bad, max_header=80), [])

    def test_lk02_period(self):
        self.assertEqual(rules("docs: update readme."), ["LK02"])

    def test_lk03_imperative(self):
        for m in ("feat: added a flag", "fix: fixed the bug", "docs: updates readme",
                  "chore: bumping deps", "feat: made it faster"):
            self.assertIn("LK03", rules(m), m)
        for m in ("feat: add a flag", "fix: fix the bug", "docs: update readme", "chore: bump deps",
                  "refactor: process input lazily", "docs: address review", "feat: embed assets",
                  "docs: string handling notes"):
            self.assertNotIn("LK03", rules(m), m)

    def test_lk04_lowercase(self):
        self.assertIn("LK04", rules("feat: Add a flag"))


class BodyAndFooterRules(unittest.TestCase):
    def test_lk05_wrapping(self):
        line = "word " * 20  # 100 chars incl. trailing space trimmed below
        msg = "feat: add x\n\n" + line.strip() + "\n"
        self.assertIn("LK05", rules(msg))
        self.assertNotIn("LK05", rules(msg, max_body=120))

    def test_lk05_boundary(self):
        ok = ("a" * 37 + " " + "b" * 37)      # 75
        bad = ("a" * 38 + " " + "b" * 37)     # 76
        self.assertNotIn("LK05", rules("feat: add x\n\n%s\n" % ok))
        self.assertIn("LK05", rules("feat: add x\n\n%s\n" % bad))

    def test_lk06_fixes_format(self):
        base = "fix: stop leak\n\nWhy.\n\n%s\n"
        for bad in ("Fixes: abc", "Fixes: %s" % SHA, 'Fixes: abc123 ("x")',
                    'Fixes: %s ("")' % SHA, "Fixes: %s (x)" % SHA, 'fixes: %s ("x")' % SHA,
                    'Fixes: %s ("x")' % SHA.upper()):
            self.assertIn("LK06", rules(base % bad), bad)
        self.assertNotIn("LK06", rules(base % ('Fixes: %s ("subject here")' % SHA)))
        self.assertNotIn("LK06", rules(base % ('Fixes: %s ("subject here")' % (SHA + "0123456789abcdef"))))

    def test_lk06_split_fixes(self):
        msg = 'fix: stop leak\n\nWhy.\n\nFixes: %s\n  ("subject")\n' % SHA
        self.assertIn("LK06", rules(msg))

    def test_lk06_accepts_multiple_kernel_style_fixes_trailers(self):
        msg = ('fix: stop leak\n\nWhy.\n\n'
               'Fixes: %s ("first subject")\n'
               'Fixes: 0123456789ab ("second subject")\n' % SHA)
        self.assertNotIn("LK06", rules(msg))

    def test_lk07_fix_provenance(self):
        self.assertIn("LK07", rules("fix: stop leak\n\nWhy.\n"))
        self.assertNotIn("LK07", rules("feat: add x\n\nWhy.\n"))

    def test_lk08_body_for_substantive_types(self):
        self.assertIn("LK08", rules("feat: add x"))
        self.assertIn("LK08", rules("perf: speed up y"))
        self.assertNotIn("LK08", rules("docs: add x"))
        self.assertNotIn("LK08", rules("feat: add x", body_types=()))

    def test_lk09_attribution(self):
        for trailer in ("Co-authored-by: A Bot <bot@example.com>", "Signed-off-by: A Person <a@example.com>"):
            msg = "docs: add x\n\n%s\n" % trailer
            self.assertIn("LK09", rules(msg), trailer)
            self.assertNotIn("LK09", rules(msg, allow_attribution=True), trailer)

    def test_lk10_trailing_whitespace(self):
        self.assertEqual(rules("docs: add x \n"), ["LK10"])
        self.assertIn("LK10", rules("feat: add x\n\nbody \n"))

    def test_lk11_blank_lines(self):
        self.assertIn("LK11", rules("feat: add x\n\nPara one.\n\n\nPara two.\n"))

    def test_lk12_generated_with(self):
        msg = "docs: add x\n\n\U0001F916 Generated with Claude Code\n"
        self.assertIn("LK12", rules(msg))
        self.assertNotIn("LK12", rules(msg, allow_attribution=True))

    def test_lk13_revert(self):
        self.assertIn("LK13", rules('Revert "feat: add x"\n\nBecause.\n'))

    def test_cc06_footer_glued_to_body(self):
        msg = 'fix: stop leak\n\nWhy.\nFixes: %s ("x")\n' % SHA
        self.assertIn("CC06", rules(msg))

    def test_cc06_empty_value(self):
        self.assertIn("CC06", rules("docs: add x\n\nWhy.\n\nCloses:\n"))

    def test_cc07_breaking_change(self):
        self.assertIn("CC07", rules("feat: add x\n\nWhy.\n\nbreaking change: yes\n"))
        self.assertIn("CC07", rules("feat: add x\n\nWhy.\n\nBREAKING CHANGE:\n"))

    def test_multiline_breaking_change_value(self):
        msg = ("feat: add x\n\nWhy.\n\nBREAKING CHANGE: first line of the break\n"
               "continues here without indentation\n")
        self.assertEqual(rules(msg), [])

    def test_footer_value_may_continue_on_unindented_lines(self):
        msg = ("docs: record the reviewers\n\nWhy.\n\n"
               "Reviewed-by: Alice Example\nBob Example <bob@example.com>\n")
        self.assertEqual(rules(msg), [])

    def test_footer_separator_must_be_colon_space_or_space_hash(self):
        self.assertIn("CC06", rules("docs: add x\n\nWhy.\n\nCloses:\n#12\n"))
        self.assertIn("CC07", rules("feat: add x\n\nWhy.\n\nBREAKING CHANGE:\n"
                                    "the old flag is gone\n"))

    def test_known_footer_glued_to_body_is_flagged(self):
        self.assertIn("CC06", rules("docs: add x\n\nWhy.\nReviewed-by: Alice\n"))

    def test_body_starting_with_token_is_not_a_footer(self):
        msg = "feat: add x\n\nWhy: because.\nMore text here follows.\n"
        res = cl.lint_message(msg)
        self.assertEqual([f.rule for f in res.findings], [])


class CommentStripping(unittest.TestCase):
    def test_hook_style_comments_removed(self):
        msg = ("docs: add x\n\n# Please enter the commit message for your changes. " + "word " * 20 + "\n"
               "#\n# ------------------------ >8 ------------------------\n"
               "diff --git a/x b/x\n")
        self.assertEqual(rules(msg, strip_comments=True), [])
        self.assertIn("LK05", rules(msg))  # without stripping, the comment text is judged


class CommandLine(unittest.TestCase):
    def run_cli(self, *args, input_text=None, cwd=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, LINT] + list(args), input=input_text,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                              cwd=cwd, env=env)

    def test_exit_codes(self):
        self.assertEqual(self.run_cli("-m", "docs: add x").returncode, 0)
        self.assertEqual(self.run_cli("-m", "nonsense").returncode, 1)
        self.assertEqual(self.run_cli("--strict", "-m", "feat: add x").returncode, 1)  # LK08 warning
        self.assertEqual(self.run_cli("-m", "feat: add x").returncode, 0)
        self.assertEqual(self.run_cli("/no/such/file").returncode, 2)

    def test_non_ascii_text_never_crashes_a_narrow_console(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="ascii")
        p = subprocess.run([sys.executable, LINT, "-m", "docs: a\u00f1adir gu\u00eda de instalaci\u00f3n."],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.assertEqual(p.returncode, 1)          # LK02: trailing period - a lint result, not a traceback
        self.assertNotIn(b"Traceback", p.stderr)

    def test_usage_error(self):
        self.assertEqual(self.run_cli("-m", "a", "--commit", "HEAD").returncode, 2)

    def test_empty_or_invalid_option_values_are_usage_errors(self):
        cases = (("",), ("-m", "docs: x", "--types", ""), ("-m", "docs: x", "--scopes", ""),
                 ("-m", "docs: x", "--body-types", ""), ("-m", "docs: x", "--max-header", "0"),
                 ("-m", "docs: x", "--max-body", "-1"), ("-m", "docs: x", "--comment-char", ""),
                 ("-m", "docs: x", "--comment-char", "ab"), ("-m", "docs: x", "--config", ""),
                 ("--commit", ""), ("--range", ""))
        for args in cases:
            r = self.run_cli(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertNotIn("Traceback", r.stderr)

    def test_revision_option_injection_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "git-option-output")
            cases = (
                "--commit=--output=" + out,
                "--range=--output=" + out,
                "--range=HEAD..HEAD --output=" + out,
                "--range=HEAD..HEAD\n--output=" + out,
                "--commit=-x",
            )
            for arg in cases:
                r = self.run_cli(arg)
                self.assertEqual(r.returncode, 2, (arg, r.stdout + r.stderr))
                self.assertIn("invalid ", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertFalse(os.path.exists(out), arg)

    def test_stdin_and_json(self):
        p = self.run_cli("-", "--format", "json", input_text="feat: add x\n\nBody.\n")
        self.assertEqual(p.returncode, 0)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        p = self.run_cli("-", "--format", "json", input_text="bad\n")
        self.assertEqual(json.loads(p.stdout)["results"][0]["findings"][0]["rule"], "CC01")

    def test_file_input(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "msg.txt")
            with open(f, "w") as fh:
                fh.write("fix(io): handle EOF\n\nWhy.\nintroducing commit unknown\n")
            p = self.run_cli("--strict", f)
            self.assertEqual(p.returncode, 0, p.stdout)


def git(cwd, *args, check=True, env=None):
    e = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
             GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
             GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com", PYTHONDONTWRITEBYTECODE="1")
    if env:
        e.update(env)
    return subprocess.run(("git",) + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, env=e, check=check)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class GitIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        git(self.tmp, "init", "-q")
        with open(os.path.join(self.tmp, "a.txt"), "w") as fh:
            fh.write("1\n")
        git(self.tmp, "add", "a.txt")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def commit(self, msg, **kw):
        return git(self.tmp, "commit", "-q", "--allow-empty", "-m", msg, check=False, **kw)

    def test_commit_and_range_and_head(self):
        self.assertEqual(self.commit("feat: add a\n\nWhy.").returncode, 0)
        self.assertEqual(self.commit("Added b.").returncode, 0)  # no hook yet
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        head = subprocess.run([sys.executable, LINT, "--commit", "HEAD"], cwd=self.tmp,
                              stdout=subprocess.PIPE, universal_newlines=True, env=env)
        self.assertEqual(head.returncode, 1)
        rng = subprocess.run([sys.executable, LINT, "--range", "HEAD~1..HEAD", "-q"], cwd=self.tmp,
                             stdout=subprocess.PIPE, universal_newlines=True, env=env)
        self.assertEqual(rng.returncode, 1)
        default = subprocess.run([sys.executable, LINT], cwd=self.tmp, stdout=subprocess.PIPE,
                                 universal_newlines=True, env=env)
        self.assertEqual(default.returncode, 1)

    def install(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, CP, "install-hook", "--repo", self.tmp] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)

    def test_hook_install_blocks_bad_and_allows_good(self):
        self.assertEqual(self.install().returncode, 0)
        hooks = os.path.join(self.tmp, ".git", "hooks")
        self.assertTrue(os.access(os.path.join(hooks, "commit-msg"), os.X_OK))
        self.assertTrue(os.path.exists(os.path.join(hooks, "commit_lint.py")))
        bad = self.commit("Added things.")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("CC01", bad.stdout + bad.stderr)
        good = self.commit("docs: add things")
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        sob = self.commit("docs: add more\n\nSigned-off-by: A <a@example.com>")
        self.assertNotEqual(sob.returncode, 0)
        sob_ok = self.commit("docs: add more\n\nSigned-off-by: A <a@example.com>",
                             env={"COMMIT_LINT_ARGS": "--allow-attribution"})
        self.assertEqual(sob_ok.returncode, 0, sob_ok.stdout + sob_ok.stderr)
        strict = self.commit("feat: add flag", env={"COMMIT_LINT_ARGS": "--strict"})
        self.assertNotEqual(strict.returncode, 0)

    def test_hook_ignores_editor_comment_lines(self):
        self.install()
        msg = os.path.join(self.tmp, "msg")
        with open(msg, "w") as fh:
            fh.write("docs: add things\n\n# a comment line that git would strip\n")
        r = git(self.tmp, "commit", "-q", "--allow-empty", "-F", msg, "--cleanup=strip", check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_install_idempotent_force_and_uninstall(self):
        hooks = os.path.join(self.tmp, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        custom = os.path.join(hooks, "commit-msg")
        with open(custom, "w") as fh:
            fh.write("#!/bin/sh\necho custom\n")
        os.chmod(custom, 0o755)
        refused = self.install()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("--force", refused.stderr)
        self.assertEqual(self.install("--force").returncode, 0)
        self.assertTrue(os.path.exists(custom + ".bak"))
        self.assertEqual(self.install().returncode, 0)  # managed hook: re-install is fine
        self.assertEqual(self.install("--uninstall").returncode, 0)
        with open(custom) as fh:
            self.assertIn("custom", fh.read())  # original restored
        self.assertFalse(os.path.exists(os.path.join(hooks, "commit_lint.py")))

    def test_force_refuses_to_overwrite_an_existing_backup(self):
        hooks = os.path.join(self.tmp, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        custom = os.path.join(hooks, "commit-msg")
        backup = custom + ".bak"
        with open(custom, "w") as fh:
            fh.write("#!/bin/sh\necho custom\n")
        with open(backup, "w") as fh:
            fh.write("#!/bin/sh\necho older backup\n")
        refused = self.install("--force")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("already exists", refused.stderr)
        with open(custom) as fh:
            self.assertIn("custom", fh.read())
        with open(backup) as fh:
            self.assertIn("older backup", fh.read())
        os.remove(backup)
        self.assertEqual(self.install("--force").returncode, 0)
        self.assertTrue(os.path.exists(backup))

    def test_uninstall_refuses_foreign_hook(self):
        hooks = os.path.join(self.tmp, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, "commit-msg"), "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        self.assertEqual(self.install("--uninstall").returncode, 1)

    def test_not_a_repo(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, CP, "install-hook", "--repo", d], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, env=env)
            self.assertEqual(r.returncode, 2)



class ImprovedHeuristics(unittest.TestCase):
    def test_not_verbs(self):
        for m in ("feat: new flag for the cli", "fix: broken parser", "docs: minor tweaks"):
            self.assertIn("LK03", rules(m), m)
        self.assertNotIn("LK03", rules("chore: initial commit"))

    def test_non_english_not_judged_for_imperative(self):
        self.assertNotIn("LK03", rules("docs: ajust\u00e9s de instalaci\u00f3n"))
        self.assertNotIn("LK03", rules("docs: a\u00f1adir gu\u00eda de instalaci\u00f3n"))

    def test_display_width(self):
        wide = "\u65e5\u672c\u8a9e" * 12  # 36 wide chars = 72 columns
        self.assertEqual(rules("docs: " + wide), ["LK01"])        # 6 + 72 = 78 columns
        body = "\u65e5\u672c\u8a9e" * 14                          # 42 wide chars = 84 columns, no spaces
        self.assertIn("LK05", rules("feat: add x\n\nWhy.\n" + body + "\n"))
        url = "https://example.com/" + "a" * 100
        self.assertNotIn("LK05", rules("feat: add x\n\nWhy.\n\n" + url + "\n"))

    def test_ignore_rules(self):
        self.assertIn("LK08", rules("feat: add x"))
        self.assertNotIn("LK08", rules("feat: add x", ignore=("LK08",)))
        self.assertNotIn("LK03", rules("docs: added x", ignore=("LK03",)))


class RealWorldConventions(unittest.TestCase):
    """Cases taken from real projects that follow Conventional Commits."""

    def test_comma_separated_scopes(self):
        self.assertEqual(rules("docs(git-semver-tags,recommended-bump): explain skip-unstable"), [])
        self.assertEqual(rules("docs(api, cli): explain the flag"), [])
        self.assertIn("CC03", rules("docs(api,): explain the flag"))
        self.assertIn("CC03", rules("docs(api,,cli): explain the flag"))
        self.assertIn("CC03", rules("docs(api,web): explain", scopes=("api", "cli")))
        self.assertEqual(rules("docs(api,cli): explain", scopes=("api", "cli")), [])

    def test_bang_before_scope_gets_a_precise_hint(self):
        res = cl.lint_message("feat!(parser): rewrite the tokenizer\n\nWhy.\n")
        self.assertEqual([f.rule for f in res.findings], ["CC01"])
        self.assertIn("right before the colon", res.findings[0].message)
        self.assertEqual(rules("feat(parser)!: rewrite the tokenizer\n\nWhy.\n"), [])

    def test_github_style_issue_references_are_not_commit_references(self):
        for ref in ("Fixes #1093", "Fixes: #1093", "fixes #1093", "Fixes: org/repo#12", "Fixes: JIRA-123",
                    "Fixes: https://example.com/issues/5", "Fixes: #1, #2"):
            msg = "fix(io): include the constants file\n\nWhy.\n\n%s\n" % ref
            self.assertNotIn("LK06", rules(msg), ref)
        # ... but they are not provenance either: the skill still asks for the introducing commit
        self.assertIn("LK07", rules("fix(io): include the file\n\nWhy.\n\nFixes #1093\n"))
        self.assertNotIn("LK07", rules("fix(io): include the file\n\nWhy.\nintroducing commit unknown\n\nFixes #1093\n"))
        # a commit reference that is malformed is still an error
        self.assertIn("LK06", rules("fix(io): include the file\n\nWhy.\n\nFixes: abc123\n"))

    def test_squash_merge_footer_blocks_in_the_middle_are_not_flagged(self):
        msg = ("feat(writer): add skip option for skipping commits (#1346)\n\n"
               "closes #1179\ncloses #342\n\n---------\n\nCo-authored-by: Dan <d@example.com>\n")
        self.assertEqual(rules(msg, allow_attribution=True), [])
        msg = "feat(writer)!: x\n\nBREAKING CHANGE: the format changed\n\nMore explanation follows here.\n"
        self.assertNotIn("CC06", rules(msg.replace("feat(writer)!", "feat(writer)!")))

    def test_a_footer_glued_to_body_text_is_still_caught(self):
        for token in ('Fixes: %s ("x")' % SHA, "Closes #12", "BREAKING CHANGE: it broke"):
            self.assertIn("CC06", rules("fix(io): stop leak\n\nWhy.\n%s\n" % token), token)

    def test_prose_that_is_long_only_because_of_a_url_is_exempt(self):
        url = "https://semantic-release.org/support/node-support-policy/"
        ok = "in alignment with our node support policy: %s" % url          # > 75 columns, unwrappable
        self.assertNotIn("LK05", rules("docs: add x\n\n%s\n" % ok))
        prose = "word " * 20 + url
        self.assertIn("LK05", rules("docs: add x\n\n%s\n" % prose))      # real over-long prose is still flagged

    def test_dependency_bumps_need_no_provenance_or_body(self):
        for scope in ("deps", "deps-dev", "deps,deps-dev"):
            self.assertEqual(rules("fix(%s): update dependency yargs to v18" % scope), [], scope)
        self.assertIn("LK07", rules("fix(parser): update the state machine\n\nWhy.\n"))
        self.assertIn("LK08", rules("fix(parser): update the state machine"))

    def test_range_audits_skip_attribution_rules_unless_asked(self):
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            git(d, "commit", "-q", "--allow-empty", "-m", "docs: add x\n\nCo-authored-by: A <a@example.com>")
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            run = lambda *a: subprocess.run([sys.executable, LINT, "--no-config"] + list(a), cwd=d, env=env,  # noqa: E731
                                            stdout=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(run("--range", "HEAD~0..HEAD").returncode, 0)          # empty range
            git(d, "commit", "-q", "--allow-empty", "-m", "docs: add y\n\nCo-authored-by: A <a@example.com>")
            self.assertEqual(run("--range", "HEAD~1..HEAD").returncode, 0)
            self.assertEqual(run("--range", "HEAD~1..HEAD", "--audit-attribution").returncode, 1)
            self.assertEqual(run("--commit", "HEAD").returncode, 1)                  # single commit: strict


class MessageEncodings(unittest.TestCase):
    """Message files written by Windows shells: UTF-8 BOM, UTF-16 with BOM, CRLF."""

    def lint_bytes(self, data):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "msg.txt")
            with open(f, "wb") as fh:
                fh.write(data)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            return subprocess.run([sys.executable, LINT, "--no-config", f], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, universal_newlines=True, env=env)

    def test_all_encodings_decode_to_the_same_clean_message(self):
        text = "docs: add the \u00fcber guide\n\nWhy: encodings.\n"
        for name, data in (("utf-8", text.encode("utf-8")), ("utf-8-bom", b"\xef\xbb\xbf" + text.encode("utf-8")),
                           ("utf-16", text.encode("utf-16")),                     # BOM + little endian
                           ("utf-16-be", b"\xfe\xff" + text.encode("utf-16-be")),
                           ("crlf", text.replace("\n", "\r\n").encode("utf-8"))):
            r = self.lint_bytes(data)
            self.assertEqual(r.returncode, 0, "%s: %s" % (name, r.stdout))

    def test_bom_in_an_inline_message(self):
        self.assertEqual(rules("\ufeffdocs: add x"), [])


class ConfigFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.mkdir(os.path.join(self.tmp, ".git"))  # marks the repository root

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, text, name=".commit-lint.json"):
        with open(os.path.join(self.tmp, name), "w") as fh:
            fh.write(text)

    def cli(self, *args, cwd=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, LINT] + list(args), cwd=cwd or self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)

    def test_config_is_applied_and_flags_override(self):
        self.write('{"_comment": "ok", "types": ["feat", "chore"], "ignore": ["LK08"], "max_header": 40}')
        self.assertEqual(self.cli("-m", "feat: add x").returncode, 0)
        r = self.cli("-m", "docs: add x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("CC02", r.stdout)
        self.assertIn("config:", r.stdout)
        self.assertEqual(self.cli("--types", "docs", "-m", "docs: add x").returncode, 0)
        self.assertEqual(self.cli("--no-config", "-m", "docs: add x").returncode, 0)
        self.assertEqual(self.cli("-m", "feat: " + "a" * 40).returncode, 1)  # max_header 40 from the file

    def test_strict_from_config(self):
        self.write('{"strict": true}')
        self.assertEqual(self.cli("-m", "feat: add x").returncode, 1)  # LK08 warning becomes an error

    def test_config_found_from_subdirectory(self):
        self.write('{"types": ["chore"]}')
        sub = os.path.join(self.tmp, "a", "b")
        os.makedirs(sub)
        self.assertEqual(self.cli("-m", "docs: x", cwd=sub).returncode, 1)

    def test_search_stops_at_repository_root(self):
        outer = tempfile.mkdtemp()
        try:
            with open(os.path.join(outer, ".commit-lint.json"), "w") as fh:
                fh.write('{"types": ["chore"]}')
            inner = os.path.join(outer, "repo")
            os.makedirs(os.path.join(inner, ".git"))
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, LINT, "-m", "docs: add x"], cwd=inner, env=env,
                               stdout=subprocess.PIPE, universal_newlines=True)
            self.assertEqual(r.returncode, 0, r.stdout)
        finally:
            shutil.rmtree(outer, ignore_errors=True)

    def test_invalid_configs_exit_2(self):
        for bad in ("{not json", '{"nope": 1}', '{"types": "feat"}', '{"max_body": 0}',
                    '{"strict": "yes"}', '{"ignore": ["XX99"]}', "[]",
                    '{"types": []}', '{"scopes": []}', '{"body_types": []}'):
            self.write(bad)
            self.assertEqual(self.cli("-m", "docs: x").returncode, 2, bad)
        self.assertEqual(self.cli("--ignore", "XX99", "--no-config", "-m", "docs: x").returncode, 2)

    def test_explicit_config_path(self):
        self.write('{"types": ["chore"]}', name="custom.json")
        self.assertEqual(self.cli("--config", os.path.join(self.tmp, "custom.json"), "-m", "docs: x").returncode, 1)
        self.assertEqual(self.cli("--config", os.path.join(self.tmp, "missing.json"), "-m", "docs: x").returncode, 2)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class CheckFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        git(self.tmp, "init", "-q")
        git(self.tmp, "commit", "-q", "--allow-empty", "-m", "feat: add the flag")
        self.sha = git(self.tmp, "rev-parse", "--short=12", "HEAD").stdout.strip()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lint(self, fixes, repo=True, **kw):
        msg = "fix: stop leak\n\nWhy.\n\n%s\n" % fixes
        o = cl.Options(check_fixes=True, repo_dir=self.tmp if repo else tempfile.gettempdir(), **kw)
        return sorted(f.rule for f in cl.lint_message(msg, o).findings)

    def test_existing_commit_and_matching_subject(self):
        self.assertEqual(self.lint('Fixes: %s ("feat: add the flag")' % self.sha), [])

    def test_wrong_subject(self):
        self.assertEqual(self.lint('Fixes: %s ("feat: something else")' % self.sha), ["LK14"])

    def test_unknown_sha(self):
        self.assertEqual(self.lint('Fixes: 0123456789ab ("feat: add the flag")'), ["LK14"])

    def test_outside_repo_is_not_judged(self):
        self.assertEqual(self.lint('Fixes: 0123456789ab ("x")', repo=False), [])

    def test_off_by_default(self):
        msg = 'fix: stop leak\n\nWhy.\n\nFixes: 0123456789ab ("x")\n'
        self.assertEqual(sorted(f.rule for f in cl.lint_message(msg).findings), [])

if __name__ == "__main__":
    unittest.main(verbosity=1)
