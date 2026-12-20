#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""recover.py - find and rescue work that Git still has but no branch points at.

Recovery is evidence first, then one small, reversible write. Every report here
is read-only. `rescue` creates a branch and `file` writes one file, and both
refuse to overwrite anything, so a wrong guess never costs the work you were
trying to save. There is no network access and no forge dependency.

Commands
    doctor                  reflog, gc grace periods and unreachable objects
    lost [--limit N]        commits no ref reaches, from the reflog and fsck
    blobs [--limit N]       unreachable blobs, such as files staged and reset
    find <path>             commits that deleted a path, newest first
    show <sha>              what an unreachable commit is, and where it lives
    rescue <sha>            create recover/<sha> at that commit (no checkout)
    file <sha> <path>       restore one blob from a commit into the worktree
    blob <sha> --to PATH    write one unreachable blob into the worktree
    verify <ref>            prove a rescued ref is intact and reaches the commit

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
# Terminal control characters can arrive in a path, a ref or git's own error
# output; every report is read in a terminal, so they never pass through.
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
UNREACHABLE_RE = re.compile(r"^(?:unreachable|dangling) ([a-z]+) ([0-9a-f]{40,64})$")
PREVIEW_LIMIT = 80
MAX_BLOB_BYTES = 5 * 1024 * 1024


class RecoverError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], stdin: Optional[bytes] = None) -> Tuple[int, bytes, bytes]:
    try:
        p = subprocess.run(["git", "--no-pager"] + list(args), input=stdin,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise RecoverError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str]) -> Tuple[int, str, str]:
    rc, out, err = git(args)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def run(args: Sequence[str]) -> str:
    rc, out, err = git_text(args)
    if rc != 0:
        raise RecoverError("git %s failed: %s" % (" ".join(args), err.strip() or "exit %d" % rc))
    return out


def run_bytes(args: Sequence[str]) -> bytes:
    rc, out, err = git(args)
    if rc != 0:
        raise RecoverError("git %s failed: %s"
                           % (" ".join(args), err.decode("utf-8", "replace").strip()))
    return out


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text)


def toplevel() -> str:
    rc, out, _ = git_text(["rev-parse", "--show-toplevel"])
    if rc != 0:
        raise RecoverError("not inside a git repository")
    return out.strip()


def git_dir() -> str:
    rc, out, _ = git_text(["rev-parse", "--absolute-git-dir"])
    if rc != 0:
        raise RecoverError("not inside a git repository")
    return out.strip()


def git_version() -> Tuple[int, int, int]:
    rc, out, err = git_text(["version"])
    if rc != 0:
        raise RecoverError("cannot read the git version: " + (err.strip() or "exit %d" % rc))
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    if not match:
        raise RecoverError("cannot parse the git version from %r" % out.strip())
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def config_get(key: str) -> Optional[str]:
    rc, out, _ = git_text(["config", "--get", key])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def object_type(sha: str) -> Optional[str]:
    rc, out, _ = git_text(["cat-file", "-t", sha])
    return out.strip() if rc == 0 else None


def is_ancestor(a: str, b: str) -> bool:
    return git(["merge-base", "--is-ancestor", a, b])[0] == 0


def reflog_path() -> str:
    return os.path.join(git_dir(), "logs", "HEAD")


def reflog_entries() -> int:
    path = reflog_path()
    if not os.path.isfile(path):
        return 0
    with open(path, "rb") as fh:
        return sum(1 for _ in fh)


def short(sha: str) -> str:
    return sha[:12]


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------


def parse_unreachable(text: str) -> List[str]:
    """Commit ids from `git fsck --unreachable --no-reflogs`, in output order."""
    found: List[str] = []
    for line in text.splitlines():
        match = UNREACHABLE_RE.match(line.strip())
        if match and match.group(1) == "commit" and match.group(2) not in found:
            found.append(match.group(2))
    return found


