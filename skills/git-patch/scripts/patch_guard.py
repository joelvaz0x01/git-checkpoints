#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""patch_guard.py - plan, inspect and gate local Git patch series.

A patch series is a set of files exchanged by hand: `git format-patch` writes
mailbox patches that `git am` records as commits with their author, date and
message, while a raw diff from `git diff` is applied with `git apply` without
making commits. This helper is read-only: it previews a format-patch series,
inspects and checks existing patch files, and gates `git am --continue`. It
never writes a patch, never runs format-patch, am or apply, and never reaches
the network.

Commands
    doctor                  git version, tools, config, worktree and am state
    plan <range>            commits and risks before git format-patch
    verify <patch>...       inspect and check patch files before applying them
    check                   gate git am --continue while conflicts remain

Exit status: 0 ok, 1 check failed, 2 usage or environment error.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import stat
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
UNMERGED_RE = re.compile(r"^(\d{6}) ([0-9a-f]+) (\d)\t(.*)$")
MARKER_PATTERNS = ("^<<<<<<< ", "^>>>>>>> ", r"^\|\|\|\|\|\|\| ")
MAILBOX_FROM_RE = re.compile(r"^From ([0-9a-f]{7,64}) Mon Sep 17 00:00:00 2001[ \t\r]*$", re.M)
COVER_SUBJECT_RE = re.compile(r"\[[^\]]*\b0/\d+\]")
COVER_FILE_RE = re.compile(r"^\d{4}-cover-letter\.patch$")
DIFF_START_RE = re.compile(r"^(?:diff --git |--- |\+\+\+ |@@ )", re.M)
SPECIAL_MODE_RE = re.compile(
    r"(?m)^(?:index [0-9a-f]+\.\.[0-9a-f]+|(?:new|deleted) file mode|new mode|old mode) "
    r"(120000|160000)\b")
MAX_PATCH_BYTES = 64 * 1024 * 1024
MAX_SERIES_BYTES = 64 * 1024 * 1024
MAX_PARSE_BYTES = 4 * 1024 * 1024
MAX_LIST = 20
PATCH_TOOLS = ("format-patch", "am", "apply", "range-diff", "patch-id")
OTHER_OPERATIONS = (
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
    ("rebase-merge", "rebase"),
)


class GuardError(Exception):
    """Environment or usage problem; exit status 2."""


class AmState:
    def __init__(self, number: str, total: str, subject: str) -> None:
        self.number = number
        self.total = total
        self.subject = subject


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


def git_text(args: Sequence[str], stdin: Optional[bytes] = None) -> Tuple[int, str, str]:
    rc, out, err = git(args, stdin=stdin)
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


