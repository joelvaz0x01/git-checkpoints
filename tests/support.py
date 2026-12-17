#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Shared fixtures for the skill test suites.

Each test module imports the pieces it needs from here; the modules themselves
stay small and focused on one command or concern. Tests are grouped in one
package per skill under tests/, and repo-wide contracts stay at the top.

Run from the repository root:  python3 -m unittest discover -s tests -p "test_*.py"
Needs Python 3.8+ and git; writes only to temp dirs.
"""
import os
import random
import shutil
import string
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKILLS = os.path.join(ROOT, "skills")
AGENTS = os.path.join(ROOT, ".agents")
TOOLS = os.path.join(ROOT, "tools")


def skill(name):
    """The folder of one published skill under skills/."""
    return os.path.join(SKILLS, name)


SKILL = skill("git-checkpoints")
SCRIPTS = os.path.join(SKILL, "scripts")
CP = os.path.join(SCRIPTS, "checkpoint.py")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)
import checkpoint  # noqa: E402,F401  (the entry point, for build_parser and public names)
import checkpoint_agents  # noqa: E402,F401
import checkpoint_commit  # noqa: E402,F401
import checkpoint_common  # noqa: E402,F401
import checkpoint_gates  # noqa: E402,F401
import checkpoint_release  # noqa: E402,F401
import checkpoint_secrets  # noqa: E402,F401

ENV = dict(os.environ, GITLEAKS_BIN="/nonexistent/gitleaks",  # hermetic: never pick up a real scanner by accident
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
           GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="T",
           GIT_COMMITTER_EMAIL="t@example.com", PYTHONDONTWRITEBYTECODE="1")

MSG = "feat(app): add the first module\n\nWhy: bootstrap.\nTested manually.\n"
OK_MSG = "chore(app): add the file\n\nWhy: test.\nTested manually.\n"


def run(cmd, cwd, input_text=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=dict(ENV, **(env or {})), input=input_text, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True)


def git(cwd, *args):
    return run(["git"] + list(args), cwd)


def cp(cwd, *args, input_text=None, env=None):
    return run([sys.executable, CP] + list(args), cwd, input_text, env)


class Repo(unittest.TestCase):
    """Base: a fresh git repository in a temp dir."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        git(self.tmp, "init", "-q", "-b", "main")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def commit_all(self, msg="chore: init"):
        git(self.tmp, "add", "-A")
        r = git(self.tmp, "commit", "-q", "-m", msg)
        self.assertEqual(r.returncode, 0, r.stderr)

    def head(self):
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()


def make_token():
    rnd = random.Random(7)  # generated at runtime so this file never contains a secret-looking literal
    return "ghp_" + "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(36))


REAL_GITLEAKS = os.environ.get("GITLEAKS_TEST_BIN") or shutil.which("gitleaks")


STUB = textwrap.dedent("""
    import json, os, sys, time
    args = sys.argv[1:]
    if os.environ.get("STUB_LOG"):
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(json.dumps(args) + "\\n")
    if args and args[0] == "version":
        print(os.environ.get("STUB_VERSION", "8.30.1")); sys.exit(0)
    if args and args[-1] == "--help":
        if args[0] == "git" and os.environ.get("STUB_LEGACY") == "1":
            print('Error: unknown command "git" for "gitleaks"', file=sys.stderr); sys.exit(1)
        import re
        m = re.match(r"(\\d+)\\.(\\d+)\\.(\\d+)", os.environ.get("STUB_VERSION", "8.30.1"))
        v = tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
        caps = ["--exit-code", "--redact", "--log-opts"]
        if v >= (8, 4, 0) or args[0] != "protect":
            pass
        else:
            caps.remove("--log-opts")
        if v >= (8, 13, 0):
            caps += ["--baseline-path", "--no-banner"]
        if v >= (8, 16, 2):
            caps.append("--no-color")
        print(" ".join(caps)); sys.exit(0)
    if args and args[0] == "git" and os.environ.get("STUB_LEGACY") == "1":
        print('Error: unknown command "git" for "gitleaks"', file=sys.stderr); sys.exit(1)
    report = None
    for i, a in enumerate(args):
        if a in ("-r", "--report-path"):
            report = args[i + 1]
    code = int(args[args.index("--exit-code") + 1]) if "--exit-code" in args else 1
    mode = os.environ.get("STUB_MODE", "clean")
    if mode == "sleep":
        time.sleep(30)
    if mode == "error":
        print("FTL unable to load gitleaks config", file=sys.stderr); sys.exit(1)
    if mode == "badreport":
        if report:
            open(report, "w").write("this is not json")
        sys.exit(code)
    if mode == "many":
        if report:
            json.dump([{"RuleID": "generic-api-key", "File": "f%d.py" % i, "StartLine": i + 1, "Commit": "",
                        "Fingerprint": "f%d.py:generic-api-key:%d" % (i, i + 1)} for i in range(25)], open(report, "w"))
        sys.exit(code)
    if mode == "leaks":
        if report:
            json.dump([{"RuleID": "github-pat", "File": "cfg.py", "StartLine": 3, "Commit": "abcdef1234567890",
                        "Fingerprint": "cfg.py:github-pat:3", "Secret": "SENTINEL-SECRET-VALUE-123",
                        "Match": "token = SENTINEL-SECRET-VALUE-123",
                        "Description": "GitHub PAT"}], open(report, "w"))
        sys.exit(code)
    if report:
        open(report, "w").write("[]")
""")
