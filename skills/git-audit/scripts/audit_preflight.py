#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""Filesystem-only preflight audit for a local Git repository.

Nothing in this module starts a process or runs `git`. It reads `.git` metadata
and the working tree with Python's standard library so hooks, filters, external
diff/merge tools, fsmonitor programs or config-driven commands cannot run while
the repository is being audited. The audit covers the local-Git attack vectors
in `references/attack-vectors.md`; `audit_secrets.py` runs it before any scan
that invokes Git, and `audit.py run` runs it before executing Git at all.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# Vector ids are shared with the internal maintenance catalog and with the
# published references/attack-vectors.md table. Keep the ids and names in sync.
VECTORS: Dict[str, str] = {
    "V1": "config-command-execution",
    "V2": "hooks",
    "V3": "filter-drivers",
    "V4": "diff-merge-drivers",
    "V5": "tool-command-config",
    "V6": "git-metadata-escape",
    "V7": "attributes-filters",
    "V8": "config-includes",
    "V9": "cve-2025-48384-48385",
    "V10": "cve-2026-111760",
}

_SECTION_RE = re.compile(
    r"^\[\s*([A-Za-z0-9.-]+)(?:\s+\"((?:[^\"\\]|\\.)*)\")?\s*\]\s*(?:[#;].*)?$")
_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*)(?:\s*=\s*(.*))?$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_MAX_INCLUDE_DEPTH = 8
_MAX_ATTR_FILES = 5000
_MAX_ATTR_DIRS = 20000

# Git versions fixed for CVE-2025-48384 / CVE-2025-48385.
_FIXED_2025 = {43: (2, 43, 7), 44: (2, 44, 4), 45: (2, 45, 4), 46: (2, 46, 4),
               47: (2, 47, 3), 48: (2, 48, 2), 49: (2, 49, 1), 50: (2, 50, 1)}
# Git versions fixed for CVE-2026-111760 / GHSA-vp2w-7xxj-jvxr.
_FIXED_2026 = {50: (2, 50, 2), 51: (2, 51, 3), 52: (2, 52, 1), 53: (2, 53, 1),
               54: (2, 54, 1), 55: (2, 55, 1), 56: (2, 56, 1)}


@dataclass
class Check:
    level: str  # ok | warn | FAIL | info
    vector: str
    name: str
    detail: str = ""


@dataclass
class PreflightResult:
    root: str
    git_dir: Optional[str] = None
    common_dir: Optional[str] = None
    bare: bool = False
    checks: List[Check] = field(default_factory=list)

    def add(self, level: str, vector: str, name: str, detail: str = "") -> None:
        self.checks.append(Check(level, vector, name, detail))

    def ok(self, vector: str, name: str, detail: str = "") -> None:
        self.add("ok", vector, name, detail)

    def info(self, vector: str, name: str, detail: str = "") -> None:
        self.add("info", vector, name, detail)

    def warn(self, vector: str, name: str, detail: str = "") -> None:
        self.add("warn", vector, name, detail)

    def fail(self, vector: str, name: str, detail: str = "") -> None:
        self.add("FAIL", vector, name, detail)

    @property
    def failed(self) -> bool:
        return any(c.level == "FAIL" for c in self.checks)

    @property
    def warned(self) -> bool:
        return any(c.level == "warn" for c in self.checks)


# ---------------------------------------------------------------------------
# safe path helpers and repository discovery
# ---------------------------------------------------------------------------


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _inside(path: str, base: str) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(base)]) == _norm(base)
    except ValueError:
        return False


_MAX_READ_BYTES = 4 * 1024 * 1024


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            data = fh.read(_MAX_READ_BYTES + 1)
    except OSError:
        return None
    if len(data) > _MAX_READ_BYTES:
        return None
    return data.decode("utf-8", "replace")


def _resolve_gitfile(path: str) -> Tuple[Optional[str], Optional[str]]:
    """Read a `.git` or `commondir` file; return (resolved dir, error)."""
    text = _read_text(path)
    if text is None:
        return None, "cannot read %s" % path
    lines = text.splitlines()
    if len(lines) != 1:
        return None, "%s must contain one gitdir line" % path
    line = lines[0].strip()
    if not line or _CONTROL_RE.search(line):
        return None, "%s contains control characters or is empty" % path
    if path.endswith(os.sep + "commondir") or os.path.basename(path) == "commondir":
        target = line
    else:
        prefix = "gitdir:"
        if not line.startswith(prefix):
            return None, "%s is not a gitdir file" % path
        target = line[len(prefix):].strip()
        if not target:
            return None, "%s has an empty gitdir path" % path
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(path), target)
    return os.path.abspath(target), None


