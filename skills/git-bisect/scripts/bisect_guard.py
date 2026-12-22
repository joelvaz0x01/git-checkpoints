#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""bisect_guard.py - plan, gate and verify git bisect sessions safely.

`git bisect` binary-searches a range between a known good commit and a known
bad one, checking out a detached candidate at each step and recording the
answer in refs/bisect and BISECT_* files. The mistakes that waste the most
time are starting on a dirty tree, mixing up terms, classifying an unexpected
checkout, and resetting before saving the result. This helper is read-only:
it plans the range, gates the tree before classifying or running a test, and
verifies the finished result. It never runs the test command and never reaches
the network.

Commands
    doctor                  git version, bisect state, terms and worktree
    plan <bad> [good...]    range checks and risks before git bisect start
    check                   gate the current candidate before classifying it
    verify [expected]       confirm the first bad commit before git bisect reset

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
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
OID_RE = re.compile(r"^[0-9a-f]{40,64}$")
STATE_FILES = ("BISECT_START", "BISECT_NAMES", "BISECT_TERMS", "BISECT_LOG",
               "BISECT_EXPECTED_REV", "BISECT_HEAD")
OTHER_OPERATIONS = (
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
    ("rebase-merge", "rebase"),
    ("rebase-apply", "rebase or am"),
)


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str]) -> Tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(["git", "--no-pager"] + list(args),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise GuardError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str]) -> Tuple[int, str, str]:
    rc, out, err = git(args)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text)


def repo_info() -> Tuple[Optional[str], str]:
    """(worktree top or None for a bare repository, absolute git directory)."""
    rc, out, err = git_text(["rev-parse", "--absolute-git-dir"])
    if rc != 0:
        raise GuardError("not inside a git repository: " + (err.strip() or "exit %d" % rc))
    gd = out.strip()
    rc, inside, _ = git_text(["rev-parse", "--is-inside-work-tree"])
    if rc == 0 and inside.strip() == "true":
        rc, out, err = git_text(["rev-parse", "--show-toplevel"])
        if rc != 0:
            raise GuardError("cannot read the worktree top: " + (err.strip() or "exit %d" % rc))
        return out.strip(), gd
    return None, gd


