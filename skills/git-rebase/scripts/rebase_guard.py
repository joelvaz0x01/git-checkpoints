#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""rebase_guard.py - plan, inspect and finish a rebase without guessing.

A rebase replaces the commits on a branch, so the two questions that matter are
"what will be replayed onto what" and "did every commit survive". This helper
answers both from repository state alone. `plan`, `status` and `verify` are
read-only; `continue`, `skip`, `abort` and `quit` refuse unless a rebase is
actually in progress, and `continue` and `skip` also run the conflict gate.

Commands
    doctor                  environment, rebase config and this branch's shape
    plan [upstream]         what a rebase would replay, drop or conflict on
    status                  state, step and remaining todo entries
    check                   refuse to continue while conflicts or markers remain
    continue                run git rebase --continue with a non-interactive editor
    skip                    drop the stopped commit, after the gate
    abort                   restore the pre-rebase tip
    quit                    forget the rebase but keep the worktree and index
    verify [--expect N]     prove the result is linear, complete and duplicate-free

Exit status: 0 ok, 1 check failed, 2 usage or environment error.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
# Pairing patches needs the whole diff in memory; past this many commits the
# helper reports the count instead of risking an unbounded read.
MAX_PATCH_COMMITS = 1000
MARKER_PATTERNS = ("^<<<<<<< ", "^>>>>>>> ", r"^\|\|\|\|\|\|\| ")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
UNMERGED_RE = re.compile(r"^(\d{6}) ([0-9a-f]+) (\d)\t(.*)$")
STATE_DIRS = ("rebase-merge", "rebase-apply")
# Feature -> first Git release that has it, so doctor can say what is missing.
FEATURE_MIN = (
    ("--rebase-merges", (2, 18)),
    ("range-diff", (2, 19)),
    ("git switch/restore", (2, 23)),
    ("--keep-base", (2, 24)),
    ("--update-refs", (2, 38)),
    ("--empty", (2, 45)),
)


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], stdin: Optional[bytes] = None,
        env: Optional[Dict[str, str]] = None) -> Tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(["git", "--no-pager"] + list(args), input=stdin,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=dict(os.environ, **env) if env else None)
    except OSError as e:
        raise GuardError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str], env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    rc, out, err = git(args, env=env)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text)


def toplevel() -> str:
    rc, out, _ = git_text(["rev-parse", "--show-toplevel"])
    if rc != 0:
        raise GuardError("not inside a git repository")
    return out.strip()


def git_dir() -> str:
    rc, out, _ = git_text(["rev-parse", "--absolute-git-dir"])
    if rc != 0:
        raise GuardError("not inside a git repository")
    return out.strip()


def git_version() -> Tuple[int, int, int]:
    rc, out, err = git_text(["version"])
    if rc != 0:
        raise GuardError("cannot read the git version: " + (err.strip() or "exit %d" % rc))
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not match:
        raise GuardError("cannot parse the git version from %r" % out.strip())
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def version_text(version: Tuple[int, int, int]) -> str:
    return "%d.%d.%d" % version


def config_get(key: str) -> Optional[str]:
    rc, out, _ = git_text(["config", "--get", key])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def upstream_of(ref: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--abbrev-ref", "--symbolic-full-name",
                           ref + "@{upstream}"])
    return out.strip() if rc == 0 and out.strip() else None


def merge_base(a: str, b: str) -> Optional[str]:
    rc, out, _ = git_text(["merge-base", a, b])
    return out.strip() if rc == 0 else None


def is_ancestor(a: str, b: str) -> bool:
    return git(["merge-base", "--is-ancestor", a, b])[0] == 0


def subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%h %s", sha])
    return out.strip() if rc == 0 else "<unreadable commit>"


def short(sha: str) -> str:
    return sha[:12]


# ---------------------------------------------------------------------------
# rebase state
# ---------------------------------------------------------------------------


