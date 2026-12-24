#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Security badge refresh: provider mapping, tolerant failures and pinned request."""
import contextlib
import http.server
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)

import security_audit as sa  # noqa: E402
import verify_badges as vb  # noqa: E402

DETAIL = {
    "id": "owner/repo/demo",
    "audits": [
        {"provider": "Gen Agent Trust Hub", "slug": "agent-trust-hub", "status": "pass",
         "riskLevel": "SAFE", "auditedAt": "2026-12-01T00:00:00Z", "summary": "ok"},
        {"provider": "Socket", "slug": "socket", "status": "pass",
         "auditedAt": "2026-12-01T00:00:01Z", "summary": "No alerts"},
        {"provider": "Snyk", "slug": "snyk", "status": "warn",
         "riskLevel": "MEDIUM", "auditedAt": "2026-12-01T00:00:02Z", "summary": "Risk: MEDIUM"},
    ],
}
COMPACT = {
    "demo": {
        "ath": {"risk": "safe", "analyzedAt": "2026-12-01T00:00:00Z"},
        "socket": {"risk": "safe", "alerts": 0, "score": 90, "analyzedAt": "2026-12-01T00:00:01Z"},
        "snyk": {"risk": "medium", "analyzedAt": "2026-12-01T00:00:02Z"},
    }
}
DETAIL_FRESH = {
    "id": DETAIL["id"],
    "audits": [
        dict(entry, auditedAt=entry["auditedAt"].replace("2026-12-01", "2026-12-02"))
        for entry in DETAIL["audits"]
    ],
}
COMPACT_FRESH = {
    "demo": {
        key: dict(entry, analyzedAt=entry["analyzedAt"].replace("2026-12-01", "2026-12-02"))
        for key, entry in COMPACT["demo"].items()
    }
}