def git_version() -> Tuple[int, int, int]:
    rc, out, err = git_text(["version"])
    if rc != 0:
        raise GuardError("cannot read the git version: " + (err.strip() or "exit %d" % rc))
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not match:
        raise GuardError("cannot parse the git version from %r" % out.strip())
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def version_text(version: Sequence[int]) -> str:
    return ".".join(str(part) for part in version)


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", "--end-of-options",
                           rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def resolve_commitish(value: str, label: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid %s commit-ish: %r" % (label, value))
    sha = rev_parse(value)
    if not sha:
        raise GuardError("cannot resolve %s %r to a commit" % (label, value))
    return sha


def short(sha: Optional[str]) -> str:
    return sha[:12] if sha else "?"


def subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%s", sha])
    return out.strip() if rc == 0 and out.strip() else "?"


def is_ancestor(a: str, b: str) -> bool:
    return git(["merge-base", "--is-ancestor", a, b])[0] == 0


def count_commits(bad: str, goods: Sequence[str], first_parent: bool = False,
                  merges_only: bool = False) -> int:
    args = ["rev-list", "--count"]
    if merges_only:
        args.append("--merges")
    if first_parent:
        args.append("--first-parent")
    args.append(bad)
    args.append("--not")
    args.extend(goods)
    rc, out, err = git_text(args)
    if rc != 0:
        raise GuardError("cannot count commits in the range: "
                         + (err.strip() or "exit %d" % rc))
    try:
        return int(out.strip() or "0")
    except ValueError:
        raise GuardError("git rev-list returned a non-numeric count: %r" % out.strip())


def dirty_state(top: Optional[str]) -> Tuple[List[str], List[str], List[str]]:
    """(unmerged, tracked changes, untracked) paths; empty lists in a bare repo."""
    if top is None:
        return [], [], []
    unmerged: List[str] = []
    rc, out, _ = git(["ls-files", "-u", "-z"])
    if rc == 0:
        for entry in out.split(b"\0"):
            if not entry:
                continue
            _head, _sep, path = entry.partition(b"\t")
            name = path.decode("utf-8", "replace")
            if name and name not in unmerged:
                unmerged.append(name)
    tracked: List[str] = []
    for args in (["diff", "--no-ext-diff", "--name-only", "-z"],
                 ["diff", "--cached", "--no-ext-diff", "--name-only", "-z"]):
        rc, out, _ = git(args)
        if rc != 0:
            continue
        for path in out.split(b"\0"):
            name = path.decode("utf-8", "replace")
            if name and name not in tracked:
                tracked.append(name)
    untracked: List[str] = []
    rc, out, _ = git(["ls-files", "--others", "--exclude-standard", "-z"])
    if rc == 0:
        for path in out.split(b"\0"):
            name = path.decode("utf-8", "replace")
            if name and name not in untracked:
                untracked.append(name)
    return unmerged, tracked, untracked


def other_operations(gd: str) -> List[str]:
    found: List[str] = []
    for name, label in OTHER_OPERATIONS:
        if os.path.lexists(os.path.join(gd, name)):
            found.append(label)
    return found


# ---------------------------------------------------------------------------
# bisect state
# ---------------------------------------------------------------------------


def read_state_file(gd: str, name: str) -> Optional[str]:
    path = os.path.join(gd, name)
    if os.path.islink(path):
        raise GuardError("refusing symlinked bisect state file %s" % path)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError as e:
        raise GuardError("cannot read %s: %s" % (path, e))


def read_oid_file(gd: str, name: str) -> Optional[str]:
    text = read_state_file(gd, name)
    if text is None:
        return None
    value = text.strip()
    return value if OID_RE.match(value) else None


class Refs:
    def __init__(self) -> None:
        self.bad: Optional[str] = None
        self.good: List[Tuple[str, str]] = []
        self.skip: List[Tuple[str, str]] = []
        self.other: List[Tuple[str, str]] = []


class BisectState:
    def __init__(self, gd: str) -> None:
        self.gd = gd
        self.active = any(os.path.isfile(os.path.join(gd, name))
                          for name in ("BISECT_START", "BISECT_LOG"))
        # Refuse state files that are symlinks even when no bisect is active.
        for name in STATE_FILES:
            read_state_file(gd, name)
        old_term, new_term = "good", "bad"
        terms = read_state_file(gd, "BISECT_TERMS")
        if terms:
            lines = [line.strip() for line in terms.splitlines() if line.strip()]
            if len(lines) >= 2:
                new_term, old_term = lines[0], lines[1]
            elif len(lines) == 1:
                new_term = lines[0]
        if not old_term or not new_term or CONTROL_RE.search(old_term + new_term):
            raise GuardError("cannot read the bisect terms from BISECT_TERMS")
        self.old_term = old_term
        self.new_term = new_term
        self.start = (read_state_file(gd, "BISECT_START") or "").strip()
        self.names = (read_state_file(gd, "BISECT_NAMES") or "").strip()
        self.expected = read_oid_file(gd, "BISECT_EXPECTED_REV")
        self.no_checkout_head = read_oid_file(gd, "BISECT_HEAD")
        self.log = read_state_file(gd, "BISECT_LOG") or ""
        self.refs = self._read_refs()
        self.first_bad = self._first_bad_from_log()
        self.only_skipped, self.possible = self._only_skipped_from_log()

    def _read_refs(self) -> Refs:
        refs = Refs()
        rc, out, err = git_text(["for-each-ref", "--format=%(objectname) %(refname)",
                                 "refs/bisect"])
        if rc != 0:
            raise GuardError("cannot read refs/bisect: " + (err.strip() or "exit %d" % rc))
        new_ref = "refs/bisect/" + self.new_term
        old_prefix = "refs/bisect/" + self.old_term + "-"
        for line in out.splitlines():
            sha, _sep, ref = line.partition(" ")
            if not OID_RE.match(sha) or not ref:
                continue
            if ref == new_ref:
                refs.bad = sha
            elif ref.startswith(old_prefix):
                refs.good.append((sha, ref))
            elif ref.startswith("refs/bisect/skip-"):
                refs.skip.append((sha, ref))
            else:
                refs.other.append((sha, ref))
        return refs

    def _first_bad_from_log(self) -> Optional[str]:
        for line in self.log.splitlines():
            if not line.startswith("# first "):
                continue
            if " commit:" not in line:
                continue
            match = re.search(r"\[([0-9a-f]{40,64})\]", line)
            if match:
                return match.group(1)
        return None

    def _only_skipped_from_log(self) -> Tuple[bool, List[str]]:
        skipped = False
        possible: List[str] = []
        for line in self.log.splitlines():
            if line.startswith("# only skipped commits left"):
                skipped = True
                continue
            if skipped and line.startswith("# possible first "):
                match = re.search(r"\[([0-9a-f]{40,64})\]", line)
                if match:
                    possible.append(match.group(1))
        return skipped, possible

    @property
    def finished(self) -> bool:
        return self.first_bad is not None

    @property
    def no_checkout(self) -> bool:
        return self.no_checkout_head is not None

    def head_sha(self) -> Optional[str]:
        return rev_parse("HEAD")

    def candidate(self) -> Optional[str]:
        if self.no_checkout:
            return self.no_checkout_head
        return self.head_sha()

    def start_description(self) -> str:
        if not self.start:
            return "(unknown; BISECT_START is missing)"
        if OID_RE.match(self.start):
            return "detached commit " + short(self.start)
        return "branch " + self.start


def parse_names(raw: str) -> str:
    if not raw:
        return ""
    try:
        parts = [part for part in shlex.split(raw) if part != "--"]
    except ValueError:
        return raw
    return " ".join(parts) if parts else raw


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


def report_refs(rep: Report, state: BisectState) -> None:
    refs = state.refs
    if refs.bad:
        rep.info("new", "%s %s (refs/bisect/%s)"
                 % (short(refs.bad), subject(refs.bad), state.new_term))
    else:
        rep.warn("new", "no %s commit recorded yet" % state.new_term)
    if refs.good:
        shown = ", ".join(short(sha) for sha, _ref in refs.good[:5])
        more = " ..." if len(refs.good) > 5 else ""
        rep.info("old", "%d %s commit(s): %s%s"
                 % (len(refs.good), state.old_term, shown, more))
    else:
        rep.warn("old", "no %s commit recorded yet" % state.old_term)
    if refs.skip:
        rep.info("skipped", "%d skipped commit(s)" % len(refs.skip))
    if refs.other:
        rep.warn("refs", "%d unrecognised refs/bisect ref(s)" % len(refs.other))
    if state.names:
        rep.info("paths", parse_names(state.names))


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    version = git_version()
    where = top if top else "bare repository (%s)" % gd
    rep.ok("git", "%s at %s" % (version_text(version), where))
    state = BisectState(gd)
    if not state.active:
        rep.ok("state", "no bisect in progress")
    elif state.finished:
        sha = state.first_bad or state.refs.bad or "?"
        rep.ok("result", "first %s commit %s (%s)"
               % (state.new_term, short(sha), subject(sha)))
        rep.info("terms", "%s/%s" % (state.old_term, state.new_term))
        rep.info("start", "%s (git bisect reset returns here)" % state.start_description())
        report_refs(rep, state)
    elif state.only_skipped:
        rep.warn("bisect", "only skipped commits left; no unique first %s commit"
                 % state.new_term)
        for sha in state.possible[:10]:
            rep.info("possible", "%s %s" % (short(sha), subject(sha)))
        if len(state.possible) > 10:
            rep.info("possible", "... and %d more" % (len(state.possible) - 10))
        rep.info("cleanup", "git bisect reset returns to %s" % state.start_description())
    else:
        mode = " (--no-checkout)" if state.no_checkout else ""
        cand = state.candidate()
        if cand:
            rep.warn("bisect", "in progress%s at %s (%s)"
                     % (mode, short(cand), subject(cand)))
        else:
            rep.warn("bisect", "in progress%s; no candidate revision" % mode)
        rep.info("terms", "%s/%s" % (state.old_term, state.new_term))
        rep.info("start", "%s (git bisect reset returns here)" % state.start_description())
        if state.expected and cand and state.expected != cand:
            rep.warn("expected", "expected %s but candidate is %s"
                     % (short(state.expected), short(cand)))
        report_refs(rep, state)

    branch = current_branch()
    if top is not None:
        if branch:
            rep.info("branch", branch)
        elif state.active and not state.no_checkout:
            rep.info("HEAD", "detached at %s (expected during bisect)"
                     % short(state.head_sha()))
        else:
            rep.warn("HEAD", "detached at %s" % short(state.head_sha()))
    unmerged, tracked, untracked = dirty_state(top)
    if top is None:
        rep.info("worktree", "bare repository; no working tree to check")
    elif unmerged or tracked or untracked:
        total = len(unmerged) + len(tracked) + len(untracked)
        rep.warn("worktree", "%d uncommitted path(s); commit or stash before starting a "
                 "bisect" % total)
    else:
        rep.ok("worktree", "clean")
    ops = other_operations(gd)
    if ops:
        rep.warn("operation", "%s in progress; finish or abort it before bisecting"
                 % ", ".join(ops))
    else:
        rep.ok("operations", "no merge, rebase, cherry-pick or revert in progress")
    return finish(rep)


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def cmd_plan(args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    bad_sha = resolve_commitish(args.bad, "bad")
    good_shas: List[str] = []
    good_specs: List[str] = []
    duplicate_good = False
    for spec in args.goods:
        sha = resolve_commitish(spec, "good")
        if sha in good_shas:
            duplicate_good = True
        else:
            good_shas.append(sha)
        good_specs.append(spec)
    if duplicate_good:
        rep.warn("duplicates", "the same good commit is listed more than once")
    rep.info("operation", "git bisect start")
    rep.info("bad", "%s %s" % (short(bad_sha), subject(bad_sha)))
    for sha in good_shas:
        rep.info("good", "%s %s" % (short(sha), subject(sha)))
    if good_specs:
        rep.info("first-parent", "enabled" if args.first_parent
                 else "not used; the whole range is bisected")

    blocked = False
    if bad_sha in good_shas:
        rep.warn("same commit", "%s is both bad and good; git bisect start refuses it"
                 % short(bad_sha))
        blocked = True
    for sha in good_shas:
        if sha == bad_sha:
            continue
        if not is_ancestor(sha, bad_sha):
            rep.warn("ancestry", "%s is not an ancestor of %s; Git may test the merge base "
                     "first" % (short(sha), short(bad_sha)))

    if not good_shas:
        rep.warn("good", "none given; git bisect will wait for a good commit")
    elif bad_sha in good_shas:
        rep.info("candidates", "not counted; bad and good are the same commit")
    else:
        candidates = count_commits(bad_sha, good_shas, first_parent=args.first_parent)
        label = "first-parent " if args.first_parent else ""
        rep.info("candidates", "%d %scommit(s) in the range" % (candidates, label))
        merges = count_commits(bad_sha, good_shas, first_parent=args.first_parent,
                               merges_only=True)
        if merges:
            if args.first_parent:
                rep.info("merges", "%d merge commit(s) along the first-parent history"
                         % merges)
            else:
                rep.warn("merges", "%d merge commit(s) in the range; default bisect may test "
                         "them and their side branches (use --first-parent to avoid that)"
                         % merges)

    state = BisectState(gd)
    if state.active:
        rep.warn("state", "a bisect is already in progress; git bisect start resets the "
                 "previous session")
    ops = other_operations(gd)
    if ops:
        rep.warn("operation", "%s in progress; finish or abort it first"
                 % ", ".join(ops))
    if top is not None:
        unmerged, tracked, untracked = dirty_state(top)
        if unmerged:
            rep.warn("conflicts", "%d unmerged path(s); resolve them before bisecting"
                     % len(unmerged))
            blocked = True
        if tracked:
            shown = ", ".join(tracked[:5]) + (" ..." if len(tracked) > 5 else "")
            rep.warn("worktree", "%d tracked path(s) have uncommitted changes: %s"
                     % (len(tracked), shown))
        if untracked:
            shown = ", ".join(untracked[:5]) + (" ..." if len(untracked) > 5 else "")
            rep.warn("untracked", "%d untracked path(s) stay across checkouts: %s"
                     % (len(untracked), shown))
    branch = current_branch()
    if top is None:
        rep.info("repository", "bare repository; git bisect uses --no-checkout")
    elif branch:
        rep.info("HEAD", "%s on %s" % (short(rev_parse("HEAD")), branch))
    else:
        rep.info("HEAD", "detached at %s; reset returns to that commit"
                 % short(rev_parse("HEAD")))

    parts = ["git", "bisect", "start"]
    if args.first_parent:
        parts.append("--first-parent")
    parts.append(args.bad)
    parts.extend(good_specs)
    command = " ".join(shlex.quote(part) for part in parts)
    if blocked:
        rep.info("blocked", "resolve the warnings above before starting: " + command)
    else:
        rep.info("next", command)
        if not good_shas:
            rep.info("note", "then mark a good commit with git bisect %s <good>"
                     % state.old_term)
    return finish(rep)


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def cmd_check(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    state = BisectState(gd)
    if not state.active:
        rep.fail("state", "no bisect in progress")
        return finish(rep)
    if state.finished:
        sha = state.first_bad or state.refs.bad or "?"
        rep.ok("state", "bisect finished: first %s commit %s (%s)"
               % (state.new_term, short(sha), subject(sha)))
        rep.info("terms", "%s/%s" % (state.old_term, state.new_term))
        rep.info("verify", "python3 %s verify %s"
                 % (shlex.quote(os.path.abspath(__file__)), sha))
        rep.info("cleanup", "git bisect reset returns to %s" % state.start_description())
        return finish(rep)
    if state.only_skipped:
        rep.fail("state", "only skipped commits left; no unique first %s commit"
                 % state.new_term)
        for sha in state.possible[:10]:
            rep.info("possible", "%s %s" % (short(sha), subject(sha)))
        if len(state.possible) > 10:
            rep.info("possible", "... and %d more" % (len(state.possible) - 10))
        rep.info("cleanup", "git bisect reset returns to %s" % state.start_description())
        return finish(rep)

    rep.ok("state", "bisect in progress; terms %s/%s" % (state.old_term, state.new_term))
    if state.no_checkout:
        rep.info("mode", "--no-checkout; test BISECT_HEAD %s, HEAD stays at %s"
                 % (short(state.no_checkout_head), short(state.head_sha())))
    rep.info("start", "%s (git bisect reset returns here)" % state.start_description())
    report_refs(rep, state)

    cand = state.candidate()
    if cand:
        rep.info("candidate", "%s %s%s" % (short(cand), subject(cand),
                                           " (BISECT_HEAD)" if state.no_checkout else " (HEAD)"))
    else:
        rep.fail("candidate", "no candidate revision could be resolved")
    if state.expected and cand and state.expected != cand:
        rep.fail("expected", "candidate is %s but BISECT_EXPECTED_REV is %s; check out the "
                 "expected revision or reset the bisect" % (short(cand), short(state.expected)))

    if top is not None:
        unmerged, tracked, untracked = dirty_state(top)
        if unmerged:
            shown = ", ".join(unmerged[:5]) + (" ..." if len(unmerged) > 5 else "")
            rep.fail("conflicts", "%d unmerged path(s): %s; resolve them before classifying"
                     % (len(unmerged), shown))
        if tracked:
            shown = ", ".join(tracked[:5]) + (" ..." if len(tracked) > 5 else "")
            rep.fail("worktree", "%d tracked path(s) changed: %s; commit, stash or restore "
                     "them before classifying" % (len(tracked), shown))
        if untracked:
            shown = ", ".join(untracked[:5]) + (" ..." if len(untracked) > 5 else "")
            rep.warn("untracked", "%d untracked path(s) persist across checkouts: %s"
                     % (len(untracked), shown))
        if not unmerged and not tracked:
            rep.ok("worktree", "no tracked or unmerged changes")
    else:
        rep.info("worktree", "bare repository; no working tree to check")

    if not rep.failed:
        rep.info("next", "run the test, then: git bisect %s (pass), git bisect %s (fail), "
                 "or git bisect skip (untestable)"
                 % (state.old_term, state.new_term))
    return finish(rep)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    _top, gd = repo_info()
    expected_sha = None
    if args.expected is not None:
        expected_sha = resolve_commitish(args.expected, "expected")
    state = BisectState(gd)
    if not state.active:
        rep.fail("state", "no bisect in progress; git bisect reset removes the result refs")
        return finish(rep)
    rep.info("terms", "%s/%s" % (state.old_term, state.new_term))
    if state.only_skipped:
        rep.fail("result", "only skipped commits left; no unique first %s commit"
                 % state.new_term)
        for sha in state.possible[:10]:
            rep.info("possible", "%s %s" % (short(sha), subject(sha)))
        if len(state.possible) > 10:
            rep.info("possible", "... and %d more" % (len(state.possible) - 10))
        rep.info("cleanup", "git bisect reset returns to %s" % state.start_description())
        return finish(rep)
    if not state.finished:
        rep.fail("state", "bisect is not finished yet; no first %s commit recorded"
                 % state.new_term)
        if state.refs.bad:
            rep.info("new", "%s %s (refs/bisect/%s)"
                     % (short(state.refs.bad), subject(state.refs.bad), state.new_term))
        return finish(rep)

    first_bad = state.first_bad or ""
    if state.refs.bad is None:
        rep.fail("result", "refs/bisect/%s is missing" % state.new_term)
    elif state.refs.bad != first_bad:
        rep.fail("result", "first %s commit in the log is %s but refs/bisect/%s is %s"
                 % (state.new_term, short(first_bad), state.new_term, short(state.refs.bad)))
    else:
        rep.ok("result", "first %s commit %s (%s)"
               % (state.new_term, short(first_bad), subject(first_bad)))
    if not state.refs.good:
        rep.fail("result", "no %s commit ref is recorded" % state.old_term)

    if expected_sha is not None:
        if expected_sha == first_bad:
            rep.ok("expected", "matches %s %s" % (short(first_bad), subject(first_bad)))
        else:
            rep.fail("expected", "first %s commit is %s (%s), not %s (%s)"
                     % (state.new_term, short(first_bad), subject(first_bad),
                        short(expected_sha), subject(expected_sha)))
    if state.refs.skip:
        rep.info("skipped", "%d skipped commit(s) were not tested" % len(state.refs.skip))
    if state.no_checkout:
        rep.info("mode", "--no-checkout; inspect BISECT_HEAD before resetting")
    else:
        head = state.head_sha()
        if head and head != first_bad:
            rep.warn("HEAD", "at %s, not the reported first %s commit %s"
                     % (short(head), state.new_term, short(first_bad)))
    rep.info("cleanup", "git bisect reset returns to %s and removes refs/bisect; save the "
             "sha first if you need it" % state.start_description())
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bisect_guard.py",
        description="plan, gate and verify a git bisect session without guessing")
    parser.add_argument("--version", action="version", version="bisect_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, bisect state, terms and worktree")

    plan = sub.add_parser("plan", help="check a good..bad range before git bisect start")
    plan.add_argument("bad", help="commit that has the bug or new property")
    plan.add_argument("goods", nargs="*", metavar="good",
                      help="known good commit(s); Git waits for one if omitted")
    plan.add_argument("--first-parent", action="store_true",
                      help="follow only first parents across merge commits")

    sub.add_parser("check", help="gate the current candidate before classifying it")

    verify = sub.add_parser("verify", help="confirm the finished first bad commit")
    verify.add_argument("expected", nargs="?",
                        help="commit that the first bad commit is expected to be")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
    "check": cmd_check,
    "verify": cmd_verify,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        repo_info()
        return COMMANDS[args.command](args)  # type: ignore[operator]
    except GuardError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; repository state unchanged", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
