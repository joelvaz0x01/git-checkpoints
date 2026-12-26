#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""history_guard.py - read Git history as evidence, without changing it.

History questions have three shapes: a line ("when and why did this change?"),
a content search ("which commit added or removed this string?") and a range
("what is in tip but not in base?"). This helper answers them with `git log`,
`git blame`, `git grep`, `git show`, `git diff`, `git rev-list`,
`git merge-base` and `git describe`. It is read-only: it never checks out,
resets, rebases, cherry-picks, commits, tags, fetches, pushes or writes a file,
and it never reaches the network.

Commands
    doctor                  tools, history state, config and features
    find <text>             commits that add, remove or match <text>
    blame <path>            commit, author and date for a line range
    range <base> <tip>      commits, ancestry, authors and diffstat for a range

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
BLAME_HEADER_RE = re.compile(r"^\^?([0-9a-f]{40,64}) \d+ (\d+)(?: \d+)?$")
HISTORY_TOOLS = ("log", "blame", "grep", "show", "diff", "rev-list", "merge-base",
                 "describe")
MAX_COMMITS = 10000
MAX_LIST = 20
MAX_BLAME_LINES = 200
DEFAULT_BLAME_LINES = 40
BLAME_IGNORE_DEFAULT_MIN = (2, 98, 0)
FOLLOW_MERGES_MIN = (2, 98, 0)


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], config: bool = True) -> Tuple[int, bytes, bytes]:
    command = ["git", "--no-pager"]
    if config:
        command += ["-c", "color.ui=false", "-c", "log.showSignature=false",
                    "-c", "log.follow=false"]
    try:
        p = subprocess.run(command + list(args),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise GuardError("cannot run git: %s" % e)
    return p.returncode, p.stdout, p.stderr


def git_text(args: Sequence[str], config: bool = True) -> Tuple[int, str, str]:
    rc, out, err = git(args, config=config)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def clean(text: str) -> str:
    return CONTROL_RE.sub("?", text).replace("\n", "?")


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
    rc, out, _ = git_text(["config", "get", key], config=False)
    return out.strip() if rc == 0 and out.strip() else None


def config_get_all(key: str) -> List[str]:
    rc, out, _ = git_text(["config", "get", "--all", key], config=False)
    if rc != 0 or not out.strip():
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", "--end-of-options",
                           rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def short(sha: Optional[str]) -> str:
    return sha[:12] if sha else "?"


def is_shallow() -> bool:
    rc, out, _ = git_text(["rev-parse", "--is-shallow-repository"])
    return rc == 0 and out.strip() == "true"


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
# input validation
# ---------------------------------------------------------------------------


def validate_rev(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid revision: %r" % value)
    return value


def resolve_rev(value: str, label: str = "revision") -> Tuple[str, str]:
    value = validate_rev(value)
    sha = rev_parse(value)
    if sha is None:
        raise GuardError("cannot resolve %s %r" % (label, value))
    return value, sha


def validate_range(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid revision or range: %r" % value)
    if ".." not in value:
        resolve_rev(value)
        return value
    separator = "..." if "..." in value else ".."
    parts = value.split(separator)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise GuardError("invalid revision range: %r" % value)
    for part in parts:
        resolve_rev(part, "range endpoint")
    return value


def validate_path(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid path: %r" % value)
    if os.path.isabs(value):
        raise GuardError("path must be relative to the repository root: %s" % value)
    if any(part == ".." for part in value.replace("\\", "/").split("/")):
        raise GuardError("path must not contain '..': %s" % value)
    return value


def validate_text(value: str, label: str) -> str:
    if not value or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid %s: %r" % (label, value))
    return value


def validate_lines(value: str) -> Tuple[int, int]:
    match = re.fullmatch(r"(\d+),(\d+)", value.strip())
    if not match:
        raise GuardError("--lines must be START,END")
    start, end = int(match.group(1)), int(match.group(2))
    if start < 1 or end < start:
        raise GuardError("--lines needs 1 <= START <= END")
    if end - start + 1 > MAX_BLAME_LINES:
        raise GuardError("--lines spans more than %d lines" % MAX_BLAME_LINES)
    return start, end


# ---------------------------------------------------------------------------
# history helpers
# ---------------------------------------------------------------------------


def chunks(items: Sequence[str], size: int) -> List[Sequence[str]]:
    return [items[start:start + size] for start in range(0, len(items), size)]


def describe_many(shas: Sequence[str]) -> List[Tuple[str, str, str, str]]:
    """(sha, date, author, subject) for the given commits, in input order."""
    rows: List[Tuple[str, str, str, str]] = []
    for chunk in chunks(list(shas), 100):
        rc, out, err = git_text(["log", "--no-walk=unsorted", "--date=short",
                                 "--format=%H%x1f%ad%x1f%an%x1f%s"] + list(chunk))
        if rc != 0:
            raise GuardError("cannot describe commits: " + (err.strip() or "exit %d" % rc))
        for line in out.splitlines():
            parts = line.split("\x1f", 3)
            if len(parts) == 4:
                rows.append((parts[0], parts[1], parts[2], parts[3]))
    return rows


def has_tool(command: str) -> bool:
    rc, out, err = git_text([command, "-h"])
    return "usage:" in (out + err).lower()


def blame_ignore_support() -> bool:
    rc, out, err = git_text(["blame", "-h"])
    text = out + err
    return "ignore-rev" in text and "ignore-revs-file" in text


def default_blame_ignore(top: Optional[str]) -> Optional[str]:
    """The default .git-blame-ignore-revs path, if the worktree or bare HEAD has one."""
    if top is not None:
        if os.path.isfile(os.path.join(top, ".git-blame-ignore-revs")):
            return ".git-blame-ignore-revs"
        return None
    rc, _out, _err = git(["cat-file", "-e", "HEAD:.git-blame-ignore-revs"])
    return "HEAD:.git-blame-ignore-revs" if rc == 0 else None


def blame_ignore_sources(top: Optional[str], version: Sequence[int]) -> List[str]:
    """Ignore lists Git blame will use for this command on this Git version."""
    sources: List[str] = []
    if version >= BLAME_IGNORE_DEFAULT_MIN:
        default = default_blame_ignore(top)
        if default:
            sources.append("%s (Git %s+ default)"
                           % (default, version_text(BLAME_IGNORE_DEFAULT_MIN[:2])))
    files = config_get_all("blame.ignoreRevsFile")
    if files:
        sources.append("blame.ignoreRevsFile=" + ", ".join(files))
    return sources


def line_count(rev: str, path: str) -> int:
    """Number of lines in path at rev, or 0 for an empty file."""
    spec = ":(literal)" + path
    rc, out, err = git(["ls-tree", "-z", rev, "--", spec])
    if rc != 0:
        raise GuardError("cannot inspect %s at %s: %s"
                         % (path, rev, err.decode("utf-8", "replace").strip()
                            or "exit %d" % rc))
    entries = [entry for entry in out.split(b"\0") if entry]
    if not entries:
        raise GuardError("%s does not exist at %s" % (path, rev))
    header = entries[0].split(b"\t", 1)[0].decode("utf-8", "replace").split()
    if len(header) < 3 or header[1] != "blob":
        raise GuardError("%s at %s is not a file" % (path, rev))
    rc, out, err = git_text(["grep", "-c", "", rev, "--", spec])
    if rc == 1 and not out.strip():
        return 0
    if rc != 0:
        raise GuardError("cannot read %s at %s: %s"
                         % (path, rev, err.strip() or "exit %d" % rc))
    value = out.rstrip("\n").rsplit(":", 1)[-1]
    try:
        return int(value)
    except ValueError:
        raise GuardError("cannot count lines in %s at %s" % (path, rev))


def replace_refs() -> List[str]:
    rc, out, _ = git_text(["replace", "-l"])
    return [line.strip() for line in out.splitlines() if line.strip()] if rc == 0 else []


def grafts_file() -> Optional[str]:
    path = os.path.join(git_dir(), "info", "grafts")
    return path if os.path.isfile(path) else None


def commit_graph_path() -> Optional[str]:
    gd = git_dir()
    for rel in ("objects/info/commit-graph", "objects/info/commit-graphs"):
        if os.path.exists(os.path.join(gd, rel)):
            return rel
    return None


def mailmap_path(top: Optional[str]) -> Optional[str]:
    configured = config_get("mailmap.file") or config_get("mailmap.blob")
    if configured:
        return configured
    if top and os.path.isfile(os.path.join(top, ".mailmap")):
        return ".mailmap"
    return None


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
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    version = git_version()
    where = top if top else "bare repository (%s)" % gd
    rep.ok("git", "%s at %s" % (version_text(version), where))
    missing = [command for command in HISTORY_TOOLS if not has_tool(command)]
    if missing:
        rep.fail("tools", "missing: " + ", ".join(missing))
    else:
        rep.ok("tools", "log, blame, grep, show, diff, rev-list, merge-base and describe")
    head = rev_parse("HEAD")
    branch = current_branch()
    if head is None:
        rep.warn("HEAD", "no commits yet; there is no history to read")
    elif branch:
        rep.info("branch", branch)
    else:
        rep.warn("branch", "detached HEAD; history is still readable")
    if top is None:
        rep.info("worktree", "bare repository; history commands still work")
    else:
        dirty = dirty_paths()
        if dirty:
            rep.info("worktree", "%d uncommitted path(s); they are not in history"
                     % len(dirty))
        else:
            rep.ok("worktree", "clean")
    if is_shallow():
        rep.warn("shallow", "shallow repository: older commits are missing")
    replacements = replace_refs()
    if replacements:
        rep.warn("replace refs", "%d replace ref(s); log and blame may show rewritten "
                 "history" % len(replacements))
    else:
        rep.ok("replace refs", "none")
    grafts = grafts_file()
    if grafts:
        rep.warn("grafts", "info/grafts rewrites parentage; log and blame may differ "
                 "from the object graph")
    else:
        rep.ok("grafts", "none")
    mailmap = mailmap_path(top)
    if mailmap:
        rep.info("mailmap", mailmap)
    else:
        rep.info("mailmap", "none; author names and emails are shown as recorded")
    graph = commit_graph_path()
    if graph:
        rep.info("commit-graph", "present at %s" % graph)
    else:
        rep.info("commit-graph", "absent; history commands still work")
    rep.info("log.follow", config_get("log.follow")
             or "unset (git default: off; --follow enables it per path)")
    rep.info("log.showSignature", config_get("log.showSignature")
             or "unset (git default: off)")
    rep.info("diff.renames", config_get("diff.renames") or "unset (git default: on)")
    rep.info("blame.ignoreRevsFile", config_get("blame.ignoreRevsFile") or "unset")
    default_ignore = default_blame_ignore(top)
    if version >= BLAME_IGNORE_DEFAULT_MIN:
        if default_ignore:
            rep.info("blame default ignore file", "%s (used automatically by Git %s+)"
                     % (default_ignore, version_text(BLAME_IGNORE_DEFAULT_MIN[:2])))
        else:
            rep.info("blame default ignore file", "none; Git %s+ uses .git-blame-ignore-revs "
                     "when present" % version_text(BLAME_IGNORE_DEFAULT_MIN[:2]))
    elif default_ignore:
        rep.info("blame default ignore file", "%s present; not used automatically before "
                 "Git %s+" % (default_ignore, version_text(BLAME_IGNORE_DEFAULT_MIN[:2])))
    else:
        rep.info("blame default ignore file", "none")
    rep.info("core.abbrev", config_get("core.abbrev") or "unset (git default: auto)")
    rep.info("log.date", config_get("log.date") or "unset (git default: default)")
    if blame_ignore_support():
        rep.ok("features", "git blame supports --ignore-rev and --ignore-revs-file "
               "(Git 2.23+)")
    else:
        rep.warn("features", "this git blame lacks --ignore-rev and --ignore-revs-file "
                 "(Git 2.23+)")
    if version >= FOLLOW_MERGES_MIN:
        rep.info("follow=merges", "git log supports --follow=merges and log.follow=merges "
                 "(Git %s+)" % version_text(FOLLOW_MERGES_MIN[:2]))
    else:
        rep.info("follow=merges", "requires Git %s+; --follow follows linear history"
                 % version_text(FOLLOW_MERGES_MIN[:2]))
    rep.info("mode", "read-only history inspection; no checkout, rewrite or network")
    return finish(rep)


# ---------------------------------------------------------------------------
# find
# ---------------------------------------------------------------------------


def cmd_find(args: argparse.Namespace) -> int:
    if args.limit < 1:
        raise GuardError("--limit must be at least 1")
    if args.limit > MAX_COMMITS:
        raise GuardError("--limit must be at most %d" % MAX_COMMITS)
    query = validate_text(args.query, "search text")
    if args.all:
        rev_args = ["--all"]
        where = "all refs"
    else:
        spec = validate_range(args.range or "HEAD")
        rev_args = [spec]
        where = spec
    log_args = ["log", "--format=%H", "--max-count=%d" % MAX_COMMITS]
    log_args.append(("-G" if args.regex else "-S") + query)
    if args.author:
        log_args.append("--author=" + validate_text(args.author, "author"))
    if args.since:
        log_args.append("--since=" + validate_text(args.since, "since date"))
    if args.until:
        log_args.append("--until=" + validate_text(args.until, "until date"))
    paths = [validate_path(path) for path in (args.path or [])]
    if args.follow or args.follow_merges:
        if len(paths) != 1:
            flag = "--follow-merges" if args.follow_merges else "--follow"
            raise GuardError("%s needs exactly one --path" % flag)
        if args.follow_merges:
            if git_version() < FOLLOW_MERGES_MIN:
                raise GuardError("--follow-merges needs Git %s+"
                                 % version_text(FOLLOW_MERGES_MIN[:2]))
            log_args.append("--follow=merges")
        else:
            log_args.append("--follow")
    log_args += rev_args
    if paths:
        log_args += ["--"] + paths
    rc, out, err = git_text(log_args)
    if rc != 0:
        raise GuardError("cannot search history: " + (err.strip() or "exit %d" % rc))
    shas = [line.strip() for line in out.splitlines() if line.strip()]
    rep = Report()
    rep.info("query", "%s %r on %s"
             % ("regex -G" if args.regex else "pickaxe -S", query, where))
    if paths:
        rep.info("path", ", ".join(paths))
    if args.author:
        rep.info("author", args.author)
    if args.since:
        rep.info("since", args.since)
    if args.until:
        rep.info("until", args.until)
    if args.follow_merges:
        rep.info("follow", "enabled across merge parents for %s (Git %s+)"
                 % (paths[0], version_text(FOLLOW_MERGES_MIN[:2])))
    elif args.follow:
        rep.info("follow", "enabled for " + paths[0])
    if not shas:
        rep.warn("matches", "no commits match; try --regex, a wider range or --all")
        return finish(rep)
    rep.info("matches", "%d commit(s)" % len(shas))
    if len(shas) >= MAX_COMMITS:
        rep.warn("limit", "stopped after %d commits; narrow the range" % MAX_COMMITS)
    rows = describe_many(shas[:args.limit])
    for sha, date, author, title in rows:
        rep.info("commit", "%s %s %s %s" % (short(sha), date, author, title))
    if len(shas) > args.limit:
        rep.info("commit", "... and %d more; raise --limit" % (len(shas) - args.limit))
    rep.info("next", "git show " + short(shas[0]))
    return finish(rep)


# ---------------------------------------------------------------------------
# blame
# ---------------------------------------------------------------------------


def cmd_blame(args: argparse.Namespace) -> int:
    rev = validate_rev(args.rev)
    if rev_parse(rev) is None:
        raise GuardError("cannot resolve revision %r" % rev)
    path = validate_path(args.path)
    top, _gd = repo_info()
    ignore_sources = blame_ignore_sources(top, git_version())
    total = line_count(rev, path)
    if total == 0:
        raise GuardError("%s at %s has no lines to blame" % (path, rev))
    if args.lines:
        start, end = validate_lines(args.lines)
        if start > total:
            raise GuardError("%s at %s has only %d line(s)" % (path, rev, total))
        end = min(end, total)
    else:
        limit = args.limit if args.limit is not None else DEFAULT_BLAME_LINES
        if limit < 1:
            raise GuardError("--limit must be at least 1")
        if limit > MAX_BLAME_LINES:
            raise GuardError("--limit must be at most %d" % MAX_BLAME_LINES)
        start, end = 1, min(limit, total)
    rc, out, err = git_text(["blame", "--line-porcelain", "-L", "%d,%d" % (start, end),
                             rev, "--", path])
    if rc != 0:
        raise GuardError("cannot blame %s at %s: %s"
                         % (path, rev, err.strip() or "exit %d" % rc))
    records: List[Tuple[str, int, str]] = []
    sha: Optional[str] = None
    line_number: Optional[int] = None
    for line in out.splitlines():
        match = BLAME_HEADER_RE.match(line)
        if match:
            sha = match.group(1)
            line_number = int(match.group(2))
            continue
        if line.startswith("\t") and sha is not None and line_number is not None:
            records.append((sha, line_number, line[1:]))
            sha = None
            line_number = None
    rep = Report()
    rep.info("blame", "%s at %s (lines %d-%d)" % (path, rev, start, end))
    if ignore_sources:
        rep.info("ignore", "; ".join(ignore_sources)
                 + " (attribution skips listed commits)")
    if not records:
        rep.warn("lines", "no lines blamed; check the path and revision")
        return finish(rep)
    unique: List[str] = []
    for sha, _line_number, _content in records:
        if sha not in unique:
            unique.append(sha)
    details = {sha: (date, author, title) for sha, date, author, title
               in describe_many(unique)}
    rep.info("commits", "%d unique commit(s)" % len(unique))
    for sha in unique[:5]:
        date, author, title = details.get(sha, ("?", "?", ""))
        rep.info("commit", "%s %s %s %s" % (short(sha), date, author, title))
    if len(unique) > 5:
        rep.info("commit", "... and %d more" % (len(unique) - 5))
    for sha, line_number, content in records:
        rep.info("line", "%s %d: %s" % (short(sha), line_number, content))
    if not args.lines and end < total:
        rep.warn("limit", "showing the first %d of %d line(s); use --lines START,END "
                 "for another range" % (end, total))
    rep.info("next", "git show " + short(unique[0]))
    return finish(rep)


# ---------------------------------------------------------------------------
# range
# ---------------------------------------------------------------------------


def cmd_range(args: argparse.Namespace) -> int:
    if args.limit < 1:
        raise GuardError("--limit must be at least 1")
    if args.limit > MAX_COMMITS:
        raise GuardError("--limit must be at most %d" % MAX_COMMITS)
    base, base_sha = resolve_rev(args.base, "base revision")
    tip, tip_sha = resolve_rev(args.tip, "tip revision")
    rep = Report()
    rep.info("base", "%s %s" % (short(base_sha), base))
    rep.info("tip", "%s %s" % (short(tip_sha), tip))
    rc, _out, err = git_text(["merge-base", "--is-ancestor", base_sha, tip_sha])
    if rc == 0:
        rep.ok("ancestry", "base is an ancestor of tip")
    elif rc == 1:
        rep.warn("ancestry", "base is not an ancestor of tip; base..tip is not a "
                 "linear range")
    else:
        raise GuardError("cannot check ancestry: " + (err.strip() or "exit %d" % rc))
    rc, out, err = git_text(["log", "--format=%H", base_sha + ".." + tip_sha])
    if rc != 0:
        raise GuardError("cannot list commits: " + (err.strip() or "exit %d" % rc))
    commits = [line.strip() for line in out.splitlines() if line.strip()]
    if not commits:
        rep.warn("commits", "no commits in base..tip")
    else:
        rep.info("commits", "%d commit(s)" % len(commits))
    rc, out, err = git_text(["rev-list", "--min-parents=2", base_sha + ".." + tip_sha])
    if rc != 0:
        raise GuardError("cannot list merge commits: " + (err.strip() or "exit %d" % rc))
    merges = [line.strip() for line in out.splitlines() if line.strip()]
    if merges:
        rep.info("merges", "%d merge commit(s)" % len(merges))
    rc, out, err = git_text(["log", "--format=%an", base_sha + ".." + tip_sha])
    if rc != 0:
        raise GuardError("cannot list authors: " + (err.strip() or "exit %d" % rc))
    authors = sorted({line.strip() for line in out.splitlines() if line.strip()})
    if authors:
        shown = ", ".join(authors[:8])
        if len(authors) > 8:
            shown += ", ..."
        rep.info("authors", "%d: %s" % (len(authors), shown))
    rc, out, err = git_text(["log", "--format=%ad", "--date=short",
                             base_sha + ".." + tip_sha])
    if rc != 0:
        raise GuardError("cannot list dates: " + (err.strip() or "exit %d" % rc))
    dates = [line.strip() for line in out.splitlines() if line.strip()]
    if dates:
        rep.info("dates", "%s .. %s" % (dates[-1], dates[0]))
    rc, out, err = git_text(["diff", "--shortstat", base_sha, tip_sha])
    if rc != 0:
        rep.info("diffstat", "not available: " + (err.strip() or "exit %d" % rc))
    else:
        text = " ".join(out.split())
        rep.info("diffstat", text or "no file changes")
    rc, out, _err = git_text(["describe", "--tags", "--always", tip_sha])
    if rc == 0 and out.strip():
        rep.info("describe", out.strip())
    rows = describe_many(commits[:args.limit])
    for sha, date, author, title in rows:
        rep.info("commit", "%s %s %s %s" % (short(sha), date, author, title))
    if len(commits) > args.limit:
        rep.info("commit", "... and %d more; raise --limit" % (len(commits) - args.limit))
    rep.info("next", "git log --oneline %s..%s"
             % (shlex.quote(base), shlex.quote(tip)))
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="history_guard.py",
        description="read Git history as evidence without changing the repository")
    parser.add_argument("--version", action="version", version="history_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="tools, history state, config and features")

    find = sub.add_parser("find", help="commits that add, remove or match text")
    find.add_argument("query", metavar="text", help="string or regex to find in history")
    source = find.add_mutually_exclusive_group()
    source.add_argument("--range", metavar="rev",
                        help="revision or range to search (default HEAD)")
    source.add_argument("--all", action="store_true", help="search every ref")
    find.add_argument("--regex", action="store_true",
                      help="use -G (regex on diff text) instead of -S (string count)")
    find.add_argument("--path", action="append", metavar="path",
                      help="limit to a path; repeatable")
    find.add_argument("--follow", action="store_true",
                      help="follow one --path across renames")
    find.add_argument("--follow-merges", action="store_true",
                      help="follow one --path separately across each merge parent "
                           "(Git %s+)" % version_text(FOLLOW_MERGES_MIN[:2]))
    find.add_argument("--author", metavar="pattern", help="limit to an author")
    find.add_argument("--since", metavar="date", help="limit to commits after a date")
    find.add_argument("--until", metavar="date", help="limit to commits before a date")
    find.add_argument("--limit", type=int, default=20,
                      help="maximum commits to list (default 20)")

    blame = sub.add_parser("blame", help="commit, author and date for a line range")
    blame.add_argument("path", metavar="path", help="file path relative to the repository root")
    blame.add_argument("--rev", default="HEAD", metavar="rev",
                       help="revision to blame (default HEAD)")
    blame.add_argument("--lines", metavar="START,END",
                       help="line range, at most %d lines" % MAX_BLAME_LINES)
    blame.add_argument("--limit", type=int, default=None,
                       help="first N lines when --lines is omitted (default %d)"
                       % DEFAULT_BLAME_LINES)

    range_parser = sub.add_parser("range", help="commits, ancestry, authors and diffstat")
    range_parser.add_argument("base", metavar="base", help="base revision")
    range_parser.add_argument("tip", metavar="tip", help="tip revision")
    range_parser.add_argument("--limit", type=int, default=20,
                              help="maximum commits to list (default 20)")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "find": cmd_find,
    "blame": cmd_blame,
    "range": cmd_range,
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
