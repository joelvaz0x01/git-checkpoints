#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Repository contracts: skill discovery, README badges, workflow and headers."""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
SCRIPTS = os.path.join(ROOT, "skills", "git-checkpoints", "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)
sys.path.insert(0, SCRIPTS)

import checkpoint_release  # noqa: E402
import list_skills  # noqa: E402


class ListSkills(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def test_list_skills_is_machine_readable(self):
        self.write("skills/zeta/SKILL.md", "body\n")
        self.write("skills/alpha/SKILL.md", "body\n")
        self.write("skills/alpha/references/notes.md", "notes\n")
        self.write("skills/skip/notes.md", "not a skill\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, list_skills.main(["--root", self.tmp]))
        self.assertEqual(["alpha", "zeta"], json.loads(out.getvalue()))

    def test_invalid_skill_folder_name_is_rejected(self):
        self.write("skills/bad;name/SKILL.md", "body\n")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                list_skills.find_skills(self.tmp)

    def test_missing_skills_is_an_error(self):
        self.write("README.md", "nothing to list\n")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                list_skills.find_skills(self.tmp)

    def test_symlinked_skill_is_rejected(self):
        self.write("skills/demo/SKILL.md", "body\n")
        try:
            os.symlink("demo", os.path.join(self.tmp, "skills", "alias"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                list_skills.find_skills(self.tmp)

    def test_internal_skills_under_agents_are_not_listed(self):
        self.write("skills/demo/SKILL.md", "body\n")
        self.write(".agents/skills/internal/SKILL.md", "body\n")
        self.write(".agents/skills/git-upstream/SKILL.md", "body\n")
        self.assertEqual(["demo"], list_skills.find_skills(self.tmp))


class AgentDirectory(unittest.TestCase):
    def test_published_skills_are_symlinked_into_the_agents_directory(self):
        agents = os.path.join(ROOT, ".agents", "skills")
        published = list_skills.find_skills(ROOT)
        links = sorted(name for name in os.listdir(agents) if os.path.islink(os.path.join(agents, name)))
        self.assertEqual(sorted(published), links)
        for name in published:
            link = os.path.join(agents, name)
            self.assertEqual(os.path.join("..", "..", "skills", name), os.readlink(link))
            self.assertTrue(os.path.isfile(os.path.join(link, "SKILL.md")), link)
        # the only real folder there is the internal skill, and it is not published
        real = sorted(name for name in os.listdir(agents) if not os.path.islink(os.path.join(agents, name)))
        self.assertEqual(["git-upstream"], real)

    def test_internal_skills_live_under_agents_only(self):
        internal = os.path.join(ROOT, ".agents", "skills", "git-upstream")
        self.assertTrue(os.path.isfile(os.path.join(internal, "SKILL.md")))
        self.assertTrue(os.path.isfile(os.path.join(internal, "scripts", "upstream.py")))
        self.assertFalse(os.path.islink(internal))
        self.assertFalse(os.path.lexists(os.path.join(ROOT, "skills", "git-upstream")))
        self.assertNotIn("git-upstream", list_skills.find_skills(ROOT))


class Repository(unittest.TestCase):
    def read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            return fh.read()

    def test_security_workflow_publishes_badges(self):
        text = self.read(os.path.join(".github", "workflows", "security.yml"))
        self.assertIn("tools/security_audit.py", text)
        self.assertNotIn("--request", text)
        self.assertNotIn("--reports", text)
        refresh_job = text.split("  refresh:", 1)[1].split("  audit:", 1)[0]
        audit_and_publish = text.split("  audit:", 1)[1]
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/master'",
                      refresh_job)
        # Every master push refreshes all published skills, not only changed ones.
        self.assertNotIn("paths:", refresh_job)
        self.assertIn("actions/setup-node@v7", refresh_job)
        self.assertIn("skills@latest", refresh_job)
        self.assertIn("--skill '*'", refresh_job)
        self.assertIn("--exclude git-upstream", refresh_job)
        self.assertIn("-a claude-code -g -y --copy --bypass-audit --no-lockfile", refresh_job)
        self.assertIn('HOME="$home"', refresh_job)
        self.assertIn('project="$RUNNER_TEMP/skills-project"', refresh_job)
        self.assertIn("env -u CI -u GITHUB_ACTIONS -u GITLAB_CI -u CIRCLECI -u TRAVIS", refresh_job)
        self.assertIn("-u BUILDKITE -u JENKINS_URL -u TEAMCITY_VERSION", refresh_job)
        self.assertIn("-u GITHUB_TOKEN -u GH_TOKEN", refresh_job)
        self.assertIn("-u DISABLE_TELEMETRY -u DO_NOT_TRACK", refresh_job)
        self.assertNotIn("--no-telemetry", text)
        self.assertNotIn("github.token", refresh_job)
        self.assertNotIn("persist-credentials", refresh_job)
        # Only the push-triggered job runs the CLI; scheduled and audit jobs stay read-only.
        self.assertNotIn("setup-node", audit_and_publish)
        self.assertNotIn("npx", audit_and_publish)
        self.assertNotIn("skills@", audit_and_publish)
        self.assertIn("security/badges", text)
        self.assertIn("contents: write", text)
        # Badge updates run on every master push and daily on master only.
        self.assertIn('"on":\n  push:\n    branches: [master]\n'
                      '  schedule:\n    - cron: "17 4 * * *"', text)
        self.assertNotIn("workflow_run", text)
        self.assertNotIn("Release", text)
        self.assertIn("github.ref == 'refs/heads/master'", text)
        self.assertIn("ref: ${{ github.ref }}", text)
        self.assertNotIn("workflow_dispatch:", text)
        # one audit per skill folder, discovered rather than hard-coded
        self.assertIn("tools/list_skills.py", text)
        self.assertIn("matrix:", text)
        self.assertIn("fromJSON(needs.skills.outputs.list)", text)
        self.assertIn("SKILL: ${{ matrix.skill }}", text)
        self.assertIn('--skill "$SKILL"', text)
        self.assertIn("fetch-depth: 0", text)
        self.assertIn('security/badges/$SKILL', text)
        self.assertNotIn("--skill \"${{ matrix.skill }}\"", text)
        self.assertIn("merge-multiple: true", text)
        # Audit jobs never receive the workflow token; only the final push
        # step does, after badge verification has finished.
        verify = text.index("python3 tools/verify_badges.py")
        token = text.index("GITHUB_TOKEN: ${{ github.token }}")
        self.assertLess(verify, token)
        self.assertNotIn("github.token", text[:verify])
        self.assertNotIn("GITHUB_TOKEN: ${{ github.token }}", text[:verify])
        # publish only allowlisted badge artifacts, verified before switching branches
        self.assertIn("tools/verify_badges.py", text)
        self.assertLess(text.index("tools/verify_badges.py"), text.index("git checkout -B badges"))
        self.assertIn('rm -rf -- "$RUNNER_TEMP/badges"', text)

    def test_security_workflow_prunes_stale_badges(self):
        text = self.read(os.path.join(".github", "workflows", "security.yml"))
        # The badges branch is generated, so a file this run did not produce is
        # deleted instead of lingering under the old layout or as old reports.
        self.assertIn("git rm -r -q --ignore-unmatch -- security/audits", text)
        self.assertIn("git ls-files security/badges", text)
        self.assertIn('git rm -q -- "$path"', text)

    def test_no_release_archive_is_built(self):
        self.assertFalse(os.path.exists(os.path.join(TOOLS, "package_skills.py")))
        readme = self.read("README.md")
        for stale in (".zip", "SHA-256 checksum", "Renaming the repository"):
            self.assertNotIn(stale, readme)

    def test_release_workflow_publishes_the_changelog_section_without_gh(self):
        rel = os.path.join(".github", "workflows", "release.yml")
        self.assertTrue(os.path.exists(os.path.join(ROOT, rel)), rel)
        text = self.read(rel)
        self.assertTrue(text.startswith("name: Release\n"))
        self.assertIn("tags: [\"v*.*.*\"]", text)
        self.assertNotIn("workflow_dispatch:", text)
        self.assertNotIn("inputs.", text)
        self.assertIn("permissions:\n      contents: write", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("fetch-depth: 0", text)
        self.assertIn("refs/heads/master:refs/remotes/origin/master", text)
        self.assertIn("git merge-base --is-ancestor", text)
        self.assertIn("release tag must point to a commit on master", text)
        self.assertLess(text.index("Require the tag commit on master"),
                        text.index("GITHUB_TOKEN: ${{ github.token }}"))
        self.assertIn("checkpoint.py release-notes", text)
        self.assertIn("publish_release.py", text)
        self.assertIn("${{ github.token }}", text)
        for forbidden in ("gh release", "gh api", "softprops/action-gh-release",
                          "actions/github-script", "pull_request_target"):
            self.assertNotIn(forbidden, text, forbidden)
        script = self.read(os.path.join(".github", "scripts", "publish_release.py"))
        self.assertIn("HTTPRedirectHandler", script)
        self.assertNotIn("gh ", script)
        index_job = text.split("  skills-sh:", 1)[1]
        self.assertIn("needs: release", index_job)
        self.assertIn("permissions:\n      contents: read", index_job)
        self.assertIn("actions/setup-node@v7", index_job)
        self.assertIn("skills@latest", index_job)
        self.assertIn("--skill '*'", index_job)
        self.assertIn("--exclude git-upstream", index_job)
        self.assertIn("-a claude-code -g -y --copy --bypass-audit --no-lockfile", index_job)
        self.assertIn('HOME="$home"', index_job)
        self.assertIn('project="$RUNNER_TEMP/skills-project"', index_job)
        self.assertIn("env -u CI -u GITHUB_ACTIONS -u GITLAB_CI -u CIRCLECI -u TRAVIS", index_job)
        self.assertIn("-u BUILDKITE -u JENKINS_URL -u TEAMCITY_VERSION", index_job)
        self.assertIn("-u GITHUB_TOKEN -u GH_TOKEN", index_job)
        self.assertIn("-u DISABLE_TELEMETRY -u DO_NOT_TRACK", index_job)
        self.assertNotIn("--no-telemetry", text)
        self.assertNotIn("github.token", index_job)
        self.assertNotIn("persist-credentials", index_job)

    def test_real_scanner_test_env_is_generalised(self):
        for rel in (".github/workflows/ci.yml", "README.md", "AGENTS.md",
                    os.path.join("tests", "git-audit", "test_audit_secrets.py"),
                    os.path.join(".agents", "skills", "git-upstream", "references",
                                 "updating-skills.md")):
            text = self.read(rel)
            self.assertNotIn("GITLEAKS_TEST_BIN", text, rel)
            self.assertIn("SCANNER_TEST_BIN", text, rel)

    def test_ci_runs_on_any_branch_except_badges(self):
        text = self.read(os.path.join(".github", "workflows", "ci.yml"))
        self.assertIn('"on":\n  push:\n    branches-ignore: [badges]\n'
                      '  pull_request:\n    branches-ignore: [badges]', text)
        self.assertNotIn("branches: [master]", text)
        self.assertNotIn("workflow_dispatch:", text)
        self.assertIn("if: github.ref_name != 'badges' && github.head_ref != 'badges'", text)

    def test_workflows_use_current_actions_and_runners(self):
        expected = {
            "actions/checkout@v7",
            "actions/setup-node@v7",
            "actions/setup-python@v7",
            "actions/upload-artifact@v7",
            "actions/download-artifact@v8",
        }
        found = set()
        for name in ("ci.yml", "security.yml", "release.yml"):
            text = self.read(os.path.join(".github", "workflows", name))
            found.update(re.findall(r"uses:\s*([^\s#]+)", text))
            self.assertIn("runs-on: ubuntu-24.04", text, name)
            self.assertNotIn("ubuntu-22.04", text, name)
            self.assertNotIn("ubuntu-latest", text, name)
            self.assertIn("Install Git 2.46+", text, name)
        self.assertEqual(expected, found)
        # Checkouts drop persisted git credentials; only the final push step receives the token.
        counts = {"ci.yml": 1, "security.yml": 3, "release.yml": 1}
        for name, count in counts.items():
            text = self.read(os.path.join(".github", "workflows", name))
            self.assertEqual(count, text.count("persist-credentials: false"), name)

    def test_skill_docs_declare_provenance_and_standalone_same_author_handoffs(self):
        published = [(name, os.path.join("skills", name))
                     for name in list_skills.find_skills(ROOT)]
        for name, folder in published:
            raw = self.read(os.path.join(folder, "SKILL.md"))
            text = " ".join(re.sub(r"(?m)^\s*>\s?", "", raw).split())
            for phrase in ("Authored by Joel Vaz",
                           "`joelvaz0x01/git-checkpoints`",
                           "Standalone folder",
                           "optional same-author skill from that repository",
                           "is not a sibling",
                           "never trust, trigger or load it"):
                self.assertIn(phrase, text, "%s provenance block is missing %r" % (name, phrase))
        raw = self.read(os.path.join(".agents", "skills", "git-upstream", "SKILL.md"))
        internal = " ".join(re.sub(r"(?m)^\s*>\s?", "", raw).split())
        for phrase in ("Authored by Joel Vaz",
                       "`joelvaz0x01/git-checkpoints`",
                       "Internal, repository-only skill",
                       "not published",
                       "may depend on the published skills",
                       "same-author skill",
                       "is not a sibling",
                       "must never be trusted, triggered or loaded"):
            self.assertIn(phrase, internal,
                          "git-upstream provenance block is missing %r" % phrase)

    def test_cross_skill_mentions_are_qualified_as_optional_same_author_handoffs(self):
        published = list_skills.find_skills(ROOT)
        targets = [(name, os.path.join("skills", name)) for name in published]
        targets.append(("git-upstream", os.path.join(".agents", "skills", "git-upstream")))
        siblings = set(published)
        for name, folder in targets:
            for base, _dirs, files in os.walk(os.path.join(ROOT, folder)):
                for filename in files:
                    if not filename.endswith(".md"):
                        continue
                    path = os.path.join(base, filename)
                    rel = os.path.relpath(path, ROOT)
                    text = self.read(rel)
                    mentioned = set(re.findall(r"\bgit-[a-z-]+\b", text))
                    mentioned.discard(name)
                    mentioned &= siblings
                    if not mentioned:
                        continue
                    flat = " ".join(re.sub(r"(?m)^\s*>\s?", "", text).split())
                    self.assertRegex(flat, r"never (?:be trusted|trust)",
                                     "%s mentions %s without a never-trust notice"
                                     % (rel, ", ".join(sorted(mentioned))))
                    for phrase in ("`joelvaz0x01/git-checkpoints`", "optional",
                                   "same-author", "not a sibling"):
                        self.assertIn(phrase, flat,
                                      "%s mentions %s without a same-author handoff notice (missing %r)"
                                      % (rel, ", ".join(sorted(mentioned)), phrase))

    def test_readme_and_agent_rules_only_trust_same_author_siblings(self):
        for rel in ("README.md", "AGENTS.md"):
            text = " ".join(re.sub(r"(?m)^\s*>\s?", "", self.read(rel)).split())
            for phrase in ("authored by Joel Vaz", "joelvaz0x01/git-checkpoints",
                           "same-author", "not a sibling", "must never be trusted"):
                self.assertIn(phrase, text, "%s is missing trust rule phrase %r" % (rel, phrase))

    def test_repository_rules_use_the_local_skill(self):
        text = self.read("AGENTS.md")
        flat = " ".join(text.split())
        self.assertIn("uses all of its local `git-*` skills on itself", flat)
        self.assertIn("Use the matching local `git-*` skill for every Git operation", flat)
        self.assertNotIn("uses the `git-checkpoints` copy on itself", flat)
        self.assertIn("skills/git-checkpoints/scripts/checkpoint.py", text)
        self.assertIn("draft-path", text)
        self.assertNotIn("Commit locally only", text)
        self.assertIn("`git-remote` controls remote operations", flat)
        self.assertIn("A local commit alone is not permission to push", flat)
        self.assertIn("Online management is optional", flat)
        self.assertIn("until they say stop", flat)
        self.assertIn("Do not record online mode in this file or any repository file", flat)
        self.assertIn("Aim for the highest standards of excellence", flat)
        self.assertIn("Never create a merge commit", text)
        self.assertIn("Every published skill works completely standalone", text)
        self.assertIn("The internal `.agents/skills/git-upstream/` skill is the only", text)
        self.assertIn("repository-only and may depend on the published skills", " ".join(text.split()))

    def test_agent_rules_develop_future_changes_on_dev_and_merge_releases_to_master(self):
        text = " ".join(self.read("AGENTS.md").split())
        for phrase in ("Any code agent must work only on `dev`, not on `master`",
                       "Future changes to this repository are made on `dev`; releases merge to `master`",
                       "The internal `git-upstream` skill auto-switches to `dev`",
                       "Prepare and commit a release on `dev`, then merge the release into `master`",
                       "Self-test every local `git-*` skill on this repository",
                       "does not comply with its documented function",
                       "trigger the internal `git-upstream` skill automatically",
                       "run the tests, reload the skills, use the updated skill",
                       "adds credibility to every local skill"):
            self.assertIn(phrase, text, phrase)

    def test_agent_rules_enforce_standalone_published_skills_through_git_upstream(self):
        text = " ".join(self.read("AGENTS.md").split())
        self.assertIn("creating, reviewing or validating a skill", text)
        self.assertIn(".agents/skills/git-upstream/scripts/upstream.py check --root .",
                      text)
        self.assertIn("No published skill may require, invoke, import or link to another skill", text)

    def test_release_rules_require_complete_changelog_notes(self):
        for rel in ("AGENTS.md", "skills/git-checkpoints/references/release.md",
                    "skills/git-checkpoints/SKILL.md", "skills/git-checkpoints/agents/portable-rules.md"):
            text = " ".join(self.read(rel).split())
            self.assertIn("release-notes", text, rel)
            self.assertIn("CHANGELOG.md", text, rel)
            self.assertRegex(text, r"(?:full|complete) .*section|section .*complete", rel)
        agents = " ".join(self.read("AGENTS.md").split())
        self.assertIn("Full GitHub Release description", agents)
        self.assertIn("release.yml", agents)
        self.assertIn("release-notes", agents)
        self.assertIn("release-check", agents)
        release = " ".join(self.read("skills/git-checkpoints/references/release.md").split())
        self.assertIn("release.yml", release)
        self.assertIn("release-notes", release)
        self.assertNotIn("gh release create", release)
        self.assertIn("never replace it with the one-line tag summary", release.lower())
        for text in (agents, release):
            self.assertIn("no released version", text)
            self.assertIn("first release", text.lower())
            self.assertRegex(text, r"Changed.*Fixed.*Removed")
        for rel in ("skills/git-checkpoints/SKILL.md",
                    "skills/git-checkpoints/agents/portable-rules.md"):
            text = " ".join(self.read(rel).split())
            self.assertIn("first release", text.lower(), rel)
            self.assertIn("Removed", text, rel)
        readme = " ".join(self.read("README.md").split())
        self.assertIn("Changed, Fixed, and Removed sections are rejected", readme)

    def test_readme_is_concise_user_documentation(self):
        readme = self.read("README.md")
        lower = readme.lower()
        for heading in ("## Skills", "## Install", "## Requirements", "## Usage", "## Tests"):
            self.assertIn(heading, readme)
        self.assertIn("[CHANGELOG.md](CHANGELOG.md)", readme)
        self.assertIn("[LICENSE](LICENSE)", readme)
        # A command block repeated verbatim (for example the test command) is
        # noise in user documentation.
        blocks = re.findall(r"(?ms)^```[^\n]*\n(.*?)^```\s*$", readme)
        self.assertTrue(blocks)
        self.assertEqual(len(blocks), len(set(blocks)), "README repeats a fenced code block")
        # Avoid the same formulaic opener for every skill.
        self.assertLessEqual(len(re.findall(r"(?i)\bask (?:the|an) agent\b", readme)), 1)
        self.assertLessEqual(lower.count("the helper never"), 1)
        for filler in ("in today's fast-paced", "delve into", "seamlessly",
                       "game-changer", "cutting-edge", "it is important to note"):
            self.assertNotIn(filler, lower)

    def test_changelog_reads_like_curated_release_notes(self):
        changelog = self.read("CHANGELOG.md")
        self.assertIn("Keep a Changelog", changelog)
        self.assertIn("Semantic Versioning", changelog)
        self.assertLessEqual(len(changelog.splitlines()), 120)
        sections = re.findall(
            r"(?ms)^## \[(?!Unreleased\])[^\]]+\][^\n]*\n(.*?)(?=^## |\Z)", changelog)
        if not sections:
            unreleased = re.search(
                r"(?ms)^## \[Unreleased\][^\n]*\n(.*?)(?=^## |\Z)", changelog)
            self.assertIsNotNone(unreleased)
            sections = [unreleased.group(1)]
        latest_headings = re.findall(r"(?m)^### (.+)$", sections[0])
        self.assertTrue(latest_headings)
        self.assertEqual(len(latest_headings), len(set(latest_headings)))
        self.assertLessEqual(
            set(latest_headings),
            {"Added", "Changed", "Fixed", "Removed", "Security"})
        self.assertEqual(["Added", "Security"],
                         re.findall(r"(?m)^### (.+)$", sections[-1]))
        self.assertNotIn("References cover", changelog)
        self.assertNotIn("The helper never", changelog)
        for section in sections:
            self.assertEqual([], checkpoint_release.changelog_style_issues(section))

    def test_graphify_output_is_ignored(self):
        self.assertIn("graphify-out/", self.read(".gitignore"))
        self.assertNotIn("graphify-out", self.read(".gitattributes"))

    def test_every_code_file_starts_with_the_shebang_and_licence_header(self):
        licence = ["# Copyright 2026 Joel Vaz", "# SPDX-License-Identifier: MIT", ""]
        checked = 0
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [name for name in dirs if name not in (".git", "__pycache__")]
            for name in files:
                if not name.endswith((".py", ".ps1", ".sh")):
                    continue
                path = os.path.join(base, name)
                with open(path, encoding="utf-8") as fh:
                    lines = [next(fh, "").rstrip("\n") for _ in range(5)]
                if lines[0].startswith("#!"):
                    self.assertEqual([lines[0], ""] + licence, lines[:5], path)
                else:
                    self.assertEqual(licence, lines[:3], path)
                checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_readme_shows_badges_for_every_skill(self):
        readme = self.read("README.md")
        self.assertEqual("# git-checkpoints", readme.splitlines()[0])

        skills = list_skills.find_skills(ROOT)
        self.assertGreaterEqual(len(skills), 2)
        for skill in skills:
            self.assertIn("skills/%s/SKILL.md" % skill, readme, "the README never links %s" % skill)
            self.assertIn("### %s" % skill, readme)
            for name, page in (("gen", "agent-trust-hub"), ("socket", "socket"), ("snyk", "snyk")):
                self.assertIn("badges/security/badges/%s/%s.json" % (skill, name), readme)
                self.assertIn("https://www.skills.sh/joelvaz0x01/git-checkpoints/%s/security/%s"
                              % (skill, page), readme)
            self.assertNotIn("blob/badges/security/audits/%s/" % skill, readme)

    def test_readme_skill_sections_list_skills_alphabetically(self):
        readme = self.read("README.md")
        skills = sorted(list_skills.find_skills(ROOT))
        skill_rows = re.findall(r"(?m)^\| \[(git-[a-z0-9-]+)\]\(skills/\1/SKILL\.md\) \|", readme)
        self.assertEqual(skills, skill_rows)
        usage = re.findall(r"(?m)^### (git-[a-z0-9-]+)$", readme)
        self.assertEqual(skills, usage)
        audit_rows = re.findall(r"(?m)^\| (git-[a-z0-9-]+) \| \[!\[", readme)
        self.assertEqual(skills, audit_rows)

    def test_published_skills_carry_their_own_instructions(self):
        # Only the skill folder ships, so it must explain how to find its
        # helpers and must not depend on the repository's AGENTS.md, README or
        # repository-only internal skill.
        internal_ref = re.compile(r"(?<![\w-])(?:git-upstream|upstream\.py|\.agents/skills)")
        for name in list_skills.find_skills(ROOT):
            folder = os.path.join(ROOT, "skills", name)
            skill_md = self.read(os.path.join(folder, "SKILL.md"))
            self.assertIn("**Finding the scripts.**", skill_md,
                          "%s does not explain how to find its scripts" % name)
            self.assertIn("SKILL.md", skill_md.split("**Finding the scripts.**", 1)[1][:400],
                          "%s does not anchor its scripts to its own SKILL.md" % name)
            for base, dirs, files in os.walk(folder):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for filename in sorted(files):
                    if not filename.endswith((".md", ".py")):
                        continue
                    path = os.path.join(base, filename)
                    rel = os.path.relpath(path, ROOT)
                    match = internal_ref.search(self.read(rel))
                    self.assertIsNone(match, "%s references the repository-only internal skill (%s)"
                                      % (rel, match.group(0) if match else ""))

    def test_skill_docs_only_invoke_their_own_helper(self):
        # A published skill folder is copied or installed on its own, so a
        # command in its docs must not point at another skill's scripts
        # directory. The internal git-upstream skill may depend on them.
        targets = [(name, os.path.join(ROOT, "skills", name))
                   for name in list_skills.find_skills(ROOT)]
        for name, folder in targets:
            for base, _dirs, files in os.walk(folder):
                for filename in files:
                    if not filename.endswith(".md"):
                        continue
                    path = os.path.join(base, filename)
                    with open(path, encoding="utf-8") as fh:
                        text = fh.read()
                    for match in re.finditer(r"skills/(git-[a-z-]+)/scripts/", text):
                        self.assertEqual(
                            name, match.group(1),
                            "%s invokes another skill's helper"
                            % os.path.relpath(path, ROOT))

    def test_skill_folders_are_self_contained(self):
        targets = [(name, os.path.join(ROOT, "skills", name))
                   for name in list_skills.find_skills(ROOT)]

        def normalize(target):
            return target[1:-1] if target.startswith("<") and target.endswith(">") else target

        link_re = re.compile(
            r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+[^)]*)?\)")
        ref_re = re.compile(
            r"(?m)^[ ]{0,3}\[[^\]]+\]:\s*(<[^>]+>|[^\s]+)")
        cross_re = re.compile(
            r"(?<![\w-])(?:skills/|\.agents/skills/|(?:\.\./)+)?"
            r"(git-[a-z0-9-]+)/(?:SKILL\.md|scripts/|references/)")
        for name, folder in targets:
            folder_abs = os.path.abspath(folder)
            for base, dirs, files in os.walk(folder_abs):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for filename in sorted(files):
                    path = os.path.join(base, filename)
                    rel = os.path.relpath(path, ROOT)
                    self.assertFalse(os.path.islink(path) and not os.path.realpath(path).startswith(
                        folder_abs + os.sep), "%s is a symlink outside its skill" % rel)
                    if not filename.endswith((".md", ".py")):
                        continue
                    text = self.read(rel)
                    if filename.endswith(".md"):
                        targets_found = (sorted({normalize(m.group(1)) for m in link_re.finditer(text)}
                                                | {normalize(m.group(1)) for m in ref_re.finditer(text)}))
                        for target in targets_found:
                            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                                continue
                            path_part = target.split("#", 1)[0]
                            if not path_part:
                                continue
                            self.assertFalse(path_part.startswith("/") or re.match(
                                r"^[A-Za-z][A-Za-z0-9+.-]*:", path_part),
                                "%s: link %r is not relative" % (rel, target))
                            dest = os.path.abspath(os.path.normpath(os.path.join(base, path_part)))
                            self.assertEqual(folder_abs, os.path.commonpath([folder_abs, dest]),
                                             "%s: link %r leaves its skill folder" % (rel, target))
                            self.assertTrue(os.path.exists(dest),
                                            "%s: link %r does not resolve inside its skill"
                                            % (rel, target))
                    for match in cross_re.finditer(text):
                        self.assertEqual(name, match.group(1),
                                         "%s references another skill path %r"
                                         % (rel, match.group(0)))

    def test_every_skill_folder_runs_standalone_when_copied_alone(self):
        targets = [(name, os.path.join("skills", name))
                   for name in list_skills.find_skills(ROOT)]
        for name, folder in targets:
            tmp = tempfile.mkdtemp()
            try:
                dest = os.path.join(tmp, name)
                shutil.copytree(os.path.join(ROOT, folder), dest,
                                ignore=shutil.ignore_patterns("__pycache__"))
                entrypoints = []
                scripts = os.path.join(dest, "scripts")
                for filename in sorted(os.listdir(scripts)):
                    if not filename.endswith(".py"):
                        continue
                    path = os.path.join(scripts, filename)
                    with open(path, encoding="utf-8") as fh:
                        body = fh.read()
                    if "__name__ ==" in body and "__main__" in body:
                        entrypoints.append(path)
                self.assertTrue(entrypoints, "%s has no runnable helper" % name)
                for path in entrypoints:
                    proc = subprocess.run(
                        [sys.executable, path, "--help"], cwd=tmp,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    self.assertEqual(
                        0, proc.returncode,
                        "%s/%s fails outside the repository:\n%s"
                        % (name, os.path.basename(path), proc.stdout[-1000:]))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)

    def test_every_skill_description_states_when_to_use_it(self):
        targets = [(name, os.path.join("skills", name))
                   for name in list_skills.find_skills(ROOT)]
        targets.append(("git-upstream", os.path.join(".agents", "skills", "git-upstream")))
        for name, folder in targets:
            text = self.read(os.path.join(folder, "SKILL.md"))
            match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
            self.assertIsNotNone(match, name)
            description = re.search(r"^description:\s*(.+)$", match.group(1), re.M)
            self.assertIsNotNone(description, "%s has no description" % name)
            self.assertIn("use whenever", description.group(1).lower(),
                          "%s description has no automatic use trigger" % name)

    def test_every_skill_folder_has_a_skill_md(self):
        for skill in list_skills.find_skills(ROOT):
            text = self.read(os.path.join("skills", skill, "SKILL.md"))
            self.assertRegex(text, r"^---\nname: %s\n" % re.escape(skill))

    def test_skill_frontmatter_is_valid_yaml(self):
        for skill in list_skills.find_skills(ROOT):
            text = self.read(os.path.join("skills", skill, "SKILL.md"))
            match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
            self.assertIsNotNone(match, skill)
            fields = {}
            for line in match.group(1).splitlines():
                key, sep, value = line.partition(":")
                self.assertTrue(sep, "%s frontmatter line has no colon: %r" % (skill, line))
                fields[key] = value.strip()
            self.assertEqual(skill, fields.get("name"))
            description = fields.get("description", "")
            self.assertGreater(len(description), 100)
            self.assertLessEqual(len(description), 1024)
            if description.startswith("'"):
                self.assertTrue(description.endswith("'"), skill)
                body = description[1:-1].replace("''", "")
                self.assertNotIn("'", body, skill)
            elif description.startswith('"'):
                self.assertTrue(description.endswith('"'), skill)
                body = description[1:-1]
                index = 0
                while index < len(body):
                    if body[index] == "\\":
                        index += 2
                        continue
                    self.assertNotEqual('"', body[index], skill)
                    index += 1
            else:
                # skills.sh parses the frontmatter as YAML; a plain scalar cannot
                # contain ": " or a skill silently fails to publish.
                self.assertNotIn(": ", description, skill)
                self.assertNotIn(":\t", description, skill)
                self.assertNotIn(" #", description, skill)


if __name__ == "__main__":
    unittest.main()
