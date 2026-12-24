#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""`checkpoint.py release-check` and `release-notes`: version sources, changelog
sections, release stages and the notes used as a release description.

`release-check` is read-only: it reports failures and never bumps a version or
creates a tag. `release-notes` prints or atomically writes one version section.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import tempfile
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import commit_lint
from checkpoint_common import CheckpointError, Report, finish, git, read_text, toplevel
from checkpoint_secrets import _secrets_hint


# ---------------------------------------------------------------------------
# release-check
# ---------------------------------------------------------------------------

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "poetry.lock", "uv.lock",
             "composer.lock", "bun.lockb", "bun.lock")
CHANGELOGS = ("CHANGELOG.md", "CHANGELOG", "CHANGES.md", "NEWS.md", "HISTORY.md", "RELEASES.md",
              "docs/CHANGELOG.md")
DEFAULT_BRANCHES = ("main", "master", "trunk", "develop")


def _semver_key(v: str):
    m = SEMVER_RE.match(v)
    if not m:
        return None
    pre = m.group(4)
    ids = []
    if pre:
        for part in pre.split("."):
            ids.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    # a release (no prerelease) sorts after any prerelease of the same core
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1 if not pre else 0, ids)


def _core(v: str) -> Tuple[int, ...]:
    m = re.match(r"v?(\d+(?:\.\d+)*)", v.strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def _pad(t: Tuple[int, ...], n: int = 4) -> Tuple[int, ...]:
    return tuple(t) + (0,) * (n - len(t))


@dataclass
class Source:
    path: str
    kind: str
    version: str


def _toml_value(text: str, sections: Sequence[str], key: str) -> Optional[str]:
    cur = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[([^\[\]]+)\]\s*(#.*)?$", s)
        if m:
            cur = m.group(1).strip()
            continue
        if cur in sections:
            m = re.match(r"^%s\s*=\s*[\"']([^\"']+)[\"']" % re.escape(key), s)
            if m:
                return m.group(1)
    return None


def find_sources(root: str) -> List[Source]:
    """Detect where the project's own version lives (root-level files only)."""
    out: List[Source] = []

    def rd(rel: str) -> Optional[str]:
        return read_text(os.path.join(root, rel))

    t = rd("CMakeLists.txt")
    if t is not None:
        t = re.sub(r"(?m)^\s*#.*$", "", t)
        m = re.search(r"\bproject\s*\(\s*[^)]*?\bVERSION\s+([0-9]+(?:\.[0-9]+){0,3})", t, re.I | re.S)
        if m:
            out.append(Source("CMakeLists.txt", "cmake", m.group(1)))
    t = rd("package.json")
    if t is not None:
        try:
            data = json.loads(t)
        except ValueError:
            data = {}
        v = data.get("version") if isinstance(data, dict) else None
        if isinstance(v, str):
            out.append(Source("package.json", "node", v))
        lock = rd("package-lock.json")
        if lock is not None:
            try:
                data = json.loads(lock)
            except ValueError:
                data = {}
            v = data.get("version") if isinstance(data, dict) else None
            if isinstance(v, str):
                out.append(Source("package-lock.json", "node-lock", v))
    t = rd("pyproject.toml")
    if t is not None:
        v = _toml_value(t, ("project", "tool.poetry"), "version")
        if v:
            out.append(Source("pyproject.toml", "python", v))
    t = rd("setup.cfg")
    if t is not None:
        v = _toml_value(t, ("metadata",), "version")
        if v is None:
            m = re.search(r"(?ms)^\[metadata\].*?^version\s*=\s*([0-9][^\s#]*)", t)
            v = m.group(1) if m else None
        if v:
            out.append(Source("setup.cfg", "python", v))
    for rel in _glob_python_version_files(root):
        t = rd(rel)
        m = re.search(r"(?m)^__version__\s*=\s*[\"']([^\"']+)[\"']", t or "")
        if m:
            out.append(Source(rel, "python", m.group(1)))
    t = rd("Cargo.toml")
    if t is not None:
        v = _toml_value(t, ("package", "workspace.package"), "version")
        if v:
            out.append(Source("Cargo.toml", "rust", v))
            name = _toml_value(t, ("package",), "name")
            lock = rd("Cargo.lock")
            if lock and name:
                for block in lock.split("[[package]]"):
                    if re.search(r'(?m)^name\s*=\s*"%s"\s*$' % re.escape(name), block):
                        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', block)
                        if m:
                            out.append(Source("Cargo.lock", "rust-lock", m.group(1)))
                        break
    t = rd("vcpkg.json")
    if t is not None:
        try:
            data = json.loads(t)
        except ValueError:
            data = {}
        if isinstance(data, dict):
            for key in ("version", "version-semver", "version-string"):
                if isinstance(data.get(key), str):
                    out.append(Source("vcpkg.json", "vcpkg", data[key]))
                    break
    t = rd("conanfile.py")
    if t is not None:
        m = re.search(r"(?m)^\s*version\s*=\s*[\"']([^\"']+)[\"']", t)
        if m:
            out.append(Source("conanfile.py", "conan", m.group(1)))
    t = rd("Doxyfile")
    if t is not None:
        m = re.search(r"(?m)^PROJECT_NUMBER\s*=\s*\"?([^\"\n#]*?)\"?\s*$", t)
        if m and m.group(1):
            out.append(Source("Doxyfile", "doxygen", m.group(1)))
    t = rd("meson.build")
    if t is not None:
        m = re.search(r"\bproject\s*\([^)]*?version\s*:\s*['\"]([^'\"]+)['\"]", t, re.S)
        if m:
            out.append(Source("meson.build", "meson", m.group(1)))
    t = rd("gradle.properties")
    if t is not None:
        m = re.search(r"(?m)^version\s*=\s*(\S+)", t)
        if m:
            out.append(Source("gradle.properties", "gradle", m.group(1)))
    t = rd("Chart.yaml")
    if t is not None:
        m = re.search(r"(?m)^version:\s*[\"']?([^\s\"'#]+)", t)
        if m:
            out.append(Source("Chart.yaml", "helm", m.group(1)))
    for rel in ("VERSION", "version.txt"):
        t = rd(rel)
        if t is not None and t.strip() and SEMVER_RE.match(t.strip().lstrip("vV")):
            out.append(Source(rel, "file", t.strip()))
    return out


def _glob_python_version_files(root: str) -> List[str]:
    found = []
    for base in ("", "src"):
        d = os.path.join(root, base)
        if not os.path.isdir(d):
            continue
        for pkg in sorted(os.listdir(d)):
            for fn in ("__init__.py", "_version.py"):
                rel = "/".join(x for x in (base, pkg, fn) if x)
                if os.path.isfile(os.path.join(root, rel)):
                    found.append(rel)
    return found


def _matches(src: Source, expected: str) -> bool:
    cur = src.version.strip().lstrip("vV")
    if src.kind in ("cmake",):  # numeric only: compare the numeric core
        return _pad(_core(cur)) == _pad(_core(expected))
    if src.kind in ("python",):  # tolerate PEP 440 spelling (1.4.0rc1 vs 1.4.0-rc.1)
        norm = lambda v: re.sub(r"[-._]", "", v.lower())  # noqa: E731
        return norm(cur) == norm(expected)
    return cur == expected


_CHANGELOG_NAME = re.compile(r"^(?:change[-_]?log|changes|history|news|releases?|release[-_]?notes)"
                             r"(?:\.(?:md|markdown|rst|txt))?$", re.I)


def find_changelog(root: str) -> Optional[str]:
    """First changelog-like file in the root, then docs/ or doc/ (case-insensitive: ChangeLog.md, CHANGES.rst ...)."""
    for base in ("", "docs", "doc"):
        try:
            names = sorted(os.listdir(os.path.join(root, base)), key=lambda n: (n.lower() != "changelog.md", n))
        except OSError:
            continue
        for name in names:
            if _CHANGELOG_NAME.match(name) and os.path.isfile(os.path.join(root, base, name)):
                return base + "/" + name if base else name
    return None


_PEP440_RE = re.compile(
    r"^(?P<core>\d+(?:\.\d+)*)"
    r"(?:[-._]?(?P<pre>a|alpha|b|beta|c|rc|pre|preview)[-._]?(?P<pre_n>\d+)?)?"
    r"(?:[-._]?(?:post|rev|r)[-._]?(?P<post>\d+)?)?"
    r"(?:[-._]?dev[-._]?(?P<dev>\d+)?)?$", re.I)
_PRE_ALIASES = {
    "a": ("a", "alpha"), "alpha": ("a", "alpha"), "b": ("b", "beta"), "beta": ("b", "beta"),
    "c": ("c", "rc", "pre", "preview"), "rc": ("c", "rc", "pre", "preview"),
    "pre": ("c", "rc", "pre", "preview"), "preview": ("c", "rc", "pre", "preview"),
}


def _version_pattern(version: str) -> str:
    """Regex for a version heading: PEP 440 spellings are equivalent (1.4.0rc1 == 1.4.0-rc.1)."""
    v = version.strip().lstrip("vV").split("+", 1)[0]
    m = _PEP440_RE.match(v)
    if not m:
        core = re.match(r"\d+(?:\.\d+)*", v)
        if not core:
            return re.escape(v)
        return re.escape(core.group(0)) + "".join(
            "[-._]?" if part in "-._" else re.escape(part) for part in re.split(r"([-._])", v[core.end():]) if part)
    pat = re.escape(m.group("core"))
    if m.group("pre"):
        names = "|".join(sorted(_PRE_ALIASES[m.group("pre").lower()], key=len, reverse=True))
        pat += r"[-._]?(?:%s)[-._]?%s" % (names, m.group("pre_n") or "")
    if m.group("post"):
        pat += r"[-._]?(?:post|rev|r)[-._]?%s" % m.group("post")
    if m.group("dev"):
        pat += r"[-._]?dev[-._]?%s" % m.group("dev")
    return pat


def changelog_has(root: str, rel: str, version: str) -> bool:
    """Whether the changelog has a heading for `version` (with or without body text)."""
    return changelog_section(root, rel, version) is not None


_ATX_HEADING_RE = re.compile(r"^[ \t]*(#{1,6})[ \t]*(.*?)[ \t]*#*[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*$")
_LINK_DEF_RE = re.compile(r"^[ \t]*\[[^\]]+\]:")
_LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+>]|\d+[.)])\s")


