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

ENV = dict(os.environ,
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


def make_token():
    rnd = random.Random(7)  # generated at runtime so this file never contains a secret-looking literal
    return "ghp_" + "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(36))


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

