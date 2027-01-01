#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Refresh the README security badges from the skills.sh audit pipeline.

skills.sh runs Gen Agent Trust Hub, Socket and Snyk against public GitHub
skills. This script reads those published results and writes, for each
provider, a shields.io endpoint badge whose link points at the provider's
skills.sh audit page. It never asks skills.sh to rescan or runs the skills CLI.

The providers cannot be run locally: Gen Agent Trust Hub only scans its own
catalogue, and Socket and Snyk need account tokens. skills.sh is therefore the
scan engine; this script only reads and formats its results.

A provider result is published only when it is at least as new as the last
commit touching its skill folder. Missing, unavailable, malformed or stale
results show a grey `pending` badge. A failed audit is a result, not a CI
error: the script exits 0 for pass, warn, fail, pending and unavailable
results. It exits 2 for bad usage or a badge write failure.

Usage:
    python3 tools/security_audit.py --source owner/repo --skill git-checkpoints \
        --badges security/badges --summary "$GITHUB_STEP_SUMMARY"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

DEFAULT_API = "https://skills.sh"
# Undocumented compact feed used as a best-effort fallback when the detailed
# API lags or refuses unauthenticated requests; it may change without notice.
COMPACT_URL = "https://www.skills.sh/tele/audit"
MAX_RESPONSE = 1 << 20
PROVIDERS = (
    ("gen", "Gen", "Gen Agent Trust Hub", "agent-trust-hub"),
    ("socket", "Socket", "Socket", "socket"),
    ("snyk", "Snyk", "Snyk", "snyk"),
)
PROVIDER_BY_NAME = {
    "gen": "gen",
    "gen agent trust hub": "gen",
    "agent trust hub": "gen",
    "ath": "gen",
    "socket": "socket",
    "snyk": "snyk",
}
RISK_PASS = {"none", "safe", "low"}
RISK_WARN = {"medium"}
RISK_FAIL = {"high", "critical"}


class _NoCrossOriginAuthRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects that would forward an Authorization header to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        has_auth = any(name.lower() == "authorization" for name in req.headers)
        if has_auth:
            old = urllib.parse.urlsplit(req.full_url)
            new = urllib.parse.urlsplit(newurl)
            if (old.scheme.lower(), old.netloc.lower()) != (new.scheme.lower(), new.netloc.lower()):
                return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_NoCrossOriginAuthRedirect)