def _changelog_path(root: str, rel: str) -> str:
    return rel if os.path.isabs(rel) else os.path.join(root, rel)


def _changelog_text(root: str, rel: str) -> str:
    return read_text(_changelog_path(root, rel)) or ""


def _setext_level(line: str) -> int:
    s = line.strip()
    if len(s) >= 3 and set(s) == {"="}:
        return 1
    if len(s) >= 3 and set(s) == {"-"}:
        return 2
    return 0


def _pseudo_heading_level(line: str) -> int:
    s = line.strip()
    if len(s) > 4 and s.startswith("**") and s.endswith("**") and s.count("**") == 2:
        if s[2:-2].strip():
            return 2
    if len(s) > 6 and s.startswith("===") and s.endswith("==="):
        inner = s[3:-3].strip()
        if inner and not set(inner) <= {"="}:
            return 2
    return 0


def _strip_comments(line: str, in_comment: bool) -> Tuple[str, bool]:
    """Remove HTML comments from one line, tracking a comment that spans lines."""
    parts = []
    pos = 0
    while pos < len(line):
        if in_comment:
            end = line.find("-->", pos)
            if end < 0:
                return "".join(parts), True
            in_comment = False
            pos = end + 3
        else:
            start = line.find("<!--", pos)
            if start < 0:
                parts.append(line[pos:])
                break
            parts.append(line[pos:start])
            end = line.find("-->", start + 4)
            if end < 0:
                return "".join(parts), True
            pos = end + 3
    return "".join(parts), in_comment


