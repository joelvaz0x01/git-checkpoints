#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""checkpoint.py - cross-platform helpers for the git-checkpoints skill.

Python 3.8+, standard library only, no shell needed (works the same on Linux,
macOS and Windows). Subcommands:

  commit         lint a commit message, then `git commit -F` it, with guard rails
  gates          list candidate build/test/lint commands found in the repository
                 (read-only: nothing is executed)
  release-check  verify a release: preconditions (--stage pre), the version bump
                 before committing (--stage bump) and the final commit + tag
                 (--stage final). Read-only.
  release-notes  print one version's complete changelog section, for a release
                 description; --output writes it to a file. Read-only by default.
  secrets        scan for secrets with gitleaks - only if gitleaks is installed;
                 scoped to the smallest target (staged changes by default),
                 cached, output redacted
  draft-path     print the ABSOLUTE path of the commit-message draft (safe for any file-writing tool)
  doctor         one-call environment check (git identity, signing, hooks, gitleaks)
  install-hook   install/remove the commit-msg hook that runs the linter
  agent-rules    write the skill's rules into AGENTS.md, CLAUDE.md, GEMINI.md, ...

The implementation lives in the `checkpoint_*` modules next to this file; this
module only defines the command line and dispatches to them.

Exit codes: 0 ok, 1 check failed / commit refused, 2 usage or environment error.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional, Sequence

import commit_lint
import checkpoint_agents
import checkpoint_commit
import checkpoint_gates
import checkpoint_release
import checkpoint_secrets
from checkpoint_common import CheckpointError

__version__ = "1.0.0"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

MODULES = (checkpoint_commit, checkpoint_gates, checkpoint_release, checkpoint_secrets, checkpoint_agents)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="checkpoint.py",
        description="Cross-platform helpers for the git-checkpoints skill (no shell, standard library only).",
    )
    ap.add_argument("--version", action="version", version="checkpoint %s" % __version__)
    sub = ap.add_subparsers(dest="cmd", metavar="{commit,gates,release-check,release-notes,secrets,doctor,"
                                                   "draft-path,install-hook,agent-rules}")
    sub.required = True
    for module in MODULES:
        module.add_parser(sub)
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    commit_lint.use_safe_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: List[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "commit":
            return checkpoint_commit.cmd_commit(a, extra)
        if extra:
            raise CheckpointError("unexpected arguments after '--'")
        handlers = {"gates": checkpoint_gates.cmd_gates,
                    "release-check": checkpoint_release.cmd_release_check,
                    "release-notes": checkpoint_release.cmd_release_notes,
                    "secrets": checkpoint_secrets.cmd_secrets,
                    "doctor": checkpoint_agents.cmd_doctor,
                    "draft-path": checkpoint_agents.cmd_draft_path,
                    "install-hook": checkpoint_agents.cmd_install_hook,
                    "agent-rules": checkpoint_agents.cmd_agent_rules}
        return handlers[a.cmd](a)
    except CheckpointError as e:
        print("checkpoint: %s" % e, file=sys.stderr)
        return 2


def run_cli() -> None:
    """Entry point: a reader that closes the pipe early (`... | head`) is not an error."""
    try:
        sys.exit(main())
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # silence the flush at shutdown
        except (OSError, ValueError):
            pass
        sys.exit(1)


if __name__ == "__main__":
    run_cli()