def fetch_json(url: str, timeout: int = 15, headers: Optional[Dict[str, str]] = None):
    """Return (status, decoded JSON) or (None, None) on a transport error."""
    request = urllib.request.Request(
        url,
        headers=dict(
            {"Accept": "application/json", "User-Agent": "git-checkpoints-security-audit"},
            **(headers or {}),
        ),
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                return None, None
            try:
                return response.getcode(), json.loads(body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return response.getcode(), None
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, None
        finally:
            exc.close()
    except (urllib.error.URLError, OSError):
        return None, None


def _quote_path(value: str) -> str:
    return "/".join(urllib.parse.quote(part, safe="") for part in value.split("/") if part)


def detail_url(api: str, source: str, skill: str) -> str:
    return "%s/api/v1/skills/audit/%s/%s" % (
        api.rstrip("/"),
        _quote_path(source),
        urllib.parse.quote(skill, safe=""),
    )


def compact_url(base: str, source: str, skill: str) -> str:
    return "%s?%s" % (
        base,
        urllib.parse.urlencode({"source": source, "skills": skill}),
    )


def provider_key(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    return PROVIDER_BY_NAME.get(str(name).strip().lower())


def derive_status(entry: Dict) -> str:
    status = str(entry.get("status") or "").strip().lower()
    if status in ("pass", "warn", "fail"):
        return status
    risk = str(entry.get("riskLevel") or entry.get("risk") or "").strip().lower()
    if risk in RISK_PASS:
        return "pass"
    if risk in RISK_WARN:
        return "warn"
    if risk in RISK_FAIL:
        return "fail"
    return "unknown"


def parse_detail(data: Dict) -> Dict[str, Dict]:
    found = {}
    audits = data.get("audits")
    if not isinstance(audits, list):
        return found
    for entry in audits:
        if not isinstance(entry, dict):
            continue
        key = provider_key(entry.get("provider"))
        if key:
            found[key] = dict(entry)
    return found


def parse_compact(data: Dict, skill: str) -> Dict[str, Dict]:
    payload = data.get(skill)
    if not isinstance(payload, dict):
        payload = data if any(k in data for k in ("ath", "socket", "snyk")) else {}
    found = {}
    for source_key, target in (("ath", "gen"), ("socket", "socket"), ("snyk", "snyk")):
        entry = payload.get(source_key)
        if isinstance(entry, dict):
            found[target] = dict(entry)
    return found


_ISO_TIMESTAMP = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)


def _parse_timestamp(value) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    match = _ISO_TIMESTAMP.match(value.strip())
    if not match:
        return None
    date, clock, fraction, zone = match.groups()
    text = "%sT%s" % (date, clock)
    if fraction:
        text += "." + (fraction + "000000")[:6]
    if not zone or zone == "Z":
        text += "+00:00"
    elif len(zone) == 5:
        text += zone[:3] + ":" + zone[3:]
    else:
        text += zone
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def entry_timestamp(entry: Optional[Dict]) -> Optional[datetime]:
    if not isinstance(entry, dict):
        return None
    for key in ("auditedAt", "analyzedAt"):
        parsed = _parse_timestamp(entry.get(key))
        if parsed is not None:
            return parsed
    return None


def skill_commit_time(
    skill: str,
    repo_root: str = ".",
    runner: Callable = subprocess.run,
) -> Optional[datetime]:
    """Return the last commit time for skills/<skill>, or None on failure."""
    try:
        result = runner(
            ["git", "-C", repo_root, "log", "-1", "--format=%cI", "--",
             "skills/%s" % skill],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    output = (result.stdout or "").strip()
    if not output:
        return None
    return _parse_timestamp(output.splitlines()[0])


def entry_is_current(entry: Optional[Dict], skill_changed_at: Optional[datetime]) -> bool:
    """Return whether an audit exists and is not older than the skill folder."""
    if not isinstance(entry, dict) or skill_changed_at is None:
        return False
    audited_at = entry_timestamp(entry)
    return audited_at is not None and audited_at >= skill_changed_at


def newest_entry(primary: Optional[Dict], fallback: Optional[Dict]) -> Optional[Dict]:
    """Keep the provider entry with the newest audit timestamp.

    A timestamped entry beats one without a parseable timestamp; ties and
    entries without parseable timestamps on both sides keep the primary
    payload, so the detailed API remains authoritative when both feeds agree.
    """
    if primary is None:
        return fallback
    if fallback is None:
        return primary
    primary_time = entry_timestamp(primary)
    fallback_time = entry_timestamp(fallback)
    if fallback_time is not None and (primary_time is None or fallback_time > primary_time):
        return fallback
    return primary


def fetch_audits(
    api: str,
    compact_base: str,
    source: str,
    skill: str,
    fetch: Callable = fetch_json,
    timeout: int = 15,
) -> Tuple[Dict[str, Dict], Optional[str]]:
    """Return (provider entries, diagnostic) from the detailed API and the compact feed."""
    detail: Dict[str, Dict] = {}
    detail_status, detail_data = fetch(detail_url(api, source, skill), timeout=timeout)
    if detail_status == 200 and isinstance(detail_data, dict):
        detail = parse_detail(detail_data)

    compact_status, compact_data = fetch(compact_url(compact_base, source, skill), timeout=timeout)
    compact: Dict[str, Dict] = {}
    if compact_status == 200 and isinstance(compact_data, dict):
        compact = parse_compact(compact_data, skill)

    # The detail payload carries summaries and risk levels; the compact feed
    # can update before the detail API catches up, so keep whichever entry has
    # the newer audit timestamp.
    found: Dict[str, Dict] = {}
    for key in set(detail) | set(compact):
        chosen = newest_entry(detail.get(key), compact.get(key))
        if chosen is not None:
            found[key] = chosen
    if found:
        if detail and compact:
            return found, "detail+compact"
        return found, "detail" if detail else "compact"
    if detail_status == 200:
        return {}, "detail-empty"
    if compact_status == 200:
        return {}, "compact-empty"
    if compact_status is None:
        return {}, "unavailable"
    if detail_status is not None and detail_status not in (404,):
        return {}, "detail-http-%s" % detail_status
    return {}, "compact-http-%s" % compact_status


def badge(key: str, entry: Optional[Dict]) -> Dict:
    label = {item[0]: item[2] for item in PROVIDERS}[key]
    result = {"schemaVersion": 1, "label": label, "message": "pending", "color": "lightgrey"}
    if not entry:
        return result

    status = derive_status(entry)
    result["message"] = status

    if status == "pass":
        result["color"] = "brightgreen"
    elif status == "warn":
        result["color"] = "yellow"
    elif status == "fail":
        result["color"] = "red"
    return result


def _atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".security-badge-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_badges(directory: str, entries: Dict[str, Dict]) -> List[str]:
    if os.path.islink(directory):
        raise OSError("%s is a symlink; refusing to write through it" % directory)
    os.makedirs(directory, exist_ok=True)
    changed = []
    for key, _short, _full, _slug in PROVIDERS:
        path = os.path.join(directory, key + ".json")
        if os.path.islink(path):
            raise OSError("%s is a symlink; refusing to write through it" % path)
        text = json.dumps(badge(key, entries.get(key)), indent=2, sort_keys=True) + "\n"
        old = None
        try:
            with open(path, encoding="utf-8") as fh:
                old = fh.read()
        except (OSError, UnicodeError):
            old = None
        if old != text:
            _atomic_write_text(path, text)
            changed.append(path)
    return changed


def _summary_text(value, limit: Optional[int] = None, table: bool = False) -> str:
    """Render untrusted audit text as one escaped Markdown fragment."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(value)).strip()
    if limit and len(text) > limit:
        text = text[:limit - 3] + "..."
    text = text.replace("\\", "\\\\")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = text.replace("`", "'").replace("[", "\\[").replace("]", "\\]")
    if table:
        text = text.replace("|", "\\|")
    return text


def summary_markdown(
    source: str,
    skill: str,
    entries: Dict[str, Dict],
    note: Optional[str],
    diagnostic: Optional[str],
) -> str:
    source_text = _summary_text(source)
    skill_text = _summary_text(skill)
    lines = [
        "## Security audits",
        "",
        "Source: `%s` · Skill: `%s`" % (source_text, skill_text),
        "",
        "| Audit | Result | Checked | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for key, short, full, _slug in PROVIDERS:
        entry = entries.get(key) or {}
        status = derive_status(entry) if entry else "pending"
        checked = _summary_text(
            entry.get("auditedAt") or entry.get("analyzedAt") or "—", 64, table=True) or "—"
        detail = _summary_text(entry.get("summary") or "", 160, table=True)
        lines.append("| %s | **%s** | %s | %s |" % (full, status, checked, detail))
    lines += [
        "",
        "A failed audit is a result, not a CI error. Each badge links to its provider's",
        "security page on skills.sh.",
    ]
    if diagnostic and diagnostic not in ("detail", "compact"):
        lines += ["", "Audit feed: `%s`." % _summary_text(diagnostic)]
    if note:
        lines += ["", "Note: %s." % _summary_text(note)]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default=os.environ.get("GITHUB_REPOSITORY"),
                        help="GitHub repository as owner/repo (default: GITHUB_REPOSITORY)")
    parser.add_argument("--skill", default="git-checkpoints", help="skill slug (default: %(default)s)")
    parser.add_argument("--badges", default="security/badges", help="badge output directory")
    parser.add_argument("--summary", help="append a Markdown report to this file (GitHub step summary)")
    parser.add_argument("--api-url", default=DEFAULT_API, help="skills.sh API base URL")
    parser.add_argument("--compact-url", default=COMPACT_URL, help="compact audit feed URL")
    args = parser.parse_args(argv)

    source_parts = (args.source or "").split("/")
    if len(source_parts) != 2 or any(not part or part in (".", "..") for part in source_parts):
        print("error: --source owner/repo is required", file=sys.stderr)
        return 2

    fetched, diagnostic = fetch_audits(
        args.api_url,
        args.compact_url,
        args.source,
        args.skill,
    )
    skill_changed_at = skill_commit_time(args.skill)
    entries = {}
    stale = False
    for key, entry in fetched.items():
        if entry_is_current(entry, skill_changed_at):
            entries[key] = entry
        else:
            stale = True
    note = None
    if fetched and stale:
        if skill_changed_at is None:
            note = "cannot determine the latest commit for skills/%s; showing pending" % args.skill
        else:
            note = "waiting for an audit newer than the latest change to skills/%s" % args.skill

    try:
        changed = write_badges(args.badges, entries)
    except (OSError, UnicodeError) as exc:
        print("error: cannot write badges: %s" % exc, file=sys.stderr)
        return 2
    for key, _short, full, _slug in PROVIDERS:
        entry = entries.get(key) or {}
        status = derive_status(entry) if entry else "pending"
        print("%s: %s" % (full, status))
    if changed:
        print("updated: " + ", ".join(os.path.basename(path) for path in changed))
    else:
        print("badges unchanged")

    report = summary_markdown(args.source, args.skill, entries, note, diagnostic)
    print(report)
    if args.summary:
        try:
            with open(args.summary, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(report)
        except (OSError, UnicodeError) as exc:
            print("warning: cannot write summary: %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
