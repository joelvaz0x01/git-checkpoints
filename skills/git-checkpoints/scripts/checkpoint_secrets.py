#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""`checkpoint.py secrets`: optional gitleaks scans with caching and redacted output.

The scanner is never required: when it is missing the result is `unavailable`,
which `commit` treats as "skip", not "clean".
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
from typing import Dict, List, Optional, Tuple

from checkpoint_common import CheckpointError, git, read_text, toplevel


# ---------------------------------------------------------------------------
# secrets scanning with gitleaks (optional: runs only when it is installed)
# ---------------------------------------------------------------------------

LEAK_EXIT = 99  # gitleaks exits 1 on errors, so "leaks found" gets its own code
SECRETS_CACHE = "checkpoint-secrets-cache.json"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def validate_revs(value: str) -> str:
    """Reject revision arguments that could be parsed as Git options."""
    if (not value or value.startswith("-") or _CONTROL_RE.search(value)
            or any(char.isspace() for char in value)):
        raise CheckpointError("invalid revision range: %r" % value)
    return value


@dataclass
class SecretsResult:
    status: str  # clean | leaks | error | unavailable | skipped
    detail: str = ""
    mode: str = ""
    tool: str = ""
    findings: List[Dict[str, object]] = field(default_factory=list)
    seconds: float = 0.0
    cached: bool = False
    command: List[str] = field(default_factory=list)


def find_gitleaks(explicit: Optional[str] = None) -> Optional[str]:
    cand = os.path.expanduser(explicit or os.environ.get("GITLEAKS_BIN") or "gitleaks")
    if os.sep in cand or (os.altsep and os.altsep in cand):
        cand = os.path.abspath(cand)  # the scan runs with cwd=<repo root>; keep a caller-relative path valid
        return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None
    return shutil.which(cand)


def _resolve_path(value: Optional[str]) -> Optional[str]:
    """A user-supplied file path is relative to the caller's directory, not to the repository root."""
    return None if value is None else os.path.abspath(os.path.expanduser(value))


def gitleaks_version(exe: str) -> Optional[Tuple[int, int, int]]:
    try:
        p = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", (p.stdout + p.stderr).decode("utf-8", "replace"))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def gitleaks_style(ver: Optional[Tuple[int, int, int]]) -> Optional[str]:
    # `git --staged` only works from 8.20.0 (it is ignored in 8.19.x), while the hidden `detect`/`protect`
    # aliases still work there. Use the new commands from 8.20/9.x; unknown builds try modern and fall back.
    if ver is None:
        return "modern"
    if ver >= (9, 0, 0):
        return "modern"
    if ver >= (8, 20, 0):
        return "modern"
    return "legacy" if ver >= (8, 0, 0) else None


_CAPS_CACHE: Dict[Tuple[str, int, int, str], frozenset] = {}


def gitleaks_caps(exe: str, style: str, staged: bool = False) -> frozenset:
    """Long options this gitleaks build really has for the subcommand in use (8.0-8.12 lack
    --baseline-path and suppressible banners, 8.15.1 lacks --no-color), detected once per binary identity."""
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


def gitleaks_command(exe: str, style: str, mode: str, report: str, revs: Optional[str],
                     config: Optional[str], baseline: Optional[str], caps: frozenset) -> List[str]:
    # Bare --redact means 100% on every 8.x (bool on old builds, optional uint on 8.18+); json report ->
    # compact, parseable summary that never contains the secret; custom exit code to tell leaks from errors.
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
            # -m: merge commits normally show no diff, hiding resolutions.
            cmd.append("--log-opts=-m --end-of-options " + revs)
        return cmd + common + ["."]
    cmd = [exe, "protect", "--staged"] if mode == "staged" else [exe, "detect"]
    if revs:
        cmd.append("--log-opts=-m --end-of-options " + revs)
    return cmd + common + ["-s", "."]