def discover_repository(start: str) -> Tuple[Optional[PreflightResult], Optional[str]]:
    """Find the repository by filesystem walk only; never invokes git."""
    root = os.path.abspath(start)
    if not os.path.isdir(root):
        return None, "%s is not a directory" % start
    current = root
    while True:
        dotgit = os.path.join(current, ".git")
        if os.path.lexists(dotgit):
            res = PreflightResult(root=current)
            if os.path.islink(dotgit):
                res.fail("V6", ".git symlink",
                         "%s is a symlink; repository metadata must be a real directory or gitfile" % dotgit)
                target = os.path.realpath(dotgit)
                if not os.path.isdir(target):
                    res.add("FAIL", "V6", "repository metadata", "symlink target is not a directory")
                    return res, None
                git_dir = target
            elif os.path.isdir(dotgit):
                git_dir = dotgit
            else:
                git_dir, err = _resolve_gitfile(dotgit)
                if err or not git_dir:
                    res.fail("V6", "gitfile", err or "invalid .git file")
                    return res, None
                if not os.path.isdir(git_dir):
                    res.fail("V6", "gitfile", "gitdir target is not a directory: %s" % git_dir)
                    return res, None
                if not _inside(git_dir, current):
                    linked = os.path.isfile(os.path.join(git_dir, "commondir"))
                    if linked:
                        res.warn("V6", "gitfile", "linked worktree metadata lives outside the worktree: %s"
                                 % git_dir)
                    else:
                        res.fail("V6", "gitfile",
                                 "gitdir target points outside the worktree without commondir: %s" % git_dir)
            res.git_dir = git_dir
            common = git_dir
            commondir_file = os.path.join(git_dir, "commondir")
            if os.path.lexists(commondir_file):
                if os.path.islink(commondir_file):
                    res.fail("V6", "commondir symlink", "%s is a symlink" % commondir_file)
                else:
                    resolved, err = _resolve_gitfile(commondir_file)
                    if err or not resolved or not os.path.isdir(resolved):
                        res.fail("V6", "commondir", err or "commondir target is not a directory")
                    else:
                        common = resolved
            res.common_dir = common
            return res, None
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    # Bare repository: HEAD, objects/ and config in the starting directory.
    if (os.path.isfile(os.path.join(root, "HEAD"))
            and os.path.isdir(os.path.join(root, "objects"))
            and os.path.isfile(os.path.join(root, "config"))):
        res = PreflightResult(root=root, git_dir=root, common_dir=root, bare=True)
        res.warn("V6", "bare repository", "bare repositories have no worktree; hooks and metadata still apply")
        return res, None
    return None, "not inside a Git repository (no .git directory, gitfile or bare metadata found)"


# ---------------------------------------------------------------------------
# git config parsing (pure Python, no git)
# ---------------------------------------------------------------------------


@dataclass
class ConfigEntry:
    source: str
    line: int
    key: str
    value: str
    implicit: bool = False


def parse_config_text(text: str, source: str) -> Tuple[List[ConfigEntry], List[str]]:
    """Parse git config text into dotted lowercase keys without executing anything."""
    entries: List[ConfigEntry] = []
    errors: List[str] = []
    section: Optional[str] = None
    subsection = ""

    logical: List[Tuple[int, str]] = []
    buf = ""
    start = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.endswith("\r"):
            raw = raw[:-1]
        if not buf:
            start = lineno
        if raw.endswith("\\") and not raw.endswith("\\\\"):
            buf += raw[:-1]
            continue
        buf += raw
        logical.append((start, buf))
        buf = ""
    if buf:
        logical.append((start, buf))

    for lineno, line in logical:
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("["):
            match = _SECTION_RE.match(stripped)
            if not match:
                errors.append("%s:%d: malformed config section header" % (source, lineno))
                continue
            section = match.group(1).lower()
            subsection = match.group(2) or ""
            if match.group(2) is not None:
                subsection = _unescape_config(match.group(2))
            continue
        match = _KEY_RE.match(stripped)
        if not match or section is None:
            errors.append("%s:%d: malformed config entry" % (source, lineno))
            continue
        key = match.group(1).lower()
        raw_value = match.group(2)
        value = "" if raw_value is None else _parse_config_value(raw_value)
        full = section + "."
        if subsection:
            full += subsection.lower() + "."
        entries.append(ConfigEntry(source, lineno, full + key, value, raw_value is None))
    return entries, errors