def current_branch() -> Optional[str]:
    rc, out, _ = git_text(["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if rc == 0 and out.strip() else None


def short(sha: Optional[str]) -> str:
    return sha[:12] if sha else "?"


def is_shallow() -> bool:
    rc, out, _ = git_text(["rev-parse", "--is-shallow-repository"])
    return rc == 0 and out.strip() == "true"


def human_size(size: int) -> str:
    if size < 1024:
        return "%d B" % size
    if size < 1024 * 1024:
        return "%.1f KiB" % (size / 1024.0)
    if size < 1024 ** 3:
        return "%.1f MiB" % (size / (1024.0 * 1024.0))
    return "%.1f GiB" % (size / (1024.0 ** 3))


def validate_rev(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid revision or range: %r" % value)
    return value


def validate_patch_path(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid patch path: %r" % value)
    path = os.path.abspath(value)
    try:
        st = os.lstat(path)
    except OSError as e:
        raise GuardError("cannot read patch %s: %s" % (value, e.strerror or e))
    if stat.S_ISLNK(st.st_mode):
        raise GuardError("refusing symlinked patch %s" % value)
    if not stat.S_ISREG(st.st_mode):
        raise GuardError("not a regular file: %s" % value)
    return path


def read_patch_bytes(path: str, limit: Optional[int] = None) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read() if limit is None else fh.read(limit)
    except OSError as e:
        raise GuardError("cannot read patch %s: %s" % (path, e.strerror or e))


def read_state_file(path: str, limit: int = 65536) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
    except OSError:
        return None
    return data.decode("utf-8", "replace")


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


def changed_paths(sha: str) -> List[str]:
    rc, out, err = git(["diff-tree", "--root", "--no-commit-id", "--name-only",
                        "--no-renames", "-r", "-z", sha])
    if rc != 0:
        raise GuardError("cannot list files in %s: %s"
                         % (short(sha), err.decode("utf-8", "replace").strip() or "exit %d" % rc))
    return [p.decode("utf-8", "replace") for p in out.split(b"\0") if p]


# ---------------------------------------------------------------------------
# operation state
# ---------------------------------------------------------------------------


def am_state() -> Optional[AmState]:
    """The current git am state, or None. A rebase --apply is not an am."""
    state_dir = os.path.join(git_dir(), "rebase-apply")
    if not os.path.isfile(os.path.join(state_dir, "applying")):
        return None
    number = (read_state_file(os.path.join(state_dir, "next"), 64) or "?").strip() or "?"
    total = (read_state_file(os.path.join(state_dir, "last"), 64) or "?").strip() or "?"
    subject = ""
    info = read_state_file(os.path.join(state_dir, "info")) or ""
    for line in info.splitlines():
        if line.startswith("Subject:"):
            subject = line[len("Subject:"):].strip()
            break
    if not subject:
        final = read_state_file(os.path.join(state_dir, "final-commit")) or ""
        for line in final.splitlines():
            if line.strip():
                subject = line.strip()
                break
    return AmState(number, total, subject or "(no subject)")


def other_operations() -> List[str]:
    gd = git_dir()
    found: List[str] = []
    for marker, label in OTHER_OPERATIONS:
        if os.path.exists(os.path.join(gd, marker)) and label not in found:
            found.append(label)
    state_dir = os.path.join(gd, "rebase-apply")
    if os.path.isdir(state_dir) and not os.path.isfile(os.path.join(state_dir, "applying")):
        if "rebase" not in found:
            found.append("rebase")
    return found


def diff_is_empty(cached: bool = True) -> bool:
    args = ["diff", "--quiet"] + (["--cached"] if cached else []) + ["--"]
    rc, _out, err = git(args)
    if rc == 0:
        return True
    if rc == 1:
        return False
    raise GuardError("cannot read the %s diff: %s"
                     % ("index" if cached else "worktree", err.decode("utf-8", "replace").strip()
                        or "exit %d" % rc))


# ---------------------------------------------------------------------------
# conflict state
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
    rc, out, err = git(["ls-files", "-u", "-z"])
    if rc != 0:
        raise GuardError("cannot list unmerged paths: "
                         + (err.decode("utf-8", "replace").strip() or "exit %d" % rc))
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
# tools and patch files
# ---------------------------------------------------------------------------


def tool_capabilities() -> Tuple[bool, str]:
    missing = []
    for name in PATCH_TOOLS:
        _rc, out, err = git_text([name, "-h"])
        if "usage:" not in (out + err).lower():
            missing.append(name)
    if missing:
        return False, "git lacks: " + ", ".join(missing)
    return True, "format-patch, am, apply, range-diff and patch-id"


def am_has_empty_option() -> bool:
    _rc, out, err = git_text(["am", "-h"])
    return "--empty" in (out + err)


def patch_kind(data: bytes) -> str:
    text = data.decode("utf-8", "replace")
    if MAILBOX_FROM_RE.search(text) or (text.startswith("From ")
                                        and re.search(r"^(?:From|Subject):", text, re.M)):
        return "mailbox"
    if "diff --git " in text or DIFF_START_RE.search(text):
        return "diff"
    return "unknown"


def parse_mailbox(text: str) -> List[Tuple[str, str, str]]:
    """(commit sha, subject, author) for each format-patch message in text."""
    matches = list(MAILBOX_FROM_RE.finditer(text))
    messages: List[Tuple[str, str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        lines = text[match.end():end].splitlines()
        if lines and not lines[0].strip():
            lines = lines[1:]
        subject = ""
        author = ""
        i = 0
        while i < len(lines):
            line = lines[i]
            if not line:
                break
            if line.startswith("Subject:"):
                subject = line[len("Subject:"):].strip()
                i += 1
                while i < len(lines) and (lines[i].startswith(" ") or lines[i].startswith("\t")):
                    subject = (subject + " " + lines[i].strip()).strip()
                    i += 1
                continue
            if line.startswith("From:"):
                author = line[len("From:"):].strip()
            i += 1
        messages.append((match.group(1), subject or "(no subject)", author))
    return messages


def parse_numstat(text: str) -> List[Tuple[str, str, str]]:
    rows: List[Tuple[str, str, str]] = []
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            rows.append((parts[0], parts[1], parts[2]))
    return rows


def error_lines(text: str, limit: int = 3) -> List[str]:
    found: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("error:"):
            found.append(stripped)
            if len(found) >= limit:
                return found
    if found:
        return found
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return [stripped]
    return []


def first_error(text: str) -> str:
    found = error_lines(text, 1)
    return found[0] if found else ""


def combined_patch_bytes(paths: Sequence[str]) -> bytes:
    chunks: List[bytes] = []
    for path in paths:
        data = read_patch_bytes(path)
        if not data.endswith(b"\n"):
            data += b"\n"
        chunks.append(data)
    return b"".join(chunks)


def run_apply_check(extra: Sequence[str], paths: Sequence[str],
                    combined: Optional[bytes]) -> Tuple[int, str, str]:
    """Run git apply --check; for several files check them as one ordered series."""
    if len(paths) == 1:
        return git_text(["apply"] + list(extra) + ["--", paths[0]])
    if combined is not None:
        return git_text(["apply"] + list(extra) + ["-"], stdin=combined)
    combined_rc = 0
    out_parts: List[str] = []
    err_parts: List[str] = []
    for path in paths:
        rc, out, err = git_text(["apply"] + list(extra) + ["--", path])
        out_parts.append(out)
        err_parts.append(err)
        if rc != 0:
            combined_rc = rc
            break
    return combined_rc, "\n".join(out_parts), "\n".join(err_parts)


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
    supported, detail = tool_capabilities()
    if supported:
        rep.ok("tools", detail)
    else:
        rep.fail("tools", detail)
    state = am_state()
    if state:
        rep.warn("am in progress", "patch %s/%s %s; run check before continuing"
                 % (state.number, state.total, state.subject))
    else:
        others = other_operations()
        if others:
            rep.warn("operation in progress", "%s; finish or abort it before applying patches"
                     % ", ".join(others))
        else:
            rep.ok("state", "no git am or other operation in progress")
    head = rev_parse("HEAD")
    branch = current_branch()
    if head is None:
        rep.warn("HEAD", "no commits yet; format-patch has nothing to export")
    elif branch:
        rep.info("branch", branch)
    else:
        rep.warn("branch", "detached HEAD; git am commits belong to no branch")
    if top is None:
        rep.warn("worktree", "bare repository; git am and git apply need a work tree, "
                 "format-patch still works")
    else:
        dirty = dirty_paths()
        if dirty:
            rep.warn("worktree", "%d uncommitted path(s); commit or stash before git am"
                     % len(dirty))
        else:
            rep.ok("worktree", "clean")
    rep.info("am.threeWay", config_get("am.threeWay") or "unset (git default: off; git am -3 enables)")
    rep.info("apply.whitespace", config_get("apply.whitespace") or "unset (git default: warn)")
    rep.info("format.signOff", config_get("format.signOff") or "unset (git default: off)")
    rep.info("format.outputDirectory",
             config_get("format.outputDirectory") or "unset (patches go to the current directory)")
    rep.info("commit.gpgsign", config_get("commit.gpgsign") or "unset")
    if am_has_empty_option():
        rep.ok("features", "git am supports --empty=stop|drop|keep")
    else:
        rep.warn("features", "this git am lacks --empty; empty patches stop and need "
                 "--allow-empty or --skip")
    if is_shallow():
        rep.warn("shallow", "shallow repository: history is truncated; export only local commits")
    return finish(rep)


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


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
    if args.limit < 1:
        raise GuardError("--limit must be at least 1")
    if not args.spec and not args.root:
        raise GuardError("give a revision range, a since commit, or --root")
    if rev_parse("HEAD") is None:
        raise GuardError("no commits yet; nothing to export")
    rep = Report()
    top, _gd = repo_info()
    if args.root:
        target = validate_rev(args.spec) if args.spec else "HEAD"
        rev_args = [target]
        command_parts = ["git", "format-patch", "-o", "patches", "--root", target]
    else:
        spec = validate_rev(args.spec)
        if ".." in spec or spec.endswith(("^!", "^@")):
            rev_args = [spec]
        else:
            # A single commit is <since>: commits leading to HEAD but not to it.
            rev_args = [spec + "..HEAD"]
        command_parts = ["git", "format-patch", "-o", "patches", spec]

    rc, out, err = git_text(["rev-list", "--reverse", "--no-merges"] + rev_args)
    if rc != 0:
        raise GuardError("cannot resolve %s: %s"
                         % (" ".join(rev_args), err.strip() or "exit %d" % rc))
    commits = [line.strip() for line in out.splitlines() if line.strip()]
    rc, out, err = git_text(["rev-list", "--min-parents=2"] + rev_args)
    if rc != 0:
        raise GuardError("cannot list merge commits: " + (err.strip() or "exit %d" % rc))
    merges = [line.strip() for line in out.splitlines() if line.strip()]

    head = rev_parse("HEAD")
    branch = current_branch()
    rep.ok("target", "HEAD at %s on %s" % (short(head), branch or "detached HEAD"))
    rep.info("operation", "git format-patch")
    if not commits:
        rep.warn("commits", "no commits selected; git format-patch would write no patches")
    else:
        rep.info("commits", "%d commit(s) selected" % len(commits))
    rows = describe_many(commits)
    for sha, date, title in rows[: args.limit]:
        rep.info("commit", "%s %s %s" % (short(sha), date, title))
    if len(rows) > args.limit:
        rep.info("commit", "... and %d more; raise --limit" % (len(rows) - args.limit))
    if merges:
        shown = ", ".join(short(sha) for sha in merges[:5])
        more = " ..." if len(merges) > 5 else ""
        rep.warn("merge commit", "%d merge commit(s) are skipped by format-patch: %s%s; "
                 "use git bundle for full history with merges" % (len(merges), shown, more))
    for sha, _date, title in rows:
        if not changed_paths(sha):
            rep.warn("empty patch", "%s (%s) changes no files; git am stops on an empty "
                     "patch unless --empty or --allow-empty is used" % (short(sha), title))
    dirty = dirty_paths() if top else []
    if dirty:
        rep.warn("worktree", "%d uncommitted path(s); format-patch exports commits only, "
                 "so local changes are not included" % len(dirty))
    if is_shallow():
        rep.warn("shallow", "shallow repository: history is truncated; the series can "
                 "only export local commits")

    if not commits:
        rep.info("blocked", "no commits selected; nothing to export")
    else:
        command = " ".join(shlex.quote(part) for part in command_parts)
        rep.info("next", command)
        rep.info("note", "replace patches with the output directory you want; the helper "
                 "writes nothing")
    return finish(rep)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    top, _gd = repo_info()
    if top is None:
        raise GuardError("verify needs a work tree; bare repositories cannot check a patch")
    paths = [validate_patch_path(value) for value in args.patches]

    state = am_state()
    state_bad = False
    if state:
        state_bad = True
        rep.fail("state", "git am in progress (patch %s/%s); finish or abort it before "
                 "verifying or applying more patches" % (state.number, state.total))
    else:
        others = other_operations()
        if others:
            state_bad = True
            rep.fail("state", "%s in progress; finish or abort it before verifying patches"
                     % ", ".join(others))
    dirty = dirty_paths()
    if dirty:
        rep.warn("worktree", "%d uncommitted path(s); git am needs a clean tree and "
                 "git apply --check sees the worktree" % len(dirty))

    kinds: Dict[str, str] = {}
    covers: List[str] = []
    symlink_line: Optional[str] = None
    submodule_line: Optional[str] = None
    total_size = 0
    for raw, path in zip(args.patches, paths):
        st = os.lstat(path)
        total_size += st.st_size
        label = os.path.basename(path)
        rep.info("file", "%s (%s)" % (label, human_size(st.st_size)))
        if st.st_size > MAX_PATCH_BYTES:
            rep.warn("size", "%s is larger than %s; verify and apply only if you trust "
                     "the source" % (label, human_size(MAX_PATCH_BYTES)))
        data = read_patch_bytes(path, MAX_PARSE_BYTES)
        kind = patch_kind(data)
        kinds[path] = kind
        text = data.decode("utf-8", "replace")
        for mode in SPECIAL_MODE_RE.findall(text):
            if mode == "120000" and symlink_line is None:
                symlink_line = "mode 120000 in %s" % label
            elif mode == "160000" and submodule_line is None:
                submodule_line = "mode 160000 in %s" % label
        if kind == "mailbox":
            blocks = parse_mailbox(text)
            if st.st_size > MAX_PARSE_BYTES:
                rep.info("truncated", "%s: read the first %s for headers and subjects"
                         % (label, human_size(MAX_PARSE_BYTES)))
            if blocks:
                for sha, subject, _author in blocks[:MAX_LIST]:
                    rep.info("message", "%s: %s %s" % (label, short(sha), subject))
                if len(blocks) > MAX_LIST:
                    rep.info("message", "%s: ... and %d more" % (label, len(blocks) - MAX_LIST))
            else:
                rep.info("format", "%s: mailbox headers do not carry git format-patch "
                         "commit lines" % label)
            if COVER_FILE_RE.match(label) or any(COVER_SUBJECT_RE.search(subject)
                                                  for _sha, subject, _author in blocks):
                covers.append(path)
                rep.warn("cover letter", "%s is a cover letter, not a commit patch; "
                         "omit it from git am" % label)
        elif kind == "diff":
            rep.info("format", "%s: raw diff; no author or commit message is recorded" % label)
        else:
            rep.info("format", "%s: no recognizable patch header; git apply --check will "
                     "report it" % label)

    rc, out, err = git_text(["apply", "--numstat", "--"] + paths)
    if rc != 0:
        rep.info("diffstat", "not available: " + (first_error(err or out) or "exit %d" % rc))
    else:
        rows = parse_numstat(out)
        changed: List[str] = []
        adds = 0
        dels = 0
        binary = 0
        for added, deleted, path in rows:
            if path not in changed:
                changed.append(path)
            if added == "-" or deleted == "-":
                binary += 1
                continue
            try:
                adds += int(added)
                dels += int(deleted)
            except ValueError:
                pass
        detail = "%d file(s), +%d/-%d" % (len(changed), adds, dels)
        if binary:
            detail += ", %d binary" % binary
        rep.info("diffstat", detail)
        if binary:
            rep.warn("binary", "%d binary file(s); binary diffs are opaque, review them "
                     "before applying" % binary)
    rc, out, err = git_text(["apply", "--summary", "--"] + paths)
    if rc == 0:
        summary_lines = [line.strip() for line in out.splitlines() if line.strip()]
        for line in summary_lines[:MAX_LIST]:
            rep.info("change", line)
            if "mode 120000" in line or "=> 120000" in line:
                symlink_line = line
            elif "mode 160000" in line or "=> 160000" in line:
                submodule_line = line
        if len(summary_lines) > MAX_LIST:
            rep.info("change", "... and %d more" % (len(summary_lines) - MAX_LIST))
    elif rc != 0 and err.strip():
        rep.info("summary", "not available: " + (first_error(err or out) or "exit %d" % rc))
    if symlink_line:
        rep.warn("symlink", "patch creates or changes a symbolic link: " + symlink_line)
    if submodule_line:
        rep.warn("submodule", "patch creates or changes a submodule: " + submodule_line)

    combined = None
    if len(paths) > 1:
        if total_size <= MAX_SERIES_BYTES:
            combined = combined_patch_bytes(paths)
        else:
            rep.warn("size", "the series is larger than %s; checking each file on its own "
                     "may fail for dependent patches" % human_size(MAX_SERIES_BYTES))
    check_rc, check_out, check_err = run_apply_check(["--check"], paths, combined)
    if check_rc == 0:
        if len(paths) == 1:
            rep.ok("check", "applies cleanly to the current tree")
        elif combined is None:
            rep.ok("check", "%d patch file(s) apply cleanly on their own "
                   "(series too large to combine)" % len(paths))
        else:
            rep.ok("check", "%d patch file(s) apply cleanly in order" % len(paths))
    else:
        detail = first_error(check_err or check_out) or "git apply --check exited %d" % check_rc
        rep.fail("check", detail)
        seen = {detail}
        for line in error_lines(check_err or check_out, 5):
            if line not in seen:
                seen.add(line)
                rep.info("error", line)
        rev_rc, _rev_out, _rev_err = run_apply_check(["--reverse", "--check"], paths, combined)
        if rev_rc == 0:
            rep.info("already applied", "the reverse check passes; the patch appears to be "
                     "applied (git apply -R reverses it)")
        else:
            rep.info("hint", "check the base commit and conflicting paths; git am -3 can "
                     "fall back to a three-way merge when the base blobs are present")

    if check_rc == 0 and not state_bad:
        kinds_set = set(kinds.values())
        if "mailbox" in kinds_set and "diff" in kinds_set:
            rep.warn("mixed", "inputs mix mailbox patches and raw diffs; apply them separately")
        elif "mailbox" in kinds_set:
            am_args = [raw for raw, path in zip(args.patches, paths) if path not in covers]
            if am_args:
                rep.info("next", "git am " + " ".join(shlex.quote(p) for p in am_args))
            else:
                rep.info("next", "cover letter only; nothing to apply with git am")
        elif "diff" in kinds_set:
            rep.info("next", "git apply " + " ".join(shlex.quote(p) for p in args.patches))
    rep.info("trust", "patches are untrusted data; review every path and run builds or tests "
             "only in an isolated tree")
    return finish(rep)


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def cmd_check(_args: argparse.Namespace) -> int:
    rep = Report()
    top, _gd = repo_info()
    if top is None:
        raise GuardError("check needs a work tree; bare repositories have no git am state")
    state = am_state()
    if not state:
        others = other_operations()
        if others:
            rep.fail("state", "no git am in progress; %s is in progress" % ", ".join(others))
        else:
            rep.fail("state", "no git am in progress")
        return finish(rep)
    rep.ok("state", "git am in progress")
    rep.info("patch", "%s/%s %s" % (state.number, state.total, state.subject))
    rep.info("inspect", "git am --show-current-patch=diff")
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
            rep.warn("staged changes", "none; git am --continue fails with 'No changes'. "
                     "Resolve the patch and git add its paths, or use `git am --allow-empty` "
                     "to record an empty patch, `git am --skip` to drop it, or `git am --abort` "
                     "to stop")
        else:
            rep.info("next", "GIT_EDITOR=true git am --continue")
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patch_guard.py",
        description="plan, inspect and gate local Git patch series without writing or applying them")
    parser.add_argument("--version", action="version", version="patch_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, config, tools and any operation in progress")

    plan = sub.add_parser("plan", help="commits and risks before git format-patch")
    plan.add_argument("spec", nargs="?", metavar="range",
                      help="revision range, or a since commit up to HEAD")
    plan.add_argument("--root", action="store_true",
                      help="export history up to range or HEAD, like git format-patch --root")
    plan.add_argument("--limit", type=int, default=20,
                      help="maximum commits to list (default 20)")

    verify = sub.add_parser("verify", help="inspect patch files before git am or git apply")
    verify.add_argument("patches", nargs="+", metavar="patch",
                        help="patch files in apply order")

    sub.add_parser("check", help="gate git am --continue while conflicts or markers remain")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
    "verify": cmd_verify,
    "check": cmd_check,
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
