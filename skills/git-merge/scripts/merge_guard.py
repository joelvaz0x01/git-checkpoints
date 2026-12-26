#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""merge_guard.py - make a Git merge deliberate, inspected and verified.

The helper reads repository state and prints a plain report. Only `continue`
and `abort` change anything, and both refuse to run unless the repository is in
a real merge. There is no network access and no forge dependency: everything
here is core Git.

Commands
    doctor                  environment and configuration summary
    preflight <ref>         state, divergence and predicted conflicts (read-only)
    conflicts               unmerged paths and how each side changed them
    check                   refuse to continue while markers or conflicts remain
    continue                commit a resolved merge with its prepared message
    abort                   abandon an in-progress merge
    verify <ref>            prove that <ref> is now integrated and marker-free

Exit status: 0 ok, 1 check failed, 2 usage or environment error.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
MARKER_PATTERNS = ("^<<<<<<< ", "^>>>>>>> ", r"^\|\|\|\|\|\|\| ")
# Terminal control characters can arrive in a ref name, a path or git's own
# error output; a report is read in a terminal, so they never pass through.
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
CONFLICT_RE = re.compile(r"^CONFLICT \(([^)]+)\)")
MERGE_TREE_MIN = (2, 38)
ZDIF3_MIN = (2, 35)

