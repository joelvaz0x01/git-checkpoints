#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""`checkpoint.py commit`: guarded message, hygiene and secrets checks, then git commit.

The allowlist in this module is deliberate: git accepts unambiguous long-option
abbreviations, so a denylist would be bypassable.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import commit_lint
from checkpoint_common import CheckpointError, draft_path, git, toplevel
from checkpoint_secrets import _render_secrets, run_secrets


# ---------------------------------------------------------------------------
# commit
# ---------------------------------------------------------------------------

_STAGE_MSG = ("stage explicitly first - whole files with `git add`, selected hunks with `git apply --cached` "
              "or `git add -p` - because the lint and secrets checks cover exactly the staged changes")
# `commit` accepts only git options that cannot change what is committed or bypass the checks. This is an
# allowlist on purpose: git accepts unambiguous abbreviations (`--no-verif`), so a denylist is bypassable.
_ALLOWED_FLAGS = frozenset((
    "--amend", "--allow-empty", "--reset-author", "--no-edit",
    "--quiet", "-q", "--verbose", "-v", "--no-status", "--status", "--no-post-rewrite",
    "--gpg-sign", "-S",
))
_ALLOWED_VALUE_PREFIXES = ("--author=", "--date=", "--gpg-sign=", "--cleanup=")
_BLOCKED_ARGS = {
    "--no-verify": "never skip hooks",
    "-n": "never skip hooks",
    "--no-gpg-sign": "never skip signing",
    "-s": "agents must not add Signed-off-by",
    "--signoff": "agents must not add Signed-off-by",
    "-m": "give the message with -F/-m of checkpoint.py, not to git",
    "--message": "give the message with -F/-m of checkpoint.py, not to git",
    "-F": "give the message with -F/-m of checkpoint.py, not to git",
    "--file": "give the message with -F/-m of checkpoint.py, not to git",
    "-a": _STAGE_MSG, "--all": _STAGE_MSG, "-i": _STAGE_MSG, "--include": _STAGE_MSG,
    "-o": _STAGE_MSG, "--only": _STAGE_MSG,
    "-p": "interactive hunk selection inside `commit` would commit hunks that were not scanned; "
          "stage them first (git add -p or git apply --cached)",
    "--patch": "interactive hunk selection inside `commit` would commit hunks that were not scanned; "
               "stage them first (git add -p or git apply --cached)",
    "--interactive": "interactive staging inside `commit` would commit hunks that were not scanned",
    "--dry-run": "it would verify the previous commit without creating a new one; use `git status` to preview",
    "-e": "it would open an editor and block a non-interactive agent",
    "--edit": "it would open an editor and block a non-interactive agent",
    "-C": "it conflicts with the linted message given by -F",
    "--reuse-message": "it conflicts with the linted message given by -F",
    "-c": "it conflicts with the linted message given by -F",
    "--reedit-message": "it conflicts with the linted message given by -F",
    "--fixup": "the message is controlled by the linted draft; make a normal checkpoint instead",
    "--squash": "the message is controlled by the linted draft; make a normal checkpoint instead",
    "--template": "the message is controlled by the linted draft",
    "--trailer": "trailers are controlled by the linted message",
}
_BLOCKED_PREFIXES = (
    ("--message", "give the message with -F/-m of checkpoint.py, not to git"),
    ("--file", "give the message with -F/-m of checkpoint.py, not to git"),
    ("--trailer", "trailers are controlled by the linted message"),
    ("--pathspec-from-file", "a pathspec file would commit files that were not scanned; stage first"),
    ("--pathspec-file-nul", "a pathspec file would commit files that were not scanned; stage first"),
    ("--reuse-message", "it conflicts with the linted message given by -F"),
    ("--reedit-message", "it conflicts with the linted message given by -F"),
    ("--fixup", "the message is controlled by the linted draft; make a normal checkpoint instead"),
    ("--squash", "the message is controlled by the linted draft; make a normal checkpoint instead"),
    ("--template", "the message is controlled by the linted draft"),
)


