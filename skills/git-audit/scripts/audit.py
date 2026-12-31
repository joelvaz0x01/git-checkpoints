#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""Mandatory local-repository preflight audit, optional explicit secret scans and safe Git runner.

`preflight` reads `.git` metadata and the working tree with Python only: it
never runs `git`, a hook, a filter, a diff/merge driver, a pager or a config
command. `secrets` runs that preflight first and refuses to scan a failing
repository. `run` runs the same preflight and only then executes Git with
hardened flags, disabled hooks and a fixed environment.

Usage:
    audit.py preflight [--root PATH] [--git-version X.Y.Z] [--json]
    audit.py secrets --scanner betterleaks|gitleaks [...]
    audit.py run [--root PATH] [--git-version X.Y.Z] -- <git args...>

Exit status: 0 okay, 1 failed preflight / leaks / scan error, 2 usage or
environment error. `run` returns Git's own exit status after a clean preflight.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import List, Optional

import audit_preflight
import audit_secrets

VERSION = "1.0.0"


def _discover(root: str) -> audit_preflight.PreflightResult:
    try:
        return audit_preflight.preflight(root)
    except ValueError as exc:
        raise audit_secrets.AuditError(str(exc)) from exc


def render_preflight(res: audit_preflight.PreflightResult) -> str:
    width = max([len(c.name) for c in res.checks] + [4])
    lines = ["repository: %s" % res.root,
             "git dir:    %s" % (res.git_dir or "(none)"),
             "common dir: %s%s" % (res.common_dir or "(none)",
                                   " (bare)" if res.bare else "")]
    for check in res.checks:
        detail = (": " + check.detail) if check.detail else ""
        lines.append("%-4s %-3s %-*s%s" % (check.level, check.vector, width, check.name, detail))
    failed = sum(1 for c in res.checks if c.level == "FAIL")
    warned = sum(1 for c in res.checks if c.level == "warn")
    lines.append("")
    lines.append("RESULT: %s (%d failed, %d warning%s)"
                 % ("FAIL" if failed else "ok", failed, warned, "" if warned == 1 else "s"))
    return "\n".join(lines)


def preflight_json(res: audit_preflight.PreflightResult) -> str:
    return json.dumps({
        "root": res.root,
        "git_dir": res.git_dir,
        "common_dir": res.common_dir,
        "bare": res.bare,
        "failed": res.failed,
        "warned": res.warned,
        "checks": [{"level": c.level, "vector": c.vector, "name": c.name, "detail": c.detail}
                   for c in res.checks],
        "vectors": audit_preflight.VECTORS,
    }, indent=2)


def cmd_preflight(a: argparse.Namespace) -> int:
    root = os.path.abspath(a.root or os.getcwd())
    try:
        res = audit_preflight.preflight(root, a.git_version)
    except ValueError as exc:
        raise audit_secrets.AuditError(str(exc)) from exc
    print(preflight_json(res) if a.json else render_preflight(res))
    return 1 if res.failed else 0


def cmd_run(a: argparse.Namespace) -> int:
    git_args: List[str] = list(a.git_args)
    if git_args and git_args[0] == "--":
        git_args.pop(0)
    if git_args and git_args[0] == "git":
        git_args.pop(0)
    if not git_args:
        raise audit_secrets.AuditError("run needs a Git command, e.g. `audit.py run -- status`")
    root = os.path.abspath(a.root or os.getcwd())
    res = _discover(root)
    if res.failed:
        failed = [c for c in res.checks if c.level == "FAIL"]
        print("repository preflight failed; Git was not run:", file=sys.stderr)
        for check in failed:
            print("  %s %s: %s" % (check.vector, check.name, check.detail), file=sys.stderr)
        return 1
    if res.warned and not a.quiet:
        warned = sum(1 for c in res.checks if c.level == "warn")
        print("preflight: %d warning%s; run `audit.py preflight` for details"
              % (warned, "" if warned == 1 else "s"), file=sys.stderr)
    cmd = ["git", "--no-pager",
           "-c", "core.fsmonitor=false",
           "-c", "diff.external=",
           "-c", "core.pager=cat",
           "-c", "core.askPass=",
           "-c", "core.hooksPath=" + os.devnull] + git_args
    env = audit_secrets.hardened_git_env()
    try:
        proc = subprocess.run(cmd, cwd=root, env=env)
    except OSError as exc:
        raise audit_secrets.AuditError("cannot run git: %s" % exc) from exc
    return proc.returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="audit.py",
        description="local-repository preflight audit, optional explicit secret scans, and a safe Git runner")
    parser.add_argument("--version", action="version", version="audit.py " + VERSION)
    sub = parser.add_subparsers(dest="command")

    pf = sub.add_parser("preflight",
                        help="filesystem-only local-Git attack-surface audit (never runs git or hooks)")
    pf.add_argument("--root", help="repository directory (default: current directory)")
    pf.add_argument("--git-version", metavar="X.Y.Z",
                    help="Git version to check against known local-Git CVEs")
    pf.add_argument("--json", action="store_true", help="machine-readable JSON output")
    pf.set_defaults(func=cmd_preflight)

    audit_secrets.add_parser(sub)

    run = sub.add_parser("run",
                         help="run the preflight, then execute Git with hardened flags and hooks disabled")
    run.add_argument("--root", help="repository directory (default: current directory)")
    run.add_argument("--git-version", metavar="X.Y.Z",
                     help="Git version to check against known local-Git CVEs")
    run.add_argument("--quiet", action="store_true", help="do not print the preflight warning summary")
    run.add_argument("git_args", nargs=argparse.REMAINDER,
                     help="Git arguments; write `-- status` (a leading `git` is accepted too)")
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except audit_secrets.AuditError as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted; nothing was written", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
