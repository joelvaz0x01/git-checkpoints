#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""remote_guard: doctor, inspect, plan, verify and opt-in online management.

Every test runs the real CLI in throwaway repositories with a local bare
remote, because tracking, ahead/behind/diverged and gone states are Git's own
ref and config state. Planning commands are read-only and never reach the
network; online tests exercise execution against the local bare remote only
after the opt-in marker is enabled.
"""
import os
import shlex
import shutil
import sys
import tempfile
import unittest

from support import Repo, git, run, skill  # adds shared paths

SKILL = skill("git-remote")
SCRIPT = os.path.join(SKILL, "scripts", "remote_guard.py")
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import remote_guard  # noqa: E402


def guard(cwd, *args):
    return run([sys.executable, SCRIPT] + list(args), cwd)


def next_command(stdout):
    for line in stdout.splitlines():
        if line.startswith("info  next: "):
            return line[len("info  next: "):]
    return None


class Base(Repo):
    def setUp(self):
        super().setUp()
        self.outer = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.outer, True)
        self.bare = os.path.join(self.outer, "repo.git")
        r = git(self.outer, "init", "-q", "--bare", "repo.git")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.bare, "symbolic-ref", "HEAD", "refs/heads/main")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "remote", "add", "origin", self.bare)
        self.assertEqual(0, r.returncode, r.stderr)
        self.write("a.txt", "one\n")
        self.commit_all("feat: base")
        r = git(self.tmp, "push", "-q", "-u", "origin",
                "refs/heads/main:refs/heads/main")
        self.assertEqual(0, r.returncode, r.stderr)

    def commit_in(self, cwd, rel, text, msg="feat: change"):
        path = os.path.join(cwd, rel)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        r = git(cwd, "add", "--", rel)
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(cwd, "commit", "-q", "-m", msg)
        self.assertEqual(0, r.returncode, r.stderr)
        return git(cwd, "rev-parse", "HEAD").stdout.strip()

    def publisher(self):
        dest = os.path.join(self.outer, "pub-%d" % len(os.listdir(self.outer)))
        r = git(self.outer, "clone", "-q", "file://" + self.bare, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        return dest

    def push_from_publisher(self, rel="a.txt", text="remote\n"):
        pub = self.publisher()
        self.commit_in(pub, rel, text, "feat: remote change")
        r = git(pub, "push", "-q", "origin", "refs/heads/main:refs/heads/main")
        self.assertEqual(0, r.returncode, r.stderr)
        return pub

    def make_diverged(self):
        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local change")
        pub = self.publisher()
        self.commit_in(pub, "remote.txt", "remote\n", "feat: remote change")
        r = git(pub, "push", "-q", "origin", "refs/heads/main:refs/heads/main")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "fetch", "-q", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        return pub

    def remote_branch_sha(self, branch="main"):
        return git(self.bare, "rev-parse", "refs/heads/" + branch).stdout.strip()


class Cli(Base):
    def test_version_and_missing_subcommand(self):
        r = guard(self.tmp, "--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("remote_guard.py " + remote_guard.VERSION, r.stdout)
        r = guard(self.tmp)
        self.assertEqual(2, r.returncode)
        self.assertIn("usage:", r.stdout)
        r = guard(self.tmp, "plan")
        self.assertEqual(2, r.returncode)
        self.assertIn("choose a plan command", r.stderr)

    def test_parser_lists_the_documented_commands(self):
        self.assertEqual({"doctor", "inspect", "plan", "verify", "online"},
                         set(remote_guard.COMMANDS))
        args = remote_guard.build_parser().parse_args(
            ["plan", "pull", "--ff-only", "origin", "main"])
        self.assertEqual("pull", args.plan_command)
        self.assertEqual("ff-only", args.strategy)
        args = remote_guard.build_parser().parse_args(
            ["verify", "--rewrite", "--expect", "a" * 40, "origin", "main"])
        self.assertTrue(args.rewrite)
        args = remote_guard.build_parser().parse_args(
            ["online", "push", "--rewrite", "origin", "main"])
        self.assertEqual("push", args.online_command)
        self.assertTrue(args.rewrite)

    def test_outside_a_repository_is_a_usage_error(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        commands = {
            "doctor": [],
            "inspect": [],
            "plan": ["fetch", "origin"],
            "verify": ["origin", "main"],
            "online": ["status"],
        }
        for command, extra in commands.items():
            r = guard(outside, command, *extra)
            self.assertEqual(2, r.returncode, command)
            self.assertIn("not inside a git repository", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_invalid_arguments_are_usage_errors(self):
        cases = [
            (["plan", "fetch"], "remote"),
            (["plan", "fetch", "missing"], "no such remote"),
            (["plan", "push", "origin"], "branch"),
            (["plan", "push", "missing", "main"], "no such remote"),
            (["plan", "push", "--", "origin", "-bad"], "invalid branch name"),
            (["plan", "push", "origin", "a..b"], "invalid branch name"),
            (["plan", "pull"], "--ff-only"),
            (["plan", "pull", "--ff-only", "origin"], "pass both"),
            (["online"], "choose an online command"),
            (["online", "fetch"], "remote"),
            (["online", "pull"], "--ff-only"),
            (["online", "push", "origin"], "branch"),
            (["verify", "origin", "main", "--expect", "a" * 40],
             "--expect requires --rewrite"),
        ]
        for args, message in cases:
            r = guard(self.tmp, *args)
            self.assertEqual(2, r.returncode, "%r: %s" % (args, r.stderr))
            self.assertIn(message, r.stdout + r.stderr, args)
            self.assertNotIn("Traceback", r.stderr)


class Doctor(Base):
    def test_doctor_reports_a_clean_tracked_repository(self):
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    git:", r.stdout)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("ok    operation: none in progress", r.stdout)
        self.assertIn("info  remotes: 1 configured: origin", r.stdout)
        self.assertIn("main -> origin/main [in sync]", r.stdout)
        self.assertIn("ok    gone branches: none", r.stdout)
        self.assertIn("push.default:", r.stdout)
        self.assertIn("pull.rebase:", r.stdout)
        self.assertIn("fetch.prune:", r.stdout)
        self.assertIn("fetch --prune --atomic", r.stdout)

    def test_doctor_warns_on_dirty_detached_and_active_operation(self):
        self.write("dirty.txt", "x\n")
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path", r.stdout)
        os.remove(os.path.join(self.tmp, "dirty.txt"))
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        os.makedirs(os.path.join(self.tmp, ".git", "rebase-merge"))
        r = guard(self.tmp, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: detached at", r.stdout)
        self.assertIn("warn  operation: in progress: rebase", r.stdout)

    def test_doctor_reports_an_unborn_repository(self):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        git(other, "init", "-q", "-b", "main")
        r = guard(other, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: unborn branch main", r.stdout)
        self.assertIn("warn  remotes: none configured", r.stdout)

    def test_doctor_works_in_a_bare_repository(self):
        r = guard(self.bare, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("info  repository: bare repository", r.stdout)
        self.assertIn("info  worktree: none (bare repository)", r.stdout)

    def test_doctor_warns_on_a_shallow_clone(self):
        dest = os.path.join(self.outer, "shallow")
        r = git(self.outer, "clone", "-q", "--depth", "1",
                "file://" + self.bare, dest)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(dest, "doctor")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  shallow: shallow repository", r.stdout)


class Inspect(Base):
    def test_inspect_reports_remotes_branches_and_sync(self):
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("ok    worktree: clean", r.stdout)
        self.assertIn("info  remote: origin fetch=" + self.bare, r.stdout)
        self.assertIn("branch: main (current) -> origin/main [in sync]", r.stdout)

    def test_inspect_reports_ahead_behind_and_diverged(self):
        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main (current) -> origin/main [ahead 1]", r.stdout)

        git(self.tmp, "reset", "-q", "--hard", "origin/main")
        self.push_from_publisher("remote.txt", "remote\n")
        git(self.tmp, "fetch", "-q", "origin")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main (current) -> origin/main [behind 1]", r.stdout)

        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  branch: main (current) -> origin/main "
                      "[diverged: ahead 1, behind 1]", r.stdout)

    def test_inspect_reports_gone_and_untracked_branches(self):
        git(self.tmp, "switch", "-q", "-c", "old")
        self.commit_in(self.tmp, "old.txt", "old\n", "feat: old")
        r = git(self.tmp, "push", "-q", "-u", "origin", "old")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "push", "-q", "origin", "--delete", "old")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "fetch", "-q", "--prune", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "switch", "-q", "-c", "localonly")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  branch: old -> origin/old [gone]", r.stdout)
        self.assertIn("info  branch: localonly (current) has no upstream", r.stdout)
        r = guard(self.tmp, "doctor")
        self.assertIn("warn  gone branches: 1 local branch(es)", r.stdout)
        self.assertIn("old", r.stdout)

    def test_inspect_shows_multiple_remotes_and_redacts_url_credentials(self):
        git(self.tmp, "remote", "add", "upstream", self.bare)
        git(self.tmp, "config", "set", "remote.origin.url",
            "https://user:secret-token@example.invalid/project.git")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("remote: upstream fetch=" + self.bare, r.stdout)
        self.assertIn("remote: origin fetch=https://***@example.invalid/project.git",
                      r.stdout)
        self.assertNotIn("secret-token", r.stdout)

    def test_inspect_reports_local_upstream_and_unsafe_remote_name(self):
        git(self.tmp, "config", "set", "branch.main.remote", ".")
        git(self.tmp, "config", "set", "branch.main.merge", "refs/heads/main")
        git(self.tmp, "remote", "add", "--", "-unsafe", self.bare)
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("branch: main (current) -> main [local, not remote-tracking]",
                      r.stdout)
        self.assertIn("skipping '-unsafe'", r.stdout)

    def test_inspect_reports_dirty_worktree_and_detached_head(self):
        self.write("dirty.txt", "x\n")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path", r.stdout)
        os.remove(os.path.join(self.tmp, "dirty.txt"))
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "inspect")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  HEAD: detached at", r.stdout)


class PlanFetch(Base):
    def test_plan_fetch_prints_safe_fetch_and_safety_notes(self):
        before = git(self.tmp, "rev-parse", "HEAD").stdout.strip()
        r = guard(self.tmp, "plan", "fetch", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("remote: origin fetch=" + self.bare, r.stdout)
        self.assertIn("refspec: +refs/heads/*:refs/remotes/origin/*", r.stdout)
        self.assertIn("--prune deletes stale remote-tracking refs", r.stdout)
        self.assertIn("info  next: git fetch --prune --atomic origin", r.stdout)
        self.assertEqual(before, git(self.tmp, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(before, git(self.tmp, "rev-parse",
                                     "refs/remotes/origin/main").stdout.strip())

    def test_plan_fetch_warns_when_the_refspec_is_missing(self):
        r = git(self.tmp, "config", "unset", "remote.origin.fetch")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "plan", "fetch", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("remote.origin.fetch is unset", r.stdout)


class PlanPull(Base):
    def test_plan_pull_prints_explicit_strategy_commands(self):
        cases = {
            "--ff-only": "git pull --ff-only origin main",
            "--merge": "git pull --no-rebase origin main",
            "--rebase": "git pull --rebase origin main",
        }
        for flag, expected in cases.items():
            r = guard(self.tmp, "plan", "pull", flag)
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertIn("info  target: main -> origin/main", r.stdout)
            self.assertIn("tracking: main is in sync relative to "
                          "refs/remotes/origin/main", r.stdout)
            self.assertEqual(expected, next_command(r.stdout))

    def test_plan_pull_blocks_a_dirty_worktree(self):
        self.write("dirty.txt", "x\n")
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("warn  worktree: 1 uncommitted path", r.stdout)
        self.assertIn("info  blocked:", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_pull_blocks_detached_unborn_and_in_progress(self):
        git(self.tmp, "switch", "-q", "--detach", "HEAD")
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("detached HEAD", r.stdout)
        self.assertIsNone(next_command(r.stdout))

        git(self.tmp, "switch", "-q", "main")
        os.makedirs(os.path.join(self.tmp, ".git", "rebase-merge"))
        r = guard(self.tmp, "plan", "pull", "--merge")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("operation: in progress: rebase", r.stdout)
        self.assertIsNone(next_command(r.stdout))

        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        git(other, "init", "-q", "-b", "main")
        r = guard(other, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("unborn branch main", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_pull_blocks_missing_and_gone_upstream(self):
        git(self.tmp, "switch", "-q", "-c", "localonly")
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("localonly has no upstream", r.stdout)
        self.assertIsNone(next_command(r.stdout))

        git(self.tmp, "switch", "-q", "main")
        git(self.tmp, "switch", "-q", "-c", "gone")
        self.commit_in(self.tmp, "gone.txt", "x\n", "feat: gone")
        r = git(self.tmp, "push", "-q", "-u", "origin", "gone")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "push", "-q", "origin", "--delete", "gone")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "fetch", "-q", "--prune", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("remote-tracking ref refs/remotes/origin/gone is missing", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_pull_blocks_an_option_like_upstream_remote(self):
        r = git(self.tmp, "remote", "add", "--", "-unsafe", self.bare)
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "config", "set", "branch.main.remote", "-unsafe")
        git(self.tmp, "config", "set", "branch.main.merge", "refs/heads/main")
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("upstream remote '-unsafe' has an unsupported name", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_pull_allows_behind_and_then_executes_fast_forward(self):
        self.push_from_publisher("remote.txt", "remote\n")
        git(self.tmp, "fetch", "-q", "origin")
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is behind 1 relative to refs/remotes/origin/main", r.stdout)
        command = next_command(r.stdout)
        self.assertEqual("git pull --ff-only origin main", command)
        result = run(shlex.split(command), self.tmp)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.remote_branch_sha(), git(self.tmp, "rev-parse",
                                                       "HEAD").stdout.strip())

    def test_plan_pull_blocks_divergence_for_ff_only_and_allows_explicit_integration(self):
        self.make_diverged()
        r = guard(self.tmp, "plan", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is diverged: ahead 1, behind 1", r.stdout)
        self.assertIn("--ff-only refuses divergence", r.stdout)
        self.assertIsNone(next_command(r.stdout))

        for flag, expected in (("--merge", "git pull --no-rebase origin main"),
                               ("--rebase", "git pull --rebase origin main")):
            r = guard(self.tmp, "plan", "pull", flag)
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertIn("will integrate divergent history", r.stdout)
            self.assertEqual(expected, next_command(r.stdout))

    def test_plan_pull_blocks_unrelated_histories(self):
        pub = self.publisher()
        r = git(pub, "switch", "-q", "--orphan", "other")
        self.assertEqual(0, r.returncode, r.stderr)
        for name in ("a.txt",):
            path = os.path.join(pub, name)
            if os.path.exists(path):
                os.remove(path)
        self.commit_in(pub, "unrelated.txt", "other\n", "feat: unrelated")
        r = git(pub, "push", "-q", "origin", "other:refs/heads/other")
        self.assertEqual(0, r.returncode, r.stderr)
        r = git(self.tmp, "fetch", "-q", "origin")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "plan", "pull", "--merge", "origin", "other")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("histories share no merge base", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_pull_explicit_target_works_without_tracking(self):
        git(self.tmp, "switch", "-q", "-c", "feature")
        r = guard(self.tmp, "plan", "pull", "--ff-only", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("target: feature -> origin/main", r.stdout)
        self.assertEqual("git pull --ff-only origin main", next_command(r.stdout))

    def test_plan_pull_refuses_a_bare_repository(self):
        r = guard(self.bare, "plan", "pull", "--ff-only")
        self.assertEqual(2, r.returncode)
        self.assertIn("cannot pull in a bare repository", r.stderr)


class PlanPush(Base):
    def test_plan_push_first_push_uses_explicit_refspec_and_u(self):
        git(self.tmp, "switch", "-q", "-c", "feature")
        r = guard(self.tmp, "plan", "push", "origin", "feature")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("no remote-tracking ref refs/remotes/origin/feature", r.stdout)
        self.assertIn("-u sets feature to track origin/feature", r.stdout)
        self.assertEqual("git push -u origin refs/heads/feature:refs/heads/feature",
                         next_command(r.stdout))

    def test_plan_push_fast_forward_and_in_sync(self):
        r = guard(self.tmp, "plan", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is in sync with refs/remotes/origin/main", r.stdout)
        self.assertEqual("git push origin refs/heads/main:refs/heads/main",
                         next_command(r.stdout))
        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "plan", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is ahead 1 refs/remotes/origin/main", r.stdout)
        self.assertEqual("git push origin refs/heads/main:refs/heads/main",
                         next_command(r.stdout))

    def test_plan_push_blocks_a_branch_behind_its_remote(self):
        self.push_from_publisher("remote.txt", "remote\n")
        git(self.tmp, "fetch", "-q", "origin")
        r = guard(self.tmp, "plan", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is behind 1 refs/remotes/origin/main", r.stdout)
        self.assertIn("info  blocked:", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_push_blocks_divergence_without_rewrite(self):
        self.make_diverged()
        r = guard(self.tmp, "plan", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is diverged: ahead 1, behind 1", r.stdout)
        self.assertIn("plan push --rewrite", r.stdout)
        self.assertIn("never use bare --force", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_push_rewrite_verifies_and_pins_the_fetched_tip(self):
        self.make_diverged()
        remote_sha = self.remote_branch_sha()
        r = guard(self.tmp, "plan", "push", "--rewrite", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("local has 1 new commit(s); remote has 1 commit(s) not in local",
                      r.stdout)
        self.assertIn("remote-only: ", r.stdout)
        self.assertIn("ok    merge-base:", r.stdout)
        command = next_command(r.stdout)
        self.assertEqual(
            "git push --force-with-lease=refs/heads/main:%s origin "
            "refs/heads/main:refs/heads/main" % remote_sha,
            command)
        self.assertNotIn(" --force ", r.stdout)
        self.assertNotIn("--force-if-includes", r.stdout)

    def test_plan_push_rewrite_blocks_when_behind(self):
        self.push_from_publisher("remote.txt", "remote\n")
        git(self.tmp, "fetch", "-q", "origin")
        r = guard(self.tmp, "plan", "push", "--rewrite", "origin", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main is behind 1", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_plan_push_warns_when_upstream_points_elsewhere(self):
        other_dir = os.path.join(self.outer, "other.git")
        r = git(self.outer, "init", "-q", "--bare", "other.git")
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "remote", "add", "backup", other_dir)
        r = guard(self.tmp, "plan", "push", "backup", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("main tracks origin/main, not backup/main", r.stdout)
        self.assertIn("info  next: git push backup refs/heads/main:refs/heads/main",
                      r.stdout)

    def test_repair_commands_shell_quote_metacharacter_branch_names(self):
        branch = "feature;id"
        r = git(self.tmp, "switch", "-q", "-c", branch)
        self.assertEqual(0, r.returncode, r.stderr)
        expected = "git branch --set-upstream-to='origin/feature;id' 'feature;id'"
        r = guard(self.tmp, "verify", "origin", branch)
        self.assertEqual(1, r.returncode)
        self.assertIn(expected, r.stdout)
        r = git(self.tmp, "branch", "--set-upstream-to=origin/main", branch)
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "plan", "push", "origin", branch)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn(expected, r.stdout)

    def test_generated_force_with_lease_push_succeeds_and_verifies(self):
        self.make_diverged()
        r = guard(self.tmp, "plan", "push", "--rewrite", "origin", "main")
        command = next_command(r.stdout)
        self.assertIsNotNone(command)
        result = run(shlex.split(command), self.tmp)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(git(self.tmp, "rev-parse", "HEAD").stdout.strip(),
                         self.remote_branch_sha())
        r = guard(self.tmp, "verify", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("ok    sync: main matches refs/remotes/origin/main", r.stdout)
        self.assertIn("ok    upstream: main tracks origin/main", r.stdout)

    def test_pinned_lease_rejects_a_stale_expected_tip(self):
        pub = self.make_diverged()
        r = guard(self.tmp, "plan", "push", "--rewrite", "origin", "main")
        command = next_command(r.stdout)
        self.commit_in(pub, "remote2.txt", "later\n", "feat: later remote change")
        r = git(pub, "push", "-q", "origin", "refs/heads/main:refs/heads/main")
        self.assertEqual(0, r.returncode, r.stderr)
        result = run(shlex.split(command), self.tmp)
        self.assertNotEqual(0, result.returncode)
        self.assertNotEqual(git(self.tmp, "rev-parse", "HEAD").stdout.strip(),
                            self.remote_branch_sha())


class Verify(Base):
    def test_verify_passes_for_synced_tracked_branch(self):
        r = guard(self.tmp, "verify", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("ok    sync: main matches refs/remotes/origin/main", r.stdout)
        self.assertIn("ok    upstream: main tracks origin/main", r.stdout)

    def test_verify_fails_when_ahead_or_missing_tracking(self):
        git(self.tmp, "switch", "-q", "-c", "feature")
        r = guard(self.tmp, "verify", "origin", "feature")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  sync: remote-tracking ref refs/remotes/origin/feature "
                      "is missing", r.stdout)
        git(self.tmp, "switch", "-q", "main")

        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "verify", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  sync: main is ahead 1", r.stdout)

    def test_verify_fails_on_wrong_upstream_and_prints_repair(self):
        git(self.tmp, "config", "set", "branch.main.merge", "refs/heads/other")
        r = guard(self.tmp, "verify", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  upstream: main tracks origin/other, not origin/main",
                      r.stdout)
        self.assertIn("git branch --set-upstream-to=origin/main main", r.stdout)
        r = git(self.tmp, "branch", "--set-upstream-to=origin/main", "main")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "verify", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout)

    def test_verify_rewrite_checks_divergence_and_expect(self):
        self.make_diverged()
        remote_sha = self.remote_branch_sha()
        r = guard(self.tmp, "verify", "--rewrite", "--expect", remote_sha,
                  "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("ok    expect: remote-tracking ref matches", r.stdout)
        self.assertIn("ok    merge-base:", r.stdout)
        self.assertIn("info  expected: refs/remotes/origin/main:" + remote_sha,
                      r.stdout)
        command = next_command(r.stdout)
        self.assertIn("--force-with-lease=refs/heads/main:" + remote_sha, command)

        r = guard(self.tmp, "verify", "--rewrite", "--expect", "0" * 40,
                  "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  expect:", r.stdout)
        self.assertIsNone(next_command(r.stdout))

    def test_verify_rewrite_rejects_malformed_expect_and_non_diverged_branches(self):
        r = guard(self.tmp, "verify", "--rewrite", "--expect", "xyz",
                  "origin", "main")
        self.assertEqual(2, r.returncode)
        self.assertIn("--expect must be a full hexadecimal commit id", r.stderr)
        r = guard(self.tmp, "verify", "--rewrite", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  rewrite: branch is in sync", r.stdout)
        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "verify", "--rewrite", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  rewrite: branch is ahead 1", r.stdout)

    def test_verify_rewrite_rejects_behind_and_unrelated_histories(self):
        self.push_from_publisher("remote.txt", "remote\n")
        git(self.tmp, "fetch", "-q", "origin")
        r = guard(self.tmp, "verify", "--rewrite", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  rewrite: branch is behind 1", r.stdout)

        pub = self.publisher()
        git(pub, "switch", "-q", "--orphan", "other")
        for name in ("a.txt", "remote.txt"):
            path = os.path.join(pub, name)
            if os.path.exists(path):
                os.remove(path)
        self.commit_in(pub, "unrelated.txt", "other\n", "feat: unrelated")
        r = git(pub, "push", "-q", "origin", "other:refs/heads/other")
        self.assertEqual(0, r.returncode, r.stderr)
        git(self.tmp, "fetch", "-q", "origin")
        git(self.tmp, "switch", "-q", "--orphan", "unrelated")
        for name in ("a.txt", "remote.txt", "local.txt"):
            path = os.path.join(self.tmp, name)
            if os.path.exists(path):
                os.remove(path)
        self.commit_in(self.tmp, "mine.txt", "mine\n", "feat: mine")
        # The tracking ref exists but the histories have no merge base.
        git(self.tmp, "update-ref", "refs/remotes/origin/unrelated",
            git(self.tmp, "rev-parse", "refs/remotes/origin/other").stdout.strip())
        r = guard(self.tmp, "verify", "--rewrite", "origin", "unrelated")
        self.assertEqual(1, r.returncode)
        self.assertIn("no merge base", r.stdout)


class OnlineMode(Base):
    def enable(self):
        r = guard(self.tmp, "online", "enable")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r

    def test_status_defaults_disabled_and_enable_disable_only_touch_local_state(self):
        before_refs = git(self.tmp, "for-each-ref",
                          "--format=%(refname) %(objectname)").stdout
        before_status = git(self.tmp, "status", "--porcelain").stdout
        r = guard(self.tmp, "online", "status")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("online: disabled", r.stdout)

        r = self.enable()
        self.assertIn("online: enabled", r.stdout)
        self.assertIn("until online disable", r.stdout)
        r = guard(self.tmp, "online", "status")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("online: enabled", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "git-remote-online")))
        self.assertEqual(before_refs, git(self.tmp, "for-each-ref",
                                          "--format=%(refname) %(objectname)").stdout)
        self.assertEqual(before_status, git(self.tmp, "status", "--porcelain").stdout)

        r = guard(self.tmp, "online", "disable")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("online: disabled", r.stdout)
        r = guard(self.tmp, "online", "status")
        self.assertIn("online: disabled", r.stdout)
        r = guard(self.tmp, "online", "disable")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("already disabled", r.stdout)

    def test_enable_and_disable_manage_agents_reminder(self):
        original = "# Agent rules\n\n- Keep this line.\n"
        self.write("AGENTS.md", original)
        r = self.enable()
        self.assertIn("agents: recorded online mode in AGENTS.md", r.stdout)
        with open(os.path.join(self.tmp, "AGENTS.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith(original))
        self.assertIn(remote_guard.ONLINE_BEGIN, text)
        self.assertIn("until the user asks to stop", text)
        self.assertIn("must not be committed", text)
        self.assertEqual(1, text.count(remote_guard.ONLINE_BEGIN))
        r = self.enable()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("agents: AGENTS.md already records online mode", r.stdout)
        with open(os.path.join(self.tmp, "AGENTS.md"), encoding="utf-8") as fh:
            self.assertEqual(text, fh.read())
        r = guard(self.tmp, "online", "disable")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("agents: removed online mode reminder from AGENTS.md", r.stdout)
        with open(os.path.join(self.tmp, "AGENTS.md"), encoding="utf-8") as fh:
            self.assertEqual(original, fh.read())

    def test_missing_agents_file_is_skipped_and_symlink_is_not_followed(self):
        r = self.enable()
        self.assertIn("agents: no AGENTS.md at worktree root; reminder skipped", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "AGENTS.md")))
        guard(self.tmp, "online", "disable")
        target = os.path.join(self.outer, "outside-agents.md")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("do not touch\n")
        os.symlink(target, os.path.join(self.tmp, "AGENTS.md"))
        r = self.enable()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("warn  agents: AGENTS.md is not a regular file", r.stdout)
        with open(target, encoding="utf-8") as fh:
            self.assertEqual("do not touch\n", fh.read())

    def test_online_commands_refuse_to_run_without_opt_in(self):
        self.push_from_publisher("remote.txt", "remote\n")
        remote_sha = self.remote_branch_sha()
        self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        before_head = self.head()
        for args in (["online", "fetch", "origin"],
                     ["online", "pull", "--ff-only"],
                     ["online", "push", "origin", "main"]):
            r = guard(self.tmp, *args)
            self.assertEqual(1, r.returncode, args)
            self.assertIn("FAIL  online: disabled", r.stdout, args)
        self.assertEqual(before_head, self.head())
        self.assertEqual(remote_sha, self.remote_branch_sha())

    def test_online_fetch_and_pull_update_tracking_and_worktree(self):
        self.enable()
        self.push_from_publisher("remote.txt", "remote\n")
        r = guard(self.tmp, "online", "fetch", "origin")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("ok    executed: git fetch --prune --atomic origin", r.stdout)
        self.assertEqual(
            self.remote_branch_sha(),
            git(self.tmp, "rev-parse", "refs/remotes/origin/main").stdout.strip())
        r = guard(self.tmp, "online", "pull", "--ff-only")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("ok    executed: git pull --ff-only origin main", r.stdout)
        self.assertEqual(self.remote_branch_sha(), self.head())
        with open(os.path.join(self.tmp, "remote.txt"), encoding="utf-8") as fh:
            self.assertEqual("remote\n", fh.read())

    def test_online_pull_blocks_dirty_worktree_without_executing(self):
        self.enable()
        self.push_from_publisher("remote.txt", "remote\n")
        r = guard(self.tmp, "online", "fetch", "origin")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.write("dirty.txt", "keep\n")
        before_head = self.head()
        r = guard(self.tmp, "online", "pull", "--ff-only")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  online: not executed: pull plan is blocked", r.stdout)
        self.assertEqual(before_head, self.head())
        with open(os.path.join(self.tmp, "dirty.txt"), encoding="utf-8") as fh:
            self.assertEqual("keep\n", fh.read())

    def test_online_push_updates_the_remote_and_first_push_tracks_upstream(self):
        self.enable()
        r = guard(self.tmp, "online", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("ok    executed: git push origin refs/heads/main:refs/heads/main",
                      r.stdout)
        sha = self.commit_in(self.tmp, "local.txt", "local\n", "feat: local")
        r = guard(self.tmp, "online", "push", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(sha, self.remote_branch_sha())

        git(self.tmp, "switch", "-q", "-c", "feature")
        sha = self.commit_in(self.tmp, "feature.txt", "feature\n", "feat: feature")
        r = guard(self.tmp, "online", "push", "origin", "feature")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn(
            "ok    executed: git push -u origin refs/heads/feature:refs/heads/feature",
            r.stdout)
        self.assertEqual(sha, git(self.bare, "rev-parse",
                                  "refs/heads/feature").stdout.strip())
        r = guard(self.tmp, "verify", "origin", "feature")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_online_push_blocks_divergence_and_rewrites_with_pinned_lease(self):
        self.enable()
        self.make_diverged()
        remote_before = self.remote_branch_sha()
        r = guard(self.tmp, "online", "push", "origin", "main")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  online: not executed: push plan is blocked", r.stdout)
        self.assertEqual(remote_before, self.remote_branch_sha())

        r = guard(self.tmp, "online", "push", "--rewrite", "origin", "main")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn(
            "git push --force-with-lease=refs/heads/main:%s origin "
            "refs/heads/main:refs/heads/main" % remote_before, r.stdout)
        self.assertEqual(self.head(), self.remote_branch_sha())

    def test_disable_stops_online_commands_immediately(self):
        self.enable()
        r = guard(self.tmp, "online", "disable")
        self.assertEqual(0, r.returncode, r.stderr)
        r = guard(self.tmp, "online", "fetch", "origin")
        self.assertEqual(1, r.returncode)
        self.assertIn("FAIL  online: disabled", r.stdout)


class ReadOnly(Base):
    def test_plans_and_inspect_do_not_change_refs_or_worktree(self):
        self.make_diverged()
        before_refs = git(self.tmp, "for-each-ref",
                          "--format=%(refname) %(objectname)").stdout
        before_status = git(self.tmp, "status", "--porcelain").stdout
        commands = [
            ("doctor",),
            ("inspect",),
            ("plan", "fetch", "origin"),
            ("plan", "pull", "--ff-only"),
            ("plan", "pull", "--merge"),
            ("plan", "push", "origin", "main"),
            ("plan", "push", "--rewrite", "origin", "main"),
            ("verify", "origin", "main"),
            ("verify", "--rewrite", "origin", "main"),
            ("online", "status"),
        ]
        for args in commands:
            guard(self.tmp, *args)
        self.assertEqual(before_refs, git(self.tmp, "for-each-ref",
                                          "--format=%(refname) %(objectname)").stdout)
        self.assertEqual(before_status, git(self.tmp, "status", "--porcelain").stdout)


if __name__ == "__main__":
    unittest.main()