def _active_lines(lines: Sequence[str]) -> List[str]:
    """Blank fenced code and HTML comments so heading detection only sees Markdown."""
    active: List[str] = []
    fence: Optional[str] = None
    in_comment = False
    for line in lines:
        if fence is not None:
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            active.append("")
            continue
        visible, in_comment = _strip_comments(line, in_comment)
        m = _FENCE_OPEN_RE.match(visible)
        if m:
            fence = m.group(1)
            active.append("")
            continue
        active.append(visible)
    return active


def _looks_like_release_heading(line: str) -> bool:
    text = line.strip()
    text = re.sub(r"^(?:\*{2,}|_{2,}|={2,})\s*", "", text)
    text = re.sub(r"\s*(?:\*{2,}|_{2,}|={2,})$", "", text)
    text = re.sub(r"^(?:version|release|changes in)\s+", "", text, flags=re.I)
    text = text.lstrip("[")
    return bool(re.match(r"(?:v?\d+(?:\.\d+)+(?:[-._]?[A-Za-z0-9.-]+)?|unreleased)(?![\w-])",
                         text, re.I))


def _is_version_heading_text(text: str, version: str) -> bool:
    """Whether a heading-like line names `version`, not a version mentioned in prose."""
    text = text.strip()
    if not text or _LINK_DEF_RE.match(text):  # a Markdown link definition is not a section heading
        return False
    text = re.sub(r"^(?:\*{2,}|_{2,}|={2,})\s*", "", text)
    text = re.sub(r"\s*(?:\*{2,}|_{2,}|={2,})$", "", text)
    text = re.sub(r"^(?:version|release|changes in)\s+", "", text, flags=re.I)
    text = text.lstrip("[")
    m = re.match(r"v?%s" % _version_pattern(version), text, re.I)
    if not m:
        return False
    tail = text[m.end():]
    if tail[:1] and re.match(r"[\w.-]", tail[:1]):
        return False  # 1.4.01, 11.4.0 and 1.4.0-rc.1 are different versions
    tail = tail.lstrip()
    if tail.startswith("]"):
        tail = tail[1:].lstrip()
    if not tail:
        return True
    # Allow a date or annotation after the version: `(2026-12-01)`, `- 2026-12-01`,
    # `: notes`, `+build`. Reject prose such as `1.4.0 for details`.
    return tail[0] in "-–—:(,+["


