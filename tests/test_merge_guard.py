#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""merge_guard: preflight, conflicts, check, continue, abort and verify.

The CLI runs in throwaway repositories; the parsers are tested directly so a
malformed `git merge-tree` output fails loudly instead of silently reporting a
clean merge.
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKILL = os.path.join(ROOT, "skills", "git-merge")
SCRIPT = os.path.join(SKILL, "scripts", "merge_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(SKILL, "scripts"))

from support import git, run  # noqa: E402
import merge_guard  # noqa: E402


def mg(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


class Parsers(unittest.TestCase):
    def test_clean_merge_tree_is_only_a_tree(self):
        tree, paths, messages = merge_guard.parse_merge_tree(b"0da11bb7eb56\0")
        self.assertEqual("0da11bb7eb56", tree)
        self.assertEqual([], paths)
        self.assertEqual([], messages)

    def test_conflicted_merge_tree_lists_paths_and_kinds(self):
        raw = (b"9e60b3b8\0f.txt\0\0"
               b"1\0f.txt\0Auto-merging\0Auto-merging f.txt\n\0"
               b"1\0f.txt\0CONFLICT (contents)\0CONFLICT (contents): Merge conflict in f.txt\n\0")
        tree, paths, messages = merge_guard.parse_merge_tree(raw)
        self.assertEqual("9e60b3b8", tree)
        self.assertEqual(["f.txt"], paths)
        self.assertEqual({"f.txt": "contents"}, merge_guard.conflict_kinds(messages))

    def test_merge_tree_keeps_a_filename_with_a_newline(self):
        raw = b"tree\0odd\nname\0\0"
        _tree, paths, _messages = merge_guard.parse_merge_tree(raw)
        self.assertEqual(["odd\nname"], paths)

    def test_truncated_merge_tree_output_is_ignored_not_fatal(self):
        raw = b"tree\0f.txt\0" b"\x001\0f.txt\0"
        tree, paths, messages = merge_guard.parse_merge_tree(raw)
        self.assertEqual("tree", tree)
        self.assertEqual(["f.txt"], paths)
        self.assertEqual([], messages)

    def test_unmerged_stages_are_parsed(self):
        raw = (b"100644 aaa 1\tf.txt\0" b"100644 bbb 2\tf.txt\0" b"100644 ccc 3\tf.txt\0")
        self.assertEqual({"f.txt": {1: "aaa", 2: "bbb", 3: "ccc"}},
                         merge_guard.parse_unmerged(raw))

    def test_conflict_kinds(self):
        self.assertEqual("both modified", merge_guard.classify_stages({1: "", 2: "", 3: ""}))
        self.assertEqual("added by both", merge_guard.classify_stages({2: "", 3: ""}))
        self.assertEqual("deleted by them", merge_guard.classify_stages({1: "", 2: ""}))
        self.assertEqual("deleted by us", merge_guard.classify_stages({1: "", 3: ""}))

    def test_terminal_escapes_are_stripped(self):
        self.assertEqual("main?[31m", merge_guard.clean("main\x1b[31m"))
        self.assertEqual("a?b", merge_guard.clean("a\x07b"))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        git(self.tmp, "init", "-q", "-b", "main")
        self.write("f.txt", "a\nb\nc\n")
        self.commit("base")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def commit(self, message):
        git(self.tmp, "add", "-A")
        r = git(self.tmp, "commit", "-q", "-m", message)
        self.assertEqual(0, r.returncode, r.stderr)

    def topic(self, text="a\nB\nc\n", path="f.txt"):
        git(self.tmp, "switch", "-q", "-c", "topic")
        self.write(path, text)
        self.commit("topic")

    def main_change(self, text="a\nX\nc\n", path="f.txt"):
        git(self.tmp, "switch", "-q", "main")
        self.write(path, text)
        self.commit("main change")

    def conflict(self):
        self.topic()
        self.main_change()
        r = git(self.tmp, "merge", "topic")
        self.assertNotEqual(0, r.returncode, "the fixture should conflict")

    def head(self):
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()


class Doctor(Fixture):
    def test_reports_the_repository_and_settings(self):
        r = mg(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("git:", r.stdout)
        self.assertIn("repository state: clean", r.stdout)
        self.assertIn("merge.conflictStyle:", r.stdout)
        self.assertIn("rerere:", r.stdout)


class Preflight(Fixture):
    def test_fast_forward_needs_no_merge_commit(self):
        self.topic()
        git(self.tmp, "switch", "-q", "main")
        r = mg(self.tmp, "preflight", "topic")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("fast-forward: no merge commit is needed", r.stdout)

    def test_clean_divergent_merge(self):
        self.topic("a\nB\nc\n", "topic.txt")
        self.main_change()
        r = mg(self.tmp, "preflight", "topic")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("clean: every change merges automatically", r.stdout)

    def test_conflict_is_predicted_without_touching_the_tree(self):
        self.topic()
        self.main_change()
        before = self.head()
        r = mg(self.tmp, "preflight", "topic")
        self.assertEqual(1, r.returncode)
        self.assertIn("conflict preview: 1 path(s)", r.stdout)
        self.assertIn("conflict: f.txt", r.stdout)
        self.assertEqual(before, self.head())
        self.assertEqual("", git(self.tmp, "status", "--porcelain").stdout)

    def test_dirty_worktree_is_refused(self):
        self.topic()
        git(self.tmp, "switch", "-q", "main")
        self.write("f.txt", "dirty\n")
        r = mg(self.tmp, "preflight", "topic")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  worktree clean", r.stdout)

    def test_allow_dirty_warns_instead(self):
        self.topic()
        git(self.tmp, "switch", "-q", "main")
        self.write("f.txt", "dirty\n")
        r = mg(self.tmp, "preflight", "--allow-dirty", "topic")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("warn  worktree dirty", r.stdout)

    def test_merge_in_progress_is_refused(self):
        self.conflict()
        r = mg(self.tmp, "preflight", "topic")
        self.assertEqual(1, r.returncode)
        self.assertIn("merge in progress", r.stdout)

    def test_unrelated_histories_are_refused(self):
        git(self.tmp, "switch", "-q", "--orphan", "solo")
        self.write("g.txt", "g\n")
        self.commit("solo")
        r = mg(self.tmp, "preflight", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("unrelated histories", r.stdout)

    def test_unknown_revision_is_a_usage_error(self):
        r = mg(self.tmp, "preflight", "nope")
        self.assertEqual(2, r.returncode)
        self.assertIn("unknown revision: nope", r.stderr)

    def test_option_like_revision_is_rejected(self):
        r = mg(self.tmp, "preflight", "--", "-weird")
        self.assertEqual(2, r.returncode)
        self.assertIn("invalid revision", r.stderr)


class Conflicts(Fixture):
    def test_none_when_the_index_is_clean(self):
        r = mg(self.tmp, "conflicts")
        self.assertEqual(0, r.returncode)
        self.assertIn("none", r.stdout)

    def test_both_modified(self):
        self.conflict()
        r = mg(self.tmp, "conflicts")
        self.assertEqual(1, r.returncode)
        self.assertIn("f.txt: both modified", r.stdout)

    def test_deleted_by_them(self):
        git(self.tmp, "switch", "-q", "-c", "topic")
        git(self.tmp, "rm", "-q", "f.txt")
        self.commit("delete")
        self.main_change()
        git(self.tmp, "merge", "topic")
        r = mg(self.tmp, "conflicts")
        self.assertEqual(1, r.returncode)
        self.assertIn("f.txt: deleted by them", r.stdout)

    def test_added_by_both(self):
        self.topic("one\n", "both.txt")
        git(self.tmp, "switch", "-q", "main")
        self.write("both.txt", "two\n")
        self.commit("add both")
        r = git(self.tmp, "merge", "topic")
        self.assertNotEqual(0, r.returncode)
        out = mg(self.tmp, "conflicts")
        self.assertIn("both.txt: added by both", out.stdout)


class Check(Fixture):
    def test_staged_markers_fail(self):
        self.conflict()
        self.write("f.txt", "<<<<<<< HEAD\na\nX\n=======\na\nB\n>>>>>>> topic\n")
        git(self.tmp, "add", "f.txt")
        r = mg(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("f.txt:1:<<<<<<< HEAD", r.stdout)
        self.assertIn("f.txt:7:>>>>>>> topic", r.stdout)

    def test_resolved_tree_passes(self):
        self.conflict()
        self.write("f.txt", "a\nB and X\nc\n")
        git(self.tmp, "add", "f.txt")
        r = mg(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)

    def test_a_bare_equals_underline_is_not_a_conflict(self):
        self.write("notes.md", "Title\n=======\n\nBody\n")
        self.commit("docs")
        r = mg(self.tmp, "check")
        self.assertEqual(0, r.returncode, r.stdout)

    def test_unmerged_paths_are_reported(self):
        self.conflict()
        r = mg(self.tmp, "check")
        self.assertEqual(1, r.returncode)
        self.assertIn("still have conflict stages", r.stdout)


class Continue(Fixture):
    def test_requires_a_merge(self):
        r = mg(self.tmp, "continue")
        self.assertEqual(1, r.returncode)
        self.assertIn("none", r.stdout)

    def test_refuses_unresolved_paths(self):
        self.conflict()
        before = self.head()
        r = mg(self.tmp, "continue")
        self.assertEqual(1, r.returncode)
        self.assertEqual(before, self.head())
        self.assertTrue(os.path.exists(os.path.join(self.tmp, ".git", "MERGE_HEAD")))

    def test_commentary_in_the_prepared_message_is_stripped(self):
        self.conflict()
        self.write("f.txt", "a\nB and X\nc\n")
        git(self.tmp, "add", "f.txt")
        with open(os.path.join(self.tmp, ".git", "MERGE_MSG"), "a") as fh:
            fh.write("\n# Conflicts:\n#\tf.txt\n")
        r = mg(self.tmp, "continue")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        body = git(self.tmp, "log", "-1", "--format=%B").stdout
        self.assertIn("Merge branch 'topic'", body)
        self.assertNotIn("# Conflicts:", body)

    def test_commits_with_the_prepared_message(self):
        self.conflict()
        self.write("f.txt", "a\nB and X\nc\n")
        git(self.tmp, "add", "f.txt")
        r = mg(self.tmp, "continue")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        subject = git(self.tmp, "log", "-1", "--format=%s").stdout.strip()
        self.assertEqual("Merge branch 'topic'", subject)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".git", "MERGE_HEAD")))


class Abort(Fixture):
    def test_restores_the_branch(self):
        self.conflict()
        before = self.head()
        r = mg(self.tmp, "abort")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(before, self.head())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".git", "MERGE_HEAD")))

    def test_requires_a_merge(self):
        r = mg(self.tmp, "abort")
        self.assertEqual(1, r.returncode)
        self.assertIn("none", r.stdout)