class State:
    def __init__(self, gitdir: str, name: str) -> None:
        self.name = name
        self.path = os.path.join(gitdir, name)

    def file(self, name: str) -> Optional[str]:
        path = os.path.join(self.path, name)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None

    def value(self, name: str) -> Optional[str]:
        text = self.file(name)
        return text.strip() if text and text.strip() else None

    def todo(self) -> List[str]:
        """Remaining todo commands, without blanks and comments."""
        lines = []
        for line in (self.file("git-rebase-todo") or "").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                lines.append(line)
        return lines

    def done(self) -> List[str]:
        return [line for line in (self.file("done") or "").splitlines() if line.strip()]


def rebase_state() -> Optional[State]:
    gitdir = git_dir()
    for name in STATE_DIRS:
        if os.path.isdir(os.path.join(gitdir, name)):
            return State(gitdir, name)
    return None


def orig_head(state: State) -> Optional[str]:
    """The tip before the rebase started, from the state dir or ORIG_HEAD."""
    return state.value("orig-head") or rev_parse("ORIG_HEAD")


def stopped(state: State) -> Optional[str]:
    return state.value("stopped-sha") or rev_parse("REBASE_HEAD")


# ---------------------------------------------------------------------------
# conflict detection
# ---------------------------------------------------------------------------


def parse_unmerged(raw: bytes) -> Dict[str, Dict[int, str]]:
    """path -> {stage: mode}, from `git ls-files -u -z` output."""
    paths: Dict[str, Dict[int, str]] = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        head, _, path = entry.partition(b"\t")
        match = UNMERGED_RE.match(head.decode("ascii", "replace") + "\t" + path.decode("utf-8", "replace"))
        if not match:
            continue
        paths.setdefault(match.group(4), {})[int(match.group(3))] = match.group(1)
    return paths


def unmerged_paths() -> Dict[str, Dict[int, str]]:
    rc, out, _ = git(["ls-files", "-u", "-z"])
    if rc != 0:
        raise GuardError("cannot list unmerged paths")
    return parse_unmerged(out)


def classify_stages(stages: Dict[int, str]) -> str:
    present = set(stages)
    if present == {1, 2, 3}:
        return "both modified"
    if present == {2, 3}:
        return "added by both"
    if present == {1, 2}:
        return "deleted by them"
    if present == {1, 3}:
        return "deleted by us"
    return "unmerged"


