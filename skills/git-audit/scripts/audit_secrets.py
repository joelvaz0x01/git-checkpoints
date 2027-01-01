#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""Optional secret scans with an explicitly selected scanner.

The scanner is never auto-detected and never falls back to another tool: callers
name `betterleaks` or `gitleaks`, or store a local default in
`.git/git-audit/config.json`. Before any Git-based scan (including the preflight
check for staged changes), the filesystem-only repository preflight runs and a
failing repository is never scanned. Git invocations made here are hardened and
read-only. Output is redacted, scoped to the smallest target by default and
cached per scanner identity and configuration.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import audit_preflight
from audit_preflight import PreflightResult

LEAK_EXIT = 99
CACHE_FILE = "git-audit-secrets-cache.json"
CONFIG_REL = "git-audit/config.json"
CONFIG_MAX_BYTES = 4096
SCANNERS = ("betterleaks", "gitleaks")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class AuditError(Exception):
    """Usage or environment problem; exit status 2."""


def validate_revs(value: str) -> str:
    """Reject revision arguments that could be parsed as Git options."""
    if (not value or value.startswith("-") or _CONTROL_RE.search(value)
            or any(char.isspace() for char in value)):
        raise AuditError("invalid revision range: %r" % value)
    return value


@dataclass
class SecretsResult:
    status: str  # clean | leaks | error | unavailable | skipped
    detail: str = ""
    mode: str = ""
    tool: str = ""
    scanner: str = ""
    findings: List[Dict[str, object]] = field(default_factory=list)
    seconds: float = 0.0
    cached: bool = False
    command: List[str] = field(default_factory=list)
    preflight_warnings: int = 0


# ---------------------------------------------------------------------------
# hardened, read-only git calls used only after a clean preflight
# ---------------------------------------------------------------------------


def hardened_git_env() -> Dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key == "GIT_CONFIG_PARAMETERS" or key.startswith("GIT_CONFIG_KEY_") \
                or key.startswith("GIT_CONFIG_VALUE_"):
            env.pop(key, None)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    # Environment config has the highest precedence, so even programs spawned by
    # a scanner cannot re-enable hooks or fsmonitor from repository config.
    env["GIT_CONFIG_COUNT"] = "2"
    env["GIT_CONFIG_KEY_0"] = "core.hooksPath"
    env["GIT_CONFIG_VALUE_0"] = os.devnull
    env["GIT_CONFIG_KEY_1"] = "core.fsmonitor"
    env["GIT_CONFIG_VALUE_1"] = "false"
    return env