def _check_passthrough(extra: Sequence[str]) -> None:
    for arg in extra:
        if arg in _ALLOWED_FLAGS or arg.startswith(_ALLOWED_VALUE_PREFIXES) or re.fullmatch(r"-S\S+", arg):
            continue
        why = _BLOCKED_ARGS.get(arg)
        if why is None:
            for prefix, reason in _BLOCKED_PREFIXES:
                if arg == prefix or arg.startswith(prefix + "="):
                    why = reason
                    break
        if why is None and not arg.startswith("-"):
            why = ("paths and loose values would bypass the staged-changes checks; stage with git add / "
                   "git apply --cached (write --author=<value>, not --author <value>)")
        if why is None:
            why = ("unsupported git commit option; only --amend, --allow-empty, --reset-author, --no-edit, "
                   "--author=, --date=, --cleanup=, -S/--gpg-sign, -q/-v and --[no-]status are allowed")
        raise CheckpointError("refusing git option '%s' (%s)" % (arg, why))


# ---------------------------------------------------------------------------
# hygiene guard: things that must never be checkpointed, whatever the content
# ---------------------------------------------------------------------------

HYGIENE_DIRS = {
    "node_modules": "dependency directory", "__pycache__": "Python bytecode cache", ".venv": "virtualenv",
    "venv": "virtualenv", ".tox": "tox environment", ".mypy_cache": "tool cache", ".pytest_cache": "tool cache",
    ".gradle": "build cache", ".terraform": "Terraform provider cache",
}
HYGIENE_NAMES = (
    (".env", "environment file that usually holds credentials"),
    (".env.*", "environment file that usually holds credentials"),
    ("id_rsa", "private SSH key"), ("id_dsa", "private SSH key"), ("id_ecdsa", "private SSH key"),
    ("id_ed25519", "private SSH key"),
    ("*.p12", "keystore"), ("*.pfx", "keystore"), ("*.jks", "keystore"), ("*.keystore", "keystore"),
    (".netrc", "credentials file"), (".pgpass", "credentials file"),
    ("terraform.tfstate", "Terraform state (contains secrets)"), ("terraform.tfstate.*", "Terraform state (contains secrets)"),
    ("*.pyc", "Python bytecode"), ("*.pyo", "Python bytecode"), (".DS_Store", "OS metadata"), ("Thumbs.db", "OS metadata"),
)
HYGIENE_ALLOW_NAMES = (".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults")
DEFAULT_MAX_FILE_MB = 5