def markers_in_index() -> List[str]:
    rc, out, err = git_text(["grep", "--cached", "-n", "-I", "--full-name", "-E"]
                            + sum((["-e", p] for p in MARKER_PATTERNS), []) + ["--", "."])
    if rc == 1:
        return []
    if rc != 0:
        raise GuardError("cannot scan the index: " + (err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def dirty_paths() -> List[str]:
    rc, out, _ = git_text(["status", "--porcelain"])
    return [line for line in out.splitlines() if line.strip()] if rc == 0 else []


# ---------------------------------------------------------------------------
# plan helpers
# ---------------------------------------------------------------------------


def commit_rows(spec: str) -> List[str]:
    rc, out, err = git_text(["log", "--reverse", "--no-show-signature",
                             "--format=%h %s", spec])
    if rc != 0:
        raise GuardError("cannot list commits in %s: %s" % (spec, err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def already_applied(upstream: str, branch: str) -> List[str]:
    """Commits whose patch is already upstream (`git cherry` marks them `-`)."""
    rc, out, err = git_text(["cherry", "-v", upstream, branch])
    if rc != 0:
        raise GuardError("cannot compare %s with %s: %s"
                         % (upstream, branch, err.strip() or "exit %d" % rc))
    return [line[2:].strip() for line in out.splitlines() if line.startswith("- ")]


def changed_paths(spec: str) -> set:
    rc, out, _ = git_text(["diff", "--name-only", spec])
    return set(out.splitlines()) if rc == 0 else set()


def has_merges(spec: str) -> int:
    rc, out, _ = git_text(["rev-list", "--count", "--merges", spec])
    try:
        return int(out.strip()) if rc == 0 else 0
    except ValueError:
        return 0


def commit_count(spec: str) -> int:
    rc, out, _ = git_text(["rev-list", "--count", spec])
    try:
        return int(out.strip()) if rc == 0 else 0
    except ValueError:
        return -1


def patch_ids(spec: str) -> List[Tuple[str, str]]:
    """(patch-id, commit) pairs, so a doubled patch can be named."""
    # --no-textconv keeps `.gitattributes` from selecting a textconv helper
    # that would run a command of the repository's choosing.
    rc, out, err = git_text(["log", "-p", "--no-color", "--no-merges", "--no-textconv",
                             "--format=commit %H", spec])
    if rc != 0:
        raise GuardError("cannot read patches in %s: %s" % (spec, err.strip() or "exit %d" % rc))
    rc, pid, err = git(["patch-id", "--stable"], stdin=out.encode("utf-8"))
    if rc != 0:
        raise GuardError("git patch-id failed: " + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    pairs = []
    for line in pid.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2:
            pairs.append((parts[0], parts[1]))
    return pairs


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------


class Report:
    def __init__(self) -> None:
        self.rows: List[Tuple[str, str, str]] = []

    def add(self, level: str, name: str, detail: str = "") -> None:
        self.rows.append((level, name, detail))

    def ok(self, name: str, detail: str = "") -> None:
        self.add("ok", name, detail)

    def fail(self, name: str, detail: str = "") -> None:
        self.add("FAIL", name, detail)

    def warn(self, name: str, detail: str = "") -> None:
        self.add("warn", name, detail)

    def info(self, name: str, detail: str = "") -> None:
        self.add("info", name, detail)

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _name, _detail in self.rows)


def finish(rep: Report) -> int:
    for level, name, detail in rep.rows:
        print("%-5s %s%s" % (level, clean(name), ": " + clean(detail) if detail else ""))
    fails = sum(1 for level, _n, _d in rep.rows if level == "FAIL")
    warns = sum(1 for level, _n, _d in rep.rows if level == "warn")
    print("\nRESULT: %s (%d failed, %d warning%s)"
          % ("FAIL" if fails else "ok", fails, warns, "" if warns == 1 else "s"))
    return 1 if fails else 0


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    version = git_version()
    rep.ok("git", "%s at %s" % (version_text(version), toplevel()))
    branch = current_branch()
    state = rebase_state()
    if state:
        rep.warn("rebase in progress", state.name + "; status shows the step")
    else:
        rep.ok("rebase state", "none")
    if not branch:
        rep.warn("HEAD", "detached; a rebase here rewrites commits no branch names")
    else:
        rep.info("branch", branch)
        up = upstream_of(branch)
        rep.info("upstream", up or "unset (git branch --set-upstream-to=<remote>/<branch>)")
    rep.info("rebase.autoSquash", config_get("rebase.autoSquash") or "unset (git default: off)")
    rep.info("rebase.autostash", config_get("rebase.autostash") or "unset (git default: off)")
    rep.info("rebase.updateRefs", config_get("rebase.updateRefs") or "unset (git default: off)")
    rep.info("pull.rebase", config_get("pull.rebase") or "unset (git default: merge on pull)")
    rep.info("rerere.enabled", config_get("rerere.enabled") or "unset (git default: off)")
    style = config_get("merge.conflictStyle") or "merge"
    rep.info("merge.conflictStyle", style + ("" if style == "zdiff3" else " (consider zdiff3)"))
    rep.info("commit.gpgsign", config_get("commit.gpgsign") or "unset (rewritten commits lose signatures)")
    dirty = dirty_paths()
    if dirty:
        rep.warn("worktree", "%d changed path(s); a rebase refuses to start dirty" % len(dirty))
    else:
        rep.ok("worktree", "clean")
    if os.path.isfile(os.path.join(git_dir(), "logs", "HEAD")):
        rep.ok("reflog", "present; the pre-rebase tip stays recoverable")
    else:
        rep.fail("reflog", "missing; keep a copy of the pre-rebase tip before rewriting")
    missing = ["%s needs %s" % (name, version_text(minimum))
               for name, minimum in FEATURE_MIN if version < minimum]
    if missing:
        rep.warn("features", "; ".join(missing))
    else:
        rep.ok("features", "rebase-merges, range-diff, keep-base, update-refs and --empty")
    if branch and not state:
        up = upstream_of(branch)
        if up:
            ahead = commit_count(up + ".." + branch)
            behind = commit_count(branch + ".." + up)
            if ahead > 0 and behind > 0:
                rep.info("shape", "%d ahead, %d behind; a rebase or a merge is a real choice"
                         % (ahead, behind))
            elif ahead == 0:
                rep.info("shape", "nothing ahead of the upstream")
    return finish(rep)


def resolve_plan_inputs(args: argparse.Namespace) -> Tuple[str, str]:
    branch = args.branch or current_branch()
    if not branch:
        raise GuardError("HEAD is detached; pass --branch <name>")
    if rev_parse(branch) is None:
        raise GuardError("%s does not resolve to a commit" % branch)
    upstream = args.upstream or upstream_of(branch)
    if not upstream:
        raise GuardError("no upstream for %s; pass one or run "
                         "git branch --set-upstream-to=<remote>/<branch>" % branch)
    if rev_parse(upstream) is None:
        raise GuardError("%s does not resolve to a commit" % upstream)
    return branch, upstream


def cmd_plan(args: argparse.Namespace) -> int:
    branch, upstream = resolve_plan_inputs(args)
    rep = Report()
    base = merge_base(upstream, branch)
    if not base:
        rep.fail("merge base", "%s and %s share no history" % (upstream, branch))
        return finish(rep)
    rep.ok("branch", "%s onto %s (%s)" % (branch, upstream, short(upstream)))
    rep.info("merge base", short(base))
    rows = commit_rows(base + ".." + branch)
    rep.info("commits to replay", str(len(rows)))
    for row in rows[: args.limit]:
        rep.info("commit", row)
    if len(rows) > args.limit:
        rep.info("commit", "... and %d more; raise --limit" % (len(rows) - args.limit))

    applied = already_applied(upstream, branch)
    if applied:
        rep.warn("already upstream", "%d commit(s) have the same patch upstream; "
                 "git skips them, which changes the count" % len(applied))
        for row in applied[:5]:
            rep.info("upstream patch", row)
    merges = has_merges(base + ".." + branch)
    if merges:
        rep.warn("merge commits", "%d in the range; --rebase-merges replays them, "
                 "a plain rebase flattens them" % merges)

    both = changed_paths(base + ".." + upstream) & changed_paths(base + ".." + branch)
    if both:
        rep.warn("likely conflicts", "%d path(s) changed on both sides; this is a "
                 "heuristic, not a dry run" % len(both))
        for path in sorted(both)[:15]:
            rep.info("shared path", path)
        if len(both) > 15:
            rep.info("shared path", "... and %d more" % (len(both) - 15))
    else:
        rep.ok("conflict hint", "no path changed on both sides since the merge base")

    if is_ancestor(branch, upstream):
        rep.info("result", "the branch is already contained upstream; the rebase "
                 "would leave no commits to replay")
    if merge_base(upstream, branch) == rev_parse(branch):
        rep.info("result", "the branch is an ancestor of the upstream; a rebase "
                 "fast-forwards instead of replaying")
    rep.info("next", "git rebase %s %s" % (shlex.quote(upstream), shlex.quote(branch)))
    return finish(rep)


def cmd_status(_args: argparse.Namespace) -> int:
    state = rebase_state()
    if not state:
        print("no rebase in progress")
        return 0
    rep = Report()
    rep.ok("state", state.name)
    total = state.value("msgnum") or state.value("next")
    end = state.value("end") or state.value("last")
    step = "%s/%s" % (total or "?", end or "?")
    rep.info("step", step + " (%d done)" % len(state.done()))
    sha = stopped(state)
    rep.info("stopped at", subject(sha) if sha else "not stopped on a commit")
    onto = state.value("onto")
    rep.info("onto", short(onto) if onto else "unknown")
    original = orig_head(state)
    rep.info("original head", subject(original) if original else "unknown")
    todo = state.todo()
    rep.info("remaining todo", "%d entries" % len(todo))
    for line in todo[:10]:
        rep.info("todo", line)
    if len(todo) > 10:
        rep.info("todo", "... and %d more" % (len(todo) - 10))
    conflicts = unmerged_paths()
    if conflicts:
        rep.fail("conflicts", "%d unmerged path(s)" % len(conflicts))
        for path, stages in list(conflicts.items())[:15]:
            rep.info("conflict", "%s (%s)" % (path, classify_stages(stages)))
    else:
        rep.ok("conflicts", "none")
    markers = markers_in_index()
    if markers:
        rep.fail("markers", "%d conflict marker line(s) staged" % len(markers))
        for line in markers[:10]:
            rep.info("marker", line)
    else:
        rep.ok("markers", "none staged")
    return finish(rep)


def gate(rep: Report) -> None:
    conflicts = unmerged_paths()
    if conflicts:
        rep.fail("conflicts", "%d unmerged path(s); resolve and git add them first" % len(conflicts))
    markers = markers_in_index()
    if markers:
        rep.fail("markers", "%d conflict marker line(s) staged" % len(markers))


def cmd_check(_args: argparse.Namespace) -> int:
    rep = Report()
    if not rebase_state():
        rep.fail("rebase", "none in progress")
        return finish(rep)
    gate(rep)
    if not rep.failed:
        rep.ok("conflicts", "none unmerged")
        rep.ok("markers", "none staged")
    return finish(rep)


def require_state() -> State:
    state = rebase_state()
    if not state:
        raise GuardError("no rebase in progress")
    return state


def cmd_continue(args: argparse.Namespace) -> int:
    require_state()
    rep = Report()
    gate(rep)
    if rep.failed:
        rep.warn("continue", "refused; the gate below lists what is left")
        return finish(rep)
    env = {} if args.edit else {"GIT_EDITOR": "true"}
    rc, out, err = git_text(["rebase", "--continue"], env=env)
    text = (out + err).strip()
    if rc != 0:
        rep.fail("rebase --continue", "stopped again; read git's output below")
        for line in text.splitlines()[-8:]:
            rep.info("git", line)
        conflicts = unmerged_paths()
        for path, stages in list(conflicts.items())[:15]:
            rep.info("conflict", "%s (%s)" % (path, classify_stages(stages)))
        return finish(rep)
    for line in text.splitlines()[-6:]:
        rep.info("git", line)
    if rebase_state():
        rep.warn("still in progress", "another step stopped; run status")
    else:
        rep.ok("rebase", "finished; run verify before calling it done")
    return finish(rep)


def cmd_skip(args: argparse.Namespace) -> int:
    state = require_state()
    rep = Report()
    if not args.force:
        gate(rep)
        if rep.failed:
            rep.warn("skip", "refused with unresolved conflicts; --force drops them")
            return finish(rep)
    sha = stopped(state)
    rc, out, err = git_text(["rebase", "--skip"])
    text = (out + err).strip()
    if rc != 0:
        rep.fail("rebase --skip", "failed")
        for line in text.splitlines()[-8:]:
            rep.info("git", line)
        return finish(rep)
    rep.warn("dropped", subject(sha) if sha else "the stopped step")
    if rebase_state():
        rep.warn("still in progress", "another step stopped; run status")
    else:
        rep.ok("rebase", "finished; the dropped commit is still in ORIG_HEAD")
    return finish(rep)


def cmd_abort(_args: argparse.Namespace) -> int:
    state = require_state()
    original = orig_head(state)
    rc, out, err = git_text(["rebase", "--abort"])
    if rc != 0:
        raise GuardError("git rebase --abort failed: " + (err.strip() or "exit %d" % rc))
    rep = Report()
    rep.ok("rebase", "aborted")
    if original:
        rep.info("restored", subject(original))
    else:
        rep.info("restored", "the pre-rebase tip, from the state directory")
    return finish(rep)


def cmd_quit(_args: argparse.Namespace) -> int:
    require_state()
    rc, _out, err = git_text(["rebase", "--quit"])
    if rc != 0:
        raise GuardError("git rebase --quit failed: " + (err.strip() or "exit %d" % rc))
    rep = Report()
    rep.ok("rebase", "forgotten; HEAD keeps the last applied commit")
    rep.warn("worktree", "the index and worktree are left as the rebase stopped; "
             "any unmerged paths stay unmerged, not staged")
    return finish(rep)


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    branch = args.branch or current_branch()
    if not branch:
        rep.fail("branch", "HEAD is detached; pass --branch")
        return finish(rep)
    upstream = args.upstream or upstream_of(branch)
    if not upstream:
        rep.fail("upstream", "unset for %s; pass one" % branch)
        return finish(rep)
    tip = rev_parse(branch)
    if not tip:
        rep.fail("ref", "%s does not resolve to a commit" % branch)
        return finish(rep)
    rep.info("branch", "%s -> %s onto %s" % (branch, short(tip), upstream))
    if not is_ancestor(upstream, branch):
        rep.fail("containment", "%s does not contain %s; the rebase did not land on it"
                 % (branch, upstream))
    else:
        rep.ok("containment", "%s is an ancestor of %s" % (upstream, branch))
    merges = has_merges(upstream + ".." + branch)
    if merges and not args.allow_merges:
        rep.warn("merge commits", "%d replayed; pass --allow-merges if --rebase-merges was used"
                 % merges)
    count = commit_count(upstream + ".." + branch)
    if args.expect is not None:
        if count == args.expect:
            rep.ok("count", "%d commit(s), as expected" % count)
        else:
            rep.fail("count", "%d commit(s), expected %d" % (count, args.expect))
    else:
        rep.info("count", "%d commit(s) after %s" % (count, upstream))
    if 0 <= count <= MAX_PATCH_COMMITS:
        duplicates: Dict[str, List[str]] = {}
        for pid, sha in patch_ids(upstream + ".." + branch):
            duplicates.setdefault(pid, []).append(sha)
        doubled = {pid: shas for pid, shas in duplicates.items() if len(shas) > 1}
        if doubled:
            rep.fail("duplicates", "%d patch(es) applied more than once" % len(doubled))
            for shas in list(doubled.values())[:5]:
                rep.info("doubled", ", ".join(short(sha) for sha in shas))
        else:
            rep.ok("duplicates", "no patch appears twice")
    else:
        rep.warn("duplicates", "skipped: %d commits is past the %d commit patch-id limit"
                 % (count, MAX_PATCH_COMMITS))
    old = rev_parse("ORIG_HEAD")
    if old:
        rep.info("previous tip", short(old) + " (compare: git range-diff <old-base>.."
                 + short(old) + " " + upstream + ".." + short(tip) + ")")
    active = rebase_state()
    if active:
        rep.fail("state", "%s is still present; this rebase did not finish" % active.name)
    else:
        rep.ok("state", "no rebase in progress")
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rebase_guard.py",
        description="plan, inspect and finish a rebase without guessing")
    parser.add_argument("--version", action="version", version="rebase_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, rebase config and branch shape")

    plan = sub.add_parser("plan", help="show what a rebase would replay, drop or conflict on")
    plan.add_argument("upstream", nargs="?", help="new base (default: the branch upstream)")
    plan.add_argument("--branch", help="branch to rebase (default: HEAD)")
    plan.add_argument("--limit", type=int, default=20, help="commit rows to print (default: 20)")

    sub.add_parser("status", help="state, step, remaining todo and conflicts")
    sub.add_parser("check", help="refuse to continue while conflicts or markers remain")

    cont = sub.add_parser("continue", help="run git rebase --continue")
    cont.add_argument("--edit", action="store_true",
                      help="let the editor open instead of accepting the prepared message")

    skip = sub.add_parser("skip", help="drop the stopped commit")
    skip.add_argument("--force", action="store_true",
                      help="skip even with unresolved conflicts (their resolution is lost)")

    sub.add_parser("abort", help="restore the pre-rebase tip")
    sub.add_parser("quit", help="forget the rebase but keep the worktree")

    verify = sub.add_parser("verify", help="prove the result is linear and complete")
    verify.add_argument("--branch", help="branch to verify (default: HEAD)")
    verify.add_argument("--upstream", help="new base (default: the branch upstream)")
    verify.add_argument("--expect", type=int, help="required commit count after the base")
    verify.add_argument("--allow-merges", action="store_true",
                        help="accept a rebase that replayed merge commits")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
    "status": cmd_status,
    "check": cmd_check,
    "continue": cmd_continue,
    "skip": cmd_skip,
    "abort": cmd_abort,
    "quit": cmd_quit,
    "verify": cmd_verify,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        os.chdir(toplevel())
        return COMMANDS[args.command](args)  # type: ignore[operator]
    except GuardError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; repository state unchanged", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
