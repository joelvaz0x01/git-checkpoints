#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Verify that downloaded security badge artifacts contain only expected files.

The publish job runs this before copying badges onto the generated `badges`
branch. Only regular JSON badge files for the repository's current skills are
accepted; symlinks, extra files, missing files and malformed badges fail.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from typing import List, Set

import list_skills

PROVIDER_FILES = ("gen.json", "socket.json", "snyk.json")
EXPECTED_LABELS = {
    "gen.json": "Gen Agent Trust Hub",
    "socket.json": "Socket",
    "snyk.json": "Snyk",
}
ALLOWED_MESSAGES = frozenset(("pass", "warn", "fail", "pending", "unknown"))
ALLOWED_COLORS = frozenset(("brightgreen", "yellow", "red", "lightgrey"))
MAX_BADGE_BYTES = 16384


class BadgeArtifactError(Exception):
    """The badge artifact tree is not exactly the expected generated files."""


def expected_files(skills: List[str]) -> Set[str]:
    return {os.path.join(skill, name).replace(os.sep, "/")
            for skill in skills for name in PROVIDER_FILES}


def verify_badges(root: str, skills: List[str]) -> List[str]:
    if os.path.islink(root) or not os.path.isdir(root):
        raise BadgeArtifactError("badge artifact directory is missing or a symlink: %s" % root)
    expected = expected_files(skills)
    found: Set[str] = set()
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in dirs:
            path = os.path.join(base, name)
            if os.path.islink(path):
                raise BadgeArtifactError("symlinked badge artifact path: %s" % path)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel not in skills:
                raise BadgeArtifactError("unexpected badge artifact directory: %s" % rel)
        for name in files:
            path = os.path.join(base, name)
            if os.path.islink(path):
                raise BadgeArtifactError("symlinked badge artifact file: %s" % path)
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise BadgeArtifactError("badge artifact is not a regular file: %s" % path)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel not in expected:
                raise BadgeArtifactError("unexpected badge artifact file: %s" % rel)
            if os.path.getsize(path) > MAX_BADGE_BYTES:
                raise BadgeArtifactError("badge artifact is too large: %s" % rel)
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError, UnicodeError) as exc:
                raise BadgeArtifactError("cannot read badge artifact %s: %s" % (rel, exc))
            name = os.path.basename(rel)
            if (not isinstance(data, dict) or type(data.get("schemaVersion")) is not int
                    or data.get("schemaVersion") != 1
                    or not all(isinstance(data.get(key), str) for key in ("label", "message", "color"))):
                raise BadgeArtifactError("not a shields endpoint badge: %s" % rel)
            if (data["label"] != EXPECTED_LABELS[name]
                    or data["message"] not in ALLOWED_MESSAGES
                    or data["color"] not in ALLOWED_COLORS):
                raise BadgeArtifactError("unexpected badge values: %s" % rel)
            found.add(rel)
    missing = sorted(expected - found)
    if missing:
        raise BadgeArtifactError("missing badge artifact file(s): %s" % ", ".join(missing))
    return sorted(found)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", help="downloaded badge artifact directory")
    parser.add_argument("--repo-root", default=os.getcwd(), help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    try:
        skills = list_skills.find_skills(os.path.abspath(args.repo_root))
        found = verify_badges(args.root, skills)
    except BadgeArtifactError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print("verified %d badge file(s) for %d skill(s)" % (len(found), len(skills)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
