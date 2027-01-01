#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Security badge refresh: provider mapping, freshness gating and tolerant failures."""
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

    def test_request_path_is_removed(self):
        for name in ("request_audit", "child_environment", "repository_is_public",
                     "is_fresh_entry", "WORKFLOW_CONTROL_VARS"):
            self.assertFalse(hasattr(sa, name), name)
        self.assertNotIn("--request", sa.__doc__ or "")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                sa.main(["--source", "owner/repo", "--request"])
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

    def test_entry_is_current_requires_a_timestamp_not_older_than_the_skill(self):
        changed = sa._parse_timestamp("2026-12-02T00:00:00Z")
        self.assertTrue(sa.entry_is_current(
            {"status": "pass", "auditedAt": "2026-12-02T00:00:00Z"}, changed))
        self.assertTrue(sa.entry_is_current(
            {"status": "pass", "auditedAt": "2026-12-03T00:00:00Z"}, changed))
        self.assertFalse(sa.entry_is_current(
            {"status": "pass", "auditedAt": "2026-12-01T00:00:00Z"}, changed))
        self.assertFalse(sa.entry_is_current({"status": "pass"}, changed))
        self.assertFalse(sa.entry_is_current(
            {"status": "pass", "auditedAt": "2026-12-03T00:00:00Z"}, None))
        self.assertFalse(sa.entry_is_current(None, changed))

    def test_skill_commit_time_reads_git_log(self):
        seen = {}

        class Result:
            returncode = 0
            stdout = "2026-12-02T03:04:05+01:00\n"

        def runner(command, **kwargs):
            seen["command"] = command
            seen.update(kwargs)
            return Result()

        when = sa.skill_commit_time("demo", repo_root="/repo", runner=runner)
        self.assertEqual(sa._parse_timestamp("2026-12-02T03:04:05+01:00"), when)
        self.assertEqual(
            ["git", "-C", "/repo", "log", "-1", "--format=%cI", "--", "skills/demo"],
            seen["command"])
        self.assertEqual(15, seen["timeout"])

    def test_skill_commit_time_fails_closed(self):
        class Result:
            returncode = 0
            stdout = ""

        class Failed(Result):
            returncode = 128

        class BadDate(Result):
            stdout = "not-a-date\n"

        def boom(*args, **kwargs):
            raise OSError("git missing")

        for runner in (
                lambda *a, **k: Result(),
                lambda *a, **k: Failed(),
                lambda *a, **k: BadDate(),
                boom):
            self.assertIsNone(sa.skill_commit_time("demo", runner=runner))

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

    def test_fetch_ignores_malformed_or_missing_feeds(self):
        def malformed(url, timeout=15, headers=None):
            if "/api/v1/skills/audit/" in url:
                return 404, None
            return 200, {"demo": "not a dict"}

        found, diagnostic = sa.fetch_audits(
            "https://api", "https://compact", "owner/repo", "demo", fetch=malformed)
        self.assertEqual({}, found)
        self.assertEqual("compact-empty", diagnostic)

        found, diagnostic = sa.fetch_audits(
            "https://api", "https://compact", "owner/repo", "demo",
            fetch=lambda url, timeout=15, headers=None: (404, None))
        self.assertEqual({}, found)
        self.assertEqual("compact-http-404", diagnostic)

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
        changed = sa._parse_timestamp("2026-11-30T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(failed, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed):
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

    def test_stale_audit_publishes_pending_badges(self):
        entries = sa.parse_detail(DETAIL)
        changed = sa._parse_timestamp("2026-12-02T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(entries, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed):
            code, output = self.main("--source", "owner/repo", "--skill", "demo")
        self.assertEqual(0, code)
        for key in ("gen", "socket", "snyk"):
            with open(os.path.join(self.badges, key + ".json"), encoding="utf-8") as fh:
                badge = json.load(fh)
            self.assertEqual("pending", badge["message"], key)
            self.assertEqual("lightgrey", badge["color"], key)
        self.assertIn("Snyk: pending", output)
        self.assertIn("waiting for an audit newer than the latest change to skills/demo", output)
        with open(self.summary, encoding="utf-8") as fh:
            report = fh.read()
        self.assertNotIn("**warn**", report)
        self.assertIn("**pending**", report)

    def test_only_current_provider_results_are_published(self):
        entries = {
            "gen": {"status": "pass", "auditedAt": "2026-12-03T00:00:00Z"},
            "socket": {"status": "pass", "auditedAt": "2026-12-01T00:00:00Z"},
            "snyk": {"status": "warn", "auditedAt": "2026-12-01T00:00:00Z"},
        }
        changed = sa._parse_timestamp("2026-12-02T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(entries, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed):
            code, output = self.main("--source", "owner/repo", "--skill", "demo")
        self.assertEqual(0, code)
        self.assertIn("Gen Agent Trust Hub: pass", output)
        self.assertIn("Socket: pending", output)
        self.assertIn("Snyk: pending", output)
        with open(os.path.join(self.badges, "gen.json"), encoding="utf-8") as fh:
            self.assertEqual("pass", json.load(fh)["message"])
        with open(os.path.join(self.badges, "snyk.json"), encoding="utf-8") as fh:
            self.assertEqual("pending", json.load(fh)["message"])

    def test_audit_without_timestamp_publishes_pending(self):
        entries = {
            "gen": {"status": "pass"},
            "socket": {"status": "pass", "auditedAt": "2026-12-03T00:00:00Z"},
            "snyk": {"status": "warn", "auditedAt": "2026-12-03T00:00:00Z"},
        }
        changed = sa._parse_timestamp("2026-12-02T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(entries, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed):
            code, output = self.main("--source", "owner/repo", "--skill", "demo")
        self.assertEqual(0, code)
        self.assertIn("Gen Agent Trust Hub: pending", output)
        with open(os.path.join(self.badges, "gen.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual("pending", badge["message"])
        self.assertEqual("lightgrey", badge["color"])

    def test_unknown_skill_commit_publishes_pending(self):
        entries = sa.parse_detail(DETAIL)
        with mock.patch.object(sa, "fetch_audits", return_value=(entries, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=None):
            code, output = self.main("--source", "owner/repo", "--skill", "demo")
        self.assertEqual(0, code)
        self.assertIn("cannot determine the latest commit for skills/demo", output)
        for key in ("gen", "socket", "snyk"):
            with open(os.path.join(self.badges, key + ".json"), encoding="utf-8") as fh:
                badge = json.load(fh)
            self.assertEqual("pending", badge["message"], key)
            self.assertEqual("lightgrey", badge["color"], key)

    def test_missing_provider_results_publish_pending(self):
        entries = {"gen": sa.parse_detail(DETAIL)["gen"]}
        changed = sa._parse_timestamp("2026-11-30T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(entries, "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed):
            code, output = self.main("--source", "owner/repo", "--skill", "demo")
        self.assertEqual(0, code)
        self.assertIn("Gen Agent Trust Hub: pass", output)
        self.assertIn("Socket: pending", output)
        self.assertIn("Snyk: pending", output)
        with open(os.path.join(self.badges, "snyk.json"), encoding="utf-8") as fh:
            badge = json.load(fh)
        self.assertEqual("pending", badge["message"])
        self.assertEqual("lightgrey", badge["color"])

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
            "waiting for audit\n[bad](https://evil.test)", "diag`|")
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
        changed = sa._parse_timestamp("2026-11-30T00:00:00Z")
        with mock.patch.object(sa, "fetch_audits", return_value=(sa.parse_detail(DETAIL), "detail")), \
                mock.patch.object(sa, "skill_commit_time", return_value=changed), \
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
