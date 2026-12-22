#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""worktree_guard.py - create, inspect and remove linked worktrees safely.

A linked worktree shares one object database and one set of refs with the main
working tree, but has its own HEAD, index and working files. That makes it cheap
to work in parallel and easy to lose work in: a detached worktree can hold the
only reference to a commit, a second checkout of the same branch can diverge,
and pruning a moved worktree deletes the metadata that repair needs. This helper
plans an add, inspects the registry, gates removal and previews prune before
touching anything. It uses only local Git and never reaches the network.

Commands
    doctor                  environment, config and registered worktrees
    plan <path> [rev]       what git worktree add would create and its risks
    verify                  registry consistency, locks, detached and duplicate branches
    remove <path>           remove a linked worktree after safety gates
    prune [--apply]         preview stale admin entries, or remove them with --apply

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
FEATURES = (
    ((2, 29), "worktree repair and add -d (Git 2.29+)"),
    ((2, 30), "worktree list shows lock state (Git 2.30+)"),
    ((2, 42), "worktree add --orphan (Git 2.42+)"),
    ((2, 48), "worktree relative paths (Git 2.48+)"),
)


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], cwd: Optional[str] = None) -> Tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(["git", "--no-pager"] + list(args),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    except OSError as e:
        raise GuardError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str], cwd: Optional[str] = None) -> Tuple[int, str, str]:
    rc, out, err = git(args, cwd=cwd)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text)


def repo_info() -> Tuple[Optional[str], str]:
    """(worktree top or None for a bare repo, absolute common git dir)."""
    rc, out, err = git_text(["rev-parse", "--git-common-dir"])
    if rc != 0:
        raise GuardError("not inside a git repository: " + (err.strip() or "exit %d" % rc))
    common = os.path.abspath(out.strip())
    rc, inside, _ = git_text(["rev-parse", "--is-inside-work-tree"])
    if rc == 0 and inside.strip() == "true":
        rc, out, err = git_text(["rev-parse", "--show-toplevel"])
        if rc != 0:
            raise GuardError("cannot read the worktree top: " + (err.strip() or "exit %d" % rc))
        return out.strip(), common
    return None, common


def toplevel() -> str:
    top, _common = repo_info()
    if top is None:
        raise GuardError("not inside a working tree (bare repository)")
    return top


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


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def short(sha: str) -> str:
    return sha[:12] if sha else "?"


def is_zero(sha: Optional[str]) -> bool:
    return bool(sha) and set(sha) <= {"0"}


def subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%s", sha])
    return out.strip() if rc == 0 and out.strip() else "?"


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", "--end-of-options",
                           rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def resolve_commitish(rev: str) -> str:
    if rev == "-":
        rev = "@{-1}"
    sha = rev_parse(rev)
    if not sha:
        raise GuardError("cannot resolve %r to a commit" % rev)
    return sha


def valid_branch_name(name: str) -> bool:
    if not name or name.startswith("-") or CONTROL_RE.search(name):
        return False
    rc, _out, _err = git(["check-ref-format", "--branch", name])
    return rc == 0


def branch_exists(name: str) -> bool:
    rc, _out, _err = git(["show-ref", "--verify", "--quiet", "refs/heads/" + name])
    return rc == 0


def local_branch_name(spec: str) -> Optional[str]:
    name = spec[len("refs/heads/"):] if spec.startswith("refs/heads/") else spec
    if valid_branch_name(name) and branch_exists(name):
        return name
    return None


