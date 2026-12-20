#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""pick_guard.py - plan, gate and verify cherry-picks and reverts.

A cherry-pick copies a commit's change forward onto HEAD; a revert applies its
inverse. Both create new commits, both can stop on a conflict and leave
sequencer state behind, and both are silent about a patch that was already
applied. Every command here is read-only: it plans the sequence, gates a
stopped operation before `--continue`, and proves with patch-id that each
change is in HEAD. There is no network access and no forge dependency.

Commands
    doctor                  git version, config and any operation in progress
    plan <rev>...           what will be picked or reverted, and what is risky
    check                   refuse to continue while conflicts or markers remain
    verify <rev>...         prove each patch is in HEAD (or its inverse, --revert)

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
PATCH_SCAN_DEPTH = 500
EMPTY_MIN = (2, 45)
MARKER_PATTERNS = ("^<<<<<<< ", "^>>>>>>> ", r"^\|\|\|\|\|\|\| ")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
UNMERGED_RE = re.compile(r"^(\d{6}) ([0-9a-f]+) (\d)\t(.*)$")


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], stdin: Optional[bytes] = None) -> Tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(["git", "--no-pager"] + list(args), input=stdin,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise GuardError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str]) -> Tuple[int, str, str]:
    rc, out, err = git(args)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def diff_is_empty(cached: bool) -> bool:
    args = ["diff", "--quiet"] + (["--cached"] if cached else [])
    rc, _out, err = git(args)
    if rc not in (0, 1):
        raise GuardError("cannot read the index diff: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    return rc == 0


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text)


def toplevel() -> str:
    rc, out, _ = git_text(["rev-parse", "--show-toplevel"])
    if rc != 0:
        raise GuardError("not inside a git repository")
    return out.strip()


def git_dir() -> str:
    rc, out, err = git_text(["rev-parse", "--absolute-git-dir"])
    if rc != 0:
        raise GuardError("not inside a git repository: " + (err.strip() or "exit %d" % rc))
    return out.strip()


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


def config_get(key: str) -> Optional[str]:
    rc, out, _ = git_text(["config", "--get", key])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", "--end-of-options",
                           rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def is_ancestor(a: str, b: str) -> bool:
    return git(["merge-base", "--is-ancestor", a, b])[0] == 0


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def short(sha: str) -> str:
    return sha[:12]


def subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%s", sha])
    return out.strip() if rc == 0 else "?"


def parents_of(sha: str) -> List[str]:
    rc, out, err = git_text(["rev-list", "--parents", "-n", "1", sha])
    if rc != 0:
        raise GuardError("cannot read parent of %s: %s" % (sha, err.strip() or "exit %d" % rc))
    parts = out.split()
    return parts[1:] if parts else []


