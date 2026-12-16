#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Security badge refresh: provider mapping, tolerant failures and pinned request."""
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
TOOLS = os.path.join(ROOT, "tools")
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)

import security_audit as sa  # noqa: E402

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
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.reports = os.path.join(self.tmp, "audits")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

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

    def test_pending_report_says_so(self):
        text = sa.audit_markdown("owner/repo", "demo", "socket", None)
        self.assertIn("# Socket", text)
        self.assertIn("- Result: **pending**", text)

    def test_reports_describe_each_provider(self):
        paths = sa.write_reports(self.reports, "owner/repo", "demo", sa.parse_detail(DETAIL))
        self.assertEqual(["gen.md", "socket.md", "snyk.md"],
                         [os.path.basename(path) for path in paths])
        with open(paths[2], encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("# Snyk", text)
        self.assertIn("- Result: **warn**", text)
        self.assertIn("- Risk level: MEDIUM", text)
        self.assertIn("Risk: MEDIUM", text)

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

    def test_request_audit_runs_the_pinned_cli(self):
        calls = []
        seen = {}

        def fake_fetch(url, timeout=15, headers=None):
            return (200, DETAIL) if "/api/v1/skills/audit/" in url else (200, COMPACT)

        class Result:
            returncode = 0
            stdout = "installed"

        def runner(command, **kwargs):
            calls.append(command)
            seen.update(kwargs)
            return Result()

        note, found = sa.request_audit(
            "owner/repo", "demo", 0, 1,
            fetch=fake_fetch, runner=runner, which=lambda name: "/usr/bin/npx",
        )
        self.assertIn("all providers reported", note)
        self.assertEqual({"gen", "socket", "snyk"}, set(found))
        self.assertEqual(1, len(calls))
        command = calls[0]
        self.assertIn("skills@1.11.0", command)
        self.assertIn("--bypass-audit", command)
        self.assertIn("--no-lockfile", command)
        self.assertIn("--metadata", command)
        self.assertEqual("true", seen["env"]["npm_config_ignore_scripts"])

    def test_missing_npx_is_not_an_error(self):
        note, found = sa.request_audit("owner/repo", "demo", 0, 1, which=lambda name: None)
        self.assertIn("npx is not installed", note)
        self.assertIsNone(found)


class AuditMain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.badges = os.path.join(self.tmp, "badges")
        self.reports = os.path.join(self.tmp, "audits")
        self.summary = os.path.join(self.tmp, "summary.md")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = sa.main(list(args) + ["--badges", self.badges, "--reports", self.reports,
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
        with open(os.path.join(self.reports, "snyk.md"), encoding="utf-8") as fh:
            self.assertIn("- Result: **fail**", fh.read())
        with open(self.summary, encoding="utf-8") as fh:
            self.assertIn("**fail**", fh.read())

    def test_badges_are_idempotent(self):
        changed = sa.write_badges(self.badges, sa.parse_detail(DETAIL))
        self.assertEqual(3, len(changed))
        self.assertEqual([], sa.write_badges(self.badges, sa.parse_detail(DETAIL)))
        with open(os.path.join(self.badges, "gen.json"), encoding="utf-8") as fh:
            self.assertEqual("Gen Agent Trust Hub", json.load(fh)["label"])

    def test_source_is_required(self):
        code, output = self.main("--source", "")
        self.assertEqual(2, code)
        self.assertIn("--source owner/repo is required", output)


if __name__ == "__main__":
    unittest.main()