def _unescape_config(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def _parse_config_value(raw: str) -> str:
    out: List[str] = []
    in_quote = False
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            out.append({"n": "\n", "t": "\t", "b": "\b", "\\": "\\", '"': '"'}.get(nxt, nxt))
            i += 2
            continue
        if ch == '"':
            in_quote = not in_quote
            i += 1
            continue
        if not in_quote and ch in "#;":
            break
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _falsey(value: str) -> bool:
    return value.strip().lower() in ("", "false", "no", "off", "0")


def _config_command_problem(key: str, value: str, implicit: bool = False
                            ) -> Optional[Tuple[str, str, str]]:
    """Return (vector, name, detail) for a dangerous local config key, else None."""
    k = key.lower()
    if k == "core.fsmonitor":
        if implicit or not _falsey(value):
            return ("V1", "core.fsmonitor", "config drives a fsmonitor program; disable or remove it")
    if k in ("core.sshcommand", "core.editor", "core.askpass", "core.gitproxy",
             "core.alternaterefscommand", "sequence.editor", "gpg.program",
             "gpg.ssh.program", "sendemail.sendmailcmd", "core.pager"):
        if implicit or not _falsey(value):
            return ("V1", k, "config names an executable command; remove it or review it")
    if k.endswith(".program") and k.startswith("gpg."):
        if implicit or not _falsey(value):
            return ("V1", k, "config names an executable program; remove it or review it")
    if k.startswith("pager.") or (k.startswith("browser.") and k.endswith(".cmd")):
        if implicit or not _falsey(value):
            return ("V1", k, "config names a pager/browser command; remove it or review it")
    if k.startswith("man.") and k.endswith(".cmd"):
        if implicit or not _falsey(value):
            return ("V1", k, "config names a manual-page viewer command; remove it or review it")
    if k == "credential.helper" or (k.startswith("credential.") and k.endswith(".helper")):
        if implicit or value.strip():
            return ("V1", k, "config invokes a credential helper command; remove it or review it")
    if k.startswith("alias.") and value.lstrip().startswith("!"):
        return ("V1", k, "alias runs a shell command; remove it or review it")
    if k.startswith("filter.") and k.rsplit(".", 1)[-1] in ("clean", "smudge", "process"):
        if implicit or value.strip():
            return ("V3", k, "filter driver executes a command; remove it or review it")
    if k == "diff.external" and (implicit or not _falsey(value)):
        return ("V4", k, "config names an external diff command; remove it or review it")
    if k.startswith("diff.") and k.rsplit(".", 1)[-1] in ("textconv", "command"):
        if implicit or not _falsey(value):
            return ("V4", k, "diff driver executes a command; remove it or review it")
    if k.startswith("merge.") and k.endswith(".driver") and value.strip():
        return ("V4", k, "merge driver executes a command; remove it or review it")
    if (k.startswith("mergetool.") or k.startswith("difftool.")) and k.endswith(".cmd") and value.strip():
        return ("V4", k, "tool driver executes a command; remove it or review it")
    if k in ("uploadpack.packobjectshook", "gc.recentobjectshook", "imap.tunnel") and value.strip():
        return ("V5", k, "server/tool hook config executes a command; remove it or review it")
    if k.startswith("tar.") and k.endswith(".command") and value.strip():
        return ("V5", k, "archive command config executes a command; remove it or review it")
    if k.startswith("remote.") and k.endswith((".uploadpack", ".receivepack")) and value.strip():
        return ("V5", k, "remote helper config names a command; remove it or review it")
    if k == "protocol.ext.allow" and value.strip().lower() not in ("", "never", "off", "false", "user", "no"):
        return ("V1", k, "external remote helper protocol is enabled; use protocol.ext.allow=never")
    if k.startswith("submodule.") and k.endswith(".update") and value.lstrip().startswith("!"):
        return ("V1", k, "submodule update runs a shell command; remove it or review it")
    if k == "core.worktree" and value.strip():
        return ("V6", k, "core.worktree redirects the worktree to %r; review or remove it" % value)
    return None


def _collect_config_entries(res: PreflightResult, files: Sequence[str]) -> List[ConfigEntry]:
    entries: List[ConfigEntry] = []
    queue: List[Tuple[str, str, int]] = [(path, path, 0) for path in files]
    seen = set()
    while queue:
        path, origin, depth = queue.pop(0)
        if not path or path in seen:
            continue
        seen.add(path)
        if os.path.islink(path):
            res.fail("V6", "config symlink", "%s is a symlink; config files must be regular files" % path)
            continue
        if not os.path.isfile(path):
            continue
        text = _read_text(path)
        if text is None:
            res.fail("V6", "config unreadable", "cannot read %s" % path)
            continue
        try:
            parsed, errors = parse_config_text(text, path)
        except Exception as exc:  # defensive: a hostile config must not crash the audit
            res.fail("V6", "config parse", "%s could not be parsed: %s" % (path, exc))
            continue
        for err in errors[:5]:
            res.fail("V6", "config syntax", err)
        entries.extend(parsed)
        for entry in parsed:
            if "include" not in entry.key or not entry.key.endswith(".path"):
                continue
            value = entry.value.strip()
            if not value:
                continue
            if depth >= _MAX_INCLUDE_DEPTH:
                res.fail("V8", "config include", "include depth limit reached for %s" % value)
                continue
            target = os.path.expanduser(value)
            if not os.path.isabs(target):
                target = os.path.join(os.path.dirname(path), target)
            target = os.path.abspath(target)
            if os.path.islink(target):
                res.fail("V8", "config include", "%s includes a symlink config file: %s"
                         % (os.path.basename(path), value))
                continue
            if not _inside(target, res.root):
                res.fail("V8", "config include", "%s includes a file outside the repository: %s"
                         % (os.path.basename(path), value))
                continue
            res.warn("V8", "config include", "%s includes %s (parsed and audited)" % (os.path.basename(path), value))
            if os.path.isfile(target):
                queue.append((target, target, depth + 1))
            else:
                res.warn("V8", "config include", "included file does not exist: %s" % value)
    return entries


def _check_config(res: PreflightResult) -> List[ConfigEntry]:
    assert res.git_dir and res.common_dir
    files = [os.path.join(res.common_dir, "config")]
    if res.git_dir != res.common_dir:
        files.append(os.path.join(res.git_dir, "config"))
        wt = os.path.join(res.git_dir, "config.worktree")
        if os.path.lexists(wt):
            files.append(wt)
    entries = _collect_config_entries(res, files)
    dangerous = 0
    aliases = 0
    for entry in entries:
        problem = _config_command_problem(entry.key, entry.value, entry.implicit)
        if problem:
            vector, name, detail = problem
            res.fail(vector, name, "%s:%d: %s" % (os.path.relpath(entry.source, res.root), entry.line, detail))
            dangerous += 1
        elif entry.key.startswith("alias."):
            aliases += 1
    if not dangerous:
        res.ok("V1", "dangerous config keys", "no command-executing local config keys found")
    if aliases:
        res.info("V1", "aliases", "%d local alias(es) checked; shell aliases are refused" % aliases)
    return entries


# ---------------------------------------------------------------------------
# hooks, attributes and metadata attack surfaces
# ---------------------------------------------------------------------------


def _check_hooks(res: PreflightResult, entries: Sequence[ConfigEntry]) -> None:
    assert res.git_dir and res.common_dir
    hook_dirs = []
    for base in (res.common_dir, res.git_dir):
        candidate = os.path.join(base, "hooks")
        if candidate not in hook_dirs:
            hook_dirs.append(candidate)
    hooks_path = None
    for entry in entries:
        if entry.key == "core.hookspath" and (entry.value.strip() or entry.implicit):
            hooks_path = entry.value.strip() or "true"
    if hooks_path:
        expanded = os.path.expanduser(hooks_path)
        if not os.path.isabs(expanded):
            expanded = os.path.join(res.root, expanded)
        expanded = os.path.abspath(expanded)
        if expanded == os.path.abspath(os.devnull):
            res.info("V2", "hooksPath", "core.hooksPath disables hooks (%s)" % hooks_path)
        else:
            hook_dirs.append(expanded)
            res.fail("V2", "hooksPath", "core.hooksPath redirects hooks to %s" % expanded)
    found = 0
    for directory in hook_dirs:
        if not os.path.lexists(directory):
            continue
        if os.path.islink(directory):
            res.fail("V2", "hooks directory", "%s is a symlink; hook directories must be real directories" % directory)
            continue
        if not os.path.isdir(directory):
            continue
        try:
            names = sorted(os.listdir(directory))
        except OSError as exc:
            res.fail("V2", "hooks directory", "cannot list %s: %s" % (directory, exc))
            continue
        for name in names:
            if name.endswith(".sample"):
                continue
            path = os.path.join(directory, name)
            if os.path.isdir(path) and not os.path.islink(path):
                continue
            if os.path.islink(path):
                res.fail("V2", "hook symlink", "%s is a symlink" % path)
                found += 1
                continue
            if not os.path.isfile(path):
                continue
            try:
                mode = os.stat(path).st_mode
            except OSError:
                mode = 0
            if mode & 0o111 or os.name == "nt":
                res.warn("V2", "hook", "executable hook %s will run on its Git event; review it"
                         % os.path.relpath(path, res.root))
                found += 1
    if not found:
        res.ok("V2", "hooks", "no executable hooks found")


def _attribute_files(res: PreflightResult) -> List[Tuple[str, str]]:
    """[(path, label)] for info/attributes and worktree .gitattributes files."""
    assert res.git_dir and res.common_dir
    found: List[Tuple[str, str]] = []
    seen_paths = set()
    for base in (res.common_dir, res.git_dir):
        path = os.path.join(base, "info", "attributes")
        if os.path.lexists(path) and path not in seen_paths:
            seen_paths.add(path)
            found.append((path, os.path.relpath(path, res.root)))
    if res.bare:
        return found
    seen_files = 0
    seen_dirs = 0
    for base, dirs, files in os.walk(res.root, followlinks=False):
        seen_dirs += 1
        if seen_dirs > _MAX_ATTR_DIRS or seen_files > _MAX_ATTR_FILES:
            res.warn("V7", "attributes scan", "worktree walk capped; deeper .gitattributes files were not read")
            break
        dirs[:] = sorted(d for d in dirs if d != ".git" and not os.path.islink(os.path.join(base, d)))
        seen_files += len(files)
        if ".gitattributes" in files:
            path = os.path.join(base, ".gitattributes")
            if path not in seen_paths:
                seen_paths.add(path)
                found.append((path, os.path.relpath(path, res.root)))
    return found


def _check_attributes(res: PreflightResult, entries: Sequence[ConfigEntry]) -> None:
    risky = 0
    files = _attribute_files(res)
    configured = [e for e in entries if e.key == "core.attributesfile"]
    if configured:
        entry = configured[-1]
        value = entry.value.strip()
        if entry.implicit or not value:
            res.fail("V7", "core.attributesFile", "%s:%d: invalid empty attributesFile setting"
                     % (os.path.relpath(entry.source, res.root), entry.line))
        else:
            target = os.path.expanduser(value)
            if not os.path.isabs(target):
                target = os.path.join(res.root, target)
            target = os.path.abspath(target)
            if not _inside(target, res.root):
                res.fail("V7", "core.attributesFile",
                         "%s:%d: core.attributesFile points outside the repository: %s"
                         % (os.path.relpath(entry.source, res.root), entry.line, value))
                risky += 1
            else:
                files.append((target, "core.attributesFile (%s)" % value))
    for path, label in files:
        if os.path.islink(path):
            res.fail("V6", "attributes symlink", "%s is a symlink; attributes files must be regular files" % label)
            continue
        text = _read_text(path)
        if text is None:
            res.fail("V7", "attributes unreadable", "cannot read %s" % label)
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            tokens = stripped.split()
            if len(tokens) < 2:
                continue
            for token in tokens[1:]:
                if token.startswith(("-", "!")):
                    continue
                name, sep, _value = token.partition("=")
                if name in ("filter", "diff"):
                    res.fail("V7", "attribute %s" % name,
                             "%s:%d assigns %s to pattern %r; a filter/diff driver can execute a command"
                             % (label, lineno, token, tokens[0]))
                    risky += 1
    if not risky:
        res.ok("V7", "attributes", "no active filter/diff attribute mappings found")


def _check_metadata(res: PreflightResult) -> None:
    assert res.git_dir and res.common_dir
    objects = os.path.join(res.common_dir, "objects")
    if os.path.islink(objects) and not _inside(os.path.realpath(objects), res.root):
        res.fail("V6", "objects symlink", "%s leaves the repository" % objects)
    for filename, label in ((os.path.join(objects, "info", "alternates"), "objects/info/alternates"),
                            (os.path.join(objects, "info", "http-alternates"), "objects/info/http-alternates")):
        if not os.path.lexists(filename):
            continue
        if os.path.islink(filename):
            res.fail("V6", label, "%s is a symlink" % label)
            continue
        text = _read_text(filename) or ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
        for line in lines:
            if label.endswith("http-alternates"):
                res.fail("V6", label, "remote object alternates are configured: %s" % line[:120])
                continue
            if line.startswith('"') and line.endswith('"'):
                line = line[1:-1]
            target = line if os.path.isabs(line) else os.path.join(objects, line)
            if not _inside(target, res.root):
                res.fail("V6", label, "object alternate points outside the repository: %s" % line)
            else:
                res.warn("V6", label, "object alternate inside the repository: %s" % line)
    for rel, label, level in (("refs/replace", "replacement refs", "warn"),
                              ("info/grafts", "grafts", "warn")):
        path = os.path.join(res.common_dir, *rel.split("/"))
        if os.path.lexists(path):
            present = True
            if os.path.isdir(path) and not os.path.islink(path):
                try:
                    present = bool(os.listdir(path))
                except OSError:
                    present = True
            if present:
                res.add(level, "V6", label, "%s exists; history/replacement metadata is active" % rel)
    for path in (os.path.join(res.common_dir, "commondir"),):
        if os.path.islink(path):
            res.fail("V6", "commondir", "%s is a symlink" % path)
    if res.bare:
        res.ok("V6", "repository metadata", "no worktree; metadata checks completed")


# ---------------------------------------------------------------------------
# known vulnerable Git versions
# ---------------------------------------------------------------------------


def parse_git_version(text: str) -> Optional[Tuple[int, int, int]]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def _below_fix(version: Tuple[int, int, int], fixes: Dict[int, Tuple[int, int, int]]) -> Optional[int]:
    major, minor, patch = version
    if major > 2:
        return None
    if major < 2:
        return min(fixes)
    if minor in fixes:
        return minor if (2, minor, patch) < fixes[minor] else None
    lower = [m for m in fixes if m > minor]
    if lower:
        return min(lower)
    return None


def version_findings(version_text: str) -> List[Tuple[str, str, str]]:
    """[(vector, name, detail)] for known local-Git version vulnerabilities."""
    version = parse_git_version(version_text)
    if version is None:
        return [("V9", "git version", "cannot parse Git version %r" % version_text)]
    found: List[Tuple[str, str, str]] = []
    rendered = "%d.%d.%d" % version
    if _below_fix(version, _FIXED_2025) is not None:
        found.append(("V9", "CVE-2025-48384/48385",
                      "Git %s predates the fixed releases 2.43.7, 2.44.4, 2.45.4, 2.46.4, 2.47.3, "
                      "2.48.2, 2.49.1 and 2.50.1" % rendered))
    if _below_fix(version, _FIXED_2026) is not None:
        found.append(("V10", "CVE-2026-111760",
                      "Git %s predates the fixed releases 2.50.2, 2.51.3, 2.52.1, 2.53.1, "
                      "2.54.1, 2.55.1 and 2.56.1" % rendered))
    return found


def _check_version(res: PreflightResult, version: Optional[str]) -> None:
    if not version:
        res.info("V9", "git version", "pass --git-version X.Y.Z to check known local-Git CVEs")
        res.info("V10", "git version", "no version supplied; version gates were not evaluated")
        return
    findings = version_findings(version)
    if not findings:
        res.ok("V9", "git version", "Git %s is not affected by the tracked 2025 clone CVEs"
               % ".".join(str(x) for x in (parse_git_version(version) or (0, 0, 0))))
        res.ok("V10", "git version", "Git %s is not affected by GHSA-vp2w-7xxj-jvxr" % version)
        return
    for vector, name, detail in findings:
        res.fail(vector, name, detail)


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------


def preflight(root: Optional[str] = None, git_version: Optional[str] = None) -> PreflightResult:
    start = os.path.abspath(root or os.getcwd())
    discovered, error = discover_repository(start)
    if error or discovered is None:
        raise ValueError(error or "cannot discover the repository")
    res = discovered
    assert res.git_dir and res.common_dir
    if not os.path.isdir(res.git_dir):
        res.fail("V6", "git directory", "missing git directory: %s" % res.git_dir)
        return res
    entries = _check_config(res)
    _check_hooks(res, entries)
    _check_attributes(res, entries)
    _check_metadata(res)
    _check_version(res, git_version)
    return res