def _tool_identity(path: str) -> str:
    """Cache identity of the scanner binary itself, so upgrading gitleaks cannot reuse old clean results."""
    try:
        st = os.stat(path)
        return "%s|%d|%d" % (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return path


def _file_digest(root: str, rel: Optional[str]) -> str:
    if not rel:
        return "-"
    path = rel if os.path.isabs(rel) else os.path.join(root, rel)
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return "-"


def _secrets_cache_key(root: str, mode: str, revs: Optional[str], tool: str, identity: str,
                       config: Optional[str], baseline: Optional[str]) -> Optional[str]:
    h = hashlib.sha256()
    h.update(("v2\0%s\0%s\0%s\0%s\0" % (mode, revs or "", tool, identity)).encode("utf-8"))
    if mode == "staged":
        rc, out, _ = git(["write-tree"], root)  # hash of exactly what would be committed
        if rc != 0:
            return None
        rc_head, head_tree, _ = git(["rev-parse", "--verify", "--quiet", "HEAD^{tree}"], root)
        h.update(out.encode("utf-8"))
        # --staged scans the diff from HEAD to the index, so the same index tree
        # is different content after HEAD moves (for example reset --soft).
        h.update(b"\0head\0" + (head_tree.strip() if rc_head == 0 else "no-head").encode("utf-8"))
    elif mode == "history":
        rc, out, _ = git(["rev-list", "--all"], root)
        if rc != 0:
            return None
        h.update(out.encode("utf-8"))
    else:
        rc, out, _ = git(["rev-list", "--end-of-options", revs or "HEAD"], root)
        if rc != 0:
            return None
        h.update(out.encode("utf-8"))
    for rel in (config, baseline, os.environ.get("GITLEAKS_CONFIG"), ".gitleaks.toml", ".gitleaksignore"):
        h.update(_file_digest(root, rel).encode("utf-8"))
    h.update(os.environ.get("GITLEAKS_CONFIG_TOML", "").encode("utf-8"))  # inline TOML, not a path
    return h.hexdigest()


def _cache_file(root: str) -> Optional[str]:
    rc, out, _ = git(["rev-parse", "--git-path", SECRETS_CACHE], root)
    if rc != 0 or not out.strip():
        return None
    p = out.strip()
    return p if os.path.isabs(p) else os.path.join(root, p)


def _cache_load(path: Optional[str]) -> Dict[str, dict]:
    if not path:
        return {}
    try:
        data = json.loads(read_text(path) or "{}")
    except ValueError:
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
        fd, tmp = tempfile.mkstemp(prefix=".checkpoint-secrets-", dir=directory)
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


def _read_report(path: str) -> Optional[List[Dict[str, object]]]:
    try:
        data = json.loads(read_text(path) or "[]")
    except ValueError:
        return None
    if not isinstance(data, list) or any(not isinstance(f, dict) for f in data):
        return None
    out: List[Dict[str, object]] = []
    for f in data:
        # never copy Secret / Match into our output, even though --redact is on
        out.append({"rule": f.get("RuleID", ""), "file": f.get("File", ""), "line": f.get("StartLine"),
                    "commit": (f.get("Commit") or "")[:10], "fingerprint": f.get("Fingerprint", ""),
                    "description": f.get("Description", "")})
    return out


def _excerpt(text: str, lines: int = 6) -> str:
    kept = [_ANSI_RE.sub("", ln).rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


def run_secrets(root: str, mode: str = "staged", revs: Optional[str] = None, exe: Optional[str] = None,
                config: Optional[str] = None, baseline: Optional[str] = None, timeout: int = 120,
                use_cache: bool = True) -> SecretsResult:
    path = find_gitleaks(exe)
    if not path:
        return SecretsResult("unavailable", "gitleaks not found (install it, or point GITLEAKS_BIN at it)", mode)
    config = _resolve_path(config)
    baseline = _resolve_path(baseline)
    ver = gitleaks_version(path)
    style = gitleaks_style(ver)
    identity = _tool_identity(path)
    tool = "gitleaks " + (".".join(str(x) for x in ver) if ver else "(unknown version)")
    if style is None:
        return SecretsResult("unavailable", "%s is too old; gitleaks 8.x is required" % tool, mode, tool)

    note = ""
    if mode == "staged":
        if git(["diff", "--cached", "--quiet"], root)[0] == 0:
            return SecretsResult("skipped", "nothing staged", mode, tool)
    elif mode == "since-last-tag":
        rc, out, _ = git(["describe", "--tags", "--abbrev=0"], root)
        if rc != 0 or not out.strip():
            mode, note = "history", "no tag found, scanning the full history"
        else:
            tag = validate_revs(out.strip())
            rc, cnt, _ = git(["rev-list", "--count", "--end-of-options", "%s..HEAD" % tag], root)
            if rc == 0 and cnt.strip() == "0":
                return SecretsResult("skipped", "no commits since %s" % tag, mode, tool)
            revs = "%s..HEAD" % tag
    elif mode == "range" and not revs:
        raise CheckpointError("--range needs a revision range such as origin/main..HEAD")
    if revs:
        revs = validate_revs(revs)

    caps = gitleaks_caps(path, style, mode == "staged")
    if revs and "--log-opts" not in caps:
        return SecretsResult("error", "%s cannot scan a revision range (no --log-opts; use a newer gitleaks "
                             "or scan the staged changes)" % tool, mode, tool)
    if baseline and "--baseline-path" not in caps:
        return SecretsResult("error", "%s does not support --baseline (use gitleaks 8.13+)" % tool, mode, tool)

    key = _secrets_cache_key(root, mode, revs, tool, identity, config, baseline) if use_cache else None
    cache_path = _cache_file(root) if key else None
    if key and key in _cache_load(cache_path):
        return SecretsResult("clean", "identical content was already scanned clean", mode, tool, cached=True)

    fd, report = tempfile.mkstemp(prefix="gitleaks-", suffix=".json")
    os.close(fd)
    try:
        cmd = gitleaks_command(path, style, mode, report, revs, config, baseline, caps)
        started = time.time()
        try:
            p = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            out = (p.stdout + p.stderr).decode("utf-8", "replace")
            if ver is None and style == "modern" and p.returncode == 1 and "unknown command" in out:
                caps = gitleaks_caps(path, "legacy", mode == "staged")
                cmd = gitleaks_command(path, "legacy", mode, report, revs, config, baseline, caps)
                p = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
                out = (p.stdout + p.stderr).decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return SecretsResult("error", "scan did not finish within %ds, so the change is NOT verified clean "
                                 "(raise --timeout or scan a narrower range)" % timeout, mode, tool, command=cmd)
        except OSError as e:
            return SecretsResult("error", "cannot run gitleaks: %s" % e, mode, tool, command=cmd)
        elapsed = time.time() - started
        if p.returncode == 0:
            if key:
                _cache_store(cache_path, key, mode)
            return SecretsResult("clean", note, mode, tool, seconds=elapsed, command=cmd)
        if p.returncode == LEAK_EXIT:
            findings = _read_report(report)
            detail = note
            if findings is None:
                findings, detail = [], "report unreadable; gitleaks said:\n" + _excerpt(out)
            return SecretsResult("leaks", detail, mode, tool, findings, elapsed, command=cmd)
        return SecretsResult("error", "gitleaks failed (exit %d):\n%s" % (p.returncode, _excerpt(out)),
                             mode, tool, seconds=elapsed, command=cmd)
    finally:
        try:
            os.remove(report)
        except OSError:
            pass


def _render_secrets(res: SecretsResult, brief: bool = False) -> str:
    if res.status in ("unavailable", "skipped"):
        return "secrets scan skipped: %s" % res.detail
    if res.status == "clean":
        if res.cached:
            return "%s: no leaks in %s (cached: identical content was already scanned clean)" % (res.tool, res.mode)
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
        lines.append("  %-24s %-28s%s  fingerprint: %s" % (f.get("rule"), where, commit, f.get("fingerprint")))
    if len(res.findings) > 20:
        lines.append("  ... and %d more" % (len(res.findings) - 20))
    lines.append("Do not commit these. Remove the secret from the change; rotate it if it was ever pushed or shared.")
    lines.append("Confirmed false positive? Tell the user: they can add the fingerprint to .gitleaksignore or an "
                 "allowlist in .gitleaks.toml. Do not bypass the scan.")
    return "\n".join(lines)


def _secrets_hint(rep: "Report") -> None:
    if find_gitleaks():
        rep.info("secrets", "gitleaks is installed: run `checkpoint.py secrets --since-last-tag` before tagging "
                 "(the release commit itself is scanned by `checkpoint.py commit`)")


def add_parser(sub) -> None:
    sc = sub.add_parser("secrets", help="scan for secrets with gitleaks (skipped if it is not installed)",
                        description="Scans only what is needed: staged changes by default, commits since the last "
                                    "tag for releases, never the whole history unless --history. Output is "
                                    "redacted and compact. Results for identical content are cached. Exit 0 "
                                    "clean/skipped, 1 leaks or scan error, 2 gitleaks missing with --require.")
    g = sc.add_mutually_exclusive_group()
    g.add_argument("--staged", action="store_true", help="staged changes (default)")
    g.add_argument("--since-last-tag", action="store_true", help="commits since the latest tag")
    g.add_argument("--range", metavar="REVS", help="a revision range such as origin/main..HEAD")
    g.add_argument("--history", action="store_true", help="the full history (slow on big repositories)")
    sc.add_argument("--require", action="store_true", help="exit 2 if gitleaks is not installed")
    sc.add_argument("--gitleaks", metavar="PATH", help="gitleaks binary (default: GITLEAKS_BIN or PATH)")
    sc.add_argument("--config", metavar="FILE", help="gitleaks config (default: .gitleaks.toml if present)")
    sc.add_argument("--baseline", metavar="FILE", help="gitleaks baseline report of known findings")
    sc.add_argument("--timeout", type=int, default=120, metavar="SECONDS",
                    help="give up after this long (default 120)")
    sc.add_argument("--no-cache", action="store_true", help="always scan, even if identical content was clean")
    sc.add_argument("--json", action="store_true")


def cmd_secrets(a: argparse.Namespace) -> int:
    root = toplevel()
    for name in ("range", "config", "baseline", "gitleaks"):
        value = getattr(a, name)
        if value is not None and not value.strip():
            raise CheckpointError("--%s needs a non-empty value" % name)
    if a.timeout <= 0:
        raise CheckpointError("--timeout must be a positive number of seconds")
    mode = ("since-last-tag" if a.since_last_tag else "range" if a.range is not None
            else "history" if a.history else "staged")
    res = run_secrets(root, mode, a.range, a.gitleaks, a.config, a.baseline, a.timeout, not a.no_cache)
    if a.json:
        print(json.dumps({"status": res.status, "mode": res.mode, "tool": res.tool, "detail": res.detail,
                          "cached": res.cached, "seconds": round(res.seconds, 2), "findings": res.findings}, indent=2))
    else:
        print(_render_secrets(res))
    if res.status == "unavailable" and a.require:
        return 2
    return 1 if res.status in ("leaks", "error") else 0