def _sizes_from_blobs(root: str, paths: Sequence[str], blobs: Dict[str, str]) -> Dict[str, int]:
    """Sizes for the blobs named by `paths`, from one `git cat-file --batch-check` process.

    Blob ids, not paths, are fed to cat-file: a path may contain a newline or a tab, and this must still
    enforce the size limit for it.
    """
    order = [p for p in paths if p in blobs]
    if not order:
        return {}
    try:
        p = subprocess.run(["git", "cat-file", "--batch-check=%(objectsize)"], cwd=root,
                           input=("\n".join(blobs[x] for x in order) + "\n").encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        return {}
    sizes: Dict[str, int] = {}
    for path, line in zip(order, p.stdout.decode("utf-8", "replace").splitlines()):
        if line.strip().isdigit():
            sizes[path] = int(line)
    return sizes


def _staged_sizes(root: str, paths: Sequence[str]) -> Dict[str, int]:
    """Sizes of the staged blobs."""
    if not paths:
        return {}
    wanted = set(paths)
    rc, out, _ = git(["ls-files", "-s", "-z"], root)
    if rc != 0:
        return {}
    blobs: Dict[str, str] = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, sep, path = rec.partition("\t")
        parts = meta.split()
        if sep and path in wanted and len(parts) >= 2:
            blobs[path] = parts[1]
    return _sizes_from_blobs(root, paths, blobs)


def _tree_sizes(root: str, rev: str, paths: Sequence[str]) -> Dict[str, int]:
    """Sizes of the blobs under `rev` for the given paths."""
    if not paths:
        return {}
    wanted = set(paths)
    rc, out, _ = git(["ls-tree", "-r", "-z", "--full-tree", rev], root)
    if rc != 0:
        return {}
    blobs: Dict[str, str] = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, sep, path = rec.partition("\t")
        parts = meta.split()
        if sep and path in wanted and len(parts) >= 3 and parts[1] == "blob":
            blobs[path] = parts[2]
    return _sizes_from_blobs(root, paths, blobs)


def _hygiene_reasons(paths: Sequence[str], sizes: Dict[str, int], conf: dict) -> List[Tuple[str, str]]:
    """Apply the hygiene rules to already-resolved paths and blob sizes."""
    import fnmatch
    allow = list(conf.get("allow_paths", []))
    block = list(conf.get("block_paths", []))
    limit = int(conf.get("max_file_mb", DEFAULT_MAX_FILE_MB)) * 1024 * 1024
    problems: List[Tuple[str, str]] = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g) for g in allow):
            continue
        reason = None
        for part in path.split("/")[:-1]:
            if part in HYGIENE_DIRS:
                reason = "%s (%s/)" % (HYGIENE_DIRS[part], part)
                break
        if reason is None and name not in HYGIENE_ALLOW_NAMES:
            for pattern, why in HYGIENE_NAMES:
                if fnmatch.fnmatchcase(name, pattern):
                    reason = why
                    break
        if reason is None and any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g) for g in block):
            reason = "blocked by block_paths in .commit-lint.json"
        if reason is None and sizes.get(path, 0) > limit:
            reason = "%.1f MB, over the %d MB limit" % (sizes[path] / 1048576.0, limit // 1048576)
        if reason:
            problems.append((path, reason))
    return problems


def hygiene_problems(root: str, conf: Optional[dict] = None) -> List[Tuple[str, str]]:
    """Staged files that should not be committed: [(path, reason)]. Deletions are always fine."""
    conf = conf or {}
    rc, out, _ = git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], root)
    paths = [x for x in out.split("\0") if x]
    return _hygiene_reasons(paths, _staged_sizes(root, paths), conf)


def committed_hygiene_problems(root: str, rev: str, parent: str, conf: Optional[dict] = None
                               ) -> List[Tuple[str, str]]:
    """Files a commit added or changed that the hygiene rules refuse: [(path, reason)].

    Used after `git commit`: a pre-commit hook can stage content after the staged
    check but before the commit is created, so the resulting commit must be checked
    in its own right.
    """
    conf = conf or {}
    if parent:
        rc, out, _ = git(["diff", "--name-only", "--diff-filter=ACMR", "-z", parent, rev], root)
    else:
        rc, out, _ = git(["ls-tree", "-r", "--name-only", "-z", "--full-tree", rev], root)
    if rc != 0:
        return []
    paths = [x for x in out.split("\0") if x]
    return _hygiene_reasons(paths, _tree_sizes(root, rev, paths), conf)


def _render_hygiene(problems: List[Tuple[str, str]], noun: str = "staged") -> str:
    lines = ["hygiene: %d %s file%s should not be checkpointed:" % (
        len(problems), noun, "" if len(problems) == 1 else "s")]
    for path, why in problems[:15]:
        lines.append("  %-44s %s" % (path if len(path) <= 44 else "..." + path[-41:], why))
    if len(problems) > 15:
        lines.append("  ... and %d more" % (len(problems) - 15))
    lines.append("Unstage them (git restore --staged <path>) and add them to .gitignore. If the project really "
                 "tracks such a file, the user can allow it in .commit-lint.json (\"allow_paths\", \"max_file_mb\").")
    return "\n".join(lines)


def _repo_config(root: str) -> dict:
    path = commit_lint.find_config(root)
    if not path:
        return {}
    try:
        return commit_lint.load_config(path)
    except commit_lint.ConfigError as e:
        raise CheckpointError(str(e))


DEFAULT_MAX_FILES_PER_COMMIT = 20
DEFAULT_MAX_LINES_PER_COMMIT = 800


