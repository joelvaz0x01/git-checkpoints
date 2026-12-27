#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""remote_guard.py - inspect, plan and optionally manage fetch, pull and push.

A remote-tracking ref is only as good as the last fetch, and `git pull` and
`git push` can change a branch or the working tree in ways that are easy to
regret. The planning helper is read-only: it inspects remotes and upstream
tracking, prints the safe fetch, pull and push commands, and gates dirty or
ambiguous pulls and non-fast-forward pushes. The optional online mode records
the user's explicit opt-in in local Git metadata and then runs gated fetch,
pull and push commands against the remote until the user asks to stop.

Commands
    doctor                  environment, remotes, tracking, worktree and config
    inspect                 remotes, branches, ahead/behind/diverged and gone
    plan fetch <remote>     the safe pruned fetch and what it can remove
    plan pull --ff-only|--merge|--rebase [<remote> <branch>]
                            gate a pull and print the explicit command
    plan push [--rewrite] <remote> <branch>
                            gate a push; --rewrite plans a pinned lease
    verify [--rewrite] [--expect <oid>] <remote> <branch>
                            verify tracking sync, or verify a rewrite first
    online status           report whether opt-in online management is enabled
    online enable|disable   opt in after asking the user, or stop immediately;
                            also adds/removes a managed reminder block in AGENTS.md
    online fetch <remote>   run a gated pruned fetch
    online pull --ff-only|--merge|--rebase [<remote> <branch>]
                            run a gated pull
    online push [--rewrite] <remote> <branch>
                            run a gated push, including a pinned lease rewrite

Planning commands never fetch, pull, push, prune, rewrite a ref, write files
or reach the network. Online commands refuse to run unless the user's opt-in
marker is present. Enabling also records a local reminder in the worktree's
AGENTS.md when that regular file exists; disabling removes it.

Exit status: 0 ok, 1 check or gate failed, 2 usage or environment error.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "1.2.0"
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
OID_RE = re.compile(r"^[0-9a-f]{40,64}$")
URL_CRED_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]*@)")
URL_CRED_ANY = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]*@)")
ONLINE_BEGIN = "<!-- git-remote:online:start -->"
ONLINE_END = "<!-- git-remote:online:end -->"
ONLINE_REMINDER = """\
<!-- git-remote:online:start -->
## git-remote online mode (local reminder)

Online management is enabled for this checkout after an explicit user request.
It remains active until the user asks to stop; do not ask again for every fetch,
pull or push while it is enabled. Use `remote_guard.py online fetch`, `online
pull` or `online push` under the skill's safety gates. When the user asks to
stop, run `remote_guard.py online disable`. The clone's local Git marker is the
source of truth; this reminder is local state and must not be committed.
<!-- git-remote:online:end -->
"""
CONFIG_MIN = (2, 46)
FETCH_ATOMIC_MIN = (2, 31)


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


def redact_text(text: str) -> str:
    return URL_CRED_ANY.sub(r"\1***@", clean(text))


def command_text(argv: Sequence[str]) -> str:
    return " ".join(shlex.quote(part) for part in ["git"] + list(argv))


def brief_output(out: bytes, err: bytes, limit: int = 500) -> str:
    raw = err.decode("utf-8", "replace") if err.strip() else out.decode("utf-8", "replace")
    text = " ".join(redact_text(raw).split())
    if len(text) > limit:
        text = text[:limit] + "..."
    return text


def run_online_git(rep: "Report", argv: Sequence[str]) -> None:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        proc = subprocess.run(["git", "--no-pager"] + list(argv),
                              stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env)
    except OSError as e:
        rep.fail("git", "cannot run git: %s" % e)
        return
    command = command_text(argv)
    if proc.returncode == 0:
        rep.ok("executed", command)
        return
    detail = brief_output(proc.stdout, proc.stderr)
    message = "%s (git exited %d" % (command, proc.returncode)
    message += ": " + detail + ")" if detail else ")"
    rep.fail("executed", message)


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


def toplevel() -> str:
    top, _gd = repo_info()
    if top is None:
        raise GuardError("not inside a working tree (bare repository)")
    return top


def common_git_dir(gd: str) -> str:
    rc, out, _ = git_text(["rev-parse", "--git-common-dir"])
    if rc != 0 or not out.strip():
        return gd
    path = out.strip()
    if not os.path.isabs(path):
        path = os.path.abspath(path)
    return path


def online_marker_path(gd: str) -> str:
    return os.path.join(common_git_dir(gd), "git-remote-online")


def online_enabled(gd: str) -> bool:
    path = online_marker_path(gd)
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode)


def write_online_marker(gd: str) -> None:
    path = online_marker_path(gd)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as e:
        raise GuardError("cannot enable online mode: %s" % e)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("enabled\n")
    except OSError as e:
        raise GuardError("cannot enable online mode: %s" % e)


def remove_online_marker(gd: str) -> bool:
    path = online_marker_path(gd)
    if not os.path.lexists(path):
        return False
    try:
        os.unlink(path)
    except OSError as e:
        raise GuardError("cannot disable online mode: %s" % e)
    return True


def strip_agents_reminder(text: str) -> Tuple[str, bool]:
    lines = text.splitlines(keepends=True)
    kept: List[str] = []
    removed = False
    i = 0
    while i < len(lines):
        if lines[i].strip() == ONLINE_BEGIN:
            j = i + 1
            while j < len(lines) and lines[j].strip() != ONLINE_END:
                j += 1
            if j < len(lines):
                if kept and kept[-1].strip() == "":
                    kept.pop()
                i = j + 1
                removed = True
                continue
        kept.append(lines[i])
        i += 1
    return "".join(kept), removed


