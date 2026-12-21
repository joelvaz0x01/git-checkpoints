#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Create or complete a GitHub Release from a notes file, using the REST API.

The release workflow runs this after a tag push. It uses no `gh` command and no
third-party action. A release that is already published is left untouched: a
published release is immutable, so a wrong one is fixed with a new patch
release. A draft release with the same tag is completed, and a missing release
is created.

Exit codes: 0 ok, 1 API or input error, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Optional, Tuple

API_VERSION = "2026-03-10"
MAX_BODY = 125000  # GitHub's release-body limit, in characters
MAX_RESPONSE = 1 << 20
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
_PRERELEASE_RE = re.compile(r"^v?\d+\.\d+\.\d+-")

Request = Callable[[str, str, str, Optional[Dict]], Tuple[int, Optional[Dict]]]


class ReleaseError(Exception):
    """A release could not be created or completed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the token is never sent to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def prerelease(tag: str) -> bool:
    """Whether a SemVer tag names a prerelease, such as v1.4.0-rc.1."""
    return bool(_PRERELEASE_RE.match(tag))


def _detail(data: Optional[Dict]) -> str:
    if isinstance(data, dict):
        message = data.get("message")
        if message:
            return ": " + str(message)[:200]
    return ""


def _validate_repo(repo: str) -> Tuple[str, str]:
    if not _REPO_RE.match(repo) or any(part in (".", "..") for part in repo.split("/")):
        raise ReleaseError("--repo must be owner/name")
    return repo.split("/", 1)


def _validate_tag(tag: str) -> str:
    if not tag or tag.startswith("-") or any(ord(char) < 32 for char in tag):
        raise ReleaseError("--tag must be a non-empty tag name")
    return tag


def request_json(method: str, url: str, token: str, payload: Optional[Dict] = None,
                 timeout: int = 30) -> Tuple[int, Optional[Dict]]:
    """Return (status, decoded JSON) for one GitHub API request."""
    data = None
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "User-Agent": "git-checkpoints-release",
        "X-GitHub-Api-Version": API_VERSION,
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            body = response.read(MAX_RESPONSE + 1)
            status = response.getcode()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_RESPONSE + 1)
        finally:
            exc.close()
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        raise ReleaseError("request to %s failed: %s" % (url, exc))
    if len(body) > MAX_RESPONSE:
        raise ReleaseError("response from %s is too large" % url)
    if not body:
        return status, None
    try:
        decoded = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, None
    return status, decoded if isinstance(decoded, dict) else None


def _create_payload(tag: str, notes: str, target: Optional[str]) -> Dict:
    payload = {
        "tag_name": tag,
        "name": tag,
        "body": notes,
        "draft": False,
        "prerelease": prerelease(tag),
    }
    if target:
        payload["target_commitish"] = target
    return payload


def _update_payload(tag: str, notes: str) -> Dict:
    return {
        "name": tag,
        "body": notes,
        "draft": False,
        "prerelease": prerelease(tag),
    }


def publish(repo: str, tag: str, notes: str, target: Optional[str] = None,
            token: str = "", api: str = "https://api.github.com",
            request: Request = request_json) -> Tuple[str, str]:
    """Create or complete one release. Return (state, html_url)."""
    owner, name = _validate_repo(repo)
    tag = _validate_tag(tag)
    if not token:
        raise ReleaseError("no token: set GITHUB_TOKEN")
    if not notes.strip():
        raise ReleaseError("the notes file is empty")
    if len(notes) > MAX_BODY:
        raise ReleaseError("the notes are %d characters; GitHub allows at most %d"
                           % (len(notes), MAX_BODY))
    if target and not _SHA_RE.match(target):
        raise ReleaseError("--target must be a commit SHA")
    base = "%s/repos/%s/%s" % (api.rstrip("/"),
                               urllib.parse.quote(owner, safe=""),
                               urllib.parse.quote(name, safe=""))
    tag_path = urllib.parse.quote(tag, safe="")
    status, data = request("GET", base + "/releases/tags/" + tag_path, token)
    if status == 200:
        if not isinstance(data, dict):
            raise ReleaseError("the release for %s has no readable body" % tag)
        url = str(data.get("html_url") or "")
        if data.get("draft") is False:
            return "unchanged", url
        release_id = data.get("id")
        if not isinstance(release_id, int):
            raise ReleaseError("the draft release for %s has no id" % tag)
        status, data = request("PATCH", base + "/releases/%d" % release_id, token,
                               _update_payload(tag, notes))
        if status not in (200, 201):
            raise ReleaseError("cannot complete the draft release for %s: HTTP %s%s"
                               % (tag, status, _detail(data)))
        return "published", str((data or {}).get("html_url") or url)
    if status == 404:
        status, data = request("POST", base + "/releases", token,
                               _create_payload(tag, notes, target))
        if status not in (200, 201):
            raise ReleaseError("cannot create the release for %s: HTTP %s%s"
                               % (tag, status, _detail(data)))
        return "published", str((data or {}).get("html_url") or "")
    raise ReleaseError("cannot read the release for %s: HTTP %s%s"
                       % (tag, status, _detail(data)))


def _read_notes(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeError) as exc:
        raise ReleaseError("cannot read the notes file %s: %s" % (path, exc))


def main(argv=None, request: Request = request_json) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--tag", required=True, help="the release tag, e.g. v1.4.0")
    parser.add_argument("--notes-file", required=True, help="the complete release notes")
    parser.add_argument("--target", help="the tagged commit SHA")
    parser.add_argument("--api-url", default=os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    try:
        notes = _read_notes(args.notes_file)
        state, url = publish(args.repo, args.tag, notes, args.target, token,
                             args.api_url, request)
    except ReleaseError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print("%s %s" % (state, url))
    return 0


if __name__ == "__main__":
    sys.exit(main())