def _staged_stats(root: str) -> Tuple[int, int, int]:
    """(files, insertions, deletions) for the staged diff, from one numstat call."""
    rc, out, _ = git(["diff", "--cached", "--numstat"], root)
    files = added = deleted = 0
    if rc != 0:
        return 0, 0, 0
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        files += 1
        if parts[0].isdigit():
            added += int(parts[0])
        if parts[1].isdigit():
            deleted += int(parts[1])
    return files, added, deleted


def _review_staged(root: str, conf: dict) -> None:
    """Show the size of the checkpoint and warn when it is big enough to hide several concerns."""
    files, added, deleted = _staged_stats(root)
    print("staged: %d file%s, %d insertion%s(+), %d deletion%s(-)" % (
        files, "" if files == 1 else "s", added, "" if added == 1 else "s", deleted, "" if deleted == 1 else "s"))
    max_files = int(conf.get("max_files_per_commit", DEFAULT_MAX_FILES_PER_COMMIT))
    max_lines = int(conf.get("max_lines_per_commit", DEFAULT_MAX_LINES_PER_COMMIT))
    over_files = bool(max_files) and files > max_files
    over_lines = bool(max_lines) and (added + deleted) > max_lines
    if over_files or over_lines:
        print("review warning: this checkpoint is larger than the reviewable default (%s%s%s). If it mixes "
              "independent changes, split it into a series of atomic commits (references/commit-series.md); "
              "set max_files_per_commit / max_lines_per_commit in .commit-lint.json to tune this."
              % ("%d files" % files if over_files else "",
                 " and " if over_files and over_lines else "",
                 "%d changed lines" % (added + deleted) if over_lines else ""))


def _same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.realpath(os.path.abspath(left))) == os.path.normcase(
        os.path.realpath(os.path.abspath(right)))


def add_parser(sub) -> None:
    c = sub.add_parser("commit", help="lint the message, then git commit -F it",
                       description="Checks, in order: staged changes exist, message lint (--strict --check-fixes, "
                                   ".commit-lint.json), hygiene (dependency dirs, credential files, oversized "
                                   "files), gitleaks if installed; then runs `git commit -F -`. Extra git options "
                                   "go after `--`, e.g. `-- -S`. Refuses --no-verify, -s/--signoff, --trailer and "
                                   "amending a tagged commit.")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("-F", "--file", help="message file, preferably the draft-path ('-' reads stdin); "
                                        "warns when it is not the draft path")
    g.add_argument("-m", "--message", help="message text")
    c.add_argument("--if-changes", action="store_true",
                   help="exit 0 without committing when nothing is staged (for automatic checkpoints)")