def hardened_git(args: Sequence[str], root: str, input_bytes: Optional[bytes] = None,
                 timeout: Optional[int] = None) -> Tuple[int, bytes, bytes]:
    cmd = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "diff.external=",
           "-c", "core.pager=cat", "-c", "core.askPass=",
           "-c", "core.hooksPath=" + os.devnull] + list(args)
    try:
        proc = subprocess.run(cmd, cwd=root, env=hardened_git_env(), input=input_bytes,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AuditError("git %s timed out" % " ".join(args[:2])) from exc
    except OSError as exc:
        raise AuditError("cannot run git: %s" % exc) from exc
    return proc.returncode, proc.stdout, proc.stderr


def _git_text(args: Sequence[str], root: str) -> Tuple[int, str, str]:
    rc, out, err = hardened_git(args, root)
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# scanner discovery and versions
# ---------------------------------------------------------------------------


def find_scanner(scanner: str, explicit: Optional[str] = None) -> Optional[str]:
    if scanner not in SCANNERS:
        raise AuditError("choose an explicit scanner: betterleaks or gitleaks")
    env_name = "BETTERLEAKS_BIN" if scanner == "betterleaks" else "GITLEAKS_BIN"
    cand = os.path.expanduser(explicit or os.environ.get(env_name) or scanner)
    if os.sep in cand or (os.altsep and os.altsep in cand):
        cand = os.path.abspath(cand)
        return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None
    return shutil.which(cand)


def scanner_version(exe: str) -> Optional[Tuple[int, int, int]]:
    try:
        p = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", (p.stdout + p.stderr).decode("utf-8", "replace"))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def gitleaks_style(ver: Optional[Tuple[int, int, int]]) -> Optional[str]:
    # `git --staged` only works from 8.20.0 (it is ignored in 8.19.x), while the hidden
    # `detect`/`protect` aliases still work there.
    if ver is None:
        return "modern"
    if ver >= (8, 20, 0):
        return "modern"
    return "legacy" if ver >= (8, 0, 0) else None


_CAPS_CACHE: Dict[Tuple[str, int, int, str], frozenset] = {}


def gitleaks_caps(exe: str, style: str, staged: bool = False) -> frozenset:
    """Long options this gitleaks build really has for the subcommand in use."""
    try:
        st = os.stat(exe)
        key = (os.path.abspath(exe), st.st_size, st.st_mtime_ns, "help")
    except OSError:
        key = (exe, 0, 0, "help")
    subcmd = "git" if style == "modern" else ("protect" if staged else "detect")
    key = key[:3] + (subcmd,)
    if key in _CAPS_CACHE:
        return _CAPS_CACHE[key]
    try:
        p = subprocess.run([exe, subcmd, "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        text = (p.stdout + p.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        text = ""
    caps = frozenset(name for name in (
        "--baseline-path", "--log-opts", "--no-banner", "--no-color", "--exit-code", "--redact")
        if name in text)
    _CAPS_CACHE[key] = caps
    return caps


def _resolve_path(value: Optional[str]) -> Optional[str]:
    """A user-supplied file path is relative to the caller's directory, not the repository root."""
    return None if value is None else os.path.abspath(os.path.expanduser(value))


def _tool_identity(path: str, scanner: str) -> str:
    try:
        st = os.stat(path)
        return "%s|%s|%d|%d" % (scanner, os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return "%s|%s" % (scanner, path)


def _file_digest(root: str, rel: Optional[str]) -> str:
    if not rel:
        return "-"
    path = rel if os.path.isabs(rel) else os.path.join(root, rel)
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return "-"


# ---------------------------------------------------------------------------
# cache
# ---------------------------------------------------------------------------


def _cache_key(root: str, mode: str, revs: Optional[str], tool: str, identity: str,
               scanner: str, config: Optional[str], baseline: Optional[str],
               ignore_file: Optional[str]) -> Optional[str]:
    h = hashlib.sha256()
    h.update(("v3\0%s\0%s\0%s\0%s\0%s\0" % (scanner, mode, revs or "", tool, identity)).encode("utf-8"))
    if mode == "staged":
        rc, out, _ = hardened_git(["write-tree"], root)
        if rc != 0:
            return None
        rc_head, head_tree, _ = hardened_git(["rev-parse", "--verify", "--quiet", "HEAD^{tree}"], root)
        h.update(out)
        h.update(b"\0head\0" + (head_tree.strip() if rc_head == 0 else b"no-head"))
    elif mode == "history":
        rc, out, _ = hardened_git(["rev-list", "--all"], root)
        if rc != 0:
            return None
        h.update(out)
    else:
        rc, out, _ = hardened_git(["rev-list", "--end-of-options", revs or "HEAD"], root)
        if rc != 0:
            return None
        h.update(out)
    if scanner == "gitleaks":
        for rel in (config, baseline, os.environ.get("GITLEAKS_CONFIG"), ".gitleaks.toml", ".gitleaksignore"):
            h.update(_file_digest(root, rel).encode("utf-8"))
        h.update(os.environ.get("GITLEAKS_CONFIG_TOML", "").encode("utf-8"))
    else:
        for rel in (config, ignore_file, os.environ.get("BETTERLEAKS_CONFIG")):
            h.update(_file_digest(root, rel).encode("utf-8"))
        h.update(os.environ.get("BETTERLEAKS_CONFIG_TOML", "").encode("utf-8"))
        h.update((os.environ.get("BETTERLEAKS_IGNORE_FILE", "") + "\0").encode("utf-8"))
        h.update((os.environ.get("BETTERLEAKS_VALIDATE", "") + "\0").encode("utf-8"))
    return h.hexdigest()


def _cache_file(git_dir: str) -> Optional[str]:
    directory = os.path.join(git_dir)
    if not os.path.isdir(directory):
        return None
    return os.path.join(directory, CACHE_FILE)


def _cache_load(path: Optional[str]) -> Dict[str, dict]:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if isinstance(value, dict)}


def _cache_timestamp(entry: dict) -> float:
    value = entry.get("ts", 0)
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _cache_store(path: Optional[str], key: str, mode: str) -> None:
    if not path:
        return
    data = _cache_load(path)
    data[key] = {"ts": time.time(), "mode": mode}
    for old in sorted(data, key=lambda k: _cache_timestamp(data[k]))[:-40]:
        data.pop(old, None)
    directory = os.path.dirname(os.path.abspath(path)) or "."
    try:
        fd, tmp = tempfile.mkstemp(prefix=".git-audit-secrets-", dir=directory)
    except OSError:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# command construction and report parsing
# ---------------------------------------------------------------------------


def gitleaks_command(exe: str, style: str, mode: str, report: str, revs: Optional[str],
                     config: Optional[str], baseline: Optional[str], caps: frozenset) -> List[str]:
    common = ["--redact", "--exit-code", str(LEAK_EXIT), "-f", "json", "-r", report]
    if "--no-banner" in caps:
        common.append("--no-banner")
    if "--no-color" in caps:
        common.append("--no-color")
    if config:
        common += ["-c", config]
    if baseline:
        common += ["-b", baseline]
    if style == "modern":
        cmd = [exe, "git"] + (["--staged"] if mode == "staged" else [])
        if revs:
            cmd.append("--log-opts=-m --end-of-options " + revs)
        return cmd + common + ["."]
    cmd = [exe, "protect", "--staged"] if mode == "staged" else [exe, "detect"]
    if revs:
        cmd.append("--log-opts=-m --end-of-options " + revs)
    return cmd + common + ["-s", "."]


def betterleaks_command(exe: str, mode: str, report: str, revs: Optional[str],
                        config: Optional[str], ignore_file: Optional[str]) -> List[str]:
    # Betterleaks 2.x has no --staged value for `git`; staged diffs go through stdin --git-diff.
    if mode == "staged":
        cmd = [exe, "stdin", "--git-diff"]
    else:
        cmd = [exe, "git"]
        if revs:
            cmd.append("--revision=" + revs)
    common = ["--redact", "--exit-code", str(LEAK_EXIT), "--no-banner", "--no-color",
              "--validate=false", "--analyze=false", "-o", report]
    if config:
        common += ["-c", config]
    if ignore_file:
        common += ["--ignore-file", ignore_file]
    if mode == "staged":
        return cmd + common
    return cmd + common + ["."]


def _read_report(path: str, scanner: str) -> Optional[List[Dict[str, object]]]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    raw: object
    if scanner == "gitleaks":
        raw = data
    else:
        if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
            return None
        raw = data["findings"]
    if not isinstance(raw, list) or any(not isinstance(f, dict) for f in raw):
        return None
    out: List[Dict[str, object]] = []
    for f in raw:
        if scanner == "gitleaks":
            # never copy Secret / Match into our output, even though --redact is on
            out.append({"rule": f.get("RuleID", ""), "file": f.get("File", ""),
                        "line": f.get("StartLine"), "commit": (f.get("Commit") or "")[:10],
                        "fingerprint": f.get("Fingerprint", ""),
                        "description": f.get("Description", "")})
        else:
            loc = f.get("location") if isinstance(f.get("location"), dict) else {}
            attrs = f.get("attributes") if isinstance(f.get("attributes"), dict) else {}
            match = f.get("match") if isinstance(f.get("match"), dict) else {}
            out.append({"rule": f.get("rule_id", ""), "file": loc.get("path", ""),
                        "line": loc.get("start_line"), "commit": (attrs.get("git.sha") or "")[:10],
                        "fingerprint": match.get("fingerprint") or f.get("fingerprint", ""),
                        "description": f.get("description", "")})
    return out


def _excerpt(text: str, lines: int = 6) -> str:
    kept = [_ANSI_RE.sub("", ln).rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


def _preflight_failure(result: PreflightResult) -> str:
    failed = [c for c in result.checks if c.level == "FAIL"]
    names = ", ".join("%s (%s)" % (c.name, c.vector) for c in failed[:6])
    more = "" if len(failed) <= 6 else " and %d more" % (len(failed) - 6)
    return "repository preflight failed; secret scan was not run: %s%s" % (names, more)


def run_preflight(root: str, git_version: Optional[str] = None) -> PreflightResult:
    try:
        return audit_preflight.preflight(root, git_version)
    except ValueError as exc:
        raise AuditError(str(exc)) from exc


def local_scanner(git_dir: str) -> Optional[str]:
    """Read the local default scanner from <git-dir>/git-audit/config.json."""
    path = os.path.join(git_dir, *CONFIG_REL.split("/"))
    if not os.path.lexists(path):
        return None
    parent = os.path.dirname(path)
    if os.path.islink(parent) or os.path.islink(path) or not os.path.isfile(path):
        raise AuditError("local config must be a regular file: .git/%s" % CONFIG_REL)
    try:
        if os.path.getsize(path) > CONFIG_MAX_BYTES:
            raise AuditError("local config is too large: .git/%s" % CONFIG_REL)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            raw = fh.read(CONFIG_MAX_BYTES + 1)
    except OSError as exc:
        raise AuditError("cannot read local config .git/%s: %s" % (CONFIG_REL, exc)) from exc
    if len(raw) > CONFIG_MAX_BYTES:
        raise AuditError("local config is too large: .git/%s" % CONFIG_REL)
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise AuditError("invalid JSON in local config .git/%s: %s" % (CONFIG_REL, exc)) from exc
    if not isinstance(data, dict):
        raise AuditError("local config .git/%s must be a JSON object" % CONFIG_REL)
    unknown = sorted(set(data) - {"scanner"})
    if unknown:
        raise AuditError("unknown key(s) in local config .git/%s: %s"
                         % (CONFIG_REL, ", ".join(unknown)))
    scanner = data.get("scanner")
    if not isinstance(scanner, str) or scanner not in SCANNERS:
        raise AuditError('local config "scanner" must be "betterleaks" or "gitleaks"')
    return scanner


def run_secrets(root: str, scanner: Optional[str], mode: str = "staged", revs: Optional[str] = None,
                exe: Optional[str] = None, config: Optional[str] = None,
                baseline: Optional[str] = None, ignore_file: Optional[str] = None,
                timeout: int = 120, use_cache: bool = True,
                git_version: Optional[str] = None) -> SecretsResult:
    if scanner is not None and scanner not in SCANNERS:
        raise AuditError("--scanner must be betterleaks or gitleaks")
    if mode == "range" and not revs:
        raise AuditError("--range needs a revision range such as origin/main..HEAD")
    if revs:
        revs = validate_revs(revs)
    config = _resolve_path(config)
    baseline = _resolve_path(baseline)
    ignore_file = _resolve_path(ignore_file)

    # Mandatory local repository audit before any Git-based scan, config read
    # or scanner execution.
    preflight = run_preflight(root, git_version)
    if preflight.failed:
        return SecretsResult("error", _preflight_failure(preflight), mode, scanner=scanner or "")
    warnings = sum(1 for c in preflight.checks if c.level == "warn")

    if scanner is None:
        git_dir = preflight.common_dir or preflight.git_dir
        assert git_dir
        scanner = local_scanner(git_dir)
        if scanner is None:
            raise AuditError("--scanner is required (betterleaks or gitleaks), or set \"scanner\" in "
                             ".git/%s" % CONFIG_REL)
    if scanner == "gitleaks" and ignore_file:
        raise AuditError("--ignore-file is a betterleaks option; gitleaks uses --config/.gitleaksignore")
    if scanner == "betterleaks" and baseline:
        raise AuditError("--baseline is a gitleaks option; betterleaks uses --ignore-file")

    path = find_scanner(scanner, exe)
    if not path:
        return SecretsResult("unavailable",
                             "%s is not installed or not executable (install it, or pass --binary/--%s path)"
                             % (scanner, scanner), mode, scanner, preflight_warnings=warnings)
    ver = scanner_version(path)
    identity = _tool_identity(path, scanner)
    tool = "%s %s" % (scanner, ".".join(str(x) for x in ver) if ver else "(unknown version)")
    if scanner == "gitleaks":
        style = gitleaks_style(ver)
        if style is None:
            return SecretsResult("unavailable", "%s is too old; gitleaks 8.x is required" % tool,
                                 mode, tool, scanner, preflight_warnings=warnings)
    else:
        style = "modern"
        if ver is None or ver < (2, 0, 0):
            return SecretsResult("unavailable", "%s is not supported; betterleaks 2.x is required" % tool,
                                 mode, tool, scanner, preflight_warnings=warnings)

    note = ""
    if mode == "staged":
        rc, _out, _err = hardened_git(["diff", "--cached", "--quiet"], root)
        if rc == 0:
            return SecretsResult("skipped", "nothing staged", mode, tool, scanner,
                                 preflight_warnings=warnings)
    elif mode == "since-last-tag":
        rc, out, _ = _git_text(["describe", "--tags", "--abbrev=0"], root)
        if rc != 0 or not out.strip():
            mode, note = "history", "no tag found, scanning the full history"
        else:
            tag = validate_revs(out.strip())
            rc, cnt, _ = _git_text(["rev-list", "--count", "--end-of-options", "%s..HEAD" % tag], root)
            if rc == 0 and cnt.strip() == "0":
                return SecretsResult("skipped", "no commits since %s" % tag, mode, tool, scanner,
                                     preflight_warnings=warnings)
            revs = "%s..HEAD" % tag

    caps = gitleaks_caps(path, style, mode == "staged") if scanner == "gitleaks" else frozenset()
    if scanner == "gitleaks":
        if revs and "--log-opts" not in caps:
            return SecretsResult("error", "%s cannot scan a revision range (no --log-opts; use a newer "
                                 "gitleaks or scan the staged changes)" % tool, mode, tool, scanner)
        if baseline and "--baseline-path" not in caps:
            return SecretsResult("error", "%s does not support --baseline (use gitleaks 8.13+)" % tool,
                                 mode, tool, scanner)

    key = (_cache_key(root, mode, revs, tool, identity, scanner, config, baseline, ignore_file)
           if use_cache else None)
    cache_path = _cache_file(preflight.git_dir or os.path.join(root, ".git")) if key else None
    if key and key in _cache_load(cache_path):
        return SecretsResult("clean", "identical content was already scanned clean", mode, tool, scanner,
                             cached=True, preflight_warnings=warnings)

    fd, report = tempfile.mkstemp(prefix="%s-" % scanner, suffix=".json")
    os.close(fd)
    try:
        stdin_bytes: Optional[bytes] = None
        if scanner == "gitleaks":
            cmd = gitleaks_command(path, style, mode, report, revs, config, baseline, caps)
        else:
            cmd = betterleaks_command(path, mode, report, revs, config, ignore_file)
            if mode == "staged":
                rc, diff_bytes, diff_err = hardened_git(
                    ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-color",
                     "--src-prefix=a/", "--dst-prefix=b/"], root)
                if rc != 0:
                    return SecretsResult("error", "cannot read the staged diff: %s"
                                         % _excerpt(diff_err.decode("utf-8", "replace")),
                                         mode, tool, scanner, command=cmd)
                stdin_bytes = diff_bytes
        started = time.time()
        try:
            p = subprocess.run(cmd, cwd=root, env=hardened_git_env(),
                               input=stdin_bytes, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=timeout)
            out = (p.stdout + p.stderr).decode("utf-8", "replace")
            if (scanner == "gitleaks" and ver is None and style == "modern"
                    and p.returncode == 1 and "unknown command" in out):
                caps = gitleaks_caps(path, "legacy", mode == "staged")
                cmd = gitleaks_command(path, "legacy", mode, report, revs, config, baseline, caps)
                p = subprocess.run(cmd, cwd=root, env=hardened_git_env(), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=timeout)
                out = (p.stdout + p.stderr).decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return SecretsResult("error", "scan did not finish within %ds, so the change is NOT verified "
                                 "clean (raise --timeout or scan a narrower range)" % timeout,
                                 mode, tool, scanner, command=cmd, preflight_warnings=warnings)
        except OSError as exc:
            return SecretsResult("error", "cannot run %s: %s" % (scanner, exc), mode, tool, scanner,
                                 command=cmd, preflight_warnings=warnings)
        elapsed = time.time() - started
        if p.returncode == 0:
            if key:
                _cache_store(cache_path, key, mode)
            return SecretsResult("clean", note, mode, tool, scanner, seconds=elapsed, command=cmd,
                                 preflight_warnings=warnings)
        if p.returncode == LEAK_EXIT:
            findings = _read_report(report, scanner)
            detail = note
            if findings is None:
                findings, detail = [], "report unreadable; %s said:\n" % scanner + _excerpt(out)
            return SecretsResult("leaks", detail, mode, tool, scanner, findings, elapsed,
                                 command=cmd, preflight_warnings=warnings)
        return SecretsResult("error", "%s failed (exit %d):\n%s" % (scanner, p.returncode, _excerpt(out)),
                             mode, tool, scanner, seconds=elapsed, command=cmd,
                             preflight_warnings=warnings)
    finally:
        try:
            os.remove(report)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# rendering and CLI
# ---------------------------------------------------------------------------


def render_secrets(res: SecretsResult) -> str:
    if res.status == "unavailable":
        return "secrets scan unavailable: %s" % res.detail
    if res.status == "skipped":
        return "secrets scan skipped: %s" % res.detail
    if res.status == "clean":
        if res.cached:
            return "%s: no leaks in %s (cached: identical content was already scanned clean)" % (
                res.tool, res.mode)
        return "%s: no leaks in %s (%.1fs)%s" % (res.tool, res.mode, res.seconds,
                                                 " - " + res.detail if res.detail else "")
    if res.status == "error":
        return "%s: scan error in %s: %s" % (res.tool, res.mode, res.detail)
    lines = ["%s (%s): LEAKS FOUND - %d finding%s (values redacted)" % (
        res.tool, res.mode, len(res.findings), "" if len(res.findings) == 1 else "s")]
    if res.detail:
        lines.append("  " + res.detail.replace("\n", "\n  "))
    for f in res.findings[:20]:
        where = "%s:%s" % (f.get("file"), f.get("line"))
        commit = " commit %s" % f.get("commit") if f.get("commit") else ""
        lines.append("  %-24s %-28s%s  fingerprint: %s" % (
            f.get("rule"), where, commit, f.get("fingerprint")))
    if len(res.findings) > 20:
        lines.append("  ... and %d more" % (len(res.findings) - 20))
    lines.append("Do not commit these. Remove the secret from the change; rotate it if it was ever pushed or shared.")
    if res.scanner == "betterleaks":
        lines.append("Confirmed false positive? Tell the user: betterleaks only reads a config passed with "
                     "--config or an ignore file passed with --ignore-file (never auto-loaded); add the "
                     "fingerprint there. Do not bypass the scan.")
    else:
        lines.append("Confirmed false positive? Tell the user: they can add the fingerprint to .gitleaksignore "
                     "or an allowlist in .gitleaks.toml. Do not bypass the scan.")
    return "\n".join(lines)


def add_parser(sub) -> None:
    sc = sub.add_parser(
        "secrets",
        help="optional secret scan with an explicitly selected scanner (betterleaks or gitleaks)",
        description="Runs the local repository preflight first, then scans only what is needed: staged "
                    "changes by default, commits since the last tag for releases, never the whole history "
                    "unless --history. Select the scanner with --scanner or configure a local default in "
                    ".git/git-audit/config.json; there is no auto-detection or fallback. Output is redacted "
                    "and compact. Exit 0 clean/skipped, 1 leaks or scan error, 2 usage, missing scanner or "
                    "blocked preflight.")
    sc.add_argument("--scanner", choices=SCANNERS,
                    help="scanner to use explicitly: betterleaks or gitleaks (default: the local "
                         ".git/git-audit/config.json scanner, if configured)")
    sc.add_argument("--root", help="repository directory (default: current directory)")
    g = sc.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true", help="staged changes (default)")
    g.add_argument("--since-last-tag", action="store_true", help="commits since the latest tag")
    g.add_argument("--range", metavar="REVS", help="a revision range such as origin/main..HEAD")
    g.add_argument("--history", action="store_true", help="the full history (slow on big repositories)")
    sc.add_argument("--binary", metavar="PATH",
                    help="scanner binary (default: GITLEAKS_BIN/BETTERLEAKS_BIN for the chosen scanner, "
                         "then PATH)")
    sc.add_argument("--config", metavar="FILE", help="scanner config file")
    sc.add_argument("--baseline", metavar="FILE", help="gitleaks baseline report (gitleaks only)")
    sc.add_argument("--ignore-file", metavar="FILE",
                    help="betterleaks ignore file (betterleaks only; never auto-loaded)")
    sc.add_argument("--timeout", type=int, default=120, metavar="SECONDS",
                    help="give up after this long (default 120)")
    sc.add_argument("--no-cache", action="store_true", help="always scan, even if identical content was clean")
    sc.add_argument("--git-version", metavar="X.Y.Z",
                    help="Git version to check against known CVEs during preflight")
    sc.add_argument("--json", action="store_true")
    sc.set_defaults(func=cmd_secrets)


def cmd_secrets(a: argparse.Namespace) -> int:
    for name in ("range", "config", "baseline", "ignore_file", "binary"):
        value = getattr(a, name)
        if value is not None and not value.strip():
            raise AuditError("--%s needs a non-empty value" % name.replace("_", "-"))
    if a.timeout <= 0:
        raise AuditError("--timeout must be a positive number of seconds")
    mode = ("since-last-tag" if a.since_last_tag else "range" if a.range is not None
            else "history" if a.history else "staged")
    root = os.path.abspath(a.root or os.getcwd())
    res = run_secrets(root, a.scanner, mode, a.range, a.binary, a.config, a.baseline,
                      a.ignore_file, a.timeout, not a.no_cache, a.git_version)
    if a.json:
        print(json.dumps({"status": res.status, "scanner": res.scanner, "mode": res.mode,
                          "tool": res.tool, "detail": res.detail, "cached": res.cached,
                          "seconds": round(res.seconds, 2), "findings": res.findings,
                          "preflight_warnings": res.preflight_warnings}, indent=2))
    else:
        if res.preflight_warnings and res.status in ("clean", "leaks"):
            print("preflight note: %d warning(s) from the repository audit; run `audit.py preflight` "
                  "for details" % res.preflight_warnings)
        print(render_secrets(res))
    if res.status == "unavailable":
        return 2
    return 1 if res.status in ("leaks", "error") else 0
