#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""stash_guard.py - inspect, plan and verify a Git stash without losing entries.

The helper is read-only. It reports what a stash would capture, what an entry
contains, whether an entry is already applied or committed, and whether the
worktree matches it after an apply. It never runs `git stash push`, `apply`,
`pop`, `drop` or `clear`, and it never reaches the network.

Commands
    doctor                  environment, config, features and the stash stack
    plan [--include-untracked|--all]
                            what git stash push would capture, and what it leaves
    list [--limit N]        the stash stack, newest first
    show <stash>            one entry: base, parents, files and apply risk
    check --drop <stash>    refuse to drop an entry that is not applied or committed
    check --clear           check every entry before a clear
    verify <stash>          prove the worktree matches an applied entry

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
SHOW_UNTRACKED_MIN = (2, 32)
STAGED_MIN = (2, 35)
PATH_CHUNK = 200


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


def config_get(key: str) -> Optional[str]:
    rc, out, _ = git_text(["config", "--get", key])
    return out.strip() if rc == 0 and out.strip() else None


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def head_sha() -> Optional[str]:
    return rev_parse("HEAD")


def head_subject(sha: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--format=%s", sha])
    return clean(out.strip()) if rc == 0 else ""


def status_counts() -> Dict[str, int]:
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


def status_paths() -> Dict[str, List[str]]:
    rc, out, err = git_text(["status", "--porcelain", "--ignored"])
    if rc != 0:
        raise GuardError("cannot read status: " + (err.strip() or "exit %d" % rc))
    paths: Dict[str, List[str]] = {"staged": [], "unstaged": [], "untracked": [], "ignored": []}
    for line in out.splitlines():
        if len(line) < 4:
            continue
        x, y, path = line[0], line[1], line[3:]
        if x == "?" and y == "?":
            paths["untracked"].append(path)
        elif x == "!" and y == "!":
            paths["ignored"].append(path)
        else:
            if x != " ":
                paths["staged"].append(path)
            if y != " ":
                paths["unstaged"].append(path)
    return paths


def in_progress() -> List[str]:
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


def normalize_stash(arg: str) -> str:
    return "stash@{%s}" % arg if arg.isdigit() else arg


def stash_rows() -> List[Tuple[str, str, str]]:
    # --date changes %gd from stash@{N} to stash@{date}, so use %ci for the date.
    rc, out, err = git_text(["stash", "list",
                             "--format=%gd%x09%ci%x09%gs"])
    if rc != 0:
        raise GuardError("cannot list stashes: " + (err.strip() or "exit %d" % rc))
    rows: List[Tuple[str, str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            rows.append((parts[0], parts[1], parts[2]))
    return rows


def parents(sha: str) -> List[str]:
    rc, out, _ = git_text(["rev-list", "--parents", "-n", "1", sha])
    if rc != 0:
        return []
    return out.split()[1:]


def tree_paths(sha: str) -> List[str]:
    rc, out, err = git_text(["ls-tree", "-r", "-z", "--name-only", sha])
    if rc != 0:
        raise GuardError("cannot read the tree of %s: %s"
                         % (sha[:12], err.strip() or "exit %d" % rc))
    return [path for path in out.split("\0") if path]


def paths_equal(a: str, b: str, paths: Sequence[str]) -> bool:
    """Compare only these paths between two commits."""
    for start in range(0, len(paths), PATH_CHUNK):
        chunk = list(paths[start:start + PATH_CHUNK])
        if git(["diff", "--quiet", a, b, "--"] + chunk)[0] != 0:
            return False
    return True


def ls_tree_entries(commit: str, paths: Sequence[str]) -> Dict[str, Tuple[str, str]]:
    """path -> (mode, blob id) for the paths that exist in the commit's tree."""
    entries: Dict[str, Tuple[str, str]] = {}
    for start in range(0, len(paths), PATH_CHUNK):
        chunk = list(paths[start:start + PATH_CHUNK])
        rc, out, err = git(["ls-tree", "-r", "-z", commit, "--"] + chunk)
        if rc != 0:
            raise GuardError("cannot read %s: %s"
                             % (commit[:12], err.decode("utf-8", "replace").strip()
                                or "exit %d" % rc))
        for record in out.split(b"\0"):
            if not record:
                continue
            header, sep, raw_path = record.partition(b"\t")
            fields = header.split()
            if sep and len(fields) == 3:
                entries[os.fsdecode(raw_path)] = (fields[0].decode("ascii"),
                                                  fields[2].decode("ascii"))
    return entries


def worktree_mismatches(commit: str, paths: Sequence[str]) -> List[str]:
    """Paths whose worktree content or absence differs from the commit's tree."""
    if not paths:
        return []
    root = toplevel()
    expected = ls_tree_entries(commit, paths)
    bad: List[str] = []
    for path in paths:
        full = os.path.join(root, path)
        entry = expected.get(path)
        if entry is None:
            if os.path.lexists(full):
                bad.append(path)
            continue
        mode, oid = entry
        if mode == "120000":
            if not os.path.islink(full):
                bad.append(path)
                continue
            rc, blob, _ = git(["cat-file", "blob", oid])
            if rc != 0 or os.fsencode(os.readlink(full)) != blob:
                bad.append(path)
            continue
        if os.path.islink(full) or not os.path.isfile(full):
            bad.append(path)
            continue
        # No --path: a read-only check must not run a repository clean filter.
        rc, out, err = git(["hash-object", "--", full])
        if rc != 0 or out.decode("ascii", "replace").strip() != oid:
            bad.append(path)
    return bad


def stash_touched_paths(sha: str) -> Tuple[List[str], List[str], List[str]]:
    """(parent chain, changed tracked paths, untracked paths) for a stash commit."""
    chain = parents(sha)
    rc, out, err = git(["diff", "--name-only", "-z", chain[0], sha])
    if rc != 0:
        raise GuardError("cannot diff the stash base: %s"
                         % (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    tracked = [os.fsdecode(path) for path in out.split(b"\0") if path]
    untracked = tree_paths(chain[2]) if len(chain) >= 3 else []
    return chain, tracked, untracked


def applied_in_head(sha: str) -> bool:
    chain, tracked, untracked = stash_touched_paths(sha)
    if not paths_equal(sha, "HEAD", tracked):
        return False
    if untracked and not paths_equal(chain[2], "HEAD", untracked):
        return False
    return True


def applied_in_worktree(sha: str) -> bool:
    chain, tracked, untracked = stash_touched_paths(sha)
    if worktree_mismatches(sha, tracked):
        return False
    if untracked and worktree_mismatches(chain[2], untracked):
        return False
    return True


def stash_commit(arg: str) -> Tuple[Optional[str], Optional[str]]:
    """(resolved sha, error message) for a stash ref or stash-like commit."""
    ref = normalize_stash(arg)
    sha = rev_parse(ref)
    if not sha:
        return None, "%s does not resolve to a commit" % clean(arg)
    if len(parents(sha)) < 2:
        return None, "%s is not a stash commit (it has fewer than two parents)" % clean(arg)
    return sha, None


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
    rep.ok("git", "%d.%d.%d at %s" % (version[0], version[1], version[2], toplevel()))
    sha = head_sha()
    branch = current_branch()
    if sha:
        rep.ok("HEAD", "%s at %s (%s)" % (branch or "detached HEAD", sha[:12],
                                          head_subject(sha) or "no subject"))
    else:
        rep.warn("HEAD", "unborn branch %s: a stash needs a base commit"
                 % clean(branch or "HEAD"))
    counts = status_counts()
    rep.info("worktree", "%d staged, %d unstaged, %d untracked, %d ignored path(s)"
             % (counts["staged"], counts["unstaged"], counts["untracked"], counts["ignored"]))
    ops = in_progress()
    if ops:
        rep.warn("operation", "%s in progress; finish or abort it before stashing"
                 % ", ".join(ops))
    else:
        rep.ok("operation", "none in progress")
    rows = stash_rows()
    rep.info("stashes", "%d entr%s under refs/stash"
             % (len(rows), "y" if len(rows) == 1 else "ies"))
    for ref, date, subject in rows[:5]:
        rep.info("  " + ref, "%s  %s" % (date[:19], subject))
    if len(rows) > 5:
        rep.info("  ...", "%d more; run stash_guard.py list" % (len(rows) - 5))
    rep.info("stash.showIncludeUntracked", config_get("stash.showIncludeUntracked") or "unset")
    rep.info("stash.showPatch", config_get("stash.showPatch") or "unset")
    if version < SHOW_UNTRACKED_MIN:
        rep.warn("show --include-untracked", "needs Git 2.32+")
    if version < STAGED_MIN:
        rep.warn("push --staged", "needs Git 2.35+; use --keep-index or a pathspec")
    rep.info("next step", "stash_guard.py plan, then list and show <stash>")
    return finish(rep)


def print_paths(label: str, paths: Sequence[str], limit: int = 20) -> None:
    print("%s: %d path%s" % (label, len(paths), "" if len(paths) == 1 else "s"))
    for path in paths[:limit]:
        print("  " + clean(path))
    if len(paths) > limit:
        print("  ... %d more" % (len(paths) - limit))


def cmd_plan(args: argparse.Namespace) -> int:
    sha = head_sha()
    if not sha:
        print("error: an unborn branch has no base commit; commit first, then stash",
              file=sys.stderr)
        return 1
    counts = status_counts()
    paths = status_paths()
    print("HEAD: %s (%s)" % (sha[:12], head_subject(sha) or "no subject"))
    print_paths("staged", paths["staged"])
    print_paths("unstaged", paths["unstaged"])
    print_paths("untracked", paths["untracked"])
    if args.all:
        print_paths("ignored", paths["ignored"])
    print("")
    print("a plain push captures %d staged and %d unstaged tracked path(s)"
          % (counts["staged"], counts["unstaged"]))
    if args.include_untracked:
        print("--include-untracked also captures %d untracked path(s)" % counts["untracked"])
    if args.all:
        print("--all also captures %d untracked and %d ignored path(s)"
              % (counts["untracked"], counts["ignored"]))
    if not args.include_untracked and not args.all and counts["untracked"]:
        print("note: %d untracked path(s) would stay in the worktree; use --include-untracked"
              % counts["untracked"])
    print("--keep-index leaves the staged content in the worktree as well")
    print("--staged (Git 2.35+) captures only the index; pathspec limits the push")
    ops = in_progress()
    if ops:
        print("warning: %s in progress; stashing now may conflict with the operation"
              % ", ".join(ops))
    if not (counts["staged"] or counts["unstaged"] or counts["untracked"] or counts["ignored"]):
        print("nothing to stash: the worktree and index are clean")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    rows = stash_rows()
    if not rows:
        print("no stash entries")
        print("save work with: git stash push --include-untracked -m <message>")
        return 0
    limit = max(1, args.limit)
    print("%d stash entr%s, newest first (limit %d):"
          % (len(rows), "y" if len(rows) == 1 else "ies", limit))
    for ref, date, subject in rows[:limit]:
        print("  %s  %s  %s" % (clean(ref), clean(date[:19]), clean(subject)))
    if len(rows) > limit:
        print("  ... %d more; raise --limit to see them" % (len(rows) - limit))
    print("\nnext: stash_guard.py show 'stash@{0}', then apply and verify")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    sha, error = stash_commit(args.stash)
    if error:
        print("error: " + error, file=sys.stderr)
        return 1
    assert sha is not None
    ref = normalize_stash(args.stash)
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--date=iso",
                           "--format=%ci%n%s", sha])
    lines = out.splitlines() if rc == 0 else []
    print("%s -> %s" % (clean(ref), sha))
    for line in lines:
        print("  " + clean(line))
    chain = parents(sha)
    base = chain[0]
    print("  base: %s (%s)" % (base[:12], head_subject(base) or "no subject"))
    print("  parents: %d (base, index%s)"
          % (len(chain), ", untracked" if len(chain) >= 3 else ""))
    if git(["merge-base", "--is-ancestor", base, "HEAD"])[0] == 0:
        print("  base is an ancestor of HEAD")
    else:
        print("  base is NOT an ancestor of HEAD; apply may conflict")
    print("  already in HEAD: " + ("yes" if applied_in_head(sha) else "no"))
    print("  currently applied: " + ("yes" if applied_in_worktree(sha) else "no"))
    version = git_version()
    show_args = ["stash", "show", "--stat"]
    if len(chain) >= 3 and version >= SHOW_UNTRACKED_MIN:
        show_args.append("--include-untracked")
    rc, out, err = git_text(show_args + [ref])
    print("  files:")
    if rc == 0:
        for line in out.splitlines()[:30]:
            print("    " + clean(line))
    else:
        print("    cannot show the diff: " + clean(err.strip() or "exit %d" % rc))
    if len(chain) >= 3:
        print("  note: this entry also has an untracked-files parent")
    print("\nnext: git stash apply %s, then stash_guard.py verify %s"
          % (shlex.quote(ref), shlex.quote(ref)))
    return 0


def safe_to_drop(sha: str) -> Tuple[bool, str]:
    if applied_in_head(sha):
        return True, "already represented in HEAD"
    if applied_in_worktree(sha):
        return True, "currently applied in the worktree"
    return False, "not applied or committed"


def cmd_check(args: argparse.Namespace) -> int:
    rep = Report()
    ops = in_progress()
    if ops:
        rep.warn("operation", "%s in progress; dropping now is hard to undo" % ", ".join(ops))
    if args.clear:
        rows = stash_rows()
        if not rows:
            rep.ok("stashes", "none to clear")
            return finish(rep)
        unsafe = []
        for ref, _date, _subject in rows:
            sha = rev_parse(ref)
            if not sha:
                unsafe.append((ref, "does not resolve"))
                continue
            safe, reason = safe_to_drop(sha)
            if safe:
                rep.ok(ref, reason)
            else:
                unsafe.append((ref, reason))
        if unsafe:
            rep.fail("clear", "%d entr%s not applied or committed; apply and verify first: %s"
                     % (len(unsafe), "y is" if len(unsafe) == 1 else "ies are",
                        ", ".join(clean(ref) for ref, _reason in unsafe)))
        else:
            rep.ok("clear", "every entry is applied or committed")
        return finish(rep)

    ref = normalize_stash(args.drop)
    rows = {row[0] for row in stash_rows()}
    if ref not in rows:
        rep.fail("stash", "%s is not a current stash entry; run stash_guard.py list"
                 % clean(args.drop))
        return finish(rep)
    sha = rev_parse(ref)
    if not sha:
        rep.fail("stash", "%s does not resolve to a commit" % clean(ref))
        return finish(rep)
    safe, reason = safe_to_drop(sha)
    if safe:
        rep.ok("drop", "%s is %s; dropping loses nothing" % (clean(ref), reason))
    else:
        rep.fail("drop", "%s is %s; apply it, verify, then drop"
                 % (clean(ref), reason))
        rep.info("apply", "git stash apply %s" % shlex.quote(ref))
        rep.info("verify", "stash_guard.py verify %s" % shlex.quote(ref))
    return finish(rep)


def cmd_verify(args: argparse.Namespace) -> int:
    sha, error = stash_commit(args.stash)
    if error:
        print("error: " + error, file=sys.stderr)
        return 1
    assert sha is not None
    ref = normalize_stash(args.stash)
    rep = Report()
    chain, tracked, untracked = stash_touched_paths(sha)
    bad = worktree_mismatches(sha, tracked)
    if bad:
        rep.fail("tracked", "%d path(s) differ from the stash" % len(bad))
        for path in bad[:20]:
            rep.info("  diff", clean(path))
        if len(bad) > 20:
            rep.info("  ...", "%d more" % (len(bad) - 20))
    else:
        rep.ok("tracked", "%d path(s) match the stash" % len(tracked))
    if len(chain) >= 3:
        missing = worktree_mismatches(chain[2], untracked)
        if missing:
            rep.fail("untracked", "the worktree is missing or differs from the stash's "
                     "untracked files")
            for path in missing[:20]:
                rep.info("  diff", clean(path))
            if len(missing) > 20:
                rep.info("  ...", "%d more" % (len(missing) - 20))
        else:
            rep.ok("untracked", "%d untracked path(s) match the stash" % len(untracked))
    else:
        rep.info("untracked", "this entry has no untracked-files parent")
    rep.info("index", "staged state is not compared; apply with --index to restore it")
    if not rep.failed:
        rep.info("drop", "safe to drop with: git stash drop %s" % shlex.quote(ref))
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stash_guard.py",
        description="inspect, plan and verify a Git stash without losing entries")
    parser.add_argument("--version", action="version", version="stash_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, config, features and the stash stack")

    plan = sub.add_parser("plan", help="what git stash push would capture")
    group = plan.add_mutually_exclusive_group()
    group.add_argument("--include-untracked", action="store_true",
                       help="also report untracked files")
    group.add_argument("--all", action="store_true",
                       help="also report untracked and ignored files")

    listing = sub.add_parser("list", help="list the stash stack")
    listing.add_argument("--limit", type=int, default=20, help="rows to print (default: 20)")

    show = sub.add_parser("show", help="describe one stash entry")
    show.add_argument("stash", help="stash@{n}, a number, or a stash commit")

    check = sub.add_parser("check", help="gate a drop or clear")
    choice = check.add_mutually_exclusive_group(required=True)
    choice.add_argument("--drop", metavar="STASH", help="refuse to drop an unapplied entry")
    choice.add_argument("--clear", action="store_true", help="check every entry before a clear")

    verify = sub.add_parser("verify", help="prove the worktree matches an applied entry")
    verify.add_argument("stash", help="stash@{n}, a number, or a stash commit")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
    "list": cmd_list,
    "show": cmd_show,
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