def cmd_commit(a: argparse.Namespace, extra: List[str]) -> int:
    root = toplevel()
    _check_passthrough(extra)
    if "--amend" in extra:
        rc, out, _ = git(["tag", "--points-at", "HEAD"])
        if rc == 0 and out.strip():
            raise CheckpointError("refusing to amend HEAD: it carries tag(s) %s" % ", ".join(out.split()))

    if a.message is not None:
        text = a.message
        msg_file = None
    else:
        msg_file = a.file
        if msg_file == "-":
            text = commit_lint.decode_message(sys.stdin.buffer.read())
        else:
            try:
                with open(msg_file, "rb") as fh:
                    text = commit_lint.decode_message(fh.read())  # BOM / UTF-16 safe (Windows PowerShell)
            except OSError:
                raise CheckpointError("cannot read message file %s" % msg_file)

    if "--allow-empty" not in extra and "--amend" not in extra and git(["diff", "--cached", "--quiet"], root)[0] == 0:
        if a.if_changes:
            print("nothing staged: no checkpoint needed")
            return 0
        print("checkpoint: nothing is staged, so there is nothing to commit. Stage the files first "
              "(git add <paths>), or use --if-changes to treat this as a no-op.")
        return 1

    print("== staged change ==")
    expected_draft = draft_path(root)
    if msg_file and msg_file != "-" and not _same_path(msg_file, expected_draft):
        print("warning: message file %s is not the draft path from `checkpoint.py draft-path` (%s). "
              "Write agent drafts there; this file was read and is left in place."
              % (msg_file, expected_draft))
    try:
        conf = _repo_config(root)
    except CheckpointError:
        conf = {}  # the linter below reports the broken config precisely, once
    _review_staged(root, conf)

    print("== lint message ==")
    lint_rc = commit_lint.main(["--strict", "--check-fixes", "--message=" + text])
    if lint_rc == 1:
        print("checkpoint: message rejected; nothing was committed. Fix it and run again.")
        return 1
    if lint_rc != 0:  # 2: the linter could not run (bad .commit-lint.json, bad input) - not a verdict on the message
        print("checkpoint: the linter could not run (configuration or input error, see above); "
              "nothing was committed.")
        return 2

    print("== hygiene ==")
    problems = hygiene_problems(root, conf)
    if problems:
        print(_render_hygiene(problems))
        print("checkpoint: nothing was committed (hygiene).")
        return 1
    print("ok: no dependency/build directories, credential files or oversized files staged")

    # Remember exactly what was scanned. After `git commit`, the new tree must still be that tree; a pre-commit
    # hook that stages extra content would otherwise slip unscanned bytes into the commit.
    rc, old_head, _ = git(["rev-parse", "--verify", "HEAD"], root)
    old_head = old_head.strip() if rc == 0 else ""
    rc, scanned_tree, _ = git(["write-tree"], root)
    scanned_tree = scanned_tree.strip() if rc == 0 else ""

    print("== secrets ==")
    sres = run_secrets(root, "staged")
    print(_render_secrets(sres, brief=True))
    if sres.status in ("leaks", "error"):
        print("checkpoint: nothing was committed (secrets scan: %s)." % sres.status)
        return 1

    print("== git commit ==")
    sys.stdout.flush()
    try:
        p = subprocess.run(["git", "commit", "-F", "-"] + extra, input=text.encode("utf-8"))
    except OSError as e:
        raise CheckpointError("cannot run git: %s" % e)
    if p.returncode != 0:
        print("checkpoint: git commit failed (exit %d); a hook may have rejected it." % p.returncode)
        return 1

    rc, new_head, _ = git(["rev-parse", "--verify", "HEAD"], root)
    new_head = new_head.strip() if rc == 0 else ""
    if not new_head or new_head == old_head:
        print("checkpoint: git commit reported success but HEAD did not move (dry run or a hook?); "
              "no checkpoint was created.")
        return 1

    if scanned_tree:
        rc, committed_tree, _ = git(["rev-parse", "HEAD^{tree}"], root)
        if rc == 0 and committed_tree.strip() != scanned_tree:
            print("checkpoint: the commit was created, but a hook changed the staged content during the commit. "
                  "Re-scanning the new commit before trusting it...")
            hproblems = committed_hygiene_problems(root, "HEAD", old_head, conf)
            if hproblems:
                print(_render_hygiene(hproblems, noun="committed"))
                print("checkpoint: the commit EXISTS but a hook added content the hygiene rules refuse; "
                      "do not push it. Fix the content and amend or revert it as the user decides.")
                return 1
            rescan = run_secrets(root, "range", (old_head + "..HEAD") if old_head else "HEAD", use_cache=False)
            print(_render_secrets(rescan))
            if rescan.status in ("leaks", "error"):
                print("checkpoint: the commit EXISTS but was NOT verified clean; do not push it. Fix the content "
                      "and amend or revert it as the user decides.")
                return 1

    print("== verify HEAD ==")
    rc = commit_lint.main(["--commit", "HEAD", "--strict", "--check-fixes"])
    if rc != 0:
        print("checkpoint: the commit was created but its stored message does not pass the linter "
              "(a hook may have rewritten it). Do not push it; fix the message before continuing.")
        return 1

    if msg_file and msg_file != "-" and _same_path(msg_file, expected_draft):
        # Remove only the skill's own draft, and only after the checkpoint is fully verified.
        try:
            os.remove(msg_file)
        except OSError:
            pass

    sys.stdout.flush()
    subprocess.run(["git", "show", "--stat", "--oneline", "HEAD"])
    return 0