def _parse_headings(active: Sequence[str]) -> List[Tuple[int, int, str, int]]:
    """Return (start line, level, heading text, body start line) for release headings."""
    found: List[Tuple[int, int, str, int]] = []
    i = 0
    while i < len(active):
        line = active[i]
        if not line.strip():
            i += 1
            continue
        m = _ATX_HEADING_RE.match(line)
        if m:
            found.append((i, len(m.group(1)), m.group(2), i + 1))
            i += 1
            continue
        if (i + 1 < len(active) and _setext_level(active[i + 1]) and not _setext_level(line)
                and not _LIST_ITEM_RE.match(line) and not _LINK_DEF_RE.match(line)):
            found.append((i, _setext_level(active[i + 1]), line.strip(), i + 2))
            i += 2
            continue
        level = _pseudo_heading_level(line)
        if level and _looks_like_release_heading(line):
            found.append((i, level, line.strip(), i + 1))
        i += 1
    return found


def _section_body(lines: Sequence[str], headings: Sequence[Tuple[int, int, str, int]],
                  pos: int, level: int, start: int) -> str:
    end = len(lines)
    for other, other_level, _other_text, _start in headings[pos + 1:]:
        if other_level <= level:
            end = other
            break
    body = list(lines[start:end])
    while body and (not body[-1].strip() or _LINK_DEF_RE.match(body[-1].strip())):
        body.pop()
    return "\n".join(body).strip("\n")


def _sections(root: str, rel: str) -> Optional[Tuple[List[str], List[Tuple[int, int, str, int]]]]:
    text = _changelog_text(root, rel)
    if not text:
        return None
    lines = text.splitlines()
    return lines, _parse_headings(_active_lines(lines))


def _heading_label(text: str) -> str:
    label = re.sub(r"^(?:\*{2,}|_{2,}|={2,})\s*", "", text.strip())
    label = re.sub(r"\s*(?:\*{2,}|_{2,}|={2,})$", "", label)
    return label.strip().strip("[]").strip().lower()


def changelog_section(root: str, rel: str, version: str) -> Optional[str]:
    """The body of the `version` section, without its heading; None when there is no heading."""
    parsed = _sections(root, rel)
    if parsed is None:
        return None
    lines, headings = parsed
    for pos, (_index, level, heading_text, start) in enumerate(headings):
        if _is_version_heading_text(heading_text, version):
            return _section_body(lines, headings, pos, level, start)
    return None


def changelog_unreleased(root: str, rel: str) -> Optional[str]:
    """The body of the `Unreleased` section, without its heading; None when there is none."""
    parsed = _sections(root, rel)
    if parsed is None:
        return None
    lines, headings = parsed
    for pos, (_index, level, heading_text, start) in enumerate(headings):
        if _heading_label(heading_text) == "unreleased":
            return _section_body(lines, headings, pos, level, start)
    return None


_FIRST_RELEASE_TYPES = {
    "changed": "Changed", "changes": "Changed",
    "fixed": "Fixed", "fixes": "Fixed", "bug fixes": "Fixed",
    "removed": "Removed", "remove": "Removed", "removes": "Removed",
    "removal": "Removed", "removals": "Removed",
}

_RAW_COMMIT_SUBJECT_RE = re.compile(
    r"^(?:feat|fix|docs|chore|refactor|test|perf|ci|build|style|revert|security)"
    r"(?:\([^)]*\))?!?:\s+", re.I)
_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD|FIXME|XXX)\b")
_MAX_CHANGELOG_ENTRY = 600


