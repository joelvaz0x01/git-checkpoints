#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Build the GitHub release archive from the skills/ folder only.

The archive root contains the skill folders, so `skills/git-checkpoints/...`
becomes `git-checkpoints/...`. Nothing outside `skills/` is packaged.

Usage:
    python3 tools/package_skills.py --tag v1.0.0 --output dist
    python3 tools/package_skills.py --list-skills

`--list-skills` prints the skill folder names as a JSON array, which is how the
security workflow builds its per-skill audit matrix.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile
from typing import List, NoReturn

EXCLUDED_DIRS = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox"}
EXCLUDED_FILES = {".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES = (".pyc", ".pyo")
FIXED_DATE = (1980, 1, 1, 0, 0, 0)
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
DEFAULT_NAME = "git-checkpoints"


def fail(message: str) -> NoReturn:
    print("error: " + message, file=sys.stderr)
    raise SystemExit(2)


def safe_part(value: str, what: str) -> str:
    if not value or not TAG_RE.match(value):
        fail("invalid %s %r (use letters, digits, dot, underscore, plus or dash)" % (what, value))
    return value


def safe_tag(tag: str) -> str:
    return safe_part(tag, "tag")


def find_skills(root: str) -> List[str]:
    """Return the skill folder names under root/skills that contain a SKILL.md."""
    skills_dir = os.path.join(root, "skills")
    if not os.path.isdir(skills_dir):
        fail("no skills/ directory under %s" % root)
    names = []
    for name in sorted(os.listdir(skills_dir)):
        path = os.path.join(skills_dir, name)
        if os.path.islink(path):
            fail("refusing to package symlinked skill %s" % path)
        if os.path.isdir(path) and os.path.isfile(os.path.join(path, "SKILL.md")):
            names.append(name)
    if not names:
        fail("no skill folders with SKILL.md under %s" % skills_dir)
    return names


def iter_files(path: str):
    """Yield regular files below path, sorted and without cache/build junk."""
    for dirpath, dirnames, filenames in os.walk(path):
        for dirname in dirnames:
            full = os.path.join(dirpath, dirname)
            if os.path.islink(full):
                fail("refusing to package symlink %s" % full)
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
        for filename in sorted(filenames):
            if filename in EXCLUDED_FILES or filename.endswith(EXCLUDED_SUFFIXES):
                continue
            full = os.path.join(dirpath, filename)
            if os.path.islink(full):
                fail("refusing to package symlink %s" % full)
            if not os.path.isfile(full):
                fail("refusing to package non-regular file %s" % full)
            yield full


def add_file(archive: zipfile.ZipFile, path: str, arcname: str) -> None:
    info = zipfile.ZipInfo(arcname.replace(os.sep, "/"), FIXED_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o644 & 0xFFFF) << 16
    with open(path, "rb") as fh:
        archive.writestr(info, fh.read())


def build(root: str, output: str, tag: str, name: str = DEFAULT_NAME) -> str:
    safe_tag(tag)
    safe_part(name, "archive name")
    skills = find_skills(root)
    os.makedirs(output, exist_ok=True)
    zip_name = "%s-%s.zip" % (name, tag)
    zip_path = os.path.join(output, zip_name)
    fd, tmp_path = tempfile.mkstemp(prefix=zip_name + ".", suffix=".tmp", dir=output)
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for skill in skills:
                skill_dir = os.path.join(root, "skills", skill)
                for path in iter_files(skill_dir):
                    rel = os.path.relpath(path, skill_dir)
                    add_file(archive, path, os.path.join(skill, rel))
        os.replace(tmp_path, zip_path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)

    digest = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    checksum_path = zip_path + ".sha256"
    with open(checksum_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("%s  %s\n" % (digest.hexdigest(), zip_name))
    return zip_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.getcwd(), help="repository root (default: current directory)")
    parser.add_argument("--output", default="dist", help="output directory (default: dist)")
    parser.add_argument("--tag", help="release tag, e.g. v1.0.0")
    parser.add_argument("--name", default=DEFAULT_NAME, help="archive base name (default: %(default)s)")
    parser.add_argument("--list-skills", action="store_true",
                        help="print the skill folder names as JSON and exit")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    if args.list_skills:
        print(json.dumps(find_skills(root)))
        return 0
    if not args.tag:
        fail("--tag is required (or use --list-skills)")
    zip_path = build(root, os.path.abspath(args.output), args.tag, args.name)
    print(zip_path)
    print(zip_path + ".sha256")
    return 0


if __name__ == "__main__":
    sys.exit(main())
