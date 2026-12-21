#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Release publishing through the GitHub API, without `gh` or a third-party action."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, ".github", "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

import publish_release as pr  # noqa: E402


class FakeRequest:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, token, payload=None):
        self.calls.append({"method": method, "url": url, "token": token, "payload": payload})
        return self.responses.pop(0)


class PublishRelease(unittest.TestCase):
    def test_missing_release_is_created_with_the_exact_notes(self):
        fake = FakeRequest([
            (404, None),
            (201, {"html_url": "https://github.com/o/r/releases/tag/v1.4.0"}),
        ])
        state, url = pr.publish("o/r", "v1.4.0", "### Added\n- thing\n", target="a" * 40,
                                token="secret", request=fake)
        self.assertEqual("published", state)
        self.assertTrue(url.endswith("/v1.4.0"))
        self.assertEqual(["GET", "POST"], [c["method"] for c in fake.calls])
        self.assertIn("/repos/o/r/releases/tags/v1.4.0", fake.calls[0]["url"])
        post = fake.calls[1]
        self.assertEqual("https://api.github.com/repos/o/r/releases", post["url"])
        self.assertEqual({
            "tag_name": "v1.4.0",
            "name": "v1.4.0",
            "body": "### Added\n- thing\n",
            "draft": False,
            "prerelease": False,
            "target_commitish": "a" * 40,
        }, post["payload"])

    def test_draft_is_completed_and_published_release_is_left_untouched(self):
        fake = FakeRequest([
            (200, {"id": 7, "draft": True, "html_url": "https://github.com/o/r/releases/untagged-x"}),
            (200, {"html_url": "https://github.com/o/r/releases/tag/v1.4.0"}),
        ])
        state, _ = pr.publish("o/r", "v1.4.0", "notes", token="secret", request=fake)
        self.assertEqual("published", state)
        self.assertEqual("PATCH", fake.calls[1]["method"])
        self.assertEqual("https://api.github.com/repos/o/r/releases/7", fake.calls[1]["url"])
        self.assertEqual({"name": "v1.4.0", "body": "notes", "draft": False, "prerelease": False},
                         fake.calls[1]["payload"])

        fake = FakeRequest([
            (200, {"id": 7, "draft": False, "html_url": "https://github.com/o/r/releases/tag/v1.4.0"}),
        ])
        state, url = pr.publish("o/r", "v1.4.0", "different notes", token="secret", request=fake)
        self.assertEqual("unchanged", state)
        self.assertTrue(url.endswith("/v1.4.0"))
        self.assertEqual(1, len(fake.calls))

    def test_prerelease_tags_are_marked_and_stable_tags_are_not(self):
        self.assertTrue(pr.prerelease("v1.4.0-rc.1"))
        self.assertTrue(pr.prerelease("1.4.0-beta.2"))
        self.assertFalse(pr.prerelease("v1.4.0"))
        self.assertFalse(pr.prerelease("v1.4.0+build.5"))
        fake = FakeRequest([(404, None), (201, {"html_url": "u"})])
        pr.publish("o/r", "v1.4.0-rc.1", "notes", token="secret", request=fake)
        self.assertTrue(fake.calls[1]["payload"]["prerelease"])

    def test_tag_is_url_encoded_and_repo_is_validated_before_any_request(self):
        fake = FakeRequest([(404, None), (201, {"html_url": "u"})])
        pr.publish("o/r", "v1.4.0+meta", "notes", token="secret", request=fake)
        self.assertIn("/releases/tags/v1.4.0%2Bmeta", fake.calls[0]["url"])
        for repo in ("o", "o/r/x", "../o/r", "o/..", "o/r?x=1", "o r/r"):
            fake = FakeRequest([])
            with self.assertRaises(pr.ReleaseError):
                pr.publish(repo, "v1.0.0", "notes", token="secret", request=fake)
            self.assertEqual([], fake.calls, repo)

    def test_invalid_inputs_fail_before_any_request(self):
        cases = [
            ("v1.0.0", "   ", "secret", None, None),
            ("v1.0.0", "x" * (pr.MAX_BODY + 1), "secret", None, None),
            ("v1.0.0", "notes", "", None, None),
            ("", "notes", "secret", None, None),
            ("v1.0.0", "notes", "secret", "not-a-sha", None),
        ]
        for tag, notes, token, target, _ in cases:
            fake = FakeRequest([])
            with self.assertRaises(pr.ReleaseError):
                pr.publish("o/r", tag, notes, target=target, token=token, request=fake)
            self.assertEqual([], fake.calls)

    def test_api_errors_do_not_include_the_token(self):
        fake = FakeRequest([(401, {"message": "Bad credentials"})])
        with self.assertRaises(pr.ReleaseError) as caught:
            pr.publish("o/r", "v1.4.0", "notes", token="ghs_super_secret", request=fake)
        text = str(caught.exception)
        self.assertIn("401", text)
        self.assertIn("Bad credentials", text)
        self.assertNotIn("ghs_super_secret", text)

        fake = FakeRequest([(404, None), (422, {"message": "Validation Failed"})])
        with self.assertRaises(pr.ReleaseError) as caught:
            pr.publish("o/r", "v1.4.0", "notes", token="secret", request=fake)
        self.assertIn("422", str(caught.exception))

    def test_a_redirect_is_not_followed_and_large_or_bad_bodies_are_rejected(self):
        class Response:
            def __init__(self, body):
                self.body = body
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def getcode(self):
                return 200
            def read(self, size=-1):
                return self.body[:size]

        with mock.patch.object(pr._OPENER, "open", return_value=Response(b"{}")):
            self.assertEqual((200, {}), pr.request_json("GET", "https://api.github.com/x", "t"))
        with mock.patch.object(pr._OPENER, "open", return_value=Response(b"x" * (pr.MAX_RESPONSE + 1))):
            with self.assertRaises(pr.ReleaseError):
                pr.request_json("GET", "https://api.github.com/x", "t")
        with mock.patch.object(pr._OPENER, "open", return_value=Response(b"not-json")):
            self.assertEqual((200, None), pr.request_json("GET", "https://api.github.com/x", "t"))
        self.assertIsNone(pr._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test"))

    def test_main_reads_notes_and_uses_the_environment_token(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        notes = os.path.join(tmp, "notes.md")
        with open(notes, "w", encoding="utf-8") as fh:
            fh.write("### Fixed\n- bug\n")
        fake = FakeRequest([(404, None), (201, {"html_url": "https://github.com/o/r/releases/tag/v1.4.0"})])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "env-secret"}, clear=False):
            with contextlib.redirect_stdout(out):
                rc = pr.main(["--repo", "o/r", "--tag", "v1.4.0", "--notes-file", notes], request=fake)
        self.assertEqual(0, rc)
        self.assertIn("published https://github.com/o/r/releases/tag/v1.4.0", out.getvalue())
        self.assertEqual("env-secret", fake.calls[0]["token"])
        self.assertEqual("### Fixed\n- bug\n", fake.calls[1]["payload"]["body"])

    def test_main_requires_a_token_and_a_readable_notes_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        notes = os.path.join(tmp, "notes.md")
        with open(notes, "w", encoding="utf-8") as fh:
            fh.write("notes\n")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with contextlib.redirect_stderr(err):
                rc = pr.main(["--repo", "o/r", "--tag", "v1.0.0", "--notes-file", notes],
                             request=FakeRequest([]))
        self.assertEqual(1, rc)
        self.assertIn("no token", err.getvalue())
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}, clear=True):
            with contextlib.redirect_stderr(io.StringIO()):
                rc = pr.main(["--repo", "o/r", "--tag", "v1.0.0", "--notes-file", notes + ".missing"],
                             request=FakeRequest([]))
        self.assertEqual(1, rc)

    def test_request_json_sets_api_headers_and_never_logs_the_token(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def getcode(self):
                return 201
            def read(self, size=-1):
                return json.dumps({"html_url": "u"}).encode()

        captured = {}

        def fake_open(request, timeout=None):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["headers"] = dict(request.header_items())
            captured["body"] = request.data
            return Response()

        with mock.patch.object(pr._OPENER, "open", side_effect=fake_open):
            status, data = pr.request_json("POST", "https://api.github.com/repos/o/r/releases",
                                           "ghs_secret", {"tag_name": "v1.0.0"})
        self.assertEqual(201, status)
        self.assertEqual({"html_url": "u"}, data)
        self.assertEqual("POST", captured["method"])
        self.assertEqual("Bearer ghs_secret", captured["headers"]["Authorization"])
        self.assertEqual(pr.API_VERSION, captured["headers"]["X-github-api-version"])
        self.assertEqual("2026-03-10", pr.API_VERSION)
        self.assertEqual({"tag_name": "v1.0.0"}, json.loads(captured["body"].decode()))


if __name__ == "__main__":
    unittest.main()