def unreachable_objects(kind: str) -> List[str]:
    """Ids of one object type that no ref and no reflog entry reaches."""
    rc, out, err = git_text(["fsck", "--unreachable", "--no-reflogs", "--no-progress"])
    # Unreachable objects are normal and fsck still exits 0; a broken object
    # makes it exit non-zero, and that must not look like "nothing to recover".
    if rc != 0:
        raise RecoverError("git fsck failed: " + (err.strip() or "exit %d" % rc))
    found: List[str] = []
    for line in (out + err).splitlines():
        match = UNREACHABLE_RE.match(line.strip())
        if match and match.group(1) == kind and match.group(2) not in found:
            found.append(match.group(2))
    return found


def reachable_commits() -> set:
    """Every commit any ref reaches, in one pass, so candidates can be filtered."""
    rc, out, err = git_text(["rev-list", "--all"])
    if rc != 0:
        raise RecoverError("cannot list the commits refs reach: " + (err.strip() or "exit %d" % rc))
    return set(out.split())


def reflog_commits() -> List[str]:
    """Commit ids named by any reflog entry, newest entry first, without repeats."""
    rc, out, _ = git_text(["reflog", "--all", "--format=%H"])
    if rc != 0:
        return []
    seen: List[str] = []
    for sha in out.split():
        if sha not in seen:
            seen.append(sha)
    return seen


def lost_commits() -> List[str]:
    """Reflog-only commits first, then objects fsck keeps but nothing names.

    A reset or amend leaves the old tip reachable from the reflog, so fsck does
    not call it unreachable; the reflog is where the most likely recovery is.
    """
    reachable = reachable_commits()
    found: List[str] = []
    for sha in reflog_commits() + unreachable_objects("commit"):
        if sha not in reachable and sha not in found:
            found.append(sha)
    return found


def blob_size(sha: str) -> int:
    rc, out, _ = git_text(["cat-file", "-s", sha])
    try:
        return int(out.strip()) if rc == 0 else -1
    except ValueError:
        return -1


def preview(sha: str, size: int) -> str:
    """First line of a small text blob, so the reader can recognise the work."""
    if size < 0 or size > 1024 * 1024:
        return "<too large to preview>"
    payload = run_bytes(["cat-file", "blob", sha])
    if b"\0" in payload:
        return "<binary>"
    first = payload.split(b"\n", 1)[0].decode("utf-8", "replace")
    return clean(first[:PREVIEW_LIMIT]) or "<empty line>"


def reflog_mentions(sha: str) -> bool:
    """True when a reflog entry still names this commit (it is not yet garbage)."""
    rc, out, _ = git_text(["reflog", "--all", "--format=%H"])
    return rc == 0 and sha in out.split()


