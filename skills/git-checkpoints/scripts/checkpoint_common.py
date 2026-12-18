#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""Shared primitives for the git-checkpoints helper modules.

`checkpoint.py` is the command-line entry point; this module holds the pieces
every other helper needs: the usage-error type, the git runner, repository
discovery, UTF-8 file reading and the small report object used by read-only
checks.
"""
from __future__ import annotations

import json
import os
import subprocess
from typing import List, Optional, Sequence, Tuple


class CheckpointError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], cwd: Optional[str] = None, input_bytes: Optional[bytes] = None):
    try:
        p = subprocess.run(["git"] + list(args), cwd=cwd, input=input_bytes,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise CheckpointError("cannot run git: %s" % e)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def toplevel(cwd: Optional[str] = None) -> str:
    rc, out, _ = git(["rev-parse", "--show-toplevel"], cwd)
    if rc != 0:
        raise CheckpointError("not inside a git repository")
    return os.path.normpath(out.strip())


def draft_path(root: str) -> str:
    """The absolute path of the commit-message draft for the worktree rooted at `root`."""
    rc, out, _ = git(["rev-parse", "--git-path", "CHECKPOINT_MSG"], root)  # relative to `root` because of cwd=root
    if rc != 0 or not out.strip():
        raise CheckpointError("cannot locate the git directory")
    path = out.strip()
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(root, path))


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return None


DOC_FILES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "DEVELOPMENT.md", "README.md", "docs/DEVELOPMENT.md")


class Report:
    def __init__(self) -> None:
        self.rows: List[Tuple[str, str, str]] = []

    def add(self, level: str, name: str, detail: str = "") -> None:
        self.rows.append((level, name, detail))

    ok = lambda self, n, d="": self.add("ok", n, d)  # noqa: E731
    fail = lambda self, n, d="": self.add("FAIL", n, d)  # noqa: E731
    warn = lambda self, n, d="": self.add("warn", n, d)  # noqa: E731
    info = lambda self, n, d="": self.add("info", n, d)  # noqa: E731

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _, _ in self.rows)


def finish(rep: Report, as_json: bool = False) -> int:
    """Print a report and return the process status: 1 if any check failed, else 0."""
    if as_json:
        print(json.dumps({"ok": not rep.failed, "checks": [
            {"level": l, "check": n, "detail": d} for l, n, d in rep.rows]}, indent=2))
    else:
        for level, name, detail in rep.rows:
            print("%-5s %s%s" % (level, name, ": " + detail if detail else ""))
        fails = sum(1 for l, _, _ in rep.rows if l == "FAIL")
        warns = sum(1 for l, _, _ in rep.rows if l == "warn")
        print("\nRESULT: %s (%d failed, %d warning%s)" % ("FAIL" if fails else "ok", fails, warns,
                                                          "" if warns == 1 else "s"))
    return 1 if rep.failed else 0
