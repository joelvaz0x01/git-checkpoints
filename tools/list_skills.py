#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""List the skill folders under skills/ as a JSON array.

The security workflow uses this to build one audit job per skill, so a new
folder needs no workflow edit. A folder counts as a skill when it holds a
SKILL.md. A symlinked folder is refused: the audit and the skills.sh installer
would each follow it somewhere this repository does not control.

Usage:
    python3 tools/list_skills.py [--root <path>]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import List, NoReturn

SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def fail(message: str) -> NoReturn:
    print("error: " + message, file=sys.stderr)
    raise SystemExit(2)


def find_skills(root: str) -> List[str]:
    """Return the sorted skill folder names under root/skills."""
    skills_dir = os.path.join(root, "skills")
    if not os.path.isdir(skills_dir):
        fail("no skills/ directory under %s" % root)
    names = []
    for name in sorted(os.listdir(skills_dir)):
        path = os.path.join(skills_dir, name)
        if os.path.islink(path):
            fail("refusing to list symlinked skill %s" % path)
        if os.path.isdir(path) and os.path.isfile(os.path.join(path, "SKILL.md")):
            if not SKILL_NAME_RE.match(name):
                fail("invalid skill folder name %r; use letters, digits, '.', '_' or '-'" % name)
            names.append(name)
    if not names:
        fail("no skill folders with SKILL.md under %s" % skills_dir)
    return names


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.getcwd(), help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    print(json.dumps(find_skills(os.path.abspath(args.root))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
