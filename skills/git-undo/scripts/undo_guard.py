#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""undo_guard.py - classify and protect a Git undo before anything is destroyed.

Every report here is read-only except `snapshot`, which records the current
tracked worktree and index as a stash-style commit under refs/undo/ without
touching either one. The helper never resets, restores, reverts, cleans or
switches; it reports the state, gates the dangerous cases and verifies the
result. Local Git only: no network and no forge.

Commands
    doctor                  worktree, index, operations, tags and published state
    snapshot [--name NAME]  save tracked worktree and index under refs/undo/
    snapshots               list the safety refs under refs/undo/
    check --rewrite <rev>   refuse to rewrite a commit that is published
    check --discard         refuse when tracked or untracked work would be lost
    verify [--head <rev>] [--clean] [--contains <rev>]
                            prove the state after an undo

Exit status: 0 ok, 1 check failed, 2 usage or environment error.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import shlex
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
RESTORE_MIN = (2, 23)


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


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def head_sha() -> Optional[str]:
    return rev_parse("HEAD")


def head_subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%s", sha])
    return clean(out.strip()) if rc == 0 else ""


def status_summary() -> Dict[str, int]:
    """Counts of staged, unstaged, untracked and ignored paths."""
    rc, out, err = git_text(["status", "--porcelain", "--ignored"])
    if rc != 0:
        raise GuardError("cannot read status: " + (err.strip() or "exit %d" % rc))
    counts = {"staged": 0, "unstaged": 0, "untracked": 0, "ignored": 0}
    for line in out.splitlines():
        if len(line) < 2:
            continue
        x, y = line[0], line[1]
        if x == "?" and y == "?":
            counts["untracked"] += 1
        elif x == "!" and y == "!":
            counts["ignored"] += 1
        else:
            if x != " ":
                counts["staged"] += 1
            if y != " ":
                counts["unstaged"] += 1
    return counts


def in_progress() -> List[str]:
    """Names of operations that own the worktree or index right now."""
    path = git_dir()
    ops: List[str] = []
    if os.path.exists(os.path.join(path, "MERGE_HEAD")):
        ops.append("merge")
    if os.path.exists(os.path.join(path, "CHERRY_PICK_HEAD")):
        ops.append("cherry-pick")
    if os.path.exists(os.path.join(path, "REVERT_HEAD")):
        ops.append("revert")
    if os.path.isdir(os.path.join(path, "rebase-merge")):
        ops.append("rebase")
    if os.path.isdir(os.path.join(path, "rebase-apply")):
        ops.append("am" if os.path.exists(os.path.join(path, "rebase-apply", "applying"))
                   else "rebase")
    if os.path.exists(os.path.join(path, "BISECT_LOG")):
        ops.append("bisect")
    return ops


def published_refs(sha: str) -> List[str]:
    """Remote-tracking refs and tags that already contain the commit."""
    rc, out, _ = git_text(["for-each-ref", "--contains", sha, "--format=%(refname)",
                           "refs/remotes", "refs/tags"])
    return [line for line in out.splitlines() if line.strip()] if rc == 0 else []


