#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""history_guard: doctor, find, blame and range.

Every test runs the real CLI in a throwaway repository with real commits,
because the behaviour being checked is Git's: which commit a pickaxe search
finds, how blame attributes lines, what a range contains, and that no command
changes the worktree, index or refs.
"""
import os
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-history")
SCRIPT = os.path.join(SKILL, "scripts", "history_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import history_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Base(Repo):
    def commit(self, rel, text, msg, date=None, author=None):
        if rel is not None:
            self.write(rel, text)
            r = git(self.tmp, "add", "--", rel)
            self.assertEqual(0, r.returncode, r.stderr)
        cmd = ["git", "commit", "-q", "-m", msg]
        if author:
            cmd.append("--author=" + author)
        env = {}
        if date:
            env["GIT_AUTHOR_DATE"] = date
            env["GIT_COMMITTER_DATE"] = date
        r = run(cmd, self.tmp, env=env)
        self.assertEqual(0, r.returncode, r.stderr)
        return self.head()

    def two_commits(self):
        first = self.commit("f.txt", "one\ntwo\nthree\n", "commit one")
        second = self.commit("f.txt", "one\nTWO\nthree\n", "commit two")
        return first, second

    def fresh_clone(self, *args):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "clone")
        r = git(other, "clone", "-q", *args, "file://" + self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        return dest


class Cli(Base):
    def test_version_and_missing_command(self):
        self.commit("a.txt", "a\n", "commit one")
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("history_guard.py " + history_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "find", "blame", "range"}, set(history_guard.COMMANDS))
        args = history_guard.build_parser().parse_args(
            ["find", "x", "--all", "--regex", "--follow", "--follow-merges",
             "--path", "a.txt", "--author", "T", "--since", "2020-01-01",
             "--until", "2021-01-01", "--limit", "5"])
        self.assertTrue(args.all)
        self.assertTrue(args.regex)
        self.assertTrue(args.follow)
        self.assertTrue(args.follow_merges)
        self.assertEqual(["a.txt"], args.path)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        try:
            cases = (("doctor",), ("find", "x"), ("blame", "f.txt"),
                     ("range", "HEAD", "HEAD"))
            for command in cases:
                r = guard(outside, *command)
                self.assertEqual(2, r.returncode, command)
                self.assertIn("not inside a git repository", r.stderr)
                self.assertNotIn("Traceback", r.stderr)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_commands_never_change_the_repository(self):
        first = self.commit("f.txt", "one\n", "commit one")
        second = self.commit("f.txt", "two\n", "commit two")
        self.write("f.txt", "dirty\n")
        self.write("staged.txt", "staged\n")
        git(self.tmp, "add", "--", "staged.txt")
        self.write("untracked.txt", "untracked\n")

        def snapshot():
            with open(os.path.join(self.tmp, "f.txt")) as fh:
                worktree = fh.read()
            return (
                self.head(),
                git(self.tmp, "status", "--porcelain").stdout,
                git(self.tmp, "ls-files", "-s").stdout,
                git(self.tmp, "for-each-ref",
                    "--format=%(refname) %(objectname)").stdout,
                worktree,
            )

        before = snapshot()
        commands = (
            ("doctor",),
            ("find", "one", "--path", "f.txt"),
            ("blame", "f.txt", "--rev", "HEAD", "--lines", "1,1"),
            ("range", first, second),
        )
        for command in commands:
            r = guard(self.tmp, *command)
            self.assertEqual(0, r.returncode, "%s: %s" % (command, r.stderr))
            self.assertEqual(before, snapshot(), command)


class Doctor(Base):
    def test_doctor_reports_a_clean_repository(self):
        self.commit("a.txt", "a\n", "commit one")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    git:", r.stdout)
        self.assertIn("ok    tools: log, blame, grep, show, diff, rev-list, "
                      "merge-base and describe", r.stdout)
        self.assertIn("info  branch: main", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("ok    replace refs: none", r.stdout)
        self.assertIn("ok    grafts: none", r.stdout)
        self.assertIn("info  mailmap: none", r.stdout)
        self.assertIn("info  commit-graph: absent", r.stdout)
        self.assertIn("info  log.follow: unset", r.stdout)
        self.assertIn("info  log.showSignature: unset", r.stdout)
        self.assertIn("info  diff.renames: unset", r.stdout)
        self.assertIn("info  blame.ignoreRevsFile: unset", r.stdout)
        self.assertIn("info  blame default ignore file: none", r.stdout)
        self.assertIn("info  core.abbrev: unset", r.stdout)
        self.assertIn("info  log.date: unset", r.stdout)
        self.assertIn("ok    features: git blame supports --ignore-rev and "
                      "--ignore-revs-file (Git 2.23+)", r.stdout)
        self.assertIn("info  follow=merges:", r.stdout)
        self.assertIn("info  mode: read-only history inspection; no checkout, "
                      "rewrite or network", r.stdout)
        self.assertIn("RESULT: ok (0 failed, 0 warnings)", r.stdout)

    def test_doctor_reports_an_empty_repository(self):
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: no commits yet", r.stdout)
        self.assertNotIn("info  branch:", r.stdout)

    def test_doctor_reports_a_dirty_worktree(self):
        self.commit("a.txt", "a\n", "commit one")
        self.write("a.txt", "dirty\n")
        self.write("new.txt", "new\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  worktree: 2 uncommitted path(s); they are not in history",
                      r.stdout)

    def test_doctor_warns_on_detached_head(self):
        self.commit("a.txt", "a\n", "commit one")
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  branch: detached HEAD; history is still readable", r.stdout)

    def test_doctor_reports_config_and_mailmap(self):
        self.commit("a.txt", "a\n", "commit one")
        self.write(".mailmap", "Alice <a@example.com> <t@example.com>\n")
        git(self.tmp, "config", "set", "log.follow", "true")
        git(self.tmp, "config", "set", "log.showSignature", "true")
        git(self.tmp, "config", "set", "diff.renames", "copies")
        git(self.tmp, "config", "set", "blame.ignoreRevsFile", ".git-blame-ignore-revs")
        git(self.tmp, "config", "set", "core.abbrev", "12")
        git(self.tmp, "config", "set", "log.date", "iso")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  mailmap: .mailmap", r.stdout)
        self.assertIn("info  log.follow: true", r.stdout)
        self.assertIn("info  log.showSignature: true", r.stdout)
        self.assertIn("info  diff.renames: copies", r.stdout)
        self.assertIn("info  blame.ignoreRevsFile: .git-blame-ignore-revs", r.stdout)
        self.assertIn("info  core.abbrev: 12", r.stdout)
        self.assertIn("info  log.date: iso", r.stdout)

    def test_doctor_reports_a_default_blame_ignore_file(self):
        _first, second = self.two_commits()
        self.write(".git-blame-ignore-revs", second + "\n")
        r = git(self.tmp, "add", "--", ".git-blame-ignore-revs")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "commit", "-q", "-m", "record ignore list")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        if history_guard.git_version() >= history_guard.BLAME_IGNORE_DEFAULT_MIN:
            self.assertIn("info  blame default ignore file: .git-blame-ignore-revs "
                          "(used automatically by Git 2.98+)", r.stdout)
        else:
            self.assertIn("info  blame default ignore file: .git-blame-ignore-revs "
                          "present; not used automatically before Git 2.98+", r.stdout)

        others = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, others, True)
        dest = os.path.join(others, "bare.git")
        r = git(others, "clone", "-q", "--bare", self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        if history_guard.git_version() >= history_guard.BLAME_IGNORE_DEFAULT_MIN:
            self.assertIn("HEAD:.git-blame-ignore-revs", r.stdout)

    def test_doctor_reports_commit_graph(self):
        self.commit("a.txt", "a\n", "commit one")
        r = git(self.tmp, "commit-graph", "write", "--reachable")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commit-graph: present at objects/info/commit-graph",
                      r.stdout)

    def test_doctor_warns_on_replace_refs_and_grafts(self):
        first = self.commit("a.txt", "a\n", "commit one")
        self.commit("a.txt", "b\n", "commit two")
        r = git(self.tmp, "replace", first, "HEAD")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  replace refs: 1 replace ref(s)", r.stdout)

        gd = git(self.tmp, "rev-parse", "--absolute-git-dir").stdout.strip()
        os.makedirs(os.path.join(gd, "info"), exist_ok=True)
        with open(os.path.join(gd, "info", "grafts"), "w") as fh:
            fh.write(first + "\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  grafts: info/grafts rewrites parentage", r.stdout)

    def test_doctor_warns_on_a_shallow_clone(self):
        self.commit("a.txt", "a\n", "commit one")
        dest = self.fresh_clone("--depth", "1")
        r = guard(dest, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shallow: shallow repository: older commits are missing",
                      r.stdout)

    def test_doctor_reports_a_bare_repository(self):
        self.commit("a.txt", "a\n", "commit one")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "bare.git")
        r = git(other, "clone", "-q", "--bare", self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  worktree: bare repository; history commands still work",
                      r.stdout)
        self.assertIn("info  branch: main", r.stdout)


class Find(Base):
    def test_find_pickaxe_string_and_regex(self):
        first = self.commit("f.txt", "alpha\nbeta\n", "feat: add alpha beta")
        second = self.commit("f.txt", "alpha\nGAMMA\n", "fix: replace beta")
        self.commit("f.txt", "alpha\nGAMMA\ndelta\n", "feat: add delta")
        r = guard(self.tmp, "find", "beta")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  query: pickaxe -S 'beta' on HEAD", r.stdout)
        self.assertIn("info  matches: 2 commit(s)", r.stdout)
        self.assertLess(r.stdout.index(second[:12]), r.stdout.index(first[:12]))
        self.assertIn("info  next: git show " + second[:12], r.stdout)
        self.assertIn("RESULT: ok (0 failed, 0 warnings)", r.stdout)

        r = guard(self.tmp, "find", "GAM+MA", "--regex")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  query: regex -G 'GAM+MA' on HEAD", r.stdout)
        self.assertIn("info  matches: 1 commit(s)", r.stdout)
        self.assertIn(second[:12], r.stdout)

        r = guard(self.tmp, "find", "alpha")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  matches: 1 commit(s)", r.stdout)
        self.assertIn(first[:12], r.stdout)

    def test_find_path_range_and_filters(self):
        first = self.commit("a.txt", "needle\n", "add a")
        second = self.commit("b.txt", "needle\n", "add b")
        third = self.commit("c.txt", "other\n", "add c")
        r = guard(self.tmp, "find", "needle", "--path", "a.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  path: a.txt", r.stdout)
        self.assertIn(first[:12], r.stdout)
        self.assertNotIn(second[:12], r.stdout)

        r = guard(self.tmp, "find", "needle", "--range", first + ".." + second)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("on " + first + ".." + second, r.stdout)
        self.assertIn(second[:12], r.stdout)
        self.assertNotIn("info  commit: " + first[:12], r.stdout)

        r = guard(self.tmp, "find", "needle", "--range", first + ".." + third)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  matches: 1 commit(s)", r.stdout)

        r = guard(self.tmp, "find", "missing")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  matches: no commits match", r.stdout)
        self.assertNotIn("info  next:", r.stdout)
        self.assertIn("RESULT: ok (0 failed, 1 warning)", r.stdout)

    def test_find_all_searches_other_refs(self):
        self.commit("main.txt", "main\n", "main commit")
        r = git(self.tmp, "switch", "-q", "-c", "side")
        self.assertEqual(0, r.returncode, r.stderr)
        side = self.commit("side.txt", "branchonly\n", "side commit")
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)

        r = guard(self.tmp, "find", "branchonly")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  matches: no commits match", r.stdout)

        r = guard(self.tmp, "find", "branchonly", "--all")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("on all refs", r.stdout)
        self.assertIn("info  matches: 1 commit(s)", r.stdout)
        self.assertIn(side[:12], r.stdout)

    def test_find_follow_one_path_across_a_rename(self):
        first = self.commit("old.txt", "marker\n", "add old")
        r = git(self.tmp, "mv", "old.txt", "new.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "commit", "-q", "-m", "rename")
        self.assertEqual(0, r.returncode, r.stderr)
        second = self.head()

        r = guard(self.tmp, "find", "marker", "--path", "new.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn(second[:12], r.stdout)

        r = guard(self.tmp, "find", "marker", "--path", "new.txt", "--follow")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  follow: enabled for new.txt", r.stdout)
        self.assertIn("info  matches: 1 commit(s)", r.stdout)
        self.assertIn(first[:12], r.stdout)

    @unittest.skipUnless(history_guard.git_version() >= history_guard.FOLLOW_MERGES_MIN,
                         "git log --follow=merges needs Git 2.98+")
    def test_find_follow_merges_follows_non_linear_history(self):
        self.commit("old.txt", "marker\nline2\n", "base")
        r = git(self.tmp, "switch", "-q", "-c", "side")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "mv", "old.txt", "new.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "commit", "-q", "-m", "rename")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        main_edit = self.commit("old.txt", "marker\nMAINEDIT\n", "main edit")
        r = git(self.tmp, "merge", "-q", "-m", "merge", "side")
        self.assertEqual(0, r.returncode, r.stderr)

        r = guard(self.tmp, "find", "MAINEDIT", "--path", "new.txt", "--follow")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  matches: no commits match", r.stdout)

        r = guard(self.tmp, "find", "MAINEDIT", "--path", "new.txt", "--follow-merges")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  follow: enabled across merge parents for new.txt "
                      "(Git 2.98+)", r.stdout)
        self.assertIn(main_edit[:12], r.stdout)

    def test_find_author_date_and_limit(self):
        first = self.commit("f.txt", "token\n", "add token",
                            date="2020-01-01T12:00:00+0000",
                            author="Alice <alice@example.com>")
        second = self.commit("f.txt", "token\ntoken\n", "add second token",
                             date="2021-01-01T12:00:00+0000",
                             author="Bob <bob@example.com>")

        r = guard(self.tmp, "find", "token", "--author", "Alice")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  author: Alice", r.stdout)
        self.assertIn(first[:12], r.stdout)
        self.assertNotIn(second[:12], r.stdout)

        r = guard(self.tmp, "find", "token", "--since", "2020-06-01")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  since: 2020-06-01", r.stdout)
        self.assertIn(second[:12], r.stdout)
        self.assertNotIn(first[:12], r.stdout)

        r = guard(self.tmp, "find", "token", "--until", "2020-06-01")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  until: 2020-06-01", r.stdout)
        self.assertIn(first[:12], r.stdout)
        self.assertNotIn(second[:12], r.stdout)

        third = self.commit("f.txt", "token\n" * 3, "add third token")
        r = guard(self.tmp, "find", "token", "--limit", "2")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  matches: 3 commit(s)", r.stdout)
        self.assertIn(third[:12], r.stdout)
        self.assertIn("... and 1 more; raise --limit", r.stdout)

    def test_find_invalid_arguments_are_usage_errors(self):
        self.commit("f.txt", "one\n", "commit one")
        cases = [
            (( "find", "" ), "invalid search text"),
            (( "find", "x\n" ), "invalid search text"),
            (( "find", "x", "--range", "missing" ), "cannot resolve revision"),
            (( "find", "x", "--range=-bad" ), "invalid revision"),
            (( "find", "x", "--range", "HEAD~1.." ), "invalid revision range"),
            (( "find", "x", "--range", "a..b..c" ), "invalid revision range"),
            (( "find", "x", "--path", "/abs" ), "path must be relative"),
            (( "find", "x", "--path", "../x" ), "path must not contain '..'"),
            (( "find", "x", "--path=-x" ), "invalid path"),
            (( "find", "x", "--path", "a\x01" ), "invalid path"),
            (( "find", "x", "--follow" ), "--follow needs exactly one --path"),
            (( "find", "x", "--path", "a", "--path", "b", "--follow" ),
             "--follow needs exactly one --path"),
            (( "find", "x", "--follow-merges" ),
             "--follow-merges needs exactly one --path"),
            (( "find", "x", "--path", "a", "--path", "b", "--follow-merges" ),
             "--follow-merges needs exactly one --path"),
            (( "find", "x", "--author", "a\x01" ), "invalid author"),
            (( "find", "x", "--since", "a\x01" ), "invalid since date"),
            (( "find", "x", "--until", "a\x01" ), "invalid until date"),
            (( "find", "x", "--limit", "0" ), "--limit must be at least 1"),
            (( "find", "x", "--limit", "10001" ), "--limit must be at most 10000"),
        ]
        for argv, expected in cases:
            r = guard(self.tmp, *argv)
            self.assertEqual(2, r.returncode, "%s: %s" % (argv, r.stdout))
            self.assertIn(expected, r.stderr, argv)
            self.assertNotIn("Traceback", r.stderr)

        r = guard(self.tmp, "find", "x", "--all", "--range", "HEAD")
        self.assertEqual(2, r.returncode)
        self.assertIn("not allowed with argument", r.stderr)


class Blame(Base):
    def test_blame_attributes_lines_to_commits(self):
        first, second = self.two_commits()
        r = guard(self.tmp, "blame", "f.txt", "--lines", "1,3")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: f.txt at HEAD (lines 1-3)", r.stdout)
        self.assertIn("info  commits: 2 unique commit(s)", r.stdout)
        self.assertIn("info  line: %s 1: one" % first[:12], r.stdout)
        self.assertIn("info  line: %s 2: TWO" % second[:12], r.stdout)
        self.assertIn("info  line: %s 3: three" % first[:12], r.stdout)
        self.assertIn("info  next: git show " + first[:12], r.stdout)
        self.assertIn("RESULT: ok (0 failed, 0 warnings)", r.stdout)

        r = guard(self.tmp, "blame", "f.txt", "--rev", "HEAD~1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: f.txt at HEAD~1 (lines 1-3)", r.stdout)
        self.assertIn("info  commits: 1 unique commit(s)", r.stdout)
        self.assertIn("info  line: %s 1: one" % first[:12], r.stdout)
        self.assertIn("info  line: %s 2: two" % first[:12], r.stdout)

    def test_blame_default_limit_and_line_bounds(self):
        first, _second = self.two_commits()
        r = guard(self.tmp, "blame", "f.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: f.txt at HEAD (lines 1-3)", r.stdout)
        self.assertNotIn("warn  limit:", r.stdout)

        lines = "".join("line %d\n" % number for number in range(1, 61))
        big = self.commit("big.txt", lines, "add big")
        r = guard(self.tmp, "blame", "big.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: big.txt at HEAD (lines 1-40)", r.stdout)
        self.assertIn("warn  limit: showing the first 40 of 60 line(s)", r.stdout)
        self.assertIn("info  line: ", r.stdout)
        self.assertIn(" 40: line 40", r.stdout)
        self.assertNotIn(" 41: line 41", r.stdout)

        r = guard(self.tmp, "blame", "big.txt", "--limit", "5")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: big.txt at HEAD (lines 1-5)", r.stdout)
        self.assertIn("warn  limit: showing the first 5 of 60 line(s)", r.stdout)

        r = guard(self.tmp, "blame", "big.txt", "--lines", "55,70")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  blame: big.txt at HEAD (lines 55-60)", r.stdout)
        self.assertNotIn("warn  limit:", r.stdout)
        self.assertIn("info  line: %s 60: line 60" % big[:12], r.stdout)

    def test_blame_rejects_bad_paths_and_ranges(self):
        self.commit("f.txt", "one\ntwo\nthree\n", "commit one")
        self.commit("dir/inner.txt", "inner\n", "add dir")
        self.commit("empty.txt", "", "add empty")
        cases = [
            (("blame", "missing.txt"), "does not exist at HEAD"),
            (("blame", "dir"), "is not a file"),
            (("blame", "empty.txt"), "has no lines to blame"),
            (("blame", "f.txt", "--lines", "5,10"), "has only 3 line(s)"),
            (("blame", "f.txt", "--lines", "0,1"), "1 <= START <= END"),
            (("blame", "f.txt", "--lines", "3,2"), "1 <= START <= END"),
            (("blame", "f.txt", "--lines", "1,201"), "spans more than 200 lines"),
            (("blame", "f.txt", "--lines", "bad"), "--lines must be START,END"),
            (("blame", "f.txt", "--limit", "0"), "--limit must be at least 1"),
            (("blame", "f.txt", "--limit", "201"), "--limit must be at most 200"),
            (("blame", "f.txt", "--rev", "missing"), "cannot resolve revision"),
            (("blame", "f.txt", "--rev=-bad"), "invalid revision"),
            (("blame", "f.txt", "--rev", "HEAD\x01"), "invalid revision"),
            (("blame", "--", "-f"), "invalid path"),
            (("blame", "/abs"), "path must be relative"),
            (("blame", "../f.txt"), "path must not contain '..'"),
            (("blame", "f.txt\x01"), "invalid path"),
        ]
        for argv, expected in cases:
            r = guard(self.tmp, *argv)
            self.assertEqual(2, r.returncode, "%s: %s" % (argv, r.stdout))
            self.assertIn(expected, r.stderr, argv)
            self.assertNotIn("Traceback", r.stderr)

    def test_blame_cleans_control_characters_from_lines(self):
        sha = self.commit("ctrl.txt", "a\x01b\n", "add control")
        r = guard(self.tmp, "blame", "ctrl.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  line: %s 1: a?b" % sha[:12], r.stdout)
        self.assertNotIn("\x01", r.stdout)

    def test_blame_uses_default_ignore_file_on_git_298(self):
        first = self.commit("f.txt", "one\ntwo\n", "initial")
        formatting = self.commit("f.txt", "ONE\ntwo\n", "format")
        self.write(".git-blame-ignore-revs", formatting + "\n")
        r = guard(self.tmp, "blame", "f.txt", "--lines", "1,1")
        self.assertEqual(0, r.returncode, r.stderr)
        if history_guard.git_version() >= history_guard.BLAME_IGNORE_DEFAULT_MIN:
            self.assertIn("info  ignore: .git-blame-ignore-revs (Git 2.98+ default)",
                          r.stdout)
            self.assertIn("info  line: %s 1: ONE" % first[:12], r.stdout)
            self.assertNotIn(formatting[:12], r.stdout)
        else:
            self.assertNotIn("info  ignore:", r.stdout)
            self.assertIn("info  line: %s 1: ONE" % formatting[:12], r.stdout)

    def test_blame_reports_configured_ignore_file(self):
        first = self.commit("f.txt", "one\ntwo\n", "initial")
        formatting = self.commit("f.txt", "ONE\ntwo\n", "format")
        self.write("ignored.txt", formatting + "\n")
        git(self.tmp, "config", "set", "blame.ignoreRevsFile", "ignored.txt")
        r = guard(self.tmp, "blame", "f.txt", "--lines", "1,1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  ignore: blame.ignoreRevsFile=ignored.txt", r.stdout)
        self.assertIn("info  line: %s 1: ONE" % first[:12], r.stdout)

    def test_blame_reads_a_file_before_a_rename(self):
        first = self.commit("old.txt", "old\n", "add old")
        r = git(self.tmp, "mv", "old.txt", "new.txt")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "commit", "-q", "-m", "rename")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "blame", "old.txt", "--rev", first, "--lines", "1,1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  line: %s 1: old" % first[:12], r.stdout)
        r = guard(self.tmp, "blame", "old.txt")
        self.assertEqual(2, r.returncode)
        self.assertIn("does not exist at HEAD", r.stderr)


class Range(Base):
    def test_range_reports_ancestry_authors_dates_and_diffstat(self):
        first = self.commit("f.txt", "one\n", "commit one",
                            date="2020-01-01T12:00:00+0000")
        second = self.commit("f.txt", "two\n", "commit two",
                             date="2021-01-01T12:00:00+0000")
        r = guard(self.tmp, "range", first, second)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  base: %s %s" % (first[:12], first), r.stdout)
        self.assertIn("info  tip: %s %s" % (second[:12], second), r.stdout)
        self.assertIn("ok    ancestry: base is an ancestor of tip", r.stdout)
        self.assertIn("info  commits: 1 commit(s)", r.stdout)
        self.assertIn("info  authors: 1: T", r.stdout)
        self.assertIn("info  dates: 2021-01-01 .. 2021-01-01", r.stdout)
        self.assertIn("info  diffstat: 1 file changed, 1 insertion(+), 1 deletion(-)",
                      r.stdout)
        self.assertIn("info  describe: ", r.stdout)
        self.assertIn("info  commit: %s 2021-01-01 T commit two" % second[:12], r.stdout)
        self.assertIn("info  next: git log --oneline %s..%s" % (first, second), r.stdout)
        self.assertIn("RESULT: ok (0 failed, 0 warnings)", r.stdout)

    def test_range_with_same_tip_has_no_commits_or_changes(self):
        first = self.commit("f.txt", "one\n", "commit one")
        r = guard(self.tmp, "range", first, first)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    ancestry: base is an ancestor of tip", r.stdout)
        self.assertIn("warn  commits: no commits in base..tip", r.stdout)
        self.assertIn("info  diffstat: no file changes", r.stdout)
        self.assertIn("RESULT: ok (0 failed, 1 warning)", r.stdout)

    def test_range_warns_when_base_is_not_an_ancestor(self):
        self.commit("base.txt", "base\n", "base commit")
        r = git(self.tmp, "switch", "-q", "-c", "side")
        self.assertEqual(0, r.returncode, r.stderr)
        side = self.commit("side.txt", "side\n", "side commit")
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        main = self.commit("main.txt", "main\n", "main commit")
        r = guard(self.tmp, "range", "side", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  ancestry: base is not an ancestor of tip", r.stdout)
        self.assertIn("base..tip is not a linear range", r.stdout)
        self.assertIn("info  commits: 1 commit(s)", r.stdout)
        self.assertIn(main[:12], r.stdout)
        self.assertNotIn("info  commit: " + side[:12], r.stdout)

    def test_range_counts_merges(self):
        first = self.commit("base.txt", "base\n", "base commit")
        r = git(self.tmp, "switch", "-q", "-c", "topic")
        self.assertEqual(0, r.returncode, r.stderr)
        topic = self.commit("topic.txt", "topic\n", "topic commit")
        r = git(self.tmp, "switch", "-q", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        main = self.commit("main.txt", "main\n", "main commit")
        r = git(self.tmp, "merge", "-q", "--no-ff", "topic", "-m", "merge topic")
        self.assertEqual(0, r.returncode, r.stderr)
        merge = self.head()
        r = guard(self.tmp, "range", first, merge)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 3 commit(s)", r.stdout)
        self.assertIn("info  merges: 1 merge commit(s)", r.stdout)
        for sha in (topic, main, merge):
            self.assertIn(sha[:12], r.stdout)

    def test_range_limit_names_more_commits(self):
        first = self.commit("f.txt", "one\n", "commit one")
        self.commit("f.txt", "two\n", "commit two")
        third = self.commit("f.txt", "three\n", "commit three")
        r = guard(self.tmp, "range", first, third, "--limit", "1")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  commits: 2 commit(s)", r.stdout)
        self.assertIn(third[:12], r.stdout)
        self.assertIn("... and 1 more; raise --limit", r.stdout)

    def test_range_describe_uses_a_local_tag(self):
        first = self.commit("f.txt", "one\n", "commit one")
        second = self.commit("f.txt", "two\n", "commit two")
        r = git(self.tmp, "tag", "v1.0")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "range", first, second)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  describe: v1.0", r.stdout)

    def test_range_in_bare_repository(self):
        first = self.commit("f.txt", "one\n", "commit one")
        second = self.commit("f.txt", "two\n", "commit two")
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        dest = os.path.join(other, "bare.git")
        r = git(other, "clone", "-q", "--bare", self.tmp, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "range", first, second)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    ancestry: base is an ancestor of tip", r.stdout)
        self.assertIn("info  commits: 1 commit(s)", r.stdout)
        self.assertIn(second[:12], r.stdout)

    def test_range_invalid_arguments_are_usage_errors(self):
        self.commit("f.txt", "one\n", "commit one")
        cases = [
            (("range", "missing", "HEAD"), "cannot resolve base revision"),
            (("range", "HEAD", "missing"), "cannot resolve tip revision"),
            (("range", "--", "-x", "HEAD"), "invalid revision"),
            (("range", "HEAD", "--", "-x"), "invalid revision"),
            (("range", "HEAD", "HEAD", "--limit", "0"), "--limit must be at least 1"),
            (("range", "HEAD", "HEAD", "--limit", "10001"),
             "--limit must be at most 10000"),
        ]
        for argv, expected in cases:
            r = guard(self.tmp, *argv)
            self.assertEqual(2, r.returncode, "%s: %s" % (argv, r.stdout))
            self.assertIn(expected, r.stderr, argv)
            self.assertNotIn("Traceback", r.stderr)

        empty = tempfile.mkdtemp()
        try:
            git(empty, "init", "-q", "-b", "main")
            r = guard(empty, "range", "HEAD", "HEAD")
            self.assertEqual(2, r.returncode)
            self.assertIn("cannot resolve base revision", r.stderr)
        finally:
            shutil.rmtree(empty, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