def changelog_style_issues(section: str) -> List[str]:
    """Style problems that make release notes read like a raw change log.

    Checks bullets in the section for raw commit subjects, unresolved
    placeholders, duplicate entries and entries too long to scan quickly.
    Fenced code blocks and HTML comments are ignored.
    """
    entries: List[str] = []
    current: Optional[str] = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            entries.append(" ".join(current.split()))
            current = None

    for line in _active_lines(section.splitlines()):
        m = _LIST_ITEM_RE.match(line) and re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$", line)
        if m:
            flush()
            current = m.group(1).strip()
            continue
        if current is None:
            continue
        stripped = line.strip()
        if (not stripped or _ATX_HEADING_RE.match(line) or _setext_level(line)
                or _pseudo_heading_level(line) or _LINK_DEF_RE.match(stripped)):
            flush()
        else:
            current += " " + stripped
    flush()

    issues: List[str] = []
    seen = {}
    for index, entry in enumerate(entries, 1):
        if _RAW_COMMIT_SUBJECT_RE.match(entry):
            issues.append("entry %d looks like a raw commit subject; describe what changed for users" % index)
        if _PLACEHOLDER_RE.search(entry):
            issues.append("entry %d contains a placeholder (TODO/TBD/FIXME/XXX)" % index)
        if len(entry) > _MAX_CHANGELOG_ENTRY:
            issues.append("entry %d is %d characters; keep entries concise (max %d)"
                          % (index, len(entry), _MAX_CHANGELOG_ENTRY))
        key = re.sub(r"[.!?]+$", "", entry).lower()
        if key in seen:
            issues.append("entry %d duplicates entry %d" % (index, seen[key]))
        else:
            seen[key] = index
    return issues


def _check_changelog_style(rep: Report, label: str, section: str) -> None:
    issues = changelog_style_issues(section)
    if issues:
        more = "" if len(issues) <= 4 else " (and %d more)" % (len(issues) - 4)
        rep.fail("changelog style",
                 "%s: %s%s; write concise, user-facing entries" % (label, "; ".join(issues[:4]), more))
    else:
        rep.ok("changelog style", "%s entries are concise user-facing notes" % label)


def disallowed_first_release_sections(section: str) -> List[str]:
    """`Changed`/`Fixed`/`Removed` subsection headings present in a first release's notes."""
    found: List[str] = []
    for _index, _level, heading_text, _start in _parse_headings(_active_lines(section.splitlines())):
        kind = _FIRST_RELEASE_TYPES.get(_heading_label(heading_text))
        if kind and kind not in found:
            found.append(kind)
    return found


def _section_has_content(section: str) -> bool:
    """Whether a changelog section has text besides headings, comments and link definitions."""
    in_comment = False
    for raw in section.splitlines():
        line, in_comment = _strip_comments(raw, in_comment)
        s = line.strip()
        if not s:
            continue
        if _ATX_HEADING_RE.match(line) or _setext_level(line) or _pseudo_heading_level(line):
            continue
        if _LINK_DEF_RE.match(s):
            continue
        return True
    return False


def _write_notes(path: str, text: str) -> str:
    """Write release notes atomically, refusing a symlink at the destination."""
    target = os.path.abspath(os.path.expanduser(path))
    if os.path.islink(target):
        raise CheckpointError("refusing to write release notes through a symlink: %s" % target)
    directory = os.path.dirname(target) or "."
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".release-notes-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        raise CheckpointError("cannot write release notes to %s: %s" % (target, e))
    return target


def _status(root: str) -> Tuple[List[str], List[str]]:
    """(tracked changes, untracked files) from NUL-separated porcelain output.

    `-z` matters on every platform: without it git quotes non-ASCII path names (core.quotepath), so a
    file such as `café.py` would come back as `"caf\\303\\251.py"` and never match the real path.
    """
    rc, out, _ = git(["status", "--porcelain", "-z"], root)
    tracked, untracked = [], []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        line = entries[i]
        i += 1
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if code[0] in "RC" or code[1] in "RC":
            i += 1  # the original path follows the new one; report the new path only
        (untracked if code == "??" else tracked).append(path)
    return tracked, untracked


def _prior_version_tags(tags: Sequence[str], current: Optional[str] = None) -> List[Tuple[tuple, str]]:
    out = []
    for tag in tags:
        if current is not None and tag == current:
            continue
        key = _semver_key(tag.lstrip("vV"))
        if key is not None:
            out.append((key, tag))
    return sorted(out, key=lambda kt: kt[0])


def _check_first_release_sections(rep: Report, label: str, section: str) -> None:
    found = disallowed_first_release_sections(section)
    if found:
        rep.fail("first release changelog",
                 "the %s section has %s; a first release has no earlier version to compare with, "
                 "so describe what the release contains under Added (and Security) and remove them"
                 % (label, " and ".join(found)))
    else:
        rep.ok("first release changelog", "no Changed/Fixed/Removed sections in %s" % label)


