#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""bundle_guard.py - plan and verify git bundles without writing or importing them.

A git bundle packs objects and refs into one file for offline transfer or
backup. A bundle is ref-based: `git bundle create` exports refs and the
history reachable from them, not arbitrary commits. It is untrusted data that
carries no config, hooks, reflogs, worktrees or untracked files. This helper
is read-only: it plans what a create would export and verifies an existing
bundle. It never creates, clones, fetches or unbundles, and never reaches the
network.

Commands
    doctor              git version, repository state and existing bundles
    plan <rev>...       refs, commits and risks before git bundle create
    verify <bundle>     inspect an existing bundle before importing it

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
OID_RE = re.compile(r"^[0-9a-f]{40,64}$")
MAX_BUNDLE_BYTES = 512 * 1024 * 1024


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
        raise GuardError("invalid revision or rev-list argument: %r" % value)
    return value


def validate_bundle_path(value: str) -> str:
    if not value or value.startswith("-") or CONTROL_RE.search(value) or "\n" in value:
        raise GuardError("invalid bundle path: %r" % value)
    path = os.path.abspath(value)
    try:
        st = os.lstat(path)
    except OSError as e:
        raise GuardError("cannot read bundle %s: %s" % (value, e.strerror or e))
    if stat.S_ISLNK(st.st_mode):
        raise GuardError("refusing symlinked bundle %s" % value)
    if not stat.S_ISREG(st.st_mode):
        raise GuardError("not a regular file: %s" % value)
    return path


def classify_ref(ref: str) -> Optional[str]:
    """Why a ref is worth warning about when exported, or None for a plain ref."""
    if ref == "HEAD" or ref.startswith("refs/heads/") or ref.startswith("refs/tags/"):
        return None
    if ref.startswith("refs/remotes/"):
        return "remote-tracking ref"
    if ref == "refs/stash":
        return "stash ref"
    if ref.startswith("refs/notes/"):
        return "notes ref"
    if ref.startswith("refs/bisect/"):
        return "bisect ref"
    return "ref outside refs/heads and refs/tags"


def all_refs() -> List[Tuple[str, str]]:
    rc, out, err = git_text(["for-each-ref", "--format=%(objectname) %(refname)"])
    if rc != 0:
        raise GuardError("cannot list refs: " + (err.strip() or "exit %d" % rc))
    refs: List[Tuple[str, str]] = []
    for line in out.splitlines():
        sha, _sep, ref = line.partition(" ")
        if OID_RE.match(sha) and ref:
            refs.append((sha, ref))
    return refs


def ref_name(spec: str) -> Optional[str]:
    rc, out, _ = git_text(["rev-parse", "--symbolic-full-name", "--verify", "--quiet", spec])
    name = out.strip() if rc == 0 else ""
    if not name:
        return None
    if name == "HEAD" or name.startswith("refs/"):
        return name
    return None


def split_range(spec: str) -> List[str]:
    """The positive revision(s) of a rev-list range argument."""
    if "..." in spec:
        left, _sep, right = spec.partition("...")
        return [part for part in (left, right) if part]
    if ".." in spec:
        _left, _sep, right = spec.partition("..")
        return [right or "HEAD"]
    return [spec]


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


def bundle_capabilities() -> Tuple[bool, str]:
    rc, out, err = git_text(["bundle", "-h"])
    text = out + err
    missing = [word for word in ("create", "verify", "list-heads", "unbundle")
               if word not in text]
    if rc != 0 or missing:
        return False, "git bundle lacks: " + (", ".join(missing) or "usable help")
    return True, "create, verify, list-heads and unbundle"