# Checked in this order: a stopped rebase also leaves MERGE_HEAD behind.
IN_PROGRESS = (
    ("rebase", "rebase-merge"),
    ("rebase", "rebase-apply"),
    ("cherry-pick", "CHERRY_PICK_HEAD"),
    ("revert", "REVERT_HEAD"),
    ("merge", "MERGE_HEAD"),
    ("bisect", "BISECT_LOG"),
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


def run(args: Sequence[str]) -> str:
    rc, out, err = git_text(args)
    if rc != 0:
        raise GuardError("git %s failed: %s" % (" ".join(args), err.strip() or "exit %d" % rc))
    return out


def toplevel() -> str:
    rc, out, _ = git_text(["rev-parse", "--show-toplevel"])
    if rc != 0:
        raise GuardError("not inside a git repository")
    return out.strip()


def git_dir() -> str:
    return os.path.abspath(run(["rev-parse", "--git-dir"]).strip())


def in_progress(gitdir: Optional[str] = None) -> str:
    root = gitdir or git_dir()
    for name, marker in IN_PROGRESS:
        if os.path.exists(os.path.join(root, marker)):
            return name
    return ""


def config_get(key: str) -> str:
    rc, out, _ = git_text(["config", "get", key])
    return out.strip() if rc == 0 else ""


def git_version() -> Tuple[int, ...]:
    rc, out, _ = git_text(["--version"])
    if rc != 0:
        raise GuardError("cannot determine the git version")
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    return tuple(int(x) for x in m.groups(default="0")) if m else (0, 0, 0)


def short(rev: str) -> str:
    return run(["rev-parse", "--short", rev]).strip()


def clean(text: str) -> str:
    """Make third-party text safe to print: no terminal escape sequences."""
    return CONTROL_RE.sub("?", str(text))


def resolve(ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise GuardError("invalid revision: %s" % clean(ref))
    rc, out, _ = git_text(["rev-parse", "--verify", ref + "^{commit}"])
    if rc != 0:
        raise GuardError("unknown revision: %s" % ref)
    return out.strip()


def subject(rev: str) -> str:
    rc, out, _ = git_text(["log", "-1", "--format=%s", rev])
    return out.strip() if rc == 0 else ""


# ---------------------------------------------------------------------------
# parsers (pure: no git calls, unit-tested directly)
# ---------------------------------------------------------------------------


def parse_merge_tree(raw: bytes) -> Tuple[str, List[str], List[Tuple[List[str], str, str]]]:
    """Parse `git merge-tree --write-tree --name-only --messages -z`.

    Returns (tree oid, conflicted paths, [(paths, conflict type, message)]).
    A clean merge is just the tree oid followed by a NUL.
    """
    parts = raw.split(b"\0")
    tree = parts[0].decode("utf-8", "replace").strip()
    paths: List[str] = []
    i = 1
    while i < len(parts) and parts[i]:
        paths.append(parts[i].decode("utf-8", "replace"))
        i += 1
    i += 1  # the empty token that separates the two sections
    messages: List[Tuple[List[str], str, str]] = []
    while i < len(parts) and parts[i]:
        try:
            count = int(parts[i])
        except ValueError:
            break
        if count < 0 or i + count + 2 >= len(parts):
            break  # truncated or nonsensical: report what arrived, never crash
        i += 1
        these = [parts[i + k].decode("utf-8", "replace") for k in range(count)]
        i += count
        kind = parts[i].decode("utf-8", "replace") if i < len(parts) else ""
        i += 1
        text = parts[i].decode("utf-8", "replace").strip() if i < len(parts) else ""
        i += 1
        messages.append((these, kind, text))
    return tree, paths, messages


def conflict_kinds(messages: List[Tuple[List[str], str, str]]) -> Dict[str, str]:
    """Map each conflicted path to its short conflict type, e.g. "content"."""
    kinds: Dict[str, str] = {}
    for paths, kind, _text in messages:
        m = CONFLICT_RE.match(kind)
        if not m:
            continue
        for path in paths:
            kinds.setdefault(path, m.group(1))
    return kinds


def parse_unmerged(raw: bytes) -> Dict[str, Dict[int, str]]:
    """Parse `git ls-files -u -z` into {path: {stage: oid}}."""
    found: Dict[str, Dict[int, str]] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        try:
            meta, path = record.split(b"\t", 1)
            _mode, oid, stage = meta.split(b" ", 2)
            found.setdefault(path.decode("utf-8", "replace"), {})[int(stage)] = oid.decode()
        except ValueError:
            continue
    return found


def classify_stages(stages: Dict[int, str]) -> str:
    """Name the conflict from which merge stages exist (1 base, 2 ours, 3 theirs)."""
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
# repository state
# ---------------------------------------------------------------------------


def unmerged_paths() -> Dict[str, Dict[int, str]]:
    rc, out, _ = git(["ls-files", "-u", "-z"])
    if rc != 0:
        raise GuardError("cannot list unmerged paths")
    return parse_unmerged(out)


def markers_in_index() -> List[str]:
    """Conflicted markers that would be committed, as `path:line:text`."""
    rc, out, err = git_text(["grep", "--cached", "-n", "-I", "--full-name", "-E"]
                            + sum((["-e", p] for p in MARKER_PATTERNS), []) + ["--", "."])
    if rc == 1:
        return []
    if rc != 0:
        raise GuardError("cannot scan the index: " + (err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def markers_in_tree(rev: str) -> List[str]:
    rc, out, err = git_text(["grep", "-n", "-I", "--full-name", "-E"]
                            + sum((["-e", p] for p in MARKER_PATTERNS), []) + [rev, "--", "."])
    if rc == 1:
        return []
    if rc != 0:
        raise GuardError("cannot scan %s: %s" % (rev, err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def divergence(rev: str) -> Tuple[int, int]:
    rc, out, _ = git_text(["rev-list", "--left-right", "--count", "HEAD..." + rev])
    if rc != 0:
        return 0, 0
    parts = out.split()
    return (int(parts[0]), int(parts[1])) if len(parts) == 2 else (0, 0)


def is_ancestor(a: str, b: str) -> bool:
    rc, _out, _err = git(["merge-base", "--is-ancestor", a, b])
    return rc == 0


def merge_base(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["merge-base", "HEAD", rev])
    return out.strip() if rc == 0 else None


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    rep = Report()
    version = git_version()
    rep.ok("git", "%d.%d.%d at %s" % (version[0], version[1], version[2], toplevel()))
    branch = run(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    rep.info("branch", branch)
    if branch == "HEAD":
        rep.warn("detached HEAD", "a merge here leaves the commit off every branch")
    state = in_progress()
    if state:
        rep.warn("operation in progress", "%s: finish or abort it before merging" % state)
    else:
        rep.ok("repository state", "clean: no merge, rebase, pick, revert or bisect")
    style = config_get("merge.conflictStyle") or "merge"
    rep.info("merge.conflictStyle", style + ("" if style == "zdiff3" else " (consider zdiff3)"))
    rep.info("merge.ff", config_get("merge.ff") or "unset (git default: allow fast-forwards)")
    rep.info("merge.autoStash", config_get("merge.autoStash") or "unset (off)")
    rerere = config_get("rerere.enabled")
    if rerere in ("true", "yes", "1", "on"):
        rep.ok("rerere", "enabled")
    else:
        rep.warn("rerere", "disabled: repeated conflicts will be resolved by hand each time")
    if version[:2] >= MERGE_TREE_MIN:
        rep.ok("conflict preview", "git merge-tree --write-tree is available")
    else:
        rep.warn("conflict preview", "needs git 2.38+; this git cannot preview conflicts")
    if version[:2] >= ZDIF3_MIN:
        rep.info("zdiff3", "available (git 2.35+)")
    return finish(rep)


def cmd_preflight(args: argparse.Namespace) -> int:
    rep = Report()
    sha = resolve(args.ref)
    state = in_progress()
    if state:
        rep.fail("merge in progress", "%s: finish it with `continue`, or `abort`" % state)

    dirty = run(["status", "--porcelain", "--untracked-files=no"]).strip()
    if dirty:
        if args.allow_dirty:
            rep.warn("worktree dirty", "%d tracked change(s); git merge may still refuse"
                     % len(dirty.splitlines()))
        else:
            rep.fail("worktree clean", "%d tracked change(s): commit or stash first"
                     % len(dirty.splitlines()))
    else:
        rep.ok("worktree clean")

    branch = run(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    if branch == "HEAD":
        rep.warn("detached HEAD", "no branch will advance")
    base = merge_base(sha)
    if base is None:
        rep.fail("merge base", "unrelated histories: git merge needs --allow-unrelated-histories")
        return finish(rep)

    ahead, behind = divergence(sha)
    rep.info("merge", "%s (%s) into %s (%s)" % (args.ref, short(sha), branch, short("HEAD")))
    rep.info("merge base", short(base))
    rep.info("divergence", "%d commit(s) only here, %d only in %s" % (ahead, behind, args.ref))

    if is_ancestor(sha, "HEAD"):
        rep.ok("already merged", "%s is an ancestor of HEAD; merging would be a no-op" % args.ref)
    elif is_ancestor("HEAD", sha):
        rep.ok("fast-forward", "no merge commit is needed (unless the project wants one)")
    else:
        rep.info("fast-forward", "no: the two branches have diverged")

    version = git_version()
    if version[:2] < MERGE_TREE_MIN:
        rep.warn("conflict preview", "skipped: needs git 2.38+ (this is %d.%d)"
                 % version[:2])
    else:
        rc, out, err = git(["merge-tree", "--write-tree", "--name-only", "--messages", "-z",
                            "HEAD", sha])
        if rc not in (0, 1):
            raise GuardError("git merge-tree failed: " + (err.decode("utf-8", "replace").strip()
                                                          or "exit %d" % rc))
        _tree, paths, messages = parse_merge_tree(out)
        kinds = conflict_kinds(messages)
        if not paths:
            rep.ok("conflict preview", "clean: every change merges automatically")
        else:
            rep.fail("conflict preview", "%d path(s) need a human decision" % len(paths))
            for path in paths[:10]:
                rep.info("conflict", "%s (%s)" % (path, kinds.get(path, "content")))
            if len(paths) > 10:
                rep.info("conflict", "... and %d more" % (len(paths) - 10))

    rerere = config_get("rerere.enabled")
    if rerere not in ("true", "yes", "1", "on"):
        rep.warn("rerere disabled", "enable with: git config set rerere.enabled true")
    return finish(rep)


def cmd_conflicts(_args: argparse.Namespace) -> int:
    rep = Report()
    found = unmerged_paths()
    if not found:
        rep.ok("unmerged paths", "none: the index has no conflict stages")
        return finish(rep)
    rep.fail("unmerged paths", "%d path(s) need resolution" % len(found))
    for path in sorted(found):
        rep.info(path, classify_stages(found[path]))
    return finish(rep)


def cmd_check(_args: argparse.Namespace) -> int:
    rep = Report()
    found = unmerged_paths()
    if found:
        rep.fail("index", "%d path(s) still have conflict stages" % len(found))
        for path in sorted(found)[:10]:
            rep.info(path, classify_stages(found[path]))
    else:
        rep.ok("index", "no conflict stages")
    hits = [] if found else markers_in_index()
    if hits:
        rep.fail("conflict markers", "%d line(s) would be committed" % len(hits))
        for hit in hits[:10]:
            rep.info("marker", hit)
        if len(hits) > 10:
            rep.info("marker", "... and %d more" % (len(hits) - 10))
    elif not found:
        rep.ok("conflict markers", "none in the staged content")
    return finish(rep)


def cmd_continue(_args: argparse.Namespace) -> int:
    rep = Report()
    if in_progress() != "merge":
        rep.fail("merge in progress", "none: start one with `git merge <ref>` first")
        return finish(rep)
    found = unmerged_paths()
    hits = markers_in_index() if not found else []
    if found:
        rep.fail("index", "%d path(s) still have conflict stages" % len(found))
        for path in sorted(found)[:10]:
            rep.info(path, classify_stages(found[path]))
    if hits:
        rep.fail("conflict markers", "%d line(s) would be committed" % len(hits))
        for hit in hits[:10]:
            rep.info("marker", hit)
    if rep.failed:
        rep.info("next", "resolve each path, `git add <path>`, then re-run `continue`")
        return finish(rep)

    # --cleanup=strip is what an editor-driven `git commit` would do: the
    # `# Conflicts:` block Git leaves in MERGE_MSG is commentary, not message.
    rc, out, err = git_text(["commit", "--no-edit", "--cleanup=strip"])
    if rc != 0:
        rep.fail("merge commit", (err.strip() or out.strip() or "git commit failed"))
        return finish(rep)
    rep.ok("merge commit", "%s %s" % (short("HEAD"), subject("HEAD")))
    return finish(rep)


def cmd_abort(_args: argparse.Namespace) -> int:
    rep = Report()
    if in_progress() != "merge":
        rep.fail("merge in progress", "none: nothing to abort")
        return finish(rep)
    rc, out, err = git_text(["merge", "--abort"])
    if rc != 0:
        rep.fail("abort", (err.strip() or out.strip() or "git merge --abort failed"))
        return finish(rep)
    rep.ok("aborted", "HEAD is %s again; rerere keeps any recorded resolutions" % short("HEAD"))
    return finish(rep)


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    sha = resolve(args.ref)
    if is_ancestor(sha, "HEAD"):
        rep.ok("integrated", "%s is an ancestor of HEAD" % args.ref)
    else:
        rep.fail("integrated", "%s is not on HEAD; the merge is not complete" % args.ref)
    hits = markers_in_tree("HEAD")
    if hits:
        rep.fail("conflict markers", "%d line(s) are committed" % len(hits))
        for hit in hits[:10]:
            rep.info("marker", hit)
    else:
        rep.ok("conflict markers", "none in the HEAD tree")
    rc, out, _ = git_text(["rev-list", "--count", "--merges", sha + "..HEAD"])
    rep.info("merge commits", out.strip() if rc == 0 else "unknown")
    rc, out, _ = git_text(["diff", "--shortstat", sha, "HEAD"])
    if rc == 0 and out.strip():
        rep.info("net change", out.strip())
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="merge_guard.py",
        description="Inspect, finish and verify a Git merge without a forge.")
    parser.add_argument("--version", action="version", version="merge_guard " + VERSION)
    sub = parser.add_subparsers(dest="command", metavar="command")

    sub.add_parser("doctor", help="environment and configuration summary")
    pre = sub.add_parser("preflight", help="predict whether merging a ref is safe")
    pre.add_argument("ref", help="branch, tag or commit to merge in")
    pre.add_argument("--allow-dirty", action="store_true",
                     help="warn instead of failing when tracked files are modified")
    sub.add_parser("conflicts", help="list unmerged paths and their kind")
    sub.add_parser("check", help="refuse to continue while conflicts or markers remain")
    sub.add_parser("continue", help="commit a resolved merge")
    sub.add_parser("abort", help="abandon the current merge")
    verify = sub.add_parser("verify", help="prove that a ref is integrated")
    verify.add_argument("ref", help="branch, tag or commit that was merged")
    return parser


COMMANDS = {
    "doctor": cmd_doctor,
    "preflight": cmd_preflight,
    "conflicts": cmd_conflicts,
    "check": cmd_check,
    "continue": cmd_continue,
    "abort": cmd_abort,
    "verify": cmd_verify,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 2
    try:
        os.chdir(toplevel())
        return COMMANDS[args.command](args)
    except GuardError as e:
        print("error: %s" % clean(e), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