def _infer_prefix(tags: Sequence[str]) -> str:
    """Follow the newest version tag: projects change convention over time (v1.0 ... 12.2.1)."""
    keyed = [(_semver_key(t.lstrip("vV")), t) for t in tags]
    keyed = [(k, t) for k, t in keyed if k is not None]
    if not keyed:
        return "v"
    newest = max(keyed, key=lambda kt: kt[0])[1]
    return "" if not newest.startswith(("v", "V")) else newest[0]


def add_parser(sub) -> None:
    r = sub.add_parser("release-check", help="verify a release (read-only)",
                       description="Stages: pre (before the bump), bump (after editing version files, before "
                                   "committing), final (after the commit and tag).")
    r.add_argument("version", help="the requested version, e.g. 1.4.0 or v1.4.0")
    r.add_argument("--stage", choices=("pre", "bump", "final"), default="pre")
    r.add_argument("--tag", help="tag name (default: v<version>, or <version> if existing tags have no 'v')")
    r.add_argument("--tag-only", action="store_true",
                   help="the tag is the version (e.g. Go modules): skip version-file checks")
    r.add_argument("--json", action="store_true")

    n = sub.add_parser("release-notes", help="print a version's full changelog section (read-only)",
                       description="Extract the complete section for one version from the changelog. "
                                   "Use it as the release description instead of a summary.")
    n.add_argument("version", help="the released version, e.g. 1.4.0 or v1.4.0")
    n.add_argument("--changelog", metavar="FILE", help="changelog file (default: detect it)")
    n.add_argument("--output", metavar="FILE", help="write the notes to FILE instead of stdout")


def cmd_release_check(a: argparse.Namespace) -> int:
    root = toplevel()
    rep = Report()
    version = a.version[1:] if a.version[:1] in ("v", "V") else a.version
    if not SEMVER_RE.match(version):
        rep.fail("version", "'%s' is not a valid SemVer version (X.Y.Z[-pre][+build])" % a.version)
        return finish(rep, a.json)
    rc, out, _ = git(["tag", "--list"], root)
    tags = out.split()
    tag = a.tag if a.tag is not None else (_infer_prefix(tags) + version)
    rep.info("release", "version %s, tag %s, stage %s" % (version, tag, a.stage))
    if not tag or tag.startswith("-") or git(["check-ref-format", "refs/tags/" + tag], root)[0] != 0:
        rep.fail("tag name", "'%s' is not a valid git tag name" % tag)
        return finish(rep, a.json)
    sources = [] if a.tag_only else find_sources(root)
    changelog = find_changelog(root)

    tag_exists = tag in tags
    tracked, untracked = _status(root)
    first_release = not _prior_version_tags(tags, tag)

    if a.stage == "pre":
        _stage_pre(rep, root, version, tag, tags, tag_exists, tracked, untracked, sources, changelog, a.tag_only)
    elif a.stage == "bump":
        _stage_bump(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, a.tag_only,
                    first_release)
    else:
        _stage_final(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, a.tag_only,
                     first_release)
    return finish(rep, a.json)


def cmd_release_notes(a: argparse.Namespace) -> int:
    root = toplevel()
    version = a.version[1:] if a.version[:1] in ("v", "V") else a.version
    if not SEMVER_RE.match(version):
        print("release-notes: '%s' is not a valid SemVer version (X.Y.Z[-pre][+build])" % a.version,
              file=sys.stderr)
        return 1
    if a.changelog:
        rel = os.path.abspath(os.path.expanduser(a.changelog))
        if not os.path.isfile(rel):
            raise CheckpointError("changelog not found: %s" % a.changelog)
    else:
        rel = find_changelog(root)
        if not rel:
            raise CheckpointError("no changelog found at the repository root, docs/ or doc/")
    section = changelog_section(root, rel, version)
    display = os.path.relpath(rel, root) if os.path.isabs(rel) else rel
    if section is None:
        print("release-notes: %s has no section for %s" % (display, version), file=sys.stderr)
        return 1
    if not _section_has_content(section):
        print("release-notes: the %s section in %s is empty; write complete release notes first"
              % (version, display), file=sys.stderr)
        return 1
    text = section.rstrip() + "\n"
    if a.output:
        print("wrote %s" % _write_notes(a.output, text))
    else:
        sys.stdout.write(text)
    return 0