def report_existing_bundles(rep: Report, top: Optional[str]) -> None:
    if top is None:
        rep.info("bundles", "bare repository; working tree top not scanned")
        return
    found: List[str] = []
    try:
        names = sorted(os.listdir(top))
    except OSError as e:
        rep.warn("bundles", "cannot list %s: %s" % (top, e.strerror or e))
        return
    for name in names:
        if not name.endswith(".bundle"):
            continue
        path = os.path.join(top, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            rep.warn("bundle", "%s is a symlink; skipped" % name)
        elif stat.S_ISREG(st.st_mode):
            found.append("%s (%s)" % (name, human_size(st.st_size)))
    if found:
        for entry in found:
            rep.info("bundle", entry)
    else:
        rep.info("bundles", "no *.bundle files in the working tree top")


def cmd_doctor(_args: argparse.Namespace) -> int:
    rep = Report()
    top, gd = repo_info()
    version = git_version()
    where = top if top else "bare repository (%s)" % gd
    rep.ok("git", "%s at %s" % (version_text(version), where))
    supported, detail = bundle_capabilities()
    if supported:
        rep.ok("bundle", "git bundle supports " + detail)
    else:
        rep.fail("bundle", detail)
    branch = current_branch()
    head = rev_parse("HEAD")
    if head is None:
        rep.warn("HEAD", "no commits yet; there is nothing to bundle")
    elif branch:
        rep.info("HEAD", "%s on %s" % (short(head), branch))
    else:
        rep.warn("HEAD", "detached at %s; export a branch or tag, not HEAD" % short(head))
    if is_shallow():
        rep.warn("shallow", "shallow repository: history is truncated and a bundle "
                 "carries only what is local")
    else:
        rep.ok("shallow", "no")
    refs = all_refs()
    counts: Dict[str, int] = {"heads": 0, "tags": 0, "remote": 0, "other": 0}
    for _sha, ref in refs:
        if ref.startswith("refs/heads/"):
            counts["heads"] += 1
        elif ref.startswith("refs/tags/"):
            counts["tags"] += 1
        elif ref.startswith("refs/remotes/"):
            counts["remote"] += 1
        else:
            counts["other"] += 1
    rep.info("refs", "%d branch(es), %d tag(s), %d remote-tracking, %d other"
             % (counts["heads"], counts["tags"], counts["remote"], counts["other"]))
    report_existing_bundles(rep, top)
    rep.info("scope", "a bundle carries objects and refs only; no config, hooks, "
             "reflogs, worktrees or untracked files")
    return finish(rep)


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def report_exported_ref(rep: Report, ref: str, sha: str) -> None:
    rep.info("ref", "%s %s" % (short(sha), ref))
    reason = classify_ref(ref)
    if reason:
        rep.warn("expose", "%s is a %s and would be exported" % (ref, reason))


def cmd_plan(args: argparse.Namespace) -> int:
    rep = Report()
    top, _gd = repo_info()
    revs = [validate_rev(rev) for rev in args.revs]
    if not revs and not args.all:
        raise GuardError("nothing to export: give at least one revision or --all")
    rev_args = list(revs) + (["--all"] if args.all else [])
    rep.info("operation", "git bundle create")
    rc, out, err = git_text(["rev-list", "--count"] + rev_args)
    if rc != 0:
        raise GuardError("git cannot resolve these rev-list arguments: "
                         + (err.strip() or "exit %d" % rc))
    try:
        commits = int(out.strip() or "0")
    except ValueError:
        raise GuardError("git rev-list returned a non-numeric count: %r" % out.strip())
    rc, obj_out, err = git_text(["rev-list", "--objects"] + rev_args)
    if rc != 0:
        raise GuardError("cannot count objects: " + (err.strip() or "exit %d" % rc))
    objects = len(obj_out.splitlines())
    rep.info("commits", "%d commit(s), %d object(s)" % (commits, objects))

    rc, boundary_out, err = git_text(["rev-list", "--boundary"] + rev_args)
    if rc != 0:
        raise GuardError("cannot read the range boundary: " + (err.strip() or "exit %d" % rc))
    prerequisites = [line[1:].split(" ", 1)[0] for line in boundary_out.splitlines()
                     if line.startswith("-")]
    prerequisites = [sha for sha in prerequisites if OID_RE.match(sha)]
    if prerequisites:
        shown = ", ".join(short(sha) for sha in prerequisites[:5])
        more = " ..." if len(prerequisites) > 5 else ""
        rep.info("prerequisites", "%d commit(s): %s%s; the receiving repository must "
                 "already have them" % (len(prerequisites), shown, more))
    else:
        rep.info("prerequisites", "none; the bundle records a complete history")

    exported = 0
    if args.all:
        for sha, ref in all_refs():
            report_exported_ref(rep, ref, sha)
            exported += 1
        head = rev_parse("HEAD")
        if head:
            rep.info("HEAD", "%s is included by --all" % short(head))
    for spec in revs:
        tokens = split_range(spec)
        for token in tokens:
            if token.startswith("^"):
                rep.info("excluded", token[1:])
                continue
            name = ref_name(token)
            if name is None:
                rep.warn("revision", "%s names no ref; git bundle create exports refs, "
                         "not arbitrary commits" % token)
                continue
            sha = rev_parse(token)
            report_exported_ref(rep, name, sha or "?")
            exported += 1

    blocked = False
    if exported == 0:
        rep.warn("refs", "no ref would be exported; git bundle create refuses an "
                 "empty bundle")
        blocked = True
    if commits == 0:
        rep.warn("commits", "no commits selected; git bundle create refuses an "
                 "empty bundle")
        blocked = True
    if is_shallow():
        rep.warn("shallow", "shallow repository: history is truncated and the bundle "
                 "can only carry what is local")
    branch = current_branch()
    if top is not None and branch is None and rev_parse("HEAD"):
        rep.info("HEAD", "detached at %s; name a branch or tag to export it"
                 % short(rev_parse("HEAD")))

    parts = ["git", "bundle", "create", "repo.bundle"] + revs
    if args.all:
        parts.append("--all")
    command = " ".join(shlex.quote(part) for part in parts)
    if blocked:
        rep.info("blocked", "resolve the warnings above before creating: " + command)
    else:
        rep.info("next", command)
        rep.info("note", "replace repo.bundle with the output path you want")
    return finish(rep)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def parse_verify(text: str) -> Tuple[List[str], bool, Optional[str]]:
    """(prerequisites, complete, hash algorithm) from `git bundle verify` output."""
    prerequisites: List[str] = []
    complete = False
    algorithm: Optional[str] = None
    requires = False
    for line in text.splitlines():
        if re.match(r"^The bundle requires (?:this ref|these \d+ refs):$", line):
            requires = True
            continue
        if requires:
            match = re.match(r"^([0-9a-f]{40,64})\b", line)
            if match:
                prerequisites.append(match.group(1))
                continue
            requires = False
        if line.startswith("The bundle records a complete history"):
            complete = True
        match = re.match(r"^The bundle uses this hash algorithm:\s*(\S+)", line)
        if match:
            algorithm = match.group(1)
    return prerequisites, complete, algorithm


def list_heads(path: str) -> List[Tuple[str, str]]:
    rc, out, _err = git_text(["bundle", "list-heads", path])
    heads: List[Tuple[str, str]] = []
    if rc != 0:
        return heads
    for line in out.splitlines():
        sha, _sep, ref = line.partition(" ")
        if OID_RE.match(sha) and ref:
            heads.append((sha, ref))
    return heads


def first_error(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("error:"):
            return stripped
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def cmd_verify(args: argparse.Namespace) -> int:
    rep = Report()
    repo_info()
    path = validate_bundle_path(args.bundle)
    size = os.lstat(path).st_size
    rep.info("file", "%s (%s)" % (path, human_size(size)))
    if size > MAX_BUNDLE_BYTES:
        rep.warn("size", "bundle is larger than %s; verify and import only if you "
                 "trust the source" % human_size(MAX_BUNDLE_BYTES))
    rc, out, err = git_text(["bundle", "verify", path])
    heads = list_heads(path)
    for sha, ref in heads:
        rep.info("tip", "%s %s" % (short(sha), ref))
        reason = classify_ref(ref)
        if reason:
            rep.warn("tip", "%s is a %s" % (ref, reason))
    if rc == 0:
        rep.ok("verify", "%s is okay" % os.path.basename(path))
        prerequisites, complete, algorithm = parse_verify(out)
        if complete:
            rep.ok("history", "complete; no prerequisite commits")
        else:
            shown = ", ".join(short(sha) for sha in prerequisites[:5])
            more = " ..." if len(prerequisites) > 5 else ""
            rep.info("prerequisites", "%d commit(s): %s%s"
                     % (len(prerequisites), shown, more))
            rep.warn("prerequisites", "the receiving repository must already have "
                     "these commits before fetch or clone")
        if algorithm:
            rep.info("hash", algorithm)
        if not heads:
            rep.warn("tips", "the bundle lists no refs")
        rep.info("trust", "a bundle is untrusted data; review the tips before importing "
                 "and isolate history you do not trust")
        if complete:
            rep.info("next", "git clone %s <dir>" % shlex.quote(path))
        else:
            branch = next((ref for _sha, ref in heads if ref.startswith("refs/heads/")),
                          None)
            if branch is None and heads and heads[0][1] == "HEAD":
                branch = "HEAD"
            if branch:
                rep.info("next", "git fetch %s %s:refs/heads/imported"
                         % (shlex.quote(path), branch))
                rep.info("note", "fills refs/heads/imported in a repository that has the "
                         "prerequisites; choose another destination ref if you prefer")
            elif heads:
                rep.info("next", "git fetch %s %s"
                         % (shlex.quote(path), heads[0][1]))
            else:
                rep.info("next", "git fetch %s HEAD" % shlex.quote(path))
        return finish(rep)
    detail = first_error(err or out) or "git bundle verify exited %d" % rc
    rep.fail("verify", detail)
    missing = re.findall(r"^error:\s+([0-9a-f]{40,64})\s*$", err, re.M)
    for sha in missing:
        rep.info("missing", "%s (prerequisite commit)" % sha)
    if "lacks these prerequisite commits" in err:
        rep.info("hint", "this repository lacks the prerequisites; verify in a clone "
                 "that has them, or fetch the prerequisites first")
    return finish(rep)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bundle_guard.py",
        description="plan and verify git bundles without writing or importing them")
    parser.add_argument("--version", action="version", version="bundle_guard.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="environment, refs and existing bundle files")

    plan = sub.add_parser("plan", help="refs, commits and risks before git bundle create")
    plan.add_argument("revs", nargs="*", metavar="rev",
                      help="refs or rev-list arguments to export (ranges are allowed)")
    plan.add_argument("--all", action="store_true",
                      help="export every ref, including remotes, stash and notes")

    verify = sub.add_parser("verify", help="inspect an existing bundle before importing it")
    verify.add_argument("bundle", help="path to the bundle file")
    return parser


COMMANDS: Dict[str, object] = {
    "doctor": cmd_doctor,
    "plan": cmd_plan,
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