def changed_paths(sha: str) -> List[str]:
    """Paths one commit changes, including a root commit's added files."""
    rc, out, err = git(["diff-tree", "--root", "--no-commit-id", "--name-only",
                        "--no-renames", "-r", "-z", sha])
    if rc != 0:
        raise GuardError("cannot list files in %s: %s"
                         % (short(sha), err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    return [p.decode("utf-8", "replace") for p in out.split(b"\0") if p]


def dirty_paths() -> List[str]:
    """Tracked staged, tracked unstaged and untracked paths, without duplicates."""
    found: List[str] = []
    for args in (["diff", "--cached", "--name-only", "-z"],
                 ["diff", "--name-only", "-z"],
                 ["ls-files", "--others", "--exclude-standard", "-z"]):
        rc, out, _ = git(args)
        if rc != 0:
            continue
        for path in out.split(b"\0"):
            name = path.decode("utf-8", "replace")
            if name and name not in found:
                found.append(name)
    return found


# ---------------------------------------------------------------------------
# patch ids
# ---------------------------------------------------------------------------


def patch_id_pairs(patch_bytes: bytes) -> List[Tuple[str, str]]:
    """(patch-id, commit) pairs from `git log -p` output."""
    rc, out, err = git(["patch-id", "--stable"], stdin=patch_bytes)
    if rc != 0:
        raise GuardError("git patch-id failed: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    pairs: List[Tuple[str, str]] = []
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2:
            pairs.append((parts[0], parts[1]))
    return pairs


def source_patch_id(sha: str, reverse: bool = False) -> Optional[str]:
    """The patch-id of one commit's diff, or of its inverse for a revert."""
    # --no-textconv keeps `.gitattributes` from selecting a textconv helper
    # that would run a command of the repository's choosing. --no-prefix makes
    # a reversed diff use the same path headers as the forward revert commit,
    # and --root gives a root commit the diff it actually introduces.
    args = ["log", "-1", "-p", "--root", "--no-color", "--no-textconv", "--no-prefix",
            "--format=commit %H"]
    if reverse:
        args.append("-R")
    args.append(sha)
    rc, out, err = git(args)
    if rc != 0:
        raise GuardError("cannot read the patch of %s: %s"
                         % (short(sha), err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    pairs = patch_id_pairs(out)
    return pairs[0][0] if pairs else None


def head_patch_index(depth: int) -> Dict[str, List[str]]:
    """patch-id -> commits among the last `depth` non-merge commits of HEAD."""
    rc, out, err = git(["log", "-p", "--root", "--no-color", "--no-merges", "--no-textconv",
                        "--no-prefix", "--max-count=%d" % depth, "--format=commit %H", "HEAD"])
    if rc != 0:
        raise GuardError("cannot read HEAD history: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    index: Dict[str, List[str]] = {}
    for pid, sha in patch_id_pairs(out):
        index.setdefault(pid, []).append(sha)
    return index


# ---------------------------------------------------------------------------
# operation state
# ---------------------------------------------------------------------------


class State:
    def __init__(self, name: str, stopped: Optional[str], todo: List[str]) -> None:
        self.name = name
        self.stopped = stopped
        self.todo = todo


def read_text(path: str) -> Optional[str]:
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError as e:
        raise GuardError("cannot read %s: %s" % (path, e))


def operation_state() -> Optional[State]:
    """What cherry-pick or revert left in the git directory, if anything."""
    gd = git_dir()
    pick_head = rev_parse_file(os.path.join(gd, "CHERRY_PICK_HEAD"))
    revert_head = rev_parse_file(os.path.join(gd, "REVERT_HEAD"))
    todo_path = os.path.join(gd, "sequencer", "todo")
    todo: List[str] = []
    text = read_text(todo_path)
    if text:
        todo = [line.strip() for line in text.splitlines()
                if line.strip() and not line.strip().startswith("#")]
    if pick_head:
        return State("cherry-pick", pick_head, todo)
    if revert_head:
        return State("revert", revert_head, todo)
    if todo:
        first = todo[0].split()[0] if todo[0].split() else ""
        name = "revert" if first in ("revert", "r") else "cherry-pick"
        return State(name, None, todo)
    return None


def rev_parse_file(path: str) -> Optional[str]:
    text = read_text(path)
    if text is None:
        return None
    value = text.strip()
    return value if re.match(r"^[0-9a-f]{40,64}$", value) else None


# ---------------------------------------------------------------------------
# conflicts
# ---------------------------------------------------------------------------


def parse_unmerged(raw: bytes) -> Dict[str, Dict[int, str]]:
    """path -> {stage: mode}, from `git ls-files -u -z` output."""
    paths: Dict[str, Dict[int, str]] = {}
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        head, _, path = entry.partition(b"\t")
        line = head.decode("ascii", "replace") + "\t" + path.decode("utf-8", "replace")
        match = UNMERGED_RE.match(line)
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
# plan
# ---------------------------------------------------------------------------


def expand_specs(specs: Sequence[str]) -> List[str]:
    commits: List[str] = []
    for spec in specs:
        if not spec or spec.startswith("-"):
            raise GuardError("invalid revision: %r" % spec)
        # A single revision means that commit only, as git cherry-pick does;
        # rev-list on it would list its whole ancestry.
        single = rev_parse(spec)
        if single:
            commits.append(single)
            continue
        rc, out, err = git_text(["rev-list", "--reverse", spec, "--"])
        if rc != 0:
            raise GuardError("cannot resolve %s: %s" % (spec, err.strip() or "exit %d" % rc))
        found = [line.strip() for line in out.splitlines() if line.strip()]
        if not found:
            raise GuardError("%s names no commits" % spec)
        commits.extend(found)
    return commits


def describe_many(shas: Sequence[str]) -> List[Tuple[str, str, str]]:
    rows: List[Tuple[str, str, str]] = []
    for start in range(0, len(shas), 100):
        chunk = list(shas[start:start + 100])
        rc, out, err = git_text(["log", "--no-walk=unsorted", "--no-show-signature",
                                 "--date=short", "--format=%H\t%ad\t%s"] + chunk)
        if rc != 0:
            raise GuardError("cannot describe commits: " + (err.strip() or "exit %d" % rc))
        for line in out.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3:
                rows.append((parts[0], parts[1], parts[2]))
    return rows


def cmd_plan(args: argparse.Namespace) -> int:
    if args.depth < 1:
        raise GuardError("--depth must be at least 1")
    if args.limit < 1:
        raise GuardError("--limit must be at least 1")
    commits = expand_specs(args.revs)
    rep = Report()
    head = rev_parse("HEAD")
    branch = current_branch()
    rep.ok("target", "HEAD at %s on %s" % (short(head or "?"), branch or "detached HEAD"))
    if not branch:
        rep.warn("HEAD", "detached; a new commit would belong to no branch, so switch to a "
                 "branch first")
    rep.info("operation", "git revert" if args.revert else "git cherry-pick")
    if args.revert:
        rep.info("order", "a revert range is applied newest commit first")

    dirty = dirty_paths()
    if dirty:
        rep.warn("worktree", "%d uncommitted path(s); commit or stash before the %s"
                 % (len(dirty), "revert" if args.revert else "cherry-pick"))

    if len(set(commits)) != len(commits):
        rep.warn("duplicates", "the same commit is listed more than once")

    rows = describe_many(commits)
    shown = rows[: args.limit]
    for sha, date, title in shown:
        rep.info("commit", "%s %s %s" % (short(sha), date, title))
    if len(rows) > len(shown):
        rep.info("commit", "... and %d more; raise --limit" % (len(rows) - len(shown)))

    patch_index: Optional[Dict[str, List[str]]] = None
    for sha, _date, title in rows:
        parents = parents_of(sha)
        merge = len(parents) > 1
        if merge:
            named = ", ".join("%d=%s" % (i + 1, short(p)) for i, p in enumerate(parents[:2]))
            rep.warn("merge commit", "%s is a merge (%s); %s needs -m <parent>; parent 1 "
                     "keeps the branch it was merged into"
                     % (short(sha), named, "revert" if args.revert else "cherry-pick"))
        changed = set(changed_paths(sha)) if not merge else set()
        if not merge and not changed:
            rep.warn("empty patch", "%s (%s) changes no lines; git stops on an empty %s unless "
                     "--empty=drop or --empty=keep is given"
                     % (short(sha), title, "revert" if args.revert else "pick"))
        overlap = sorted(changed & set(dirty))
        if overlap:
            rep.warn("local overlap", "%d path(s) also changed locally: %s"
                     % (len(overlap), ", ".join(overlap[:5]) + (" ..." if len(overlap) > 5 else "")))
        if not args.revert and not merge and is_ancestor(sha, "HEAD"):
            rep.warn("already in HEAD", "%s is an ancestor of HEAD; picking it again duplicates it"
                     % short(sha))
            continue
        if merge:
            continue
        pid = source_patch_id(sha, reverse=args.revert)
        if pid:
            if patch_index is None:
                patch_index = head_patch_index(args.depth)
            found = patch_index.get(pid, [])
            if found:
                rep.warn("already applied", "the patch this operation would apply is already in "
                         "HEAD as %s (searched the last %d commits)"
                         % (", ".join(short(s) for s in found[:3]), args.depth))

    quoted_revs = " ".join(shlex.quote(rev) for rev in args.revs)
    if args.revert:
        rep.info("next", "git revert " + quoted_revs)
    else:
        rep.info("next", "git cherry-pick " + quoted_revs)
        rep.info("provenance", "add -x to record the source commit in the message")
    return finish(rep)


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def cmd_check(_args: argparse.Namespace) -> int:
    rep = Report()
    state = operation_state()
    if not state:
        rep.fail("state", "no cherry-pick or revert in progress")
        return finish(rep)
    rep.ok("state", "%s in progress" % state.name)
    if state.stopped:
        rep.info("stopped at", "%s %s" % (short(state.stopped), subject(state.stopped)))
    if state.todo:
        rep.info("todo", "%d queued sequence entries" % len(state.todo))
        for line in state.todo[:10]:
            rep.info("todo", line)
        if len(state.todo) > 10:
            rep.info("todo", "... and %d more" % (len(state.todo) - 10))

    conflicts = unmerged_paths()
    if conflicts:
        rep.fail("conflicts", "%d unmerged path(s); resolve and git add them first" % len(conflicts))
        for path, stages in list(conflicts.items())[:15]:
            rep.info("conflict", "%s (%s)" % (path, classify_stages(stages)))
    else:
        rep.ok("conflicts", "none unmerged")
    markers = markers_in_index()
    if markers:
        rep.fail("markers", "%d conflict marker line(s) staged" % len(markers))
        for line in markers[:10]:
            rep.info("marker", line)
    else:
        rep.ok("markers", "none staged")
    if not conflicts and not markers:
        if diff_is_empty(cached=True):
            # --continue refuses an empty pick; the choice is to skip it or to
            # keep the commit deliberately.
            rep.warn("staged changes", "none; the %s is empty. Use `git %s --skip` to drop "
                     "it, or `git commit --allow-empty` to keep it"
                     % (state.name, state.name))
        else:
            command = "git %s --continue" % state.name
            rep.info("next", "GIT_EDITOR=true " + command)
    return finish(rep)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace) -> int:
    if args.depth < 1:
        raise GuardError("--depth must be at least 1")
    commits = expand_specs(args.revs)
    rep = Report()
    state = operation_state()
    if state:
        rep.fail("state", "%s in progress; finish or abort it before verifying" % state.name)
    head = rev_parse("HEAD")
    rep.ok("target", "HEAD at %s" % short(head or "?"))
    index: Optional[Dict[str, List[str]]] = None
    label = "reversed patch" if args.revert else "patch"
    for sha in commits:
        parents = parents_of(sha)
        if len(parents) > 1:
            rep.warn("merge commit", "%s: patch-id cannot represent a merge; inspect "
                     "git show -m %s by hand" % (short(sha), short(sha)))
            continue
        pid = source_patch_id(sha, reverse=args.revert)
        if not pid:
            rep.warn("empty patch", "%s has no textual diff to match (empty or binary-only "
                     "commit)" % short(sha))
            continue
        if index is None:
            index = head_patch_index(args.depth)
        matches = index.get(pid, [])
        others = [m for m in matches if m != sha]
        if others:
            rep.ok("applied", "%s %s is in HEAD as %s"
                   % (short(sha), label, ", ".join(short(m) for m in others[:3])))
        elif matches and not args.revert:
            rep.warn("source in HEAD", "%s is itself in HEAD; no new commit carries a copy"
                     % short(sha))
        else:
            rep.fail("missing", "%s %s not found in the last %d commits of HEAD; a conflict "
                     "resolution changes the patch-id, or raise --depth"
                     % (short(sha), label, args.depth))
    return finish(rep)


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    version = git_version()
    rep.ok("git", "%s at %s" % (version_text(version), toplevel()))
    state = operation_state()
    if state:
        where = " stopped on %s" % short(state.stopped) if state.stopped else ""
        rep.warn("operation in progress", "%s%s; run check before continuing" % (state.name, where))
    else:
        rep.ok("state", "no cherry-pick or revert in progress")
    branch = current_branch()
    if branch:
        rep.info("branch", branch)
    else:
        rep.warn("branch", "detached HEAD; a new commit belongs to no branch")
    rep.info("rerere.enabled", config_get("rerere.enabled") or "unset (git default: off)")
    style = config_get("merge.conflictStyle") or "merge"
    rep.info("merge.conflictStyle", style + ("" if style == "zdiff3" else " (consider zdiff3)"))
    rep.info("commit.gpgsign", config_get("commit.gpgsign") or "unset")
    dirty = dirty_paths()
    if dirty:
        rep.warn("worktree", "%d uncommitted path(s); commit or stash first" % len(dirty))
    else:
        rep.ok("worktree", "clean")
    if version >= EMPTY_MIN:
        rep.ok("features", "--empty=drop|keep|stop (git %s)" % version_text(EMPTY_MIN))
    else:
        rep.warn("features", "git %s predates --empty=drop|keep|stop (%s); empty picks need "
                 "--allow-empty or --keep-redundant-commits"
                 % (version_text(version), version_text(EMPTY_MIN)))
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pick_guard.py",
        description="plan, gate and verify cherry-picks and reverts without guessing")
    parser.add_argument("--version", action="version", version="pick_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, config and any operation in progress")

    plan = sub.add_parser("plan", help="show what a pick or revert would apply, and the risks")
    plan.add_argument("revs", nargs="+", metavar="rev", help="commit or range, such as A..B")
    plan.add_argument("--revert", action="store_true", help="plan git revert instead of cherry-pick")
    plan.add_argument("--limit", type=int, default=20, help="commit rows to print (default: 20)")
    plan.add_argument("--depth", type=int, default=PATCH_SCAN_DEPTH,
                      help="HEAD commits to search for an applied patch (default: %d)"
                      % PATCH_SCAN_DEPTH)

    sub.add_parser("check", help="refuse to continue while conflicts or markers remain")

    verify = sub.add_parser("verify", help="prove each patch, or its inverse, is in HEAD")
    verify.add_argument("revs", nargs="+", metavar="rev", help="source commit or range")
    verify.add_argument("--revert", action="store_true", help="match the reversed patch")
    verify.add_argument("--depth", type=int, default=PATCH_SCAN_DEPTH,
                        help="HEAD commits to search (default: %d)" % PATCH_SCAN_DEPTH)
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
        # Work from the top of the worktree so index queries and pathspecs
        # cover the whole repository even when called from a subdirectory.
        os.chdir(toplevel())
        return COMMANDS[args.command](args)  # type: ignore[operator]
    except GuardError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