def deletion_commits(path: str) -> List[str]:
    rc, out, err = git_text(["log", "--all", "--full-history", "--diff-filter=D",
                             "--date=short", "--format=%h %ad %s", "--", path])
    if rc != 0:
        raise RecoverError("cannot read history for %s: %s" % (path, err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def last_touch(path: str) -> List[str]:
    rc, out, err = git_text(["log", "--all", "-n", "5", "--date=short",
                             "--format=%h %ad %s", "--", path])
    if rc != 0:
        raise RecoverError("cannot read history for %s: %s" % (path, err.strip() or "exit %d" % rc))
    return [line for line in out.splitlines() if line.strip()]


def branch_exists(name: str) -> bool:
    return git(["show-ref", "--verify", "--quiet", "refs/heads/" + name])[0] == 0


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
    entries = reflog_entries()
    if entries:
        rep.ok("reflog", "%d entries; recent work stays reachable after a reset" % entries)
    else:
        rep.fail("reflog", "no HEAD reflog; a reset or amend can leave nothing to recover")
    expire = config_get("gc.reflogExpire")
    rep.info("gc.reflogExpire", expire or "unset (git default: 90 days)")
    prune = config_get("gc.pruneExpire")
    rep.info("gc.pruneExpire", prune or "unset (git default: 2 weeks)")
    log_all = config_get("core.logAllRefUpdates")
    if log_all == "false":
        rep.warn("core.logAllRefUpdates", "false: branch reflogs are not written")
    else:
        rep.ok("core.logAllRefUpdates", log_all or "unset (git default: true)")
    stashes = run(["stash", "list"]).splitlines()
    rep.info("stashes", "%d reachable through refs/stash" % len(stashes))
    try:
        commits = lost_commits()
    except RecoverError as e:
        rep.warn("lost commits", str(e))
    else:
        rep.info("lost commits", "%d reachable only from the reflog or fsck" % len(commits))
        if commits:
            rep.info("next step", "recover.py lost --limit 10")
    if version < (2, 23):
        rep.warn("git version", "git switch/restore are 2.23+; use checkout on this git")
    return finish(rep)


def describe_many(shas: List[str]) -> List[Tuple[str, str, str]]:
    """(date, sha, subject) for many commits, in as few git calls as argv allows."""
    rows: List[Tuple[str, str, str]] = []
    for start in range(0, len(shas), 100):
        chunk = shas[start:start + 100]
        rc, out, _ = git_text(["log", "--no-walk=unsorted", "--no-show-signature",
                               "--date=short", "--format=%H\t%ad\t%s"] + chunk)
        if rc != 0:
            continue
        for line in out.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3:
                rows.append((parts[1], parts[0], parts[2]))
    return rows


def cmd_lost(args: argparse.Namespace) -> int:
    commits = lost_commits()
    if not commits:
        print("no lost commits: every commit is reachable from a ref")
        print("note: gc removes objects after the grace period; before that, "
              "the reflog is the first place to look")
        return 0
    rows = describe_many(commits)
    rows.sort(reverse=True)
    limit = max(1, args.limit)
    print("%d lost commit%s, newest first (limit %d):"
          % (len(rows), "" if len(rows) == 1 else "s", limit))
    for date, sha, subject in rows[:limit]:
        print("  %s  %s  %s" % (sha[:12], date, clean(subject)))
    if len(rows) > limit:
        print("  ... %d more; raise --limit to see them" % (len(rows) - limit))
    print("\nnext: recover.py show <sha>, then recover.py rescue <sha>")
    return 0


def cmd_blobs(args: argparse.Namespace) -> int:
    blobs = unreachable_objects("blob")
    if not blobs:
        print("no unreachable blobs")
        return 0
    limit = max(1, args.limit)
    print("%d unreachable blob%s (limit %d):" % (len(blobs), "" if len(blobs) == 1 else "s", limit))
    for sha in blobs[:limit]:
        size = blob_size(sha)
        shown = "%d B" % size if size >= 0 else "unknown size"
        print("  %s  %8s  %s" % (sha[:12], shown, preview(sha, size)))
    if len(blobs) > limit:
        print("  ... %d more; raise --limit to see them" % (len(blobs) - limit))
    print("\nnext: recover.py blob <sha> --to <path>")
    return 0


def cmd_blob(args: argparse.Namespace) -> int:
    sha = rev_parse(args.sha) or args.sha
    if object_type(sha) != "blob":
        print("error: %s is not a blob object" % clean(args.sha), file=sys.stderr)
        return 1
    size = blob_size(sha)
    if size > MAX_BLOB_BYTES:
        print("error: blob is %d bytes, over the %d byte limit; read it with "
              "git cat-file blob %s" % (size, MAX_BLOB_BYTES, shlex.quote(sha)), file=sys.stderr)
        return 1
    payload = run_bytes(["cat-file", "blob", sha])
    try:
        dest, created = prepare_destination(args.to)
    except RecoverError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    if os.path.lexists(dest):
        cleanup_dirs(created)
        print("error: %s already exists; refusing to overwrite it" % clean(dest), file=sys.stderr)
        return 1
    try:
        write_new_file(dest, payload)
    except RecoverError as e:
        cleanup_dirs(created)
        print("error: " + clean(str(e)), file=sys.stderr)
        return 1 if "already exists" in str(e) else 2
    print("wrote %s (%d bytes) from blob %s" % (clean(dest), len(payload), sha[:12]))
    print("  the file is untracked until you add it")
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    deleted = deletion_commits(args.path)
    touched = last_touch(args.path)
    if deleted:
        print("commits that deleted %s, newest first:" % clean(args.path))
        for line in deleted[:10]:
            print("  " + clean(line))
        newest = deleted[0].split(" ", 1)[0]
        print("\nthe file is still in the parent commit:")
        print("  git show %s" % shlex.quote("%s^:%s" % (newest, args.path)))
        print("restore it with: recover.py file %s %s --to <path>"
              % (shlex.quote(newest + "^"), shlex.quote(args.path)))
        return 0
    if touched:
        print("no commit deleted %s, but history touches it:" % clean(args.path))
        for line in touched:
            print("  " + clean(line))
        print("\nit may have been renamed rather than deleted; follow it with:")
        print("  git log --follow -- %s" % shlex.quote(args.path))
        return 0
    print("no commit in any ref has ever touched %s" % clean(args.path))
    print("if the file was never committed, only the editor or the filesystem has it")
    return 1


def cmd_show(args: argparse.Namespace) -> int:
    sha = rev_parse(args.sha)
    if not sha:
        print("error: %s is not a commit in this repository" % clean(args.sha), file=sys.stderr)
        return 1
    kind = object_type(sha)
    print("%s %s" % (kind or "unknown", sha))
    rc, out, _ = git_text(["log", "-1", "--no-show-signature", "--date=iso",
                           "--format=author: %an <%ae>%ncommitter: %cn <%ce>%ndate: %ad%nsubject: %s",
                           sha])
    if rc == 0:
        for line in out.splitlines():
            print("  " + clean(line))
    refs = run(["for-each-ref", "--contains", sha, "--format=%(refname:short)"]).splitlines()
    reflog = reflog_mentions(sha)
    print("  refs: " + (", ".join(refs) if refs else "none"))
    print("  reflog: " + ("an entry still names it" if reflog else "no entry names it"))
    # --no-textconv keeps a `.gitattributes` textconv driver from running a
    # command of the repository's choosing just to print a diffstat.
    stat = run(["show", "--stat", "--oneline", "--no-color", "--no-textconv",
                "--format=", sha])
    lines = [line for line in stat.splitlines() if line.strip()]
    print("  changes:")
    for line in lines[:15]:
        print("    " + clean(line))
    if len(lines) > 15:
        print("    ... %d more lines; git show --stat %s" % (len(lines) - 15, sha))
    return 0


def cmd_rescue(args: argparse.Namespace) -> int:
    sha = rev_parse(args.sha)
    if not sha:
        print("error: %s is not a commit in this repository" % clean(args.sha), file=sys.stderr)
        return 1
    name = args.branch or "recover/" + short(sha)
    rc, _out, err = git_text(["check-ref-format", "--branch", name])
    if rc != 0:
        print("error: %r is not a valid branch name: %s" % (name, clean(err.strip())), file=sys.stderr)
        return 2
    if branch_exists(name):
        print("error: branch %s already exists; pick another with --branch" % name, file=sys.stderr)
        return 1
    rc, _out, err = git_text(["branch", name, sha])
    if rc != 0:
        print("error: cannot create %s: %s" % (name, clean(err.strip())), file=sys.stderr)
        return 1
    print("created %s at %s" % (name, sha))
    print("  inspect: git log --stat --oneline %s" % shlex.quote(name))
    print("  keep:    git switch %s" % shlex.quote(name))
    print("  discard: git branch -D %s" % shlex.quote(name))
    if is_ancestor(sha, "HEAD"):
        print("note: HEAD already reaches this commit, so nothing was lost")
    return 0


def cleanup_dirs(created: Sequence[str]) -> None:
    """Remove empty directories a failed restore created, newest first."""
    for directory in reversed(created):
        try:
            os.rmdir(directory)
        except OSError:
            pass


def prepare_destination(dest: str):
    """Validate and prepare a restore target, returning (path, created_dirs).

    A tracked symlink named like the default destination directory would
    otherwise redirect a write outside the repository, so every component is
    walked from the repository root and a symlink anywhere in the path stops
    the restore. The Git directory is never a valid restore destination.
    """
    root = os.path.realpath(toplevel())
    git_dir_path = os.path.realpath(git_dir())
    path = dest if os.path.isabs(dest) else os.path.join(root, dest)
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    rel_parent = os.path.relpath(parent, root)
    if rel_parent == os.pardir or rel_parent.startswith(os.pardir + os.sep):
        raise RecoverError("%s is outside the repository; pass --to inside it" % dest)
    rel_path = os.path.relpath(path, root)
    if rel_path == os.curdir:
        raise RecoverError("%s is the repository root; pass a file path" % dest)
    if rel_path == os.pardir or rel_path.startswith(os.pardir + os.sep):
        raise RecoverError("%s is outside the repository; pass --to inside it" % dest)
    parts = [part for part in rel_path.split(os.sep) if part not in ("", os.curdir)]
    if any(part.casefold() == ".git" for part in parts):
        raise RecoverError("%s is inside .git; choose a path in the worktree" % dest)
    path_key, git_key = os.path.normcase(path), os.path.normcase(git_dir_path)
    try:
        in_git_dir = os.path.commonpath([path_key, git_key]) == git_key
    except ValueError:  # different drives on Windows
        in_git_dir = False
    if in_git_dir:
        raise RecoverError("%s is inside the git directory; choose a path in the worktree" % dest)

    current = root
    missing = []
    for part in rel_parent.split(os.sep):
        if part in ("", os.curdir):
            continue
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise RecoverError("%s is a symlink; refusing to write through it" % current)
        if os.path.exists(current):
            if not os.path.isdir(current):
                raise RecoverError("%s is not a directory" % current)
        else:
            missing.append(current)
    if os.path.islink(path):
        raise RecoverError("%s is a symlink; refusing to write through it" % path)

    created = []
    try:
        for directory in missing:
            try:
                os.mkdir(directory)
            except FileExistsError:
                if os.path.islink(directory) or not os.path.isdir(directory):
                    raise RecoverError("%s is not a directory" % directory)
            else:
                created.append(directory)
    except RecoverError:
        cleanup_dirs(created)
        raise
    except OSError as e:
        cleanup_dirs(created)
        raise RecoverError("cannot create %s: %s" % (directory, e))
    return path, created


def write_new_file(dest: str, payload: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(dest, flags, 0o666)
    except FileExistsError:
        raise RecoverError("%s already exists; refusing to overwrite it" % dest)
    except OSError as e:
        raise RecoverError("cannot write %s: %s" % (dest, e))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
    except OSError as e:
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise RecoverError("cannot write %s: %s" % (dest, e))

def cmd_file(args: argparse.Namespace) -> int:
    sha = rev_parse(args.sha)
    if not sha:
        print("error: %s is not a commit in this repository" % clean(args.sha), file=sys.stderr)
        return 1
    rc, out, err = git_text(["ls-tree", "-z", sha, "--", args.path])
    if rc != 0:
        print("error: cannot read %s at %s: %s"
              % (clean(args.path), sha, clean(err.strip())), file=sys.stderr)
        return 1
    entries = [entry for entry in out.split("\0") if entry]
    if not entries:
        print("error: %s does not exist in %s" % (clean(args.path), sha), file=sys.stderr)
        print("it may be under another name in that commit; try: git ls-tree -r %s" % sha,
              file=sys.stderr)
        return 1
    if len(entries) > 1:
        print("error: %s matches %d entries in %s; pass an exact path"
              % (clean(args.path), len(entries), sha), file=sys.stderr)
        return 2
    header, sep, name = entries[0].partition("\t")
    fields = header.split()
    if not sep or len(fields) != 3:
        print("error: cannot parse the ls-tree entry for %s in %s"
              % (clean(args.path), sha), file=sys.stderr)
        return 1
    mode, kind, blob = fields
    if kind != "blob":
        print("error: %s is a %s, not a file" % (clean(name), kind), file=sys.stderr)
        return 1
    if mode == "120000":
        print("error: %s is a symlink; restore it by hand so it points where you intend"
              % clean(name), file=sys.stderr)
        return 1
    payload = run_bytes(["cat-file", "blob", blob])
    try:
        dest, created = prepare_destination(args.to or os.path.join("recovered",
                                                                    os.path.basename(name)))
    except RecoverError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    if os.path.lexists(dest):
        cleanup_dirs(created)
        print("error: %s already exists; refusing to overwrite it" % clean(dest), file=sys.stderr)
        print("pick another path with --to", file=sys.stderr)
        return 1
    try:
        write_new_file(dest, payload)
    except RecoverError as e:
        cleanup_dirs(created)
        print("error: " + clean(str(e)), file=sys.stderr)
        return 1 if "already exists" in str(e) else 2
    print("wrote %s (%d bytes) from %s:%s"
          % (clean(dest), len(payload), short(sha), clean(name)))
    print("  compare: git diff --no-index -- %s <original>" % shlex.quote(dest))
    print("  the file is untracked until you add it")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    tip = rev_parse(args.ref)
    if not tip:
        rep.fail("ref", "%s does not resolve to a commit" % clean(args.ref))
        return finish(rep)
    rep.ok("ref", "%s -> %s" % (clean(args.ref), tip))
    rc, out, err = git_text(["fsck", "--connectivity-only", "--no-progress"])
    if rc == 0:
        rep.ok("object graph", "connectivity check passed; no missing objects")
    else:
        detail = (err or out).strip().splitlines()
        rep.fail("object graph", "fsck reports a problem: "
                 + clean(detail[0] if detail else "exit %d" % rc))
    expected = rev_parse(args.matches) if args.matches else None
    if args.matches and not expected:
        rep.fail("matches", "%s does not resolve to a commit" % clean(args.matches))
    elif expected:
        rc, _out, _err = git(["diff", "--quiet", expected, tip])
        if rc == 0:
            rep.ok("tree", "%s and %s hold identical trees" % (short(expected), short(tip)))
        else:
            rep.fail("tree", "%s and %s differ; the rescue is not a copy of the source"
                     % (short(expected), short(tip)))
    if args.branch:
        shown = rev_parse("refs/heads/" + args.branch)
        if shown == tip:
            rep.ok("branch", "%s still points at %s" % (args.branch, short(tip)))
        else:
            rep.fail("branch", "%s points at %s, not %s"
                     % (args.branch, short(shown) if shown else "nothing", short(tip)))
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recover.py",
        description="find and rescue commits and files that no branch points at")
    parser.add_argument("--version", action="version", version="recover.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="reflog, gc grace periods and unreachable objects")

    lost = sub.add_parser("lost", help="list unreachable commits")
    lost.add_argument("--limit", type=int, default=20, help="rows to print (default: 20)")

    blobs = sub.add_parser("blobs", help="list unreachable blobs, such as staged files")
    blobs.add_argument("--limit", type=int, default=20, help="rows to print (default: 20)")

    find = sub.add_parser("find", help="show which commits deleted or touched a path")
    find.add_argument("path", help="repository-relative path")

    show = sub.add_parser("show", help="describe one commit")
    show.add_argument("sha", help="commit, abbreviated sha or ref")

    rescue = sub.add_parser("rescue", help="create a branch at a commit without checking it out")
    rescue.add_argument("sha", help="commit to keep")
    rescue.add_argument("--branch", help="branch name (default: recover/<short sha>)")

    file_p = sub.add_parser("file", help="write one blob from a commit into the worktree")
    file_p.add_argument("sha", help="commit that still has the file")
    file_p.add_argument("path", help="path inside that commit")
    file_p.add_argument("--to", help="destination (default: recovered/<name>)")

    blob_p = sub.add_parser("blob", help="write one unreachable blob into the worktree")
    blob_p.add_argument("sha", help="blob id from `recover.py blobs`")
    blob_p.add_argument("--to", required=True, help="destination path inside the repository")

    verify = sub.add_parser("verify", help="check a rescued ref and its objects")
    verify.add_argument("ref", help="ref to check")
    verify.add_argument("--matches", help="commit whose tree the ref must equal")
    verify.add_argument("--branch", help="branch that must still point at the ref tip")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "lost": cmd_lost,
    "blobs": cmd_blobs,
    "blob": cmd_blob,
    "find": cmd_find,
    "show": cmd_show,
    "rescue": cmd_rescue,
    "file": cmd_file,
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
    except RecoverError as e:
        print("error: " + clean(str(e)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; nothing was written", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