def _stage_pre(rep, root, version, tag, tags, tag_exists, tracked, untracked, sources, changelog, tag_only):
    rep.fail("tag is new", "tag %s already exists" % tag) if tag_exists else rep.ok("tag is new", tag)
    mine = _semver_key(version)
    prior = _prior_version_tags(tags, tag)
    if not prior:
        rep.warn("version is newest", "no earlier version tags found (first release?)")
    elif mine <= prior[-1][0]:
        rep.fail("version is newest", "%s is not higher than the latest release tag %s" % (version, prior[-1][1]))
    else:
        rep.ok("version is newest", "latest existing tag is %s" % prior[-1][1])

    rc, branch, _ = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    branch = branch.strip()
    if rc != 0:
        rep.fail("on a branch", "HEAD is detached")
    else:
        rc2, head, _ = git(["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], root)
        default = head.strip().split("/", 1)[-1] if rc2 == 0 and head.strip() else None
        if branch == default or (default is None and branch in DEFAULT_BRANCHES):
            rep.ok("on the release branch", branch)
        else:
            rep.warn("on the release branch", "'%s' is not the default branch (%s); confirm with the user"
                     % (branch, default or "/".join(DEFAULT_BRANCHES)))
    if tracked:
        rep.fail("working tree clean", "uncommitted changes: " + ", ".join(tracked[:8]))
    else:
        rep.ok("working tree clean")
    if untracked:
        rep.warn("untracked files", ", ".join(untracked[:8]) + (" ..." if len(untracked) > 8 else ""))

    if tag_only:
        rep.info("version sources", "--tag-only: the tag is the version; no files to bump")
    elif not sources:
        rep.warn("version sources", "none detected at the repository root. If the tag is the version "
                 "(e.g. Go), re-run with --tag-only; otherwise ask the user where the version lives")
    else:
        rep.ok("version sources", "; ".join("%s = %s" % (s.path, s.version) for s in sources))
        base = [s for s in sources if not s.kind.endswith("lock")]
        if len({_pad(_core(s.version)) for s in base}) > 1:
            rep.warn("sources agree", "current versions differ between files - check before bumping")
        for s in sources:
            cur, new = _pad(_core(s.version)), _pad(_core(version))
            if cur == new and not s.kind.endswith("lock"):
                rep.warn("bump needed", "%s already says %s" % (s.path, s.version))
            elif cur > new:
                rep.fail("bump needed", "%s is already higher (%s) than %s" % (s.path, s.version, version))
        rep.info("to update", ", ".join(s.path for s in sources)
                 + " (lockfiles usually update when you run the build/install step)")
        cur_versions = {s.version for s in sources if not s.kind.endswith("lock")}
        if len(cur_versions) == 1:
            cur = next(iter(cur_versions))
            skip = {s.path for s in sources} | set(LOCKFILES) | set(CHANGELOGS) | ({changelog} if changelog else set())
            rc, out, _ = git(["grep", "-nIF", "--", cur], root)
            hits = [h for h in out.splitlines() if h.split(":", 1)[0] not in skip]
            if hits:
                rep.info("other mentions of %s" % cur,
                         "review, update only if it is THIS project's version: " + "; ".join(hits[:10]))
    section = changelog_section(root, changelog, version) if changelog else None
    if changelog:
        if section is not None:
            if _section_has_content(section):
                rep.warn("changelog", "%s already has an entry for %s" % (changelog, version))
                _check_changelog_style(rep, version, section)
            else:
                rep.warn("changelog", "%s already has an empty %s section; write complete release notes"
                         % (changelog, version))
        else:
            rep.info("changelog", "%s: move Unreleased entries under a '%s' heading and write complete "
                     "release notes" % (changelog, version))
    else:
        rep.info("changelog", "none found; release notes are up to the project")
    if changelog and not prior:
        body, label = (section, version) if section is not None else (
            changelog_unreleased(root, changelog), "Unreleased")
        if body is not None:
            _check_first_release_sections(rep, label, body)
            if label == "Unreleased" and _section_has_content(body):
                _check_changelog_style(rep, label, body)
    _secrets_hint(rep)
    rep.info("next", "edit the version files, then: release-check %s --stage bump" % version)


def _stage_bump(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, tag_only,
                first_release):
    rep.fail("tag is new", "tag %s already exists" % tag) if tag_exists else rep.ok("tag is new", tag)
    if not tag_only:
        if not sources:
            rep.warn("version sources", "none detected; nothing was verified (use --tag-only if intended)")
        for s in sources:
            if _matches(s, version):
                rep.ok("version in %s" % s.path, s.version)
            elif s.kind.endswith("lock"):
                rep.warn("version in %s" % s.path,
                         "still %s; refresh the lockfile with the project's build/install command" % s.version)
            else:
                rep.fail("version in %s" % s.path, "is %s, expected %s" % (s.version, version))
    if changelog:
        section = changelog_section(root, changelog, version)
        if section is None:
            rep.fail("changelog", "%s has no heading for %s" % (changelog, version))
        elif not _section_has_content(section):
            rep.fail("changelog", "%s has an empty %s section; write complete release notes"
                     % (changelog, version))
        else:
            rep.ok("changelog", "%s has a %s section with release notes" % (changelog, version))
            _check_changelog_style(rep, version, section)
            if first_release:
                _check_first_release_sections(rep, version, section)
    if tag_only:
        rep.info("version bump", "--tag-only: the tag is the version, so there is nothing to bump")
    else:
        allowed = {s.path for s in sources} | set(LOCKFILES) | set(CHANGELOGS) | (
            {changelog} if changelog else set())
        unexpected = [p for p in tracked if p not in allowed]
        if not tracked:
            rep.fail("changes present", "no tracked changes - was the version actually bumped?")
        elif unexpected:
            rep.warn("only release files changed", "also modified: " + ", ".join(unexpected[:10]))
        else:
            rep.ok("only release files changed", ", ".join(tracked))
    _secrets_hint(rep)
    rep.info("next", "rebuild + run the gates on this tree, stage ONLY these files, then "
             "`checkpoint.py commit` with a chore(release): %s message, then tag" % tag)


def _stage_final(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, tag_only,
                 first_release):
    if not tag_exists:
        rep.fail("tag exists", "tag %s not found" % tag)
    else:
        rc, kind, _ = git(["cat-file", "-t", "refs/tags/" + tag], root)
        rep.ok("tag is annotated", tag) if kind.strip() == "tag" else rep.fail(
            "tag is annotated", "%s is a lightweight tag; create it with git tag -a" % tag)
        rc1, tcommit, _ = git(["rev-parse", tag + "^{commit}"], root)
        rc2, head, _ = git(["rev-parse", "HEAD"], root)
        if tcommit.strip() == head.strip():
            rep.ok("tag points at HEAD", head.strip()[:10])
        else:
            rep.fail("tag points at HEAD", "tag is on %s but HEAD is %s" % (tcommit.strip()[:10], head.strip()[:10]))
    rep.fail("working tree clean", "uncommitted changes: " + ", ".join(tracked[:8])) if tracked else rep.ok(
        "working tree clean")
    if not tag_only:
        for s in sources:
            if _matches(s, version):
                rep.ok("version in %s" % s.path, s.version)
            elif s.kind.endswith("lock"):
                rep.warn("version in %s" % s.path, "is %s; the lockfile was not refreshed" % s.version)
            else:
                rep.fail("version in %s" % s.path, "is %s, expected %s" % (s.version, version))
    if changelog:
        section = changelog_section(root, changelog, version)
        if section is None:
            rep.fail("changelog", "%s has no heading for %s" % (changelog, version))
        elif not _section_has_content(section):
            rep.fail("changelog", "%s has an empty %s section; write complete release notes"
                     % (changelog, version))
        else:
            rep.ok("changelog", "%s has a %s section with release notes" % (changelog, version))
            _check_changelog_style(rep, version, section)
            if first_release:
                _check_first_release_sections(rep, version, section)
            rep.info("release notes", "full %s section: checkpoint.py release-notes %s --output <notes path>"
                     % (version, version))
    rc, subject, _ = git(["log", "-1", "--format=%s", "HEAD"], root)
    subject = subject.strip()
    rep.ok("release commit subject", subject) if tag in subject or version in subject else rep.warn(
        "release commit subject", "'%s' does not mention %s" % (subject, tag))
    rc, msg, _ = git(["log", "-1", "--format=%B", "HEAD"], root)
    try:
        opts, _strict, _cfg = commit_lint.repo_options(root, check_fixes=True)
        res = commit_lint.lint_message(msg, opts)
    except commit_lint.ConfigError as e:
        rep.fail("commit message lint", str(e))
    else:
        if res.skipped or not res.failed(True):
            rep.ok("commit message lint")
        else:
            rep.fail("commit message lint", "; ".join("%s %s" % (f.rule, f.message) for f in res.findings))
    rc, branch, _ = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    rep.info("not pushed", "nothing was pushed. When the user asks: git push origin %s %s"
             % (shlex.quote(branch.strip()) if branch.strip() else "<branch>", shlex.quote(tag)))