class Verify(Fixture):
    def test_before_merging_it_is_not_integrated(self):
        self.topic()
        git(self.tmp, "switch", "-q", "main")
        r = mg(self.tmp, "verify", "topic")
        self.assertEqual(1, r.returncode)
        self.assertIn("is not on HEAD", r.stdout)

    def test_after_merging_it_reports_the_merge(self):
        self.topic()
        git(self.tmp, "switch", "-q", "main")
        git(self.tmp, "merge", "--no-ff", "-m", "Merge topic", "topic")
        r = mg(self.tmp, "verify", "topic")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("integrated", r.stdout)
        self.assertIn("merge commits: 1", r.stdout)

    def test_committed_markers_fail(self):
        marker = "<<<<<<< HEAD\n"
        self.write("bad.txt", marker)
        self.commit("bad merge")
        r = mg(self.tmp, "verify", "HEAD~1")
        self.assertEqual(1, r.returncode)
        self.assertIn("bad.txt:1:<<<<<<< HEAD", r.stdout)


class Usage(unittest.TestCase):
    def test_no_command_prints_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            r = mg(tmp, )
            self.assertEqual(2, r.returncode)
            self.assertIn("merge_guard.py", r.stdout)

    def test_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = mg(tmp, "--version")
            self.assertEqual(0, r.returncode)
            self.assertTrue(r.stdout.startswith("merge_guard "))

    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = mg(tmp, "doctor")
            self.assertEqual(2, r.returncode)
            self.assertIn("not inside a git repository", r.stderr)


if __name__ == "__main__":
    unittest.main()