def render_agents_reminder(text: str) -> str:
    base, _removed = strip_agents_reminder(text)
    if base and not base.endswith("\n"):
        base += "\n"
    if base and not base.endswith("\n\n"):
        base += "\n"
    return base + ONLINE_REMINDER


def update_agents_reminder(top: Optional[str], enabled: bool,
                           rep: "Report") -> None:
    if top is None:
        if enabled:
            rep.info("agents", "bare repository has no AGENTS.md; reminder skipped")
        return
    path = os.path.join(top, "AGENTS.md")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if enabled:
            rep.info("agents", "no AGENTS.md at worktree root; reminder skipped")
        return
    except OSError as e:
        rep.warn("agents", "cannot inspect AGENTS.md: %s" % e)
        return
    if not stat.S_ISREG(info.st_mode):
        rep.warn("agents", "AGENTS.md is not a regular file; reminder not written")
        return
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        rep.warn("agents", "cannot read AGENTS.md: %s" % e)
        return
    if enabled:
        updated = render_agents_reminder(text)
        if updated == text:
            rep.info("agents", "AGENTS.md already records online mode")
            return
        action = "recorded online mode in AGENTS.md; keep this local reminder uncommitted"
    else:
        updated, removed = strip_agents_reminder(text)
        if not removed:
            return
        action = "removed online mode reminder from AGENTS.md"
    directory = os.path.dirname(path)
    tmp_path: Optional[str] = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=".AGENTS.md.", suffix=".tmp",
                                        dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(updated)
        os.chmod(tmp_path, stat.S_IMODE(info.st_mode))
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError as e:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        rep.warn("agents", "cannot update AGENTS.md: %s" % e)
        return
    rep.ok("agents", action)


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
    rc, out, _ = git_text(["config", "get", key])
    return out.strip() if rc == 0 and out.strip() else None


def config_get_all(key: str) -> List[str]:
    rc, out, _ = git_text(["config", "get", "--all", key])
    if rc != 0 or not out.strip():
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def rev_parse(rev: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--verify", "--quiet", "--end-of-options",
                           rev + "^{commit}"])
    return out.strip() if rc == 0 and out.strip() else None


def short(sha: Optional[str]) -> str:
    return sha[:12] if sha else "?"


def is_shallow() -> bool:
    rc, out, _ = git_text(["rev-parse", "--is-shallow-repository"])
    return rc == 0 and out.strip() == "true"


def operations_in_progress(gd: str) -> List[str]:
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