class AuditParsing(unittest.TestCase):
    def test_detail_maps_the_three_providers(self):
        found = sa.parse_detail(DETAIL)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual("pass", sa.derive_status(found["gen"]))
        self.assertEqual("warn", sa.derive_status(found["snyk"]))

    def test_compact_feed_is_understood(self):
        found = sa.parse_compact(COMPACT, "demo")
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual("pass", sa.derive_status(found["socket"]))
        self.assertEqual("warn", sa.derive_status(found["snyk"]))

    def test_badges_use_the_full_provider_name(self):
        self.assertEqual("Gen Agent Trust Hub", sa.badge("gen", None)["label"])
        self.assertEqual("Socket", sa.badge("socket", None)["label"])
        self.assertEqual("Snyk", sa.badge("snyk", None)["label"])

    def test_badges_show_pass_warn_and_pending(self):
        self.assertEqual("pass", sa.badge("gen", {"status": "pass"})["message"])
        self.assertEqual("brightgreen", sa.badge("gen", {"status": "pass"})["color"])
        self.assertEqual("warn", sa.badge("snyk", {"riskLevel": "MEDIUM"})["message"])
        self.assertEqual("yellow", sa.badge("snyk", {"riskLevel": "MEDIUM"})["color"])
        self.assertEqual("fail", sa.badge("snyk", {"riskLevel": "HIGH"})["message"])
        self.assertEqual("red", sa.badge("snyk", {"riskLevel": "HIGH"})["color"])
        self.assertEqual({"schemaVersion": 1, "label": "Gen Agent Trust Hub", "message": "pending",
                          "color": "lightgrey"}, sa.badge("gen", None))

    def test_badge_message_is_the_reported_status(self):
        self.assertEqual("pass", sa.badge("socket", {"status": "pass", "alerts": 0})["message"])
        self.assertEqual("warn", sa.badge("socket", {"status": "warn", "alerts": 2})["message"])

    def test_reports_are_not_written(self):
        self.assertFalse(hasattr(sa, "write_reports"))
        self.assertFalse(hasattr(sa, "audit_markdown"))
        self.assertNotIn("--reports", sa.__doc__ or "")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                sa.main(["--source", "owner/repo", "--reports", "unused"])
        self.assertEqual(2, raised.exception.code)

    def test_detail_tolerates_a_malformed_audits_field(self):
        self.assertEqual({}, sa.parse_detail({"audits": "not a list"}))
        self.assertEqual({}, sa.parse_detail({"audits": {"provider": "Snyk"}}))

    def test_fetch_merges_detail_and_compact(self):
        calls = []

        def fake(url, timeout=15, headers=None):
            calls.append(url)
            if "/api/v1/skills/audit/" in url:
                return 200, DETAIL
            return 200, COMPACT

        found, diagnostic = sa.fetch_audits("https://api", "https://compact", "owner/repo", "demo", fetch=fake)
        self.assertEqual("detail+compact", diagnostic)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual(2, len(calls))

    def test_fetch_prefers_a_newer_compact_verdict(self):
        detail = {
            "audits": [
                {"provider": "Snyk", "status": "fail", "riskLevel": "HIGH",
                 "auditedAt": "2026-12-21T10:39:50Z", "summary": "old"},
            ],
        }
        compact = {
            "demo": {
                "snyk": {"risk": "medium", "analyzedAt": "2026-12-22T10:41:33Z"},
            },
        }

        def fake(url, timeout=15, headers=None):
            return (200, detail) if "/api/v1/skills/audit/" in url else (200, compact)

        found, _diagnostic = sa.fetch_audits(
            "https://api", "https://compact", "owner/repo", "demo", fetch=fake)
        self.assertEqual("medium", found["snyk"]["risk"])
        self.assertEqual("warn", sa.derive_status(found["snyk"]))

    def test_fetch_keeps_detail_when_it_is_at_least_as_new(self):
        detail = {
            "audits": [
                {"provider": "Snyk", "status": "warn", "riskLevel": "MEDIUM",
                 "auditedAt": "2026-12-22T10:41:33Z", "summary": "fresh"},
            ],
        }
        compact = {
            "demo": {
                "snyk": {"risk": "high", "analyzedAt": "2026-12-21T10:39:50Z"},
            },
        }

        def fake(url, timeout=15, headers=None):
            return (200, detail) if "/api/v1/skills/audit/" in url else (200, compact)

        found, _diagnostic = sa.fetch_audits(
            "https://api", "https://compact", "owner/repo", "demo", fetch=fake)
        self.assertEqual("warn", found["snyk"]["status"])
        self.assertEqual("fresh", found["snyk"]["summary"])

    def test_timestamp_parser_accepts_api_formats(self):
        utc = sa._parse_timestamp("2026-12-22T10:42:12.042Z")
        offset = sa._parse_timestamp("2026-12-22T10:41:33.846526+00:00")
        self.assertIsNotNone(utc)
        self.assertIsNotNone(offset)
        self.assertLess(offset, utc)
        self.assertIsNone(sa._parse_timestamp("not-a-date"))

    def test_entry_without_timestamp_is_not_fresh_against_timestamped_baseline(self):
        baseline = {"status": "fail", "auditedAt": "2026-12-01T00:00:00Z"}
        self.assertFalse(sa.is_fresh_entry({"status": "pending"}, baseline))
        self.assertFalse(sa.is_fresh_entry({"auditedAt": "not-a-date"}, baseline))
        self.assertTrue(sa.is_fresh_entry(
            {"status": "warn", "auditedAt": "2026-12-02T00:00:00Z"}, baseline))

    def test_newest_entry_prefers_a_timestamped_entry(self):
        pending = {"status": "pending"}
        failed = {"status": "fail", "auditedAt": "2026-12-01T00:00:00Z"}
        newer = {"status": "warn", "auditedAt": "2026-12-02T00:00:00Z"}
        self.assertEqual(failed, sa.newest_entry(pending, failed))
        self.assertEqual(failed, sa.newest_entry(failed, pending))
        self.assertEqual(pending, sa.newest_entry(pending, {"status": "queued"}))
        self.assertEqual(newer, sa.newest_entry(newer, failed))
        self.assertEqual(newer, sa.newest_entry(failed, newer))

    def test_fetch_falls_back_to_compact(self):
        def fake(url, timeout=15, headers=None):
            if "/api/v1/skills/audit/" in url:
                return 404, None
            return 200, COMPACT

        found, diagnostic = sa.fetch_audits("https://api", "https://compact", "owner/repo", "demo", fetch=fake)
        self.assertEqual("compact", diagnostic)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))

    def test_fetch_reports_a_network_error_without_raising(self):
        def fake(url, timeout=15, headers=None):
            return None, None

        found, diagnostic = sa.fetch_audits("https://api", "https://compact", "owner/repo", "demo", fetch=fake)
        self.assertEqual({}, found)
        self.assertEqual("unavailable", diagnostic)

    def test_repository_visibility(self):
        self.assertFalse(sa.repository_is_public("o/r", None, fetch=lambda url, headers=None: (404, None)))
        self.assertFalse(sa.repository_is_public("o/r", None, fetch=lambda url, headers=None: (200, {"private": True})))
        self.assertTrue(sa.repository_is_public("o/r", None, fetch=lambda url, headers=None: (200, {"private": False})))
        self.assertIsNone(sa.repository_is_public("o/r", None, fetch=lambda url, headers=None: (500, None)))

    def test_repository_visibility_uses_the_current_github_api_version(self):
        seen = {}

        def fetch(url, timeout=15, headers=None):
            seen.update(headers or {})
            return 200, {"private": False}

        self.assertTrue(sa.repository_is_public("o/r", "token", fetch=fetch))
        self.assertEqual("2026-03-10", seen["X-GitHub-Api-Version"])
        self.assertEqual("Bearer token", seen["Authorization"])

    def test_repository_visibility_quotes_the_source_path(self):
        seen = {}

        def fetch(url, timeout=15, headers=None):
            seen["url"] = url
            return 200, {"private": False}

        self.assertTrue(sa.repository_is_public("o/r?x=1#frag", None, fetch=fetch))
        self.assertEqual("https://api.github.com/repos/o/r%3Fx%3D1%23frag", seen["url"])

    def test_fetch_json_rejects_oversized_responses(self):
        class Big(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"x" * 128
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Big)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch.object(sa, "MAX_RESPONSE", 32):
                self.assertEqual((None, None), sa.fetch_json(
                    "http://127.0.0.1:%d/" % server.server_address[1]))
        finally:
            server.shutdown()
            server.server_close()

    def test_fetch_json_does_not_forward_authorization_across_origins(self):
        received = []
        same_auth = []

        class Target(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)
        target_url = "http://127.0.0.1:%d/final" % target.server_address[1]

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/cross":
                    location = target_url
                elif self.path == "/same":
                    location = "/final"
                else:
                    same_auth.append(self.headers.get("Authorization"))
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        redirect = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (target, redirect)
        ]
        for thread in threads:
            thread.start()
        base = "http://127.0.0.1:%d" % redirect.server_address[1]
        try:
            self.assertEqual((302, None), sa.fetch_json(
                base + "/cross", headers={"Authorization": "Bearer secret"}))
            self.assertEqual([], received)
            self.assertEqual((200, {"ok": True}), sa.fetch_json(
                base + "/same", headers={"Authorization": "Bearer secret"}))
            self.assertEqual(["Bearer secret"], same_auth)
        finally:
            for server in (redirect, target):
                server.shutdown()
                server.server_close()

    def test_request_audit_runs_the_pinned_cli(self):
        calls = []
        seen = {}
        state = {"refreshed": False}

        def fake_fetch(url, timeout=15, headers=None):
            detail, compact = (DETAIL_FRESH, COMPACT_FRESH) if state["refreshed"] else (DETAIL, COMPACT)
            return (200, detail) if "/api/v1/skills/audit/" in url else (200, compact)

        class Result:
            returncode = 0
            stdout = "installed"

        def runner(command, **kwargs):
            calls.append(command)
            seen.update(kwargs)
            state["refreshed"] = True
            return Result()

        with mock.patch.dict(os.environ, {
                "GITHUB_TOKEN": "ghs_secret_value", "GH_TOKEN": "gh_secret_value",
                "GITHUB_ENV": "/tmp/env", "GITHUB_OUTPUT": "/tmp/out",
                "GITHUB_PATH": "/tmp/path", "GITHUB_STEP_SUMMARY": "/tmp/summary",
                "RUNNER_TEMP": "/tmp/runner",
                "DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}, clear=False):
            note, found, requested = sa.request_audit(
                "owner/repo", "demo", 0, 1,
                fetch=fake_fetch, runner=runner, which=lambda name: "/usr/bin/npx",
            )
        self.assertTrue(requested)
        self.assertIn("all providers reported", note)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual(1, len(calls))
        command = calls[0]
        self.assertIn("skills@1.12.1", command)
        self.assertIn("--bypass-audit", command)
        self.assertIn("--no-lockfile", command)
        self.assertIn("--metadata", command)
        self.assertEqual("true", seen["env"]["npm_config_ignore_scripts"])
        self.assertNotIn("GITHUB_TOKEN", seen["env"])
        self.assertNotIn("GH_TOKEN", seen["env"])
        for key in ("GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY", "RUNNER_TEMP"):
            self.assertNotIn(key, seen["env"], key)
        self.assertEqual("1", seen["env"]["DISABLE_TELEMETRY"])
        self.assertEqual("1", seen["env"]["DO_NOT_TRACK"])

    def test_child_environment_drops_credentials_and_keeps_telemetry_opt_outs(self):
        source = {
            "PATH": "/usr/bin",
            "GITHUB_TOKEN": "x", "GH_TOKEN": "x", "NPM_TOKEN": "x", "NODE_AUTH_TOKEN": "x",
            "ACTIONS_RUNTIME_TOKEN": "x", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "x",
            "GITHUB_ENV": "/tmp/env", "GITHUB_OUTPUT": "/tmp/out", "GITHUB_PATH": "/tmp/path",
            "GITHUB_STATE": "/tmp/state", "GITHUB_STEP_SUMMARY": "/tmp/summary",
            "RUNNER_TEMP": "/tmp/runner",
            "MY_API_KEY": "x", "APIKEY": "x", "SERVICE_SECRET": "x", "DB_PASSWORD": "x",
            "AWS_SECRET_ACCESS_KEY": "x", "SSH_AUTH_SOCK": "/tmp/sock",
            "DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1", "npm_config_ignore_scripts": "false",
        }
        env = sa.child_environment(source)
        self.assertEqual("/usr/bin", env["PATH"])
        self.assertEqual("1", env["DISABLE_TELEMETRY"])
        self.assertEqual("1", env["DO_NOT_TRACK"])
        self.assertEqual("true", env["npm_config_ignore_scripts"])
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN",
                    "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "MY_API_KEY",
                    "APIKEY", "SERVICE_SECRET", "DB_PASSWORD", "AWS_SECRET_ACCESS_KEY",
                    "SSH_AUTH_SOCK", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH",
                    "GITHUB_STATE", "GITHUB_STEP_SUMMARY", "RUNNER_TEMP"):
            self.assertNotIn(key, env, key)

    def test_request_audit_polls_the_configured_endpoints(self):
        seen = []
        state = {"refreshed": False}

        def fake_fetch(url, timeout=15, headers=None):
            seen.append(url)
            detail, compact = (DETAIL_FRESH, COMPACT_FRESH) if state["refreshed"] else (DETAIL, COMPACT)
            return (200, detail) if url.startswith("https://api.test/") else (200, compact)

        class Result:
            returncode = 0
            stdout = "installed"

        def runner(*args, **kwargs):
            state["refreshed"] = True
            return Result()

        note, found, requested = sa.request_audit(
            "owner/repo", "demo", 0, 1,
            fetch=fake_fetch, runner=runner, which=lambda name: "/usr/bin/npx",
            api="https://api.test", compact_base="https://compact.test/audit",
        )
        self.assertTrue(requested)
        self.assertIn("all providers reported", note)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual(4, len(seen))
        self.assertTrue(seen[0].startswith("https://api.test/"), seen)
        self.assertTrue(seen[1].startswith("https://compact.test/audit?"), seen)
        self.assertTrue(seen[2].startswith("https://api.test/"), seen)
        self.assertTrue(seen[3].startswith("https://compact.test/audit?"), seen)

    def test_request_audit_does_not_stop_on_stale_results(self):
        with mock.patch.object(sa.time, "sleep", return_value=None):
            calls = {"count": 0}

            class Result:
                returncode = 0
                stdout = "installed"

            # The baseline fetch returns stale results, and so does the first
            # poll; only a later poll has the newly audited timestamps.
            def fake_sequence(url, timeout=15, headers=None):
                calls["count"] += 1
                if calls["count"] >= 5:
                    detail, compact = DETAIL_FRESH, COMPACT_FRESH
                else:
                    detail, compact = DETAIL, COMPACT
                return (200, detail) if "/api/v1/skills/audit/" in url else (200, compact)

            note, found, requested = sa.request_audit(
                "owner/repo", "demo", 5, 1,
                fetch=fake_sequence, runner=lambda *a, **k: Result(), which=lambda name: "/usr/bin/npx",
            )
        self.assertTrue(requested)
        self.assertIn("all providers reported", note)
        self.assertEqual("MEDIUM", found["snyk"]["riskLevel"])
        self.assertEqual(6, calls["count"])

    def test_request_audit_reports_stale_results_as_pending_on_timeout(self):
        class Result:
            returncode = 0
            stdout = "installed"

        def fake_fetch(url, timeout=15, headers=None):
            return (200, DETAIL) if "/api/v1/skills/audit/" in url else (200, COMPACT)

        note, found, requested = sa.request_audit(
            "owner/repo", "demo", 0, 1,
            fetch=fake_fetch, runner=lambda *a, **k: Result(), which=lambda name: "/usr/bin/npx",
        )
        self.assertTrue(requested)
        self.assertIn("still pending", note)
        self.assertNotIn("all providers reported", note)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))

    def test_request_audit_does_not_count_untimestamped_pending_as_fresh(self):
        class Result:
            returncode = 0
            stdout = "installed"

        pending_detail = {
            "audits": [
                {"provider": "Gen Agent Trust Hub", "status": "pending"},
                {"provider": "Socket", "status": "pending"},
                {"provider": "Snyk", "status": "pending"},
            ],
        }
        pending_compact = {"demo": {}}
        polls = []

        def fake_fetch(url, timeout=15, headers=None):
            polls.append(url)
            return ((200, pending_detail) if "/api/v1/skills/audit/" in url
                    else (200, pending_compact))

        note, found, requested = sa.request_audit(
            "owner/repo", "demo", 0, 1,
            fetch=fake_fetch, runner=lambda *a, **k: Result(), which=lambda name: "/usr/bin/npx",
            baseline=sa.parse_detail(DETAIL),
        )
        self.assertTrue(requested)
        self.assertIn("still pending", note)
        self.assertNotIn("all providers reported", note)
        self.assertGreaterEqual(len(polls), 2)
        self.assertIsNone(sa.entry_timestamp(found.get("snyk")))

    def test_missing_npx_is_reported_as_a_failed_request(self):
        note, found, requested = sa.request_audit("owner/repo", "demo", 0, 1, which=lambda name: None)
        self.assertIn("npx is not installed", note)
        self.assertIsNone(found)
        self.assertFalse(requested)