def refs_containing(sha: str) -> List[str]:
    if not OID_RE.match(sha):
        return []
    rc, out, err = git_text(["for-each-ref", "--contains", sha, "--format=%(refname)"])
    if rc != 0:
        raise GuardError("cannot list refs containing %s: %s"
                         % (short(sha), err.strip() or "exit %d" % rc))
    return [line.strip() for line in out.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# registered worktrees
# ---------------------------------------------------------------------------


class Worktree:
    def __init__(self, path: str) -> None:
        self.path = path
        self.head: Optional[str] = None
        self.branch: Optional[str] = None
        self.detached = False
        self.bare = False
        self.locked = False
        self.locked_reason = ""
        self.prunable = False
        self.prunable_reason = ""
        self.is_main = False

    @property
    def branch_name(self) -> str:
        if self.branch and self.branch.startswith("refs/heads/"):
            return self.branch[len("refs/heads/"):]
        return self.branch or ""


def parse_worktree_list(raw: bytes) -> List[Worktree]:
    records: List[Worktree] = []
    current: Optional[Worktree] = None
    for token in raw.split(b"\0"):
        if not token:
            if current is not None:
                records.append(current)
                current = None
            continue
        line = token.decode("utf-8", "replace")
        key, _sep, value = line.partition(" ")
        if key == "worktree":
            if current is not None:
                records.append(current)
            current = Worktree(value)
            continue
        if current is None:
            continue
        if key == "HEAD":
            current.head = value
        elif key == "branch":
            current.branch = value
        elif key == "detached":
            current.detached = True
        elif key == "bare":
            current.bare = True
        elif key == "locked":
            current.locked = True
            current.locked_reason = value
        elif key == "prunable":
            current.prunable = True
            current.prunable_reason = value
    if current is not None:
        records.append(current)
    for index, wt in enumerate(records):
        wt.is_main = index == 0
    return records


def list_worktrees(cwd: Optional[str] = None) -> List[Worktree]:
    rc, out, err = git(["worktree", "list", "--porcelain", "-z"], cwd=cwd)
    if rc != 0:
        raise GuardError("cannot list worktrees: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    records = parse_worktree_list(out)
    if not records:
        raise GuardError("git worktree list returned no worktrees")
    return records


def path_key(path: str) -> str:
    if os.path.lexists(path):
        try:
            resolved = os.path.realpath(path)
        except OSError:
            resolved = os.path.abspath(path)
    else:
        resolved = os.path.abspath(path)
    return os.path.normcase(os.path.normpath(resolved))


def absolute_path(path: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.join(os.getcwd(), path)))


def find_worktree(records: Sequence[Worktree], path: str) -> Optional[Worktree]:
    key = path_key(path)
    for wt in records:
        if path_key(wt.path) == key:
            return wt
    return None


def worktree_git_dir(path: str) -> str:
    rc, out, err = git_text(["-C", path, "rev-parse", "--absolute-git-dir"])
    if rc != 0:
        raise GuardError("cannot locate the git directory of %s: %s"
                         % (path, err.strip() or "exit %d" % rc))
    return out.strip()


def operations_in_progress(path: str) -> List[str]:
    gd = worktree_git_dir(path)
    checks = (
        ("rebase-merge", "rebase"),
        ("rebase-apply", "rebase or am"),
        ("MERGE_HEAD", "merge"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
        ("BISECT_LOG", "bisect"),
    )
    return [label for name, label in checks
            if os.path.lexists(os.path.join(gd, name))]


def status_paths(path: str) -> List[str]:
    rc, out, err = git(["--no-optional-locks", "-C", path, "status", "--porcelain=v1", "-z",
                        "--untracked-files=normal"])
    if rc != 0:
        raise GuardError("cannot read status of %s: %s"
                         % (path, err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    found: List[str] = []
    skip_next = False
    for token in out.split(b"\0"):
        if not token:
            continue
        if skip_next:
            skip_next = False
            continue
        text = token.decode("utf-8", "replace")
        code = text[:2]
        found.append(text[3:] if len(text) > 3 else text)
        if "R" in code or "C" in code:
            skip_next = True
    return found


def branch_usage(records: Sequence[Worktree]) -> Dict[str, List[str]]:
    usage: Dict[str, List[str]] = {}
    for wt in records:
        if wt.branch:
            usage.setdefault(wt.branch, []).append(wt.path)
    return usage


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
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    version = git_version()
    top, common = repo_info()
    rep.ok("git", "%s at %s" % (version_text(version), top or common))
    records = list_worktrees()
    linked = [wt for wt in records if not wt.is_main]
    locked = [wt for wt in records if wt.locked]
    prunable = [wt for wt in records if wt.prunable]

    if top is not None:
        current = find_worktree(records, top)
        kind = "bare repository" if current and current.bare else (
            "main worktree" if current and current.is_main else "linked worktree")
        branch = current_branch()
        if branch:
            rep.info("current", "%s (%s) on %s" % (top, kind, branch))
        else:
            rep.warn("branch", "detached HEAD in %s (%s)" % (top, kind))
        try:
            dirty = status_paths(top)
        except GuardError as e:
            rep.fail("worktree", str(e))
        else:
            if dirty:
                rep.warn("worktree", "%d uncommitted path(s) in the current worktree" % len(dirty))
            else:
                rep.ok("worktree", "clean")
    else:
        rep.info("repository", "bare repository at %s; linked worktrees are allowed" % common)

    rep.info("worktrees", "%d registered: main + %d linked, %d locked, %d prunable"
             % (len(records), len(linked), len(locked), len(prunable)))
    if prunable:
        rep.warn("prunable", "%d stale admin entr%s; preview with prune, or repair a moved tree"
                 % (len(prunable), "y" if len(prunable) == 1 else "ies"))
        for wt in prunable[:5]:
            rep.info("stale", "%s (%s)" % (wt.path, wt.prunable_reason or "prunable"))
    else:
        rep.ok("prune", "no stale worktree entries")

    rep.info("worktree.guessRemote", config_get("worktree.guessRemote")
             or "unset (git default: off)")
    rep.info("worktree.useRelativePaths", config_get("worktree.useRelativePaths")
             or "unset (git default: off, absolute paths)")
    rep.info("extensions.worktreeConfig", config_get("extensions.worktreeConfig")
             or "unset (shared config)")
    rep.info("gc.worktreePruneExpire", config_get("gc.worktreePruneExpire")
             or "unset (git gc uses 3.months.ago)")

    for minimum, description in FEATURES:
        if tuple(version[:2]) >= minimum:
            rep.ok("features", description)
        else:
            rep.warn("features", "git %s predates %s" % (version_text(version), description))
    return finish(rep)


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def describe_target(rep: Report, target: str, records: Sequence[Worktree],
                    common: str) -> bool:
    """Report path risks. Returns True when git worktree add is expected to refuse."""
    blocked = False
    registered = find_worktree(records, target)
    if registered is not None:
        detail = "already registered as a worktree"
        if registered.prunable:
            detail += " (prunable: %s)" % (registered.prunable_reason or "missing")
        rep.warn("path", "%s is %s; choose another path or remove/prune the old entry"
                 % (target, detail))
        blocked = True

    if os.path.islink(target):
        real = os.path.realpath(target)
        rep.warn("path", "%s is a symlink to %s; Git registers the resolved path"
                 % (target, real))
        blocked = True

    if os.path.lexists(target):
        if os.path.isdir(target):
            try:
                empty = next(os.scandir(target), None) is None
            except OSError as e:
                rep.warn("path", "cannot read %s: %s" % (target, e))
                empty = False
            if empty:
                rep.info("path", "%s is an existing empty directory; Git accepts it" % target)
            else:
                rep.warn("path", "%s exists and is not empty; git worktree add refuses it"
                         % target)
                blocked = True
        elif not os.path.islink(target):
            rep.warn("path", "%s exists and is not a directory; git worktree add refuses it"
                     % target)
            blocked = True

    real_common = os.path.realpath(common)
    real_target = os.path.realpath(target) if os.path.lexists(target) else target
    if real_target == real_common or real_target.startswith(real_common + os.sep):
        rep.warn("path", "inside the git directory (%s); Git allows it but backups, tools and "
                 "cleanup may ignore it; choose a sibling path" % real_common)
        blocked = True
    else:
        rep.info("path", target + (" (does not exist; Git creates parent directories)"
                                   if not os.path.lexists(target) else ""))
    return blocked


def cmd_plan(args: argparse.Namespace) -> int:
    if args.branch is not None and args.reset_branch is not None:
        raise GuardError("options -b and -B cannot be used together")
    if (args.branch is not None or args.reset_branch is not None) and args.detach:
        raise GuardError("options -b/-B and --detach cannot be used together")
    if args.orphan and args.detach:
        raise GuardError("options --orphan and --detach cannot be used together")
    if args.orphan and args.reset_branch is not None:
        raise GuardError("options --orphan and -B cannot be used together")
    if args.orphan and args.commitish is not None:
        raise GuardError("options --orphan and a commit-ish cannot be used together")
    if args.branch is not None and not valid_branch_name(args.branch):
        raise GuardError("-b name is not a valid branch name: %r" % args.branch)
    if args.reset_branch is not None and not valid_branch_name(args.reset_branch):
        raise GuardError("-B name is not a valid branch name: %r" % args.reset_branch)
    if not args.path or not args.path.strip():
        raise GuardError("the worktree path is empty")
    if args.path.startswith("-"):
        raise GuardError("the worktree path cannot start with '-'")
    if args.commitish is not None and args.commitish.startswith("--"):
        raise GuardError("the commit-ish cannot start with '--'")

    target = absolute_path(args.path)
    _top, common = repo_info()
    records = list_worktrees()
    usage = branch_usage(records)
    rep = Report()
    rep.info("repository", "main worktree and %d linked worktree(s) registered"
             % (len(records) - 1))
    blocked = describe_target(rep, target, records, common)

    def check_not_elsewhere(name: str) -> None:
        nonlocal blocked
        ref = "refs/heads/" + name
        paths = usage.get(ref, [])
        if paths:
            rep.warn("branch in use", "%s is already checked out at %s; git worktree add "
                     "refuses a second checkout unless --force is given, and a forced second "
                     "checkout lets two trees move the same branch. Use --detach for a "
                     "read-only copy or choose a new branch" % (name, ", ".join(paths)))
            blocked = True

    resolved: Optional[str] = None
    if args.commitish is not None:
        resolved = resolve_commitish(args.commitish)

    if args.detach:
        sha = resolved or resolve_commitish("HEAD")
        rep.info("detach", "HEAD will be detached at %s %s"
                 % (short(sha), subject(sha)))
        rep.warn("detached HEAD", "commits made in a detached worktree belong to no branch; "
                 "create a branch before removing it")
    elif args.orphan:
        name = args.branch or os.path.basename(target)
        if not valid_branch_name(name):
            rep.warn("orphan", "derived branch name %r is not valid; pass -b <name>" % name)
            blocked = True
        else:
            if branch_exists(name):
                rep.warn("orphan", "branch %s already exists; --orphan expects a new unborn "
                         "branch" % name)
                blocked = True
            rep.info("orphan", "new worktree starts on unborn branch %s with no files "
                     "(--orphan needs Git 2.42+)" % name)
    elif args.branch is not None:
        name = args.branch
        check_not_elsewhere(name)
        if branch_exists(name):
            rep.warn("branch exists", "%s already exists; -b refuses to recreate it; choose a "
                     "new name or check out the existing branch without -b" % name)
            blocked = True
        else:
            base = short(resolved) if resolved else "HEAD"
            rep.info("branch", "creates new branch %s from %s" % (name, base))
    elif args.reset_branch is not None:
        name = args.reset_branch
        base = short(resolved) if resolved else "HEAD"
        if branch_exists(name):
            rep.warn("reset branch", "%s already exists; -B resets it to %s and moves its "
                     "tip, so commits only on it become unreachable from the branch (the "
                     "reflog keeps them until gc)" % (name, base))
            check_not_elsewhere(name)
        else:
            rep.info("branch", "creates new branch %s from %s" % (name, base))
    elif args.commitish is not None:
        assert resolved is not None
        local = local_branch_name(args.commitish)
        if local:
            check_not_elsewhere(local)
            rep.info("branch", "checks out existing branch %s at %s %s"
                     % (local, short(resolved), subject(resolved)))
        else:
            rep.warn("detached HEAD", "%s resolves to %s %s, not a local branch; the new "
                     "worktree will be detached and commits made there belong to no branch"
                     % (args.commitish, short(resolved), subject(resolved)))
    else:
        name = os.path.basename(target)
        if not valid_branch_name(name):
            rep.warn("branch", "derived branch name %r is not valid; pass -b <name>" % name)
            blocked = True
        elif branch_exists(name):
            check_not_elsewhere(name)
            rep.info("branch", "checks out existing branch %s (not checked out elsewhere)"
                     % name)
        else:
            if (config_get("worktree.guessRemote") or "").lower() in ("true", "yes", "on", "1"):
                rep.warn("guessRemote", "worktree.guessRemote is enabled; Git may base branch "
                         "%s on a matching remote-tracking branch instead of HEAD" % name)
            rep.info("branch", "creates new branch %s from HEAD (the path basename)" % name)

    if args.no_checkout:
        rep.info("checkout", "skipped (--no-checkout); configure sparse-checkout or run "
                 "git checkout in the new worktree")

    parts = ["git", "worktree", "add"]
    if args.branch is not None:
        parts += ["-b", args.branch]
    elif args.reset_branch is not None:
        parts += ["-B", args.reset_branch]
    if args.detach:
        parts.append("--detach")
    if args.orphan:
        parts.append("--orphan")
    if args.no_checkout:
        parts.append("--no-checkout")
    parts.append(args.path)
    if args.commitish is not None:
        parts.append(args.commitish)
    command = " ".join(shlex.quote(part) for part in parts)
    if blocked:
        rep.info("blocked", "resolve the warnings above before running: " + command)
    else:
        rep.info("next", command)
    return finish(rep)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def cmd_verify(_args: argparse.Namespace) -> int:
    rep = Report()
    records = list_worktrees()
    usage = branch_usage(records)
    linked = sum(1 for wt in records if not wt.is_main)
    for wt in records:
        kind = "main" if wt.is_main else "linked"
        if wt.bare:
            kind += ", bare"
        if wt.prunable:
            rep.fail("worktree", "%s [%s] is prunable: %s"
                     % (wt.path, kind, wt.prunable_reason or "missing"))
            rep.info("hint", "run git worktree repair from the moved tree, or prune --apply "
                     "to drop stale metadata")
            continue
        if not os.path.isdir(wt.path):
            rep.fail("missing", "%s [%s] directory does not exist" % (wt.path, kind))
            continue
        if os.path.islink(wt.path):
            rep.warn("symlink", "%s [%s] is a symlink; Git records the resolved path"
                     % (wt.path, kind))
        if wt.locked:
            rep.info("locked", "%s%s" % (wt.path, " (%s)" % wt.locked_reason
                                         if wt.locked_reason else ""))
        if wt.bare:
            rep.ok("worktree", "%s [main, bare]" % wt.path)
            continue
        if wt.detached:
            head = wt.head or ""
            try:
                refs = refs_containing(head)
            except GuardError as e:
                rep.fail("detached", "%s: %s" % (wt.path, e))
                refs = []
            if refs:
                rep.ok("detached", "%s at %s (reachable from %s)"
                       % (wt.path, short(head), ", ".join(refs[:3])))
            else:
                rep.warn("detached", "%s at %s (%s) is not reachable from any branch or tag; "
                         "save it on a branch before removing" % (wt.path, short(head),
                                                                 subject(head)))
        elif wt.branch:
            rep.ok("worktree", "%s [%s] on %s at %s"
                   % (wt.path, kind, wt.branch_name, short(wt.head or "")))
        else:
            rep.info("worktree", "%s [%s]" % (wt.path, kind))
        if not wt.is_main:
            try:
                ops = operations_in_progress(wt.path)
            except GuardError as e:
                rep.fail("git dir", "%s: %s" % (wt.path, e))
                continue
            if ops:
                rep.warn("operation", "%s has %s in progress" % (wt.path, ", ".join(ops)))
    for ref, paths in sorted(usage.items()):
        if len(paths) > 1:
            name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
            rep.warn("shared branch", "%s is checked out in %d worktrees: %s; commits can "
                     "diverge between them" % (name, len(paths), ", ".join(paths)))
    if not rep.failed:
        rep.ok("registry", "%d worktree(s) consistent (%d linked)"
               % (len(records), linked))
    return finish(rep)


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------


def cmd_remove(args: argparse.Namespace) -> int:
    rep = Report()
    if not args.path or not args.path.strip():
        raise GuardError("the worktree path is empty")
    if args.path.startswith("-"):
        raise GuardError("the worktree path cannot start with '-'")
    _top, common = repo_info()
    records = list_worktrees()
    target = absolute_path(args.path)
    if os.path.islink(target):
        rep.fail("symlink", "%s is a symlink; pass the registered worktree path itself" % target)
        return finish(rep)
    wt = find_worktree(records, target)
    if wt is None:
        rep.fail("worktree", "%s is not a registered worktree; refusing to remove it" % target)
        if records:
            rep.info("registered", ", ".join(item.path for item in records))
        return finish(rep)
    if wt.is_main:
        rep.fail("main worktree", "%s is the main worktree (or bare repository); "
                 "git worktree remove refuses it" % wt.path)
        return finish(rep)
    rep.ok("worktree", "%s (linked)" % wt.path)
    if wt.locked:
        reason = " (%s)" % wt.locked_reason if wt.locked_reason else ""
        rep.fail("locked", "%s is locked%s; unlock it first with git worktree unlock %s"
                 % (wt.path, reason, shlex.quote(wt.path)))
        return finish(rep)
    if wt.prunable:
        rep.fail("missing", "%s is prunable (%s); run prune --apply to drop stale metadata, "
                 "or repair if the tree was moved"
                 % (wt.path, wt.prunable_reason or "prunable"))
        return finish(rep)
    if not os.path.isdir(wt.path):
        rep.fail("missing", "%s does not exist; run prune --apply to drop stale metadata, "
                 "or repair if the tree was moved" % wt.path)
        return finish(rep)
    try:
        ops = operations_in_progress(wt.path)
    except GuardError as e:
        rep.fail("git dir", str(e))
        return finish(rep)
    if ops:
        rep.fail("operation", "%s in progress in %s; finish or abort it before removing the "
                 "worktree (--force does not bypass this)" % (", ".join(ops), wt.path))
        return finish(rep)
    try:
        dirty = status_paths(wt.path)
    except GuardError as e:
        rep.fail("dirty", str(e))
        return finish(rep)
    if dirty:
        shown = ", ".join(dirty[:5]) + (" ..." if len(dirty) > 5 else "")
        if not args.force:
            rep.fail("dirty", "%d uncommitted path(s) in %s: %s; commit, move or pass --force "
                     "to discard them" % (len(dirty), wt.path, shown))
            return finish(rep)
        rep.warn("dirty", "%d uncommitted path(s) will be discarded by --force: %s"
                 % (len(dirty), shown))
    else:
        rep.ok("clean", "no modified or untracked files")

    if wt.detached:
        head = wt.head or ""
        try:
            refs = refs_containing(head)
        except GuardError as e:
            rep.fail("detached", str(e))
            return finish(rep)
        if refs:
            rep.ok("detached", "HEAD %s is still reachable from %s"
                   % (short(head), ", ".join(refs[:3])))
        else:
            subj = subject(head)
            if not args.allow_detached:
                rep.fail("detached", "HEAD %s (%s) is not contained in any branch or tag; "
                         "create a branch first (git branch save-%s %s) or pass "
                         "--allow-detached"
                         % (short(head), subj, short(head).replace("?", "worktree"), short(head)))
                return finish(rep)
            rep.warn("detached", "HEAD %s (%s) will become unreachable; git fsck "
                     "can still find it until gc" % (short(head), subj))
    elif wt.branch:
        rep.ok("branch", "%s stays after the worktree is removed" % wt.branch_name)

    command = ["worktree", "remove"]
    if args.force:
        command.append("--force")
    command += ["--", wt.path]
    rc, out, err = git_text(command)
    text = (out + err).strip()
    if rc != 0:
        rep.fail("git worktree remove", "failed")
        for line in text.splitlines()[-10:]:
            rep.info("git", line)
        return finish(rep)
    for line in text.splitlines()[-6:]:
        rep.info("git", line)
    # The caller may have been inside the removed tree, so list from the common
    # git directory, which always exists and does not depend on the old cwd.
    remaining = list_worktrees(cwd=common)
    if find_worktree(remaining, wt.path) is not None:
        rep.fail("removed", "%s is still listed after git worktree remove" % wt.path)
    else:
        rep.ok("removed", wt.path)
    return finish(rep)


# ---------------------------------------------------------------------------
# prune
# ---------------------------------------------------------------------------


def cmd_prune(args: argparse.Namespace) -> int:
    rep = Report()
    expire = args.expire
    if expire is not None:
        if not expire.strip() or CONTROL_RE.search(expire) or "\n" in expire:
            raise GuardError("--expire needs a time such as now or 3.months.ago")
    records = list_worktrees()
    locked = [wt for wt in records if wt.locked]
    if locked:
        rep.info("locked", "%d locked worktree(s) are never pruned: %s"
                 % (len(locked), ", ".join(wt.path for wt in locked[:5])))
    command = ["worktree", "prune"]
    if not args.apply:
        command += ["--dry-run"]
    command.append("--verbose")
    if expire is not None:
        command.append("--expire=" + expire)
    rc, out, err = git_text(command)
    text = (out + err).strip()
    if rc != 0:
        rep.fail("git worktree prune", "failed")
        for line in text.splitlines()[-10:]:
            rep.info("git", line)
        return finish(rep)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if args.apply:
        if not lines:
            rep.ok("prune", "no stale worktree metadata to remove")
        else:
            rep.ok("prune", "removed %d stale worktree entr%s"
                   % (len(lines), "y" if len(lines) == 1 else "ies"))
            for line in lines:
                rep.info("pruned", line)
        remaining = [wt for wt in list_worktrees() if wt.prunable]
        if remaining:
            rep.info("remaining", "%d prunable entr%s remain%s with this --expire value: %s"
                     % (len(remaining), "y" if len(remaining) == 1 else "ies",
                        "s" if len(remaining) == 1 else "", ", ".join(wt.path for wt in remaining[:5])))
        else:
            rep.ok("remaining", "no prunable worktree metadata left")
    else:
        if not lines:
            rep.ok("prune", "nothing to prune (dry run; nothing changed)")
        else:
            rep.warn("prune", "%d stale admin entr%s would be removed (dry run; nothing changed)"
                     % (len(lines), "y" if len(lines) == 1 else "ies"))
            for line in lines:
                rep.info("would prune", line)
            rep.warn("moved?", "if a working tree was moved instead of deleted, run "
                     "git worktree repair inside its new path before pruning")
            next_cmd = ("python3 %s prune --apply"
                        % shlex.quote(os.path.abspath(__file__)))
            if expire is not None:
                next_cmd += " --expire " + shlex.quote(expire)
            rep.info("next", next_cmd)
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worktree_guard.py",
        description="plan, inspect and remove linked worktrees without losing work")
    parser.add_argument("--version", action="version", version="worktree_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, config and registered worktrees")

    plan = sub.add_parser("plan", help="show what git worktree add would create, and its risks")
    plan.add_argument("path", help="where the linked worktree would be created")
    plan.add_argument("commitish", nargs="?",
                      help="branch, tag or commit to check out (default: HEAD)")
    plan.add_argument("-b", "--branch", help="create a new branch with this name")
    plan.add_argument("-B", "--reset-branch", dest="reset_branch",
                      help="reset this existing branch and check it out (dangerous)")
    plan.add_argument("--detach", action="store_true", help="detach HEAD in the new worktree")
    plan.add_argument("--orphan", action="store_true",
                      help="start on an unborn branch (Git 2.42+)")
    plan.add_argument("--no-checkout", action="store_true",
                      help="create the worktree without checking out files")

    sub.add_parser("verify", help="check registry consistency, locks and detached worktrees")

    remove = sub.add_parser("remove", help="remove a linked worktree after safety gates")
    remove.add_argument("path", help="path of the linked worktree to remove")
    remove.add_argument("-f", "--force", action="store_true",
                        help="allow removing a dirty worktree; discards uncommitted and "
                             "untracked files (locked worktrees still refuse)")
    remove.add_argument("--allow-detached", action="store_true",
                        help="allow removing a detached worktree whose commit is on no ref")

    prune = sub.add_parser("prune", help="preview stale worktree metadata; --apply removes it")
    prune.add_argument("--apply", action="store_true",
                       help="actually prune stale admin entries (default: dry run)")
    prune.add_argument("--expire", metavar="TIME",
                       help="only prune entries older than TIME, e.g. now or 3.months.ago")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
    "verify": cmd_verify,
    "remove": cmd_remove,
    "prune": cmd_prune,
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