def snapshot_refs() -> List[Tuple[str, str, str]]:
    rc, out, err = git_text(["for-each-ref", "--format=%(refname)%09%(creatordate:iso8601)"
                             "%09%(subject)", "refs/undo"])
    if rc != 0:
        raise GuardError("cannot read refs/undo: " + (err.strip() or "exit %d" % rc))
    rows: List[Tuple[str, str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            rows.append((parts[0], parts[1], parts[2]))
    return rows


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
    rep.ok("git", "%d.%d.%d at %s" % (version[0], version[1], version[2], toplevel()))
    if version < RESTORE_MIN:
        rep.warn("git version", "git switch/restore are 2.23+; use git checkout on this git")

    sha = head_sha()
    branch = current_branch()
    if sha:
        where = branch or "detached HEAD"
        rep.ok("HEAD", "%s at %s (%s)" % (where, sha[:12], head_subject(sha) or "no subject"))
    else:
        rep.warn("HEAD", "unborn branch %s: there is no commit to undo yet"
                 % clean(branch or "HEAD"))

    counts = status_summary()
    rep.info("index", "%d staged path%s" % (counts["staged"], "" if counts["staged"] == 1 else "s"))
    rep.info("worktree", "%d unstaged path%s"
             % (counts["unstaged"], "" if counts["unstaged"] == 1 else "s"))
    rep.info("untracked", "%d path%s"
             % (counts["untracked"], "" if counts["untracked"] == 1 else "s"))
    if counts["ignored"]:
        rep.info("ignored", "%d path%s; git clean -x removes these"
                 % (counts["ignored"], "" if counts["ignored"] == 1 else "s"))

    ops = in_progress()
    if ops:
        rep.warn("operation", "%s in progress; finish or abort it before undoing history"
                 % ", ".join(ops))
    else:
        rep.ok("operation", "none in progress")

    if sha:
        published = published_refs(sha)
        if published:
            rep.warn("published", "HEAD is contained in %s; revert instead of rewriting"
                     % ", ".join(clean(ref) for ref in published[:8]))
        else:
            rep.ok("published", "HEAD is local-only: no remote-tracking ref or tag contains it")

    rc, out, _ = git_text(["stash", "list"])
    stashes = [line for line in out.splitlines() if line.strip()] if rc == 0 else []
    rep.info("stashes", "%d entr%s (git-stash owns them)" % (len(stashes), "y" if len(stashes) == 1 else "ies"))
    snapshots = snapshot_refs()
    rep.info("snapshots", "%d safety ref%s under refs/undo/" % (len(snapshots), "" if len(snapshots) == 1 else "s"))
    rep.info("next step", "undo_guard.py check --discard | --rewrite <rev>, or snapshot")
    return finish(rep)


def cmd_snapshot(args: argparse.Namespace) -> int:
    sha = head_sha()
    if not sha:
        print("error: no HEAD commit to snapshot against", file=sys.stderr)
        return 1
    rc, out, err = git_text(["stash", "create"])
    if rc != 0:
        print("error: git stash create failed: " + clean(err.strip() or "exit %d" % rc),
              file=sys.stderr)
        return 1
    saved = out.strip()
    counts = status_summary()
    if not saved:
        print("nothing to snapshot: the index and tracked worktree match HEAD")
        if counts["untracked"] or counts["ignored"]:
            print("note: %d untracked and %d ignored path(s) are not captured by a snapshot"
                  % (counts["untracked"], counts["ignored"]))
        return 0

    name = (args.name or ("undo/" + datetime.datetime.now(datetime.timezone.utc)
                          .strftime("%Y%m%d-%H%M%S"))).strip("/")
    ref = "refs/undo/" + name
    if git(["check-ref-format", ref])[0] != 0:
        print("error: %r is not a valid snapshot name" % clean(name), file=sys.stderr)
        return 2
    if git(["show-ref", "--verify", "--quiet", ref])[0] == 0:
        print("error: %s already exists; pass another --name" % clean(ref), file=sys.stderr)
        return 1
    rc, _out, err = git_text(["update-ref", ref, saved, ""])
    if rc != 0:
        print("error: cannot create %s: %s" % (clean(ref), clean(err.strip() or "exit %d" % rc)),
              file=sys.stderr)
        return 1
    quoted = shlex.quote(ref)
    print("created %s at %s" % (ref, saved))
    print("  restore changes and staged state: git stash apply --index %s" % quoted)
    print("  restore changes only:            git stash apply %s" % quoted)
    print("  delete when done:                git update-ref -d %s" % quoted)
    print("note: the snapshot never touched your worktree or index")
    if counts["untracked"] or counts["ignored"]:
        print("note: %d untracked and %d ignored path(s) are not captured; copy or commit them"
              % (counts["untracked"], counts["ignored"]))
    return 0


def cmd_snapshots(_args: argparse.Namespace) -> int:
    rows = snapshot_refs()
    if not rows:
        print("no snapshots under refs/undo/")
        print("create one before a destructive undo: undo_guard.py snapshot --name before-reset")
        return 0
    print("%d snapshot%s under refs/undo/:" % (len(rows), "" if len(rows) == 1 else "s"))
    for ref, date, subject in rows:
        print("  %s  %s  %s" % (clean(ref), clean(date[:19]), clean(subject)))
        quoted = shlex.quote(ref)
        print("    restore: git stash apply --index %s" % quoted)
        print("    delete:  git update-ref -d %s" % quoted)
    return 0


def check_rewrite(rep: Report, rev: str) -> None:
    sha = rev_parse(rev)
    if not sha:
        rep.fail("rev", "%s does not resolve to a commit" % clean(rev))
        return
    ops = in_progress()
    if ops:
        rep.fail("operation", "%s in progress; finish or abort it before rewriting" % ", ".join(ops))
    published = published_refs(sha)
    if published:
        rep.fail("published", "%s is contained in %s; use git revert instead of rewriting"
                 % (sha[:12], ", ".join(clean(ref) for ref in published[:8])))
    else:
        rep.ok("published", "%s is local-only: no remote-tracking ref or tag contains it" % sha[:12])
    counts = status_summary()
    if counts["staged"] or counts["unstaged"] or counts["untracked"]:
        rep.warn("worktree", "%d staged, %d unstaged, %d untracked path(s); commit or snapshot first"
                 % (counts["staged"], counts["unstaged"], counts["untracked"]))


def check_discard(rep: Report) -> None:
    ops = in_progress()
    if ops:
        rep.fail("operation", "%s in progress; finish or abort it before discarding" % ", ".join(ops))
    counts = status_summary()
    if counts["staged"] or counts["unstaged"] or counts["untracked"]:
        rep.fail("would lose", "%d staged, %d unstaged, %d untracked path(s); snapshot or commit first"
                 % (counts["staged"], counts["unstaged"], counts["untracked"]))
    else:
        rep.ok("tracked work", "no staged, unstaged or untracked paths to lose")
    if counts["ignored"]:
        rep.warn("ignored files", "%d path(s); git clean -x would remove them"
                 % counts["ignored"])
    rep.info("dry run", "git clean -n (or -nd) lists untracked paths before removal")


def cmd_check(args: argparse.Namespace) -> int:
    rep = Report()
    if args.rewrite is not None:
        check_rewrite(rep, args.rewrite)
    else:
        check_discard(rep)
    return finish(rep)


def cmd_verify(args: argparse.Namespace) -> int:
    if args.head is None and not args.clean and args.contains is None:
        raise GuardError("pass at least one of --head, --clean or --contains")
    rep = Report()
    if args.head is not None:
        expected = rev_parse(args.head)
        actual = head_sha()
        if not expected:
            rep.fail("head", "%s does not resolve to a commit" % clean(args.head))
        elif actual == expected:
            rep.ok("head", "HEAD is at %s" % expected[:12])
        else:
            rep.fail("head", "HEAD is at %s, not %s"
                     % (actual[:12] if actual else "nothing", expected[:12]))
    if args.clean:
        counts = status_summary()
        if counts["staged"] or counts["unstaged"]:
            rep.fail("clean", "%d staged and %d unstaged path(s) remain"
                     % (counts["staged"], counts["unstaged"]))
        else:
            rep.ok("clean", "the index and tracked worktree match HEAD")
        if counts["untracked"]:
            rep.info("untracked", "%d path(s) remain; clean does not judge them"
                     % counts["untracked"])
    if args.contains is not None:
        sha = rev_parse(args.contains)
        if not sha:
            rep.fail("contains", "%s does not resolve to a commit" % clean(args.contains))
        elif git(["merge-base", "--is-ancestor", sha, "HEAD"])[0] == 0:
            rep.ok("contains", "HEAD still reaches %s" % sha[:12])
        else:
            rep.fail("contains", "HEAD no longer reaches %s" % sha[:12])
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="undo_guard.py",
        description="classify and protect a Git undo before anything is destroyed")
    parser.add_argument("--version", action="version", version="undo_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="report worktree, index, operations, tags and published state")

    snap = sub.add_parser("snapshot", help="save tracked worktree and index under refs/undo/")
    snap.add_argument("--name", help="name under refs/undo/ (default: undo/<UTC timestamp>)")

    sub.add_parser("snapshots", help="list the safety refs under refs/undo/")

    check = sub.add_parser("check", help="gate a destructive undo")
    group = check.add_mutually_exclusive_group(required=True)
    group.add_argument("--rewrite", metavar="REV", help="refuse to rewrite a published commit")
    group.add_argument("--discard", action="store_true",
                       help="refuse when tracked or untracked work would be lost")

    verify = sub.add_parser("verify", help="prove the state after an undo")
    verify.add_argument("--head", metavar="REV", help="HEAD must equal this commit")
    verify.add_argument("--clean", action="store_true",
                        help="index and tracked worktree must be clean")
    verify.add_argument("--contains", metavar="REV",
                        help="HEAD must still reach this commit")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "snapshot": cmd_snapshot,
    "snapshots": cmd_snapshots,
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
        toplevel()
        return COMMANDS[args.command](args)  # type: ignore[operator]
    except GuardError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; nothing was written", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