class BadgeArtifacts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "badges")
        self.skills = ["demo", "other"]
        for skill in self.skills:
            sa.write_badges(os.path.join(self.root, skill), sa.parse_detail(DETAIL))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_accepts_generated_badges_for_every_skill(self):
        found = vb.verify_badges(self.root, self.skills)
        self.assertEqual(6, len(found))
        repo = os.path.join(self.tmp, "repo")
        for skill in self.skills:
            path = os.path.join(repo, "skills", skill, "SKILL.md")
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("demo\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, vb.main([self.root, "--repo-root", repo]))
        self.assertIn("verified 6 badge file(s)", out.getvalue())

    def test_rejects_unexpected_files_and_directories(self):
        with open(os.path.join(self.root, "demo", "evil.txt"), "w", encoding="utf-8") as fh:
            fh.write("x\n")
        with self.assertRaises(vb.BadgeArtifactError) as ctx:
            vb.verify_badges(self.root, self.skills)
        self.assertIn("unexpected badge artifact file", str(ctx.exception))
        os.remove(os.path.join(self.root, "demo", "evil.txt"))
        os.makedirs(os.path.join(self.root, "evil"))
        with self.assertRaises(vb.BadgeArtifactError) as ctx:
            vb.verify_badges(self.root, self.skills)
        self.assertIn("unexpected badge artifact directory", str(ctx.exception))

    def test_rejects_missing_malformed_and_wrong_badges(self):
        path = os.path.join(self.root, "demo", "gen.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("not json")
        with self.assertRaises(vb.BadgeArtifactError):
            vb.verify_badges(self.root, self.skills)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schemaVersion": 1, "label": "Other", "message": "pass",
                       "color": "brightgreen"}, fh)
        with self.assertRaises(vb.BadgeArtifactError) as ctx:
            vb.verify_badges(self.root, self.skills)
        self.assertIn("unexpected badge values", str(ctx.exception))
        os.remove(path)
        with self.assertRaises(vb.BadgeArtifactError) as ctx:
            vb.verify_badges(self.root, self.skills)
        self.assertIn("missing badge artifact", str(ctx.exception))

    def test_rejects_symlinked_artifacts(self):
        victim = os.path.join(self.tmp, "victim.json")
        with open(victim, "w", encoding="utf-8") as fh:
            json.dump({"schemaVersion": 1, "label": "Gen Agent Trust Hub",
                       "message": "pass", "color": "brightgreen"}, fh)
        path = os.path.join(self.root, "demo", "gen.json")
        try:
            os.unlink(path)
            os.symlink(victim, path)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        with self.assertRaises(vb.BadgeArtifactError) as ctx:
            vb.verify_badges(self.root, self.skills)
        self.assertIn("symlinked badge artifact file", str(ctx.exception))


class AuditMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.badges = os.path.join(self.tmp, "badges")
        self.summary = os.path.join(self.tmp, "summary.md")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = sa.main(list(args) + ["--badges", self.badges,
                                         "--summary", self.summary])
        return code, stream.getvalue()

    def test_failed_audit_is_a_result_not_an_error(self):
        failed = {
            "gen": {"status": "pass", "auditedAt": "2026-12-01T00:00:00Z"},
            "socket": {"status": "warn", "alerts": 3, "auditedAt": "2026-12-01T00:00:00Z"},
            "snyk": {"status": "fail", "riskLevel": "HIGH", "auditedAt": "2026-12-01T00:00:00Z"},
        }
        with mock.patch.object(sa, "fetch_audits", return_value=(failed, "detail")):
            code, output = self.main("--source", "owner/repo")
        self.assertEqual(0, code)
        self.assertIn("Snyk: fail", output)
        with open(os.path.join(self.badges, "snyk.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual("fail", badge["message"])
        self.assertEqual("red", badge["color"])
        self.assertFalse(os.path.exists(os.path.join(self.badges, "snyk.md")))
        with open(self.summary, encoding="utf-8") as fh:
            self.assertIn("**fail**", fh.read())

    def test_request_refreshes_even_when_results_exist(self):
        with mock.patch.object(sa, "fetch_audits", return_value=(sa.parse_detail(DETAIL), "detail")), \
                mock.patch.object(sa, "repository_is_public", return_value=True), \
                mock.patch.object(sa, "request_audit", return_value=("audit requested; all providers reported",
                                                                     sa.parse_detail(DETAIL), True)) as request:
            code, output = self.main("--source", "owner/repo", "--request",
                                     "--api-url", "https://api.test",
                                     "--compact-url", "https://compact.test/audit")
        self.assertEqual(0, code)
        request.assert_called_once()
        self.assertEqual("https://api.test", request.call_args.kwargs["api"])
        self.assertEqual("https://compact.test/audit", request.call_args.kwargs["compact_base"])
        self.assertEqual(sa.parse_detail(DETAIL), request.call_args.kwargs["baseline"])
        self.assertIn("Audit request: audit requested; all providers reported.", output)

    def test_newer_initial_results_are_not_replaced_by_older_polled_results(self):
        stale = sa.parse_detail(DETAIL)
        for entry in stale.values():
            entry["auditedAt"] = entry["auditedAt"].replace("2026-12-01", "2026-12-20")
        stale["snyk"]["status"] = "fail"
        stale["snyk"]["riskLevel"] = "HIGH"
        fresh = sa.parse_detail(DETAIL)
        for entry in fresh.values():
            entry["auditedAt"] = entry["auditedAt"].replace("2026-12-01", "2026-12-22")
        with mock.patch.object(sa, "fetch_audits", return_value=(fresh, "detail")), \
                mock.patch.object(sa, "repository_is_public", return_value=True), \
                mock.patch.object(sa, "request_audit",
                                  return_value=("audit requested; some providers are still pending",
                                                stale, True)):
            code, output = self.main("--source", "owner/repo", "--request")
        self.assertEqual(0, code)
        with open(os.path.join(self.badges, "snyk.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual("warn", badge["message"])
        self.assertEqual("yellow", badge["color"])
        self.assertIn("Snyk: warn", output)

    def test_newer_initial_results_are_not_replaced_by_untimestamped_results(self):
        fresh = sa.parse_detail(DETAIL)
        for entry in fresh.values():
            entry["auditedAt"] = entry["auditedAt"].replace("2026-12-01", "2026-12-22")
        pending = {
            "gen": {"status": "pending"},
            "socket": {"status": "pending"},
            "snyk": {"status": "pending"},
        }
        with mock.patch.object(sa, "fetch_audits", return_value=(fresh, "detail")), \
                mock.patch.object(sa, "repository_is_public", return_value=True), \
                mock.patch.object(sa, "request_audit",
                                  return_value=("audit requested; results are still pending",
                                                pending, True)):
            code, output = self.main("--source", "owner/repo", "--request")
        self.assertEqual(0, code)
        with open(os.path.join(self.badges, "snyk.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual("warn", badge["message"])
        self.assertIn("Snyk: warn", output)

    def test_failed_refresh_fails_the_run(self):
        with mock.patch.object(sa, "fetch_audits", return_value=(sa.parse_detail(DETAIL), "detail")), \
                mock.patch.object(sa, "repository_is_public", return_value=True), \
                mock.patch.object(sa, "request_audit",
                                  return_value=("audit request failed: npx missing", None, False)):
            code, output = self.main("--source", "owner/repo", "--request")
        self.assertEqual(1, code)
        self.assertIn("error: audit request failed: npx missing", output)

    def test_summary_uses_the_compact_checked_timestamp(self):
        report = sa.summary_markdown(
            "owner/repo", "demo", sa.parse_compact(COMPACT, "demo"), None, "compact")
        self.assertIn("2026-12-01T00:00:02Z", report)

    def test_summary_escapes_untrusted_markdown_and_table_cells(self):
        entries = {
            "gen": {
                "status": "pass",
                "auditedAt": "2026-12-01T00:00:00Z | fake\n| injected |",
                "summary": "<script>alert(1)</script> [click](https://evil.test) `x` | y \\| z",
            },
        }
        report = sa.summary_markdown(
            "owner/repo`x", "demo\nskill", entries,
            "request failed\n[bad](https://evil.test)", "diag`|")
        self.assertNotIn("<script>", report)
        self.assertIn("&lt;script&gt;", report)
        self.assertNotIn("\n| injected", report)
        self.assertNotIn("[click]", report)
        self.assertIn("\\[click\\]", report)
        self.assertNotIn("[bad]", report)
        self.assertIn("\\[bad\\]", report)
        self.assertNotIn("`x`", report)
        self.assertIn("\\| y", report)
        table_rows = [line for line in report.splitlines() if line.startswith("|")]
        self.assertEqual(5, len(table_rows))
        for row in table_rows:
            self.assertEqual(5, len(re.findall(r"(?<!\\)\|", row)), row)

    def test_badges_are_idempotent(self):
        changed = sa.write_badges(self.badges, sa.parse_detail(DETAIL))
        self.assertEqual(3, len(changed))
        self.assertEqual([], sa.write_badges(self.badges, sa.parse_detail(DETAIL)))
        with open(os.path.join(self.badges, "gen.json"), encoding="utf-8") as fh:
            self.assertEqual("Gen Agent Trust Hub", json.load(fh)["label"])

    def test_invalid_utf8_badge_is_replaced_cleanly(self):
        os.makedirs(self.badges, exist_ok=True)
        path = os.path.join(self.badges, "gen.json")
        with open(path, "wb") as fh:
            fh.write(b"\xff\xfe not utf-8")
        changed = sa.write_badges(self.badges, sa.parse_detail(DETAIL))
        self.assertIn(path, changed)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual("Gen Agent Trust Hub", json.load(fh)["label"])

    def test_symlinked_badge_is_rejected_without_touching_the_target(self):
        os.makedirs(self.badges, exist_ok=True)
        victim = os.path.join(self.tmp, "victim.json")
        with open(victim, "w", encoding="utf-8") as fh:
            fh.write("original\n")
        link = os.path.join(self.badges, "gen.json")
        try:
            os.symlink(victim, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        with self.assertRaises(OSError):
            sa.write_badges(self.badges, sa.parse_detail(DETAIL))
        with open(victim, encoding="utf-8") as fh:
            self.assertEqual("original\n", fh.read())

    def test_symlinked_badge_directory_is_rejected_without_writing_through_it(self):
        outside = tempfile.mkdtemp()
        try:
            try:
                os.symlink(outside, self.badges)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            with self.assertRaises(OSError):
                sa.write_badges(self.badges, sa.parse_detail(DETAIL))
            self.assertEqual([], os.listdir(outside))
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_badge_write_error_is_reported_as_an_environment_error(self):
        with mock.patch.object(sa, "fetch_audits", return_value=(sa.parse_detail(DETAIL), "detail")), \
                mock.patch.object(sa, "write_badges", side_effect=OSError("disk full")):
            code, output = self.main("--source", "owner/repo")
        self.assertEqual(2, code)
        self.assertIn("cannot write badges", output)
        self.assertNotIn("Traceback", output)

    def test_source_is_required(self):
        code, output = self.main("--source", "")
        self.assertEqual(2, code)
        self.assertIn("--source owner/repo is required", output)

    def test_source_must_be_owner_and_repo(self):
        for source in ("owner", "/repo", "owner/", "owner/repo/extra", "owner/..", "../repo"):
            code, output = self.main("--source", source)
            self.assertEqual(2, code, source)
            self.assertIn("--source owner/repo is required", output)


if __name__ == "__main__":
    unittest.main()