def status_paths() -> List[str]:
    rc, out, err = git(["--no-optional-locks", "status", "--porcelain=v1", "-z",
                        "--untracked-files=normal"])
    if rc != 0:
        raise GuardError("cannot read status: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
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


# ---------------------------------------------------------------------------
# remotes and branches
# ---------------------------------------------------------------------------


def valid_remote_name(name: str) -> bool:
    if not name or name.startswith("-") or CONTROL_RE.search(name):
        return False
    return not any(char.isspace() for char in name)


def remote_names() -> List[str]:
    rc, out, err = git_text(["remote"])
    if rc != 0:
        raise GuardError("cannot list remotes: " + (err.strip() or "exit %d" % rc))
    return [line.strip() for line in out.splitlines() if line.strip()]


def require_remote(name: str) -> str:
    if not valid_remote_name(name):
        raise GuardError("invalid remote name: %r" % name)
    if name not in remote_names():
        raise GuardError("no such remote: %s" % name)
    return name


def redact_url(url: str) -> str:
    url = URL_CRED_RE.sub(r"\1***@", url)
    return clean(url)


def remote_urls(name: str) -> Tuple[List[str], List[str]]:
    fetch: List[str] = []
    push: List[str] = []
    rc, out, _ = git_text(["remote", "get-url", "--all", name])
    if rc == 0:
        fetch = [redact_url(line.strip()) for line in out.splitlines() if line.strip()]
    rc, out, _ = git_text(["remote", "get-url", "--push", "--all", name])
    if rc == 0:
        push = [redact_url(line.strip()) for line in out.splitlines() if line.strip()]
    return fetch, push


def remote_fetch_refspecs(name: str) -> List[str]:
    return config_get_all("remote.%s.fetch" % name)


def valid_branch_name(name: str) -> bool:
    if not name or name.startswith("-") or CONTROL_RE.search(name):
        return False
    rc, _out, _err = git(["check-ref-format", "refs/heads/" + name])
    return rc == 0


def validate_branch_name(name: str) -> str:
    if not valid_branch_name(name):
        raise GuardError("invalid branch name: %r" % name)
    return name


class Branch:
    def __init__(self, ref: str, upstream_ref: str, upstream_short: str,
                 upstream_remote: str, upstream_merge: str, sha: str) -> None:
        self.ref = ref
        self.name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        self.upstream_ref = upstream_ref
        self.upstream_short = upstream_short
        self.upstream_remote = upstream_remote
        self.upstream_merge = upstream_merge
        self.sha = sha


def branch_infos() -> List[Branch]:
    fmt = "%09".join([
        "%(refname)", "%(upstream)", "%(upstream:short)",
        "%(upstream:remotename)", "%(upstream:remoteref)", "%(objectname)",
    ])
    rc, out, err = git_text(["for-each-ref", "--sort=refname", "--format=" + fmt,
                             "refs/heads"])
    if rc != 0:
        raise GuardError("cannot list branches: " + (err.strip() or "exit %d" % rc))
    branches: List[Branch] = []
    for line in out.splitlines():
        if not line:
            continue
        fields = line.split("\t")
        if len(fields) != 6:
            continue
        ref, upstream, upstream_short, remote, merge, sha = fields
        if not ref.startswith("refs/heads/") or not OID_RE.match(sha):
            continue
        branches.append(Branch(ref, upstream, upstream_short, remote, merge, sha))
    return branches


def branch_map() -> Dict[str, Branch]:
    return {branch.name: branch for branch in branch_infos()}


# ---------------------------------------------------------------------------
# history relationships
# ---------------------------------------------------------------------------


def is_ancestor(ancestor: str, descendant: str) -> bool:
    rc, _out, err = git_text(["merge-base", "--is-ancestor", ancestor, descendant])
    if rc == 0:
        return True
    if rc == 1:
        return False
    raise GuardError("cannot compare %s and %s: %s"
                     % (short(ancestor), short(descendant), err.strip() or "exit %d" % rc))


def count_commits(exclude: str, include: str) -> int:
    rc, out, err = git_text(["rev-list", "--count", "%s..%s" % (exclude, include)])
    if rc != 0:
        raise GuardError("cannot count commits: " + (err.strip() or "exit %d" % rc))
    try:
        return int(out.strip())
    except ValueError:
        raise GuardError("git rev-list returned an invalid count: %r" % out.strip())


def merge_base_sha(first: str, second: str) -> Optional[str]:
    rc, out, _err = git_text(["merge-base", first, second])
    if rc == 0 and OID_RE.match(out.strip()):
        return out.strip()
    return None


def relation(local_sha: str, remote_sha: str) -> Tuple[str, int, int]:
    """(state, local commits ahead, remote commits behind)."""
    if local_sha == remote_sha:
        return "in sync", 0, 0
    if is_ancestor(remote_sha, local_sha):
        return "ahead", count_commits(remote_sha, local_sha), 0
    if is_ancestor(local_sha, remote_sha):
        return "behind", 0, count_commits(local_sha, remote_sha)
    return ("diverged", count_commits(remote_sha, local_sha),
            count_commits(local_sha, remote_sha))


def relation_text(state: str, ahead: int, behind: int) -> str:
    if state == "in sync":
        return "in sync"
    if state == "ahead":
        return "ahead %d" % ahead
    if state == "behind":
        return "behind %d" % behind
    return "diverged: ahead %d, behind %d" % (ahead, behind)


def commit_summaries(exclude: str, include: str, limit: int = 5) -> List[str]:
    rc, out, _err = git_text(["log", "--no-show-signature",
                              "--format=%h %s", "--max-count=%d" % limit,
                              "%s..%s" % (exclude, include)])
    if rc != 0:
        return []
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
    fails = sum(1 for level, _name, _detail in rep.rows if level == "FAIL")
    warns = sum(1 for level, _name, _detail in rep.rows if level == "warn")
    print("\nRESULT: %s (%d failed, %d warning%s)"
          % ("FAIL" if fails else "ok", fails, warns, "" if warns == 1 else "s"))
    return 1 if fails else 0


def report_remote(rep: Report, name: str, level: str = "info") -> None:
    fetch, push = remote_urls(name)
    fetch_text = ", ".join(fetch) if fetch else "(no URL)"
    if not push or push == fetch:
        detail = "fetch=%s" % fetch_text
    else:
        detail = "fetch=%s push=%s" % (fetch_text, ", ".join(push))
    rep.add(level, "remote", "%s %s" % (clean(name), detail))


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    version = git_version()
    top, gd = repo_info()
    rep.ok("git", "%s at %s" % (version_text(version), top or gd))
    if top is None:
        rep.info("repository", "bare repository at %s" % gd)
    else:
        rep.ok("repository", "worktree at %s" % top)

    branch = current_branch()
    head = rev_parse("HEAD")
    if head is None:
        if branch:
            rep.warn("HEAD", "unborn branch %s (no commits yet)" % clean(branch))
        else:
            rep.warn("HEAD", "no commits yet")
    elif branch:
        rep.ok("HEAD", "branch %s at %s" % (clean(branch), short(head)))
    else:
        rep.warn("HEAD", "detached at %s; switch to a branch before pulling" % short(head))

    if top is not None:
        dirty = status_paths()
        if dirty:
            rep.warn("worktree", "%d uncommitted path(s); pull plans refuse a dirty tree"
                     % len(dirty))
        else:
            rep.ok("worktree", "clean")
    else:
        rep.info("worktree", "none (bare repository)")

    ops = operations_in_progress(gd)
    if ops:
        rep.warn("operation", "in progress: %s; finish or abort before pulling"
                 % ", ".join(ops))
    else:
        rep.ok("operation", "none in progress")

    if is_shallow():
        rep.warn("shallow", "shallow repository; tracking comparisons may be incomplete")
    else:
        rep.ok("shallow", "no")

    remotes = remote_names()
    if remotes:
        shown = ", ".join(clean(name) for name in remotes[:10])
        if len(remotes) > 10:
            shown += ", ... (%d more)" % (len(remotes) - 10)
        rep.info("remotes", "%d configured: %s" % (len(remotes), shown))
    else:
        rep.warn("remotes", "none configured; add one with git remote add origin <url>")

    infos = branch_infos()
    if branch and head:
        info = next((item for item in infos if item.name == branch), None)
        if info is None or not info.upstream_ref:
            rep.info("upstream", "%s has no upstream; set one or pull with explicit remote "
                     "and branch" % clean(branch))
        elif not info.upstream_ref.startswith("refs/remotes/"):
            rep.warn("upstream", "%s tracks local %s, not a remote-tracking branch"
                     % (clean(branch), clean(info.upstream_short or info.upstream_ref)))
        else:
            remote_sha = rev_parse(info.upstream_ref)
            label = clean(info.upstream_short or info.upstream_ref)
            if remote_sha is None:
                rep.warn("upstream", "%s -> %s [gone]" % (clean(branch), label))
            else:
                state, ahead, behind = relation(info.sha, remote_sha)
                detail = "%s -> %s [%s]" % (clean(branch), label,
                                            relation_text(state, ahead, behind))
                if state == "diverged":
                    rep.warn("upstream", detail)
                else:
                    rep.info("upstream", detail)

    gone = [item.name for item in infos
            if item.upstream_ref and item.upstream_ref.startswith("refs/remotes/")
            and rev_parse(item.upstream_ref) is None]
    if gone:
        rep.warn("gone branches", "%d local branch(es) track a deleted remote branch: %s"
                 % (len(gone), ", ".join(clean(name) for name in gone[:10])))
    else:
        rep.ok("gone branches", "none")

    rep.info("push.default", config_get("push.default") or "unset (Git default: simple)")
    rep.info("remote.pushDefault", config_get("remote.pushDefault") or "unset")
    rep.info("pull.rebase", config_get("pull.rebase")
             or "unset (pass an explicit --ff-only, --merge or --rebase)")
    rep.info("pull.ff", config_get("pull.ff") or "unset")
    rep.info("fetch.prune", config_get("fetch.prune") or "unset (Git default: false)")
    if online_enabled(gd):
        rep.info("online", "enabled (opt-in); online commands may manage local state and the remote")
    else:
        rep.info("online", "disabled (planning only)")

    if version >= FETCH_ATOMIC_MIN:
        rep.ok("features", "fetch --prune --atomic available")
    else:
        rep.warn("features", "git %s predates fetch --atomic (2.31+)"
                 % version_text(version))
    if version < CONFIG_MIN:
        rep.warn("git version", "git %s predates 2.46; config get/set used by this helper "
                 "may be missing" % version_text(version))
    return finish(rep)


# ---------------------------------------------------------------------------
# inspect
# ---------------------------------------------------------------------------


def cmd_inspect(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    if top is None:
        rep.info("repository", "bare repository at %s" % gd)
    else:
        dirty = status_paths()
        if dirty:
            rep.warn("worktree", "%d uncommitted path(s)" % len(dirty))
        else:
            rep.ok("worktree", "clean")
        ops = operations_in_progress(gd)
        if ops:
            rep.warn("operation", "in progress: %s" % ", ".join(ops))

    branch = current_branch()
    head = rev_parse("HEAD")
    if head is None:
        if branch:
            rep.warn("HEAD", "unborn branch %s (no commits yet)" % clean(branch))
        else:
            rep.warn("HEAD", "no commits yet")
    elif branch is None:
        rep.warn("HEAD", "detached at %s" % short(head))

    if is_shallow():
        rep.warn("shallow", "shallow repository; ahead/behind counts may be incomplete")

    remotes = remote_names()
    if not remotes:
        rep.info("remotes", "none configured")
    else:
        for name in remotes:
            if not valid_remote_name(name):
                rep.warn("remote", "skipping %r: unsupported remote name" % name)
                continue
            report_remote(rep, name)
            if not remote_fetch_refspecs(name):
                rep.warn("refspec", "remote.%s.fetch is unset; fetch will not update "
                         "remote-tracking refs" % name)

    infos = branch_infos()
    if not infos:
        rep.info("branches", "no local branches yet")
    for info in infos:
        label = clean(info.name) + (" (current)" if info.name == branch else "")
        if not info.upstream_ref:
            rep.info("branch", "%s has no upstream" % label)
            continue
        upstream_label = clean(info.upstream_short or info.upstream_ref)
        if not info.upstream_ref.startswith("refs/remotes/"):
            rep.warn("branch", "%s -> %s [local, not remote-tracking]"
                     % (label, upstream_label))
            continue
        remote_sha = rev_parse(info.upstream_ref)
        if remote_sha is None:
            rep.warn("branch", "%s -> %s [gone]" % (label, upstream_label))
            continue
        state, ahead, behind = relation(info.sha, remote_sha)
        text = "%s -> %s [%s]" % (label, upstream_label,
                                  relation_text(state, ahead, behind))
        if state == "diverged":
            rep.warn("branch", text)
        elif state == "in sync":
            rep.ok("branch", text)
        else:
            rep.info("branch", text)
    return finish(rep)


# ---------------------------------------------------------------------------
# plan helpers
# ---------------------------------------------------------------------------


def report_target_missing(rep: Report, ref: str, remote: str) -> None:
    rep.warn("target", "remote-tracking ref %s is missing; run plan fetch %s and fetch first"
             % (clean(ref), shlex.quote(remote)))


def rewrite_checks(rep: Report, local_sha: str, remote_sha: str,
                   expect: Optional[str], strict: bool) -> bool:
    """Verify that a diverged branch is a plausible deliberate rewrite."""
    bad = rep.fail if strict else rep.warn
    good = True
    if expect is not None:
        if not OID_RE.match(expect):
            raise GuardError("--expect must be a full hexadecimal commit id")
        if expect != remote_sha:
            bad("expect", "remote-tracking ref is %s, not the expected %s"
                % (short(remote_sha), short(expect)))
            good = False
        else:
            rep.ok("expect", "remote-tracking ref matches %s" % short(expect))
    state, ahead, behind = relation(local_sha, remote_sha)
    if state != "diverged":
        bad("rewrite", "branch is %s; --force-with-lease is only for a diverged branch"
            % relation_text(state, ahead, behind))
        return False
    if ahead == 0 or behind == 0:
        bad("rewrite", "branch is %s; a force push is not a rewrite of remote-only history"
            % relation_text(state, ahead, behind))
        return False
    base = merge_base_sha(local_sha, remote_sha)
    if base is None:
        bad("rewrite", "local and remote histories share no merge base; refusing a "
            "force-with-lease rewrite")
        good = False
    else:
        rep.ok("merge-base", "%s is the common ancestor" % short(base))
    rep.info("rewrite", "local has %d new commit(s); remote has %d commit(s) not in local"
             % (ahead, behind))
    discarded = commit_summaries(local_sha, remote_sha)
    if discarded:
        sample = "; ".join(discarded)
        rep.info("remote-only", sample)
    rep.warn("rewrite consequence", "force-with-lease replaces remote history and drops "
             "the remote-only commits above; coordinate with anyone who pulled them")
    return good


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def fetch_argv(remote: str) -> List[str]:
    return ["fetch", "--prune", "--atomic", remote]


def evaluate_fetch(remote_name: str) -> Tuple[Report, List[str]]:
    rep = Report()
    remote = require_remote(remote_name)
    report_remote(rep, remote)
    specs = remote_fetch_refspecs(remote)
    if specs:
        rep.info("refspec", ", ".join(clean(spec) for spec in specs))
    else:
        rep.warn("refspec", "remote.%s.fetch is unset; fetched branches will not update "
                 "remote-tracking refs" % remote)
    if is_shallow():
        rep.warn("shallow", "repository is shallow; fetch updates refs but history stays "
                 "truncated until you deepen with git fetch --unshallow")
    rep.info("safety", "--prune deletes stale remote-tracking refs matching the fetch "
             "refspec; local branches, tags and the worktree stay untouched")
    argv = fetch_argv(remote)
    rep.info("next", command_text(argv))
    return rep, argv


def cmd_plan_fetch(args: argparse.Namespace) -> int:
    rep, _argv = evaluate_fetch(args.remote)
    return finish(rep)


def pull_argv(strategy: str, remote: str, branch: str) -> List[str]:
    strategy_flag = {"ff-only": "--ff-only", "merge": "--no-rebase",
                     "rebase": "--rebase"}[strategy]
    return ["pull", strategy_flag, remote, branch]


def evaluate_pull(args: argparse.Namespace) -> Tuple[Report, Optional[List[str]]]:
    if (args.remote is None) != (args.branch is None):
        raise GuardError("pass both <remote> and <branch>, or neither to use the current upstream")
    explicit = args.remote is not None
    remote = require_remote(args.remote) if explicit else None
    branch = validate_branch_name(args.branch) if explicit else None

    rep = Report()
    top, gd = repo_info()
    if top is None:
        raise GuardError("cannot pull in a bare repository")
    current = current_branch()
    head = rev_parse("HEAD")
    blocked = False

    if current is None:
        rep.warn("HEAD", "detached HEAD; switch to a branch before pulling")
        blocked = True
    elif head is None:
        rep.warn("HEAD", "unborn branch %s (no commits yet); make a commit or check out a "
                 "branch before pulling" % clean(current))
        blocked = True
    else:
        rep.info("branch", "%s at %s" % (clean(current), short(head)))

    ops = operations_in_progress(gd)
    if ops:
        rep.warn("operation", "in progress: %s; finish or abort before pulling"
                 % ", ".join(ops))
        blocked = True
    dirty = status_paths()
    if dirty:
        sample = ", ".join(clean(path) for path in dirty[:5])
        if len(dirty) > 5:
            sample += ", ... (%d more)" % (len(dirty) - 5)
        rep.warn("worktree", "%d uncommitted path(s): %s; commit, stash or clean them "
                 "before pulling" % (len(dirty), sample))
        blocked = True
    else:
        rep.ok("worktree", "clean")

    target_remote: Optional[str] = None
    target_branch: Optional[str] = None
    target_ref: Optional[str] = None
    if explicit:
        assert remote is not None and branch is not None
        target_remote = remote
        target_branch = branch
        target_ref = "refs/remotes/%s/%s" % (remote, branch)
    elif current is not None:
        info = branch_map().get(current)
        if info is None or not info.upstream_ref:
            rep.warn("upstream", "%s has no upstream; set one with git branch "
                     "--set-upstream-to=<remote>/<branch> or pass <remote> <branch>"
                     % clean(current))
            blocked = True
        elif not info.upstream_ref.startswith("refs/remotes/") or info.upstream_remote in ("", "."):
            rep.warn("upstream", "%s tracks local %s, not a remote-tracking branch"
                     % (clean(current), clean(info.upstream_short or info.upstream_ref)))
            blocked = True
        elif not info.upstream_merge.startswith("refs/heads/"):
            rep.warn("upstream", "%s tracks unsupported ref %s; pull an explicit remote "
                     "branch instead" % (clean(current), clean(info.upstream_merge)))
            blocked = True
        else:
            remote_branch = info.upstream_merge[len("refs/heads/"):]
            if not valid_branch_name(remote_branch):
                rep.warn("upstream", "upstream branch name %r is not valid; pass an "
                         "explicit <remote> <branch>" % remote_branch)
                blocked = True
            elif not valid_remote_name(info.upstream_remote):
                rep.warn("upstream", "upstream remote %r has an unsupported name; pass "
                         "an explicit <remote> <branch>" % info.upstream_remote)
                blocked = True
            elif info.upstream_remote not in remote_names():
                rep.warn("upstream", "upstream remote %r is not configured; add it or pass "
                         "an explicit <remote> <branch>" % info.upstream_remote)
                blocked = True
            else:
                target_remote = info.upstream_remote
                target_branch = remote_branch
                target_ref = info.upstream_ref

    executable: Optional[List[str]] = None
    if target_remote is not None and target_branch is not None and target_ref is not None:
        rep.info("target", "%s -> %s/%s" % (clean(current or "HEAD"), clean(target_remote),
                                            clean(target_branch)))
        remote_sha = rev_parse(target_ref)
        if remote_sha is None:
            report_target_missing(rep, target_ref, target_remote)
            blocked = True
        else:
            local_sha = head if head is not None else rev_parse("refs/heads/" + (current or ""))
            if local_sha is None:
                rep.warn("compare", "no local commit to compare with %s"
                         % clean(target_ref))
                blocked = True
            else:
                state, ahead, behind = relation(local_sha, remote_sha)
                text = "%s is %s relative to %s" % (
                    clean(current or "HEAD"), relation_text(state, ahead, behind),
                    clean(target_ref))
                if state == "in sync":
                    rep.ok("tracking", text + "; nothing to pull")
                elif state == "ahead":
                    rep.info("tracking", text + "; pull has no remote commits to integrate")
                elif state == "behind":
                    rep.info("tracking", text + "; fast-forward possible")
                else:
                    base = merge_base_sha(local_sha, remote_sha)
                    if base is None:
                        rep.warn("tracking", text + "; histories share no merge base; "
                                 "refusing an automatic pull")
                        blocked = True
                    elif args.strategy == "ff-only":
                        rep.warn("tracking", text + "; --ff-only refuses divergence; fetch, "
                                 "then merge or rebase deliberately")
                        blocked = True
                    else:
                        rep.warn("tracking", text + "; %s will integrate divergent history "
                                 "and may conflict" % args.strategy)
                if is_shallow():
                    rep.warn("shallow", "shallow repository; divergence counts may be "
                             "incomplete")
        argv = pull_argv(args.strategy, target_remote, target_branch)
        command = command_text(argv)
        if blocked:
            rep.info("blocked", "resolve the warnings above before running: " + command)
        else:
            rep.info("next", command)
            executable = argv
    else:
        rep.info("blocked", "resolve the warnings above before pulling")
    return rep, executable


def cmd_plan_pull(args: argparse.Namespace) -> int:
    rep, _argv = evaluate_pull(args)
    return finish(rep)


def upstream_command(remote: str, branch: str) -> str:
    return "git branch --set-upstream-to=%s %s" % (
        shlex.quote("%s/%s" % (remote, branch)), shlex.quote(branch))


def push_argv(remote: str, branch: str, add_upstream: bool = False,
              rewrite_expect: Optional[str] = None) -> List[str]:
    parts = ["push"]
    if add_upstream:
        parts.append("-u")
    if rewrite_expect is not None:
        parts.append("--force-with-lease=refs/heads/%s:%s" % (branch, rewrite_expect))
    parts.append(remote)
    parts.append("refs/heads/%s:refs/heads/%s" % (branch, branch))
    return parts


def push_command(remote: str, branch: str, add_upstream: bool = False,
                 rewrite_expect: Optional[str] = None) -> str:
    return command_text(push_argv(remote, branch, add_upstream, rewrite_expect))


def evaluate_push(args: argparse.Namespace) -> Tuple[Report, Optional[List[str]]]:
    rep = Report()
    remote = require_remote(args.remote)
    branch = validate_branch_name(args.branch)
    local_sha = rev_parse("refs/heads/" + branch)
    if local_sha is None:
        raise GuardError("local branch does not exist: %s" % branch)
    tracking_ref = "refs/remotes/%s/%s" % (remote, branch)
    remote_sha = rev_parse(tracking_ref)

    report_remote(rep, remote)
    rep.info("branch", "%s at %s" % (clean(branch), short(local_sha)))
    info = branch_map().get(branch)
    expected_merge = "refs/heads/" + branch
    target_tracks = bool(info and info.upstream_remote == remote
                         and info.upstream_merge == expected_merge)
    has_upstream = bool(info and info.upstream_ref)
    add_upstream = False
    if not has_upstream:
        add_upstream = True
    elif not target_tracks:
        rep.warn("upstream", "%s tracks %s, not %s/%s; this push will not retarget it "
                 "(repair with %s if intended)"
                 % (clean(branch), clean((info.upstream_short if info else "") or "elsewhere"),
                    clean(remote), clean(branch), upstream_command(remote, branch)))
    blocked = False

    if remote_sha is None:
        rep.info("tracking", "no remote-tracking ref %s; treat as a first push"
                 % clean(tracking_ref))
        if add_upstream:
            rep.info("upstream", "-u sets %s to track %s/%s after the push"
                     % (clean(branch), clean(remote), clean(branch)))
        argv = push_argv(remote, branch, add_upstream=add_upstream)
        rep.info("next", command_text(argv))
        return rep, argv

    state, ahead, behind = relation(local_sha, remote_sha)
    rel_text = relation_text(state, ahead, behind)
    if state == "in sync":
        rep.ok("tracking", "%s is %s with %s" % (clean(branch), rel_text, clean(tracking_ref)))
    elif state == "ahead":
        rep.info("tracking", "%s is %s %s" % (clean(branch), rel_text, clean(tracking_ref)))
    elif state == "behind":
        rep.warn("tracking", "%s is %s %s; pushing would rewind the remote and is rejected "
                 "without force; fetch and integrate first"
                 % (clean(branch), rel_text, clean(tracking_ref)))
        blocked = True
    else:
        if not args.rewrite:
            rep.warn("tracking", "%s is %s %s; a normal push is non-fast-forward and will "
                     "be rejected; fetch and integrate, or verify the rewrite and use "
                     "plan push --rewrite"
                     % (clean(branch), rel_text, clean(tracking_ref)))
            blocked = True
        else:
            rep.warn("tracking", "%s is %s %s" % (clean(branch), rel_text,
                                                 clean(tracking_ref)))
            if not rewrite_checks(rep, local_sha, remote_sha, None, strict=False):
                blocked = True
    executable: Optional[List[str]] = None
    if blocked:
        command = push_command(remote, branch, add_upstream=add_upstream)
        rep.info("blocked", "resolve the warnings above before running: " + command)
        if state == "diverged" and not args.rewrite:
            rep.info("hint", "if the divergence is a deliberate rewrite, verify it with "
                     "plan push --rewrite; never use bare --force")
    else:
        rewrite_expect = remote_sha if state == "diverged" and args.rewrite else None
        argv = push_argv(remote, branch, add_upstream=add_upstream,
                         rewrite_expect=rewrite_expect)
        rep.info("next", command_text(argv))
        if rewrite_expect is not None:
            rep.info("lease", "chains the push to the fetched remote tip %s; fetch first "
                     "and do not reuse a stale lease" % short(rewrite_expect))
        executable = argv
    return rep, executable


def cmd_plan_push(args: argparse.Namespace) -> int:
    rep, _argv = evaluate_push(args)
    return finish(rep)


def cmd_plan(args: argparse.Namespace) -> int:
    if args.plan_command == "fetch":
        return cmd_plan_fetch(args)
    if args.plan_command == "pull":
        return cmd_plan_pull(args)
    if args.plan_command == "push":
        return cmd_plan_push(args)
    raise GuardError("choose a plan command: fetch, pull or push")


# ---------------------------------------------------------------------------
# optional online management
# ---------------------------------------------------------------------------


def online_required(rep: Report, gd: str) -> bool:
    if online_enabled(gd):
        return True
    rep.fail("online", "disabled; ask the user whether to manage the local and online "
             "remote, then run remote_guard.py online enable")
    return False


def cmd_online_status(_args: argparse.Namespace) -> int:
    rep = Report()
    _top, gd = repo_info()
    if online_enabled(gd):
        rep.ok("online", "enabled; local and online remote management is active "
               "until online disable")
    else:
        rep.info("online", "disabled; planning only until the user opts in")
    return finish(rep)


def cmd_online_enable(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    if not online_enabled(gd):
        write_online_marker(gd)
        rep.ok("online", "enabled after explicit user request; local and online remote "
               "management is active until online disable")
    else:
        rep.ok("online", "already enabled; local and online remote management is active "
               "until online disable")
    update_agents_reminder(top, True, rep)
    rep.info("scope", "configured remotes of this repository, with an explicit remote and "
             "branch on every online command")
    rep.info("stop", "run remote_guard.py online disable when the user asks to stop")
    return finish(rep)


def cmd_online_disable(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    if remove_online_marker(gd):
        rep.ok("online", "disabled; remote operations again require planning and "
               "per-action authorization")
    else:
        rep.info("online", "already disabled")
    update_agents_reminder(top, False, rep)
    return finish(rep)


def cmd_online_fetch(args: argparse.Namespace) -> int:
    rep = Report()
    _top, gd = repo_info()
    if not online_required(rep, gd):
        return finish(rep)
    plan_rep, argv = evaluate_fetch(args.remote)
    run_online_git(plan_rep, argv)
    return finish(plan_rep)


def cmd_online_pull(args: argparse.Namespace) -> int:
    rep = Report()
    _top, gd = repo_info()
    if not online_required(rep, gd):
        return finish(rep)
    plan_rep, argv = evaluate_pull(args)
    if argv is None:
        plan_rep.fail("online", "not executed: pull plan is blocked")
    else:
        run_online_git(plan_rep, argv)
    return finish(plan_rep)


def cmd_online_push(args: argparse.Namespace) -> int:
    rep = Report()
    _top, gd = repo_info()
    if not online_required(rep, gd):
        return finish(rep)
    plan_rep, argv = evaluate_push(args)
    if argv is None:
        plan_rep.fail("online", "not executed: push plan is blocked")
    else:
        run_online_git(plan_rep, argv)
    return finish(plan_rep)


ONLINE_COMMANDS: Dict[str, object] = {
    "status": cmd_online_status,
    "enable": cmd_online_enable,
    "disable": cmd_online_disable,
    "fetch": cmd_online_fetch,
    "pull": cmd_online_pull,
    "push": cmd_online_push,
}


def cmd_online(args: argparse.Namespace) -> int:
    if args.online_command is None:
        raise GuardError("choose an online command: status, enable, disable, fetch, pull or push")
    return ONLINE_COMMANDS[args.online_command](args)  # type: ignore[operator]


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace) -> int:
    if args.expect is not None and not args.rewrite:
        raise GuardError("--expect requires --rewrite")
    rep = Report()
    remote = require_remote(args.remote)
    branch = validate_branch_name(args.branch)
    local_sha = rev_parse("refs/heads/" + branch)
    if local_sha is None:
        raise GuardError("local branch does not exist: %s" % branch)
    tracking_ref = "refs/remotes/%s/%s" % (remote, branch)
    remote_sha = rev_parse(tracking_ref)

    if args.rewrite:
        if remote_sha is None:
            rep.fail("rewrite", "remote-tracking ref %s is missing; fetch before verifying "
                     "a rewrite" % clean(tracking_ref))
            return finish(rep)
        verified = rewrite_checks(rep, local_sha, remote_sha, args.expect, strict=True)
        if verified and not rep.failed:
            rep.info("expected", "%s:%s" % (clean(tracking_ref), remote_sha))
            rep.info("next", push_command(remote, branch,
                                          rewrite_expect=remote_sha))
        return finish(rep)

    if remote_sha is None:
        rep.fail("sync", "remote-tracking ref %s is missing; fetch or push first"
                 % clean(tracking_ref))
    elif local_sha == remote_sha:
        rep.ok("sync", "%s matches %s at %s"
               % (clean(branch), clean(tracking_ref), short(local_sha)))
    else:
        state, ahead, behind = relation(local_sha, remote_sha)
        rep.fail("sync", "%s is %s relative to %s"
                 % (clean(branch), relation_text(state, ahead, behind),
                    clean(tracking_ref)))

    info = branch_map().get(branch)
    expected_merge = "refs/heads/" + branch
    if info is None or not info.upstream_ref:
        rep.fail("upstream", "%s has no upstream; repair with: %s"
                 % (clean(branch), upstream_command(remote, branch)))
    elif info.upstream_remote != remote or info.upstream_merge != expected_merge:
        rep.fail("upstream", "%s tracks %s/%s, not %s/%s; repair with: %s"
                 % (clean(branch),
                    clean(info.upstream_remote),
                    clean(info.upstream_merge[len("refs/heads/"):]
                          if info.upstream_merge.startswith("refs/heads/")
                          else info.upstream_merge),
                    clean(remote), clean(branch),
                    upstream_command(remote, branch)))
    else:
        rep.ok("upstream", "%s tracks %s/%s" % (clean(branch), clean(remote), clean(branch)))
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def add_fetch_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("remote", help="configured remote name")


def add_pull_arguments(parser: argparse.ArgumentParser) -> None:
    strategy = parser.add_mutually_exclusive_group(required=True)
    strategy.add_argument("--ff-only", dest="strategy", action="store_const",
                          const="ff-only", help="fast-forward only; refuse divergence")
    strategy.add_argument("--merge", dest="strategy", action="store_const",
                          const="merge", help="merge (runs git pull --no-rebase)")
    strategy.add_argument("--rebase", dest="strategy", action="store_const",
                          const="rebase", help="rebase local commits (runs git pull --rebase)")
    parser.add_argument("remote", nargs="?",
                        help="remote name (default: current branch upstream)")
    parser.add_argument("branch", nargs="?",
                        help="remote branch (default: current branch upstream)")


def add_push_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--rewrite", action="store_true",
                        help="allow a deliberate diverged rewrite with --force-with-lease")
    parser.add_argument("remote", help="configured remote name")
    parser.add_argument("branch", help="local branch name, also the remote branch name")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="remote_guard.py",
        description="inspect remotes, plan safe fetch/pull/push and run opt-in online management")
    parser.add_argument("--version", action="version", version="remote_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, remotes, tracking, worktree and config")
    sub.add_parser("inspect",
                   help="remotes, branches, ahead/behind/diverged and gone branches")

    plan = sub.add_parser("plan", help="gate a fetch, pull or push and print the command")
    psub = plan.add_subparsers(dest="plan_command")
    add_fetch_arguments(psub.add_parser("fetch", help="plan a safe pruned fetch"))
    add_pull_arguments(psub.add_parser("pull", help="gate a pull and choose an explicit strategy"))
    add_push_arguments(psub.add_parser("push", help="gate a push; --rewrite plans a pinned lease"))

    verify = sub.add_parser("verify", help="verify tracking sync or a rewrite before force push")
    verify.add_argument("--rewrite", action="store_true",
                        help="verify a diverged branch for --force-with-lease")
    verify.add_argument("--expect", metavar="OID",
                        help="with --rewrite, require remote-tracking ref to equal this full id")
    verify.add_argument("remote", help="configured remote name")
    verify.add_argument("branch", help="local branch name")

    online = sub.add_parser(
        "online", help="manage local remote state and the online remote after user opt-in")
    osub = online.add_subparsers(dest="online_command")
    osub.add_parser("status", help="show whether opt-in online management is enabled")
    osub.add_parser("enable", help="enable online management after an explicit user request")
    osub.add_parser("disable", help="stop online management immediately")
    add_fetch_arguments(osub.add_parser("fetch", help="run a gated pruned fetch"))
    add_pull_arguments(osub.add_parser("pull", help="run a gated pull"))
    add_push_arguments(osub.add_parser("push", help="run a gated push"))
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "inspect": cmd_inspect,
    "plan": cmd_plan,
    "verify": cmd_verify,
    "online": cmd_online,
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
        print("interrupted; an online git command may not have completed",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
