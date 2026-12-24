#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""`checkpoint.py release-check`: preconditions, the version bump and the final tag."""
import json
import os
import shutil

from support import Repo, cp, git  # first: adds the skill's scripts directory to sys.path

import checkpoint_release  # noqa: E402


class ReleaseCheck(Repo):
    def cmake_repo(self, version="1.3.0", tag="v1.3.0"):
        self.write("CMakeLists.txt", "cmake_minimum_required(VERSION 3.20)\n# project(old VERSION 0.0.1)\n"
                   "project(demo VERSION %s LANGUAGES C)\n" % version)
        self.write("CHANGELOG.md", "# Changelog\n\n## Unreleased\n- thing\n")
        self.commit_all()
        if tag:
            git(self.tmp, "tag", "-a", tag, "-m", "Release " + tag)

    def check(self, version, *args):
        return cp(self.tmp, "release-check", version, *args)

    def test_invalid_version(self):
        self.cmake_repo()
        r = self.check("1.4")
        self.assertEqual(r.returncode, 1)
        self.assertIn("SemVer", r.stdout)

    def test_pre_ok(self):
        self.cmake_repo()
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("CMakeLists.txt = 1.3.0", r.stdout)   # the commented-out project() is ignored
        self.assertIn("tag v1.4.0", r.stdout)

    def test_pre_failures(self):
        self.cmake_repo()
        self.assertEqual(self.check("1.3.0").returncode, 1)          # tag exists
        self.assertEqual(self.check("1.2.9").returncode, 1)          # lower than latest
        self.write("CMakeLists.txt", "project(demo VERSION 1.3.0)\n# dirty\n")
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("working tree clean", r.stdout)

    def test_pre_rejects_a_version_below_the_newest_tag_even_if_files_are_older(self):
        self.cmake_repo(version="1.3.0", tag="v1.3.0")
        self.write("n.txt", "x")
        self.commit_all("chore: later\n")
        git(self.tmp, "tag", "-a", "v2.0.0", "-m", "r")       # tag is ahead of the files: 1.3.0 < 1.4.0 < 2.0.0
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not higher than the latest release tag v2.0.0", r.stdout)

    def test_pre_detached_head(self):
        self.cmake_repo()
        git(self.tmp, "checkout", "-q", "--detach")
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("detached", r.stdout)

    def test_pre_warns_off_default_branch(self):
        self.cmake_repo()
        git(self.tmp, "checkout", "-q", "-b", "feature")
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 0)
        self.assertIn("warn", r.stdout)

    def test_full_flow(self):
        self.cmake_repo()
        # bump not done yet -> bump stage fails
        self.assertEqual(self.check("1.4.0", "--stage", "bump").returncode, 1)
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0 LANGUAGES C)\n")
        r = self.check("1.4.0", "--stage", "bump")
        self.assertEqual(r.returncode, 1)                              # changelog still lacks 1.4.0
        self.assertIn("changelog", r.stdout)
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.4.0] - 2026-12-01\n- thing\n")
        self.assertEqual(self.check("1.4.0", "--stage", "bump").returncode, 0)
        git(self.tmp, "add", "CMakeLists.txt", "CHANGELOG.md")
        msg = "chore(release): v1.4.0\n\nBump project version to 1.4.0 and update CHANGELOG.\nGates green.\n"
        r = cp(self.tmp, "commit", "-m", msg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.check("1.4.0", "--stage", "final").returncode, 1)   # no tag yet
        git(self.tmp, "tag", "v1.4.0")                                            # lightweight: rejected
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("lightweight", r.stdout)
        git(self.tmp, "tag", "-d", "v1.4.0")
        git(self.tmp, "tag", "-a", "v1.4.0", "-m", "Release v1.4.0: thing")
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("git push origin main v1.4.0", r.stdout)

    def test_final_quotes_a_non_default_branch_name_for_the_push(self):
        self.cmake_repo()
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.4.0] - 2026-12-01\n- thing\n")
        self.commit_all("chore(release): v1.4.0\n\nBump project version to 1.4.0 and update CHANGELOG.\nGates green.\n")
        git(self.tmp, "branch", "-m", "feature;echo")
        git(self.tmp, "tag", "-a", "v1.4.0", "-m", "Release v1.4.0: thing")
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("git push origin 'feature;echo' v1.4.0", r.stdout)

    def test_final_fails_when_tag_not_on_head(self):
        self.cmake_repo()
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0)\n")
        self.write("CHANGELOG.md", "## 1.4.0\n- thing\n")
        self.commit_all("chore(release): v1.4.0\n\nBump.\n")
        git(self.tmp, "tag", "-a", "v1.4.0", "-m", "r")
        self.write("x.txt", "later")
        self.commit_all("docs: add x\n")
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tag points at HEAD", r.stdout)

    def test_tag_prefix_inferred_from_existing_tags(self):
        self.cmake_repo(version="2.0.0", tag="2.0.0")
        r = self.check("2.1.0")
        self.assertIn("tag 2.1.0", r.stdout)
        r = self.check("2.1.0", "--tag", "v2.1.0")
        self.assertIn("tag v2.1.0", r.stdout)

    def test_changelog_file_names_found_in_real_projects(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        for name in ("ChangeLog.md", "CHANGES.rst", "History.txt", "NEWS", "docs/CHANGELOG.md", "RELEASE-NOTES.md"):
            for old in os.listdir(self.tmp):
                if old not in (".git", "CMakeLists.txt"):
                    path = os.path.join(self.tmp, old)
                    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
            self.write(name, "## 1.1.0\n- thing\n")
            self.assertEqual(checkpoint_release.find_changelog(self.tmp), name, name)
        self.commit_all()
        r = self.check("1.1.0", "--stage", "bump")                    # changelog edits count as release files
        self.assertNotIn("also modified", r.stdout)

    def test_release_notes_extracts_only_the_full_version_section(self):
        self.write("CHANGELOG.md",
                   "# Changelog\n\n## [Unreleased]\n- next\n\n"
                   "## [1.4.0] - 2026-12-01\n\n### Added\n- new thing\n  continued\n\n"
                   "### Fixed\n- old bug\n\n"
                   "## [1.3.0] - 2026-11-01\n- previous\n")
        self.commit_all()
        r = cp(self.tmp, "release-notes", "1.4.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("### Added", r.stdout)
        self.assertIn("- new thing\n  continued", r.stdout)
        self.assertIn("### Fixed", r.stdout)
        self.assertNotIn("Unreleased", r.stdout)
        self.assertNotIn("1.3.0", r.stdout)
        self.assertNotIn("previous", r.stdout)
        notes = os.path.join(self.tmp, "release-notes.md")
        r = cp(self.tmp, "release-notes", "v1.4.0", "--output", notes)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("wrote ", r.stdout)
        with open(notes, encoding="utf-8") as fh:
            self.assertIn("### Added", fh.read())

    def test_release_notes_heading_styles_match_the_check(self):
        heading_styles = [
            ("1.4.0", "## 1.4.0\n- thing\n"),
            ("1.4.0", "Release 1.4.0\n-----------\n- thing\n"),
            ("1.4.0", "1.4.0 (2026-12-01)\n==================\n- thing\n"),
            ("1.4.0", "**1.4.0**\n- thing\n"),
            ("1.4.0", "=== 1.4.0 ===\n- thing\n"),
            ("1.4.0", "### Changes in 1.4.0\n- thing\n"),
            ("1.4.0-rc.1", "## 1.4.0rc1\n- thing\n"),
        ]
        for version, body in heading_styles:
            self.write("CHANGELOG.md", "# Changelog\n\n%s" % body)
            self.assertEqual(checkpoint_release.changelog_section(self.tmp, "CHANGELOG.md", version),
                             "- thing", body)
        self.write("CHANGELOG.md", "## 1.4.0-rc.1\n- prerelease\n")
        self.assertIsNone(checkpoint_release.changelog_section(self.tmp, "CHANGELOG.md", "1.4.0"))
        self.write("CHANGELOG.md", "Fixed a bug in version 1.4.0 of the parser\n")
        self.assertIsNone(checkpoint_release.changelog_section(self.tmp, "CHANGELOG.md", "1.4.0"))
        self.write("CHANGELOG.md", "## 1.4.0\n- thing\n\n[1.4.0]: https://example.com/compare\n")
        self.assertEqual(checkpoint_release.changelog_section(self.tmp, "CHANGELOG.md", "1.4.0"), "- thing")

    def test_release_notes_ignore_headings_inside_code_and_note_lines(self):
        self.write("CHANGELOG.md",
                   "# Changelog\n\n## 1.4.0\n\n### Added\n"
                   "```sh\n# a shell comment\n## 1.3.0\n```\n\n"
                   "**Note:** this is a paragraph, not the next release.\n\n"
                   "<!--\n## 1.2.0\n-->\n\n"
                   "### Fixed\n- bug\n\n## 1.3.0\n- previous\n")
        section = checkpoint_release.changelog_section(self.tmp, "CHANGELOG.md", "1.4.0")
        self.assertIsNotNone(section)
        self.assertIn("# a shell comment", section)
        self.assertIn("## 1.3.0\n```", section)
        self.assertIn("**Note:** this is a paragraph", section)
        self.assertIn("### Fixed\n- bug", section)
        self.assertNotIn("- previous", section)
        self.assertTrue(checkpoint_release._section_has_content(section))

    def test_unclosed_html_comments_do_not_count_as_release_content(self):
        self.assertFalse(checkpoint_release._section_has_content("### Added\n<!-- TODO\n"))
        self.write("CHANGELOG.md", "## 1.4.0\n\n### Added\n<!-- TODO\n")
        self.commit_all()
        r = cp(self.tmp, "release-notes", "1.4.0")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("empty", r.stderr)

    def test_release_notes_rejects_missing_empty_and_symlinked_outputs(self):
        r = cp(self.tmp, "release-notes", "1.4.0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no changelog", r.stderr)
        self.write("CHANGELOG.md", "## [Unreleased]\n- next\n\n[1.4.0]: https://example.com/compare\n")
        self.commit_all()
        r = cp(self.tmp, "release-notes", "1.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no section", r.stderr)
        self.write("CHANGELOG.md", "## 1.4.0\n\n### Added\n<!-- TODO -->\n")
        r = cp(self.tmp, "release-notes", "1.4.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("empty", r.stderr)
        self.write("CHANGELOG.md", "## 1.4.0\n- thing\n")
        target = os.path.join(self.tmp, "target.md")
        link = os.path.join(self.tmp, "notes.md")
        with open(target, "w") as fh:
            fh.write("original\n")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available")
        r = cp(self.tmp, "release-notes", "1.4.0", "--output", link)
        self.assertEqual(r.returncode, 2)
        self.assertIn("symlink", r.stderr)
        with open(target) as fh:
            self.assertEqual(fh.read(), "original\n")

    def test_release_check_rejects_an_empty_version_section(self):
        self.cmake_repo()
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## 1.4.0\n\n### Added\n")
        r = self.check("1.4.0", "--stage", "bump")
        self.assertEqual(r.returncode, 1)
        self.assertIn("empty 1.4.0 section", r.stdout)
        self.commit_all("chore(release): v1.4.0\n\nBump.\n")
        git(self.tmp, "tag", "-a", "v1.4.0", "-m", "Release v1.4.0")
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("empty 1.4.0 section", r.stdout)

    def test_changelog_heading_styles_found_in_real_projects(self):
        self.cmake_repo()
        yes = ["## 1.4.0", "## [1.4.0] - 2026-12-01", "## v1.4.0", "# Version 1.4.0", "## Version 1.4.0\n\nUnreleased",
               "Release 1.4.0\n-----------", "1.4.0 (2026-12-01)\n==================", "### Changes in 1.4.0",
               "=== 1.4.0 ===", "**1.4.0**"]
        no = ["## 1.4.01", "## 11.4.0", "## 1.4.0-rc.1", "## [Unreleased]", "Fixed a bug in version 1.4.0 of the parser",
              "- see 1.4.0 for details", "## 1.4", "[1.4.0]: https://example.com/compare"]
        for text in yes:
            self.write("CHANGELOG.md", "# Changelog\n\n%s\n- thing\n" % text)
            self.assertTrue(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0"), text)
        for text in no:
            self.write("CHANGELOG.md", "# Changelog\n\n%s\n- thing\n" % text)
            self.assertFalse(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0"), text)
        self.write("CHANGELOG.md", "## 1.4.0rc1\n- thing\n")
        self.assertTrue(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0-rc.1"))  # PEP 440 spelling

    def test_changelog_style_checks_raw_subjects_placeholders_duplicates_and_length(self):
        clean = ("### Added\n- Adds offline bundles.\n- Supports undo snapshots.\n\n"
                 "```md\n- feat(parser): code example is ignored\n- TODO ignored\n```\n"
                 "<!-- - FIXME ignored -->\n")
        self.assertEqual([], checkpoint_release.changelog_style_issues(clean))
        issues = checkpoint_release.changelog_style_issues(
            "### Added\n- feat(parser): handle nested fields\n- TODO finish this\n"
            "- Adds offline bundles.\n- Adds offline bundles.\n- " + "word " * 130 + "\n")
        self.assertTrue(any("raw commit subject" in i for i in issues), issues)
        self.assertTrue(any("placeholder" in i for i in issues), issues)
        self.assertTrue(any("duplicates" in i for i in issues), issues)
        self.assertTrue(any("characters" in i for i in issues), issues)

    def test_changelog_style_is_enforced_in_pre_and_bump(self):
        self.cmake_repo(version="0.9.0", tag=None)
        self.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n### Added\n"
                   "- feat(parser): raw commit subject\n")
        self.commit_all("docs(changelog): add first release notes\n")
        r = self.check("1.0.0")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("changelog style", r.stdout)
        self.assertIn("raw commit subject", r.stdout)

        self.write("CMakeLists.txt", "project(demo VERSION 1.0.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.0.0] - 2026-12-21\n\n### Added\n"
                   "- Adds offline bundles.\n- Adds offline bundles.\n")
        r = self.check("1.0.0", "--stage", "bump")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("changelog style", r.stdout)
        self.assertIn("duplicates", r.stdout)
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.0.0] - 2026-12-21\n\n### Added\n"
                   "- Adds offline bundles.\n- Supports undo snapshots.\n")
        r = self.check("1.0.0", "--stage", "bump")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("concise user-facing notes", r.stdout)

    def test_first_release_pre_rejects_changed_and_fixed_in_unreleased(self):
        self.cmake_repo(version="0.9.0", tag=None)
        self.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n### Added\n- thing\n\n"
                   "### Changed\n- behavior\n\n### Fixed\n- bug\n")
        self.commit_all("docs(changelog): add first release notes\n")
        r = self.check("1.0.0")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Unreleased section has Changed and Fixed", r.stdout)
        self.assertIn("Added (and Security)", r.stdout)
        self.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n### Added\n- thing\n")
        self.commit_all("docs(changelog): describe what the first release contains\n")
        r = self.check("1.0.0")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("no Changed/Fixed/Removed sections in Unreleased", r.stdout)

    def test_first_release_bump_rejects_changed_and_fixed(self):
        self.cmake_repo(version="0.9.0", tag=None)
        self.write("CMakeLists.txt", "project(demo VERSION 1.0.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.0.0] - 2026-12-21\n\n### Added\n- first thing\n\n"
                   "### Changed\n- behavior\n\n### Fixed\n- bug\n")
        r = self.check("1.0.0", "--stage", "bump")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Changed and Fixed", r.stdout)
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.0.0] - 2026-12-21\n\n### Added\n- first thing\n\n"
                   "### Security\n- harden\n")
        r = self.check("1.0.0", "--stage", "bump")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("no Changed/Fixed/Removed sections in 1.0.0", r.stdout)

    def test_first_release_final_rejects_changed_and_fixed(self):
        self.cmake_repo(version="0.9.0", tag=None)
        self.write("CMakeLists.txt", "project(demo VERSION 1.0.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## 1.0.0\n\n### Changed\n- behavior\n\n### Fixed\n- bug\n")
        self.commit_all("chore(release): v1.0.0\n\nBump project version to 1.0.0.\n")
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "Release v1.0.0")
        r = self.check("1.0.0", "--stage", "final")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Changed and Fixed", r.stdout)

    def test_later_release_may_use_changed_fixed_and_removed_sections(self):
        self.cmake_repo(version="1.3.0", tag="v1.3.0")
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.4.0] - 2026-12-21\n\n### Changed\n- behavior\n\n"
                   "### Fixed\n- bug\n\n### Removed\n- old API\n")
        r = self.check("1.4.0", "--stage", "bump")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("first release changelog", r.stdout)

    def test_first_release_rejects_removed_sections_in_all_stages(self):
        self.cmake_repo(version="0.9.0", tag=None)
        self.write("CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n### Added\n- thing\n\n"
                   "### Removed\n- old feature\n")
        self.commit_all("docs(changelog): add first release notes\n")
        r = self.check("1.0.0")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Unreleased section has Removed", r.stdout)
        self.assertIn("Added (and Security)", r.stdout)

        self.write("CMakeLists.txt", "project(demo VERSION 1.0.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## [1.0.0] - 2026-12-21\n\n### Added\n- thing\n\n"
                   "### Removed\n- old feature\n")
        r = self.check("1.0.0", "--stage", "bump")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Removed", r.stdout)

        self.commit_all("chore(release): v1.0.0\n\nBump project version to 1.0.0.\n")
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "Release v1.0.0")
        r = self.check("1.0.0", "--stage", "final")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("first release changelog", r.stdout)
        self.assertIn("Removed", r.stdout)

    def test_first_release_section_check_ignores_code_comments_and_other_subsections(self):
        section = ("### Added\n- x\n\n```md\n### Changed\n### Fixed\n### Removed\n```\n\n"
                   "<!-- ### Changed -->\n\n**Note:** ### Fixed is prose, not a heading\n")
        self.assertEqual([], checkpoint_release.disallowed_first_release_sections(section))
        self.assertEqual(["Changed", "Fixed", "Removed"],
                         checkpoint_release.disallowed_first_release_sections(
                             "### Added\n- x\n\n### Changes\n- y\n\n### Fixed\n- z\n\n"
                             "### Removed\n- old\n\n### Removal\n- old too\n"))

    def test_tag_prefix_follows_the_newest_tag_not_any_tag(self):
        self.cmake_repo(version="1.0.0", tag="v1.0.0")           # old convention
        for tag in ("2.0.0", "2.1.0"):                            # project later dropped the 'v'
            self.write("n.txt", tag)
            self.commit_all("chore: %s\n" % tag)
            git(self.tmp, "tag", "-a", tag, "-m", tag)
        self.assertIn("tag 2.2.0,", self.check("2.2.0").stdout)

    def test_node_package_and_lock(self):
        self.write("package.json", json.dumps({"name": "x", "version": "0.9.0"}))
        self.write("package-lock.json", json.dumps({"name": "x", "version": "0.9.0", "lockfileVersion": 3}))
        self.write("CHANGELOG.md", "# c\n")
        self.commit_all()
        r = self.check("0.10.0")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("package.json = 0.9.0", r.stdout)
        self.write("package.json", json.dumps({"name": "x", "version": "0.10.0"}))
        self.write("CHANGELOG.md", "# c\n\n## 0.10.0\n- thing\n")
        r = self.check("0.10.0", "--stage", "bump")
        self.assertEqual(r.returncode, 0, r.stdout)          # stale lockfile is only a warning
        self.assertIn("package-lock.json", r.stdout)
        self.assertIn("warn", r.stdout)

    def test_malformed_manifests_do_not_crash(self):
        for name, body in (("package.json", "[]"), ("package-lock.json", "[]"), ("vcpkg.json", "[]")):
            self.write(name, body)
        self.write("package.json", '{"version": 1}')
        self.commit_all()
        r = self.check("1.4.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("none detected", r.stdout)

    def test_python_prerelease_spelling_and_dynamic(self):
        self.write("pyproject.toml", '[project]\nname = "x"\nversion = "1.0.0"\n')
        self.commit_all()
        self.write("pyproject.toml", '[project]\nname = "x"\nversion = "1.1.0rc1"\n')
        self.assertEqual(self.check("1.1.0-rc.1", "--stage", "bump").returncode, 0)

    def test_no_sources_warns_and_tag_only(self):
        self.write("main.go", "package main\n")
        self.commit_all()
        r = self.check("1.0.0")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--tag-only", r.stdout)
        r = self.check("1.0.0", "--tag-only")
        self.assertIn("the tag is the version", r.stdout)

    def test_tag_only_bump_and_final_need_no_version_files(self):
        self.write("main.go", "package main\n")
        self.commit_all()
        self.assertEqual(self.check("1.0.0", "--stage", "bump").returncode, 1)  # no changes to bump
        r = self.check("1.0.0", "--stage", "bump", "--tag-only")
        self.assertEqual(r.returncode, 0, r.stdout)
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "Release v1.0.0")
        r = self.check("1.0.0", "--stage", "final", "--tag-only")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_invalid_tag_names_are_rejected(self):
        self.cmake_repo()
        for tag in ("-v1.4.0", "bad..tag", "bad tag", ""):
            r = self.check("1.4.0", "--tag=" + tag)
            self.assertEqual(r.returncode, 1, tag)
            self.assertIn("tag name", r.stdout)

    def release_commit(self, message):
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0 LANGUAGES C)\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## 1.4.0\n- thing\n")
        self.commit_all(message)
        git(self.tmp, "tag", "-a", "v1.4.0", "-m", "Release v1.4.0")

    def test_final_honours_the_repo_lint_config(self):
        self.cmake_repo()
        self.release_commit("chore(release): v1.4.0\n\nBump.\n")
        self.write(".commit-lint.json", '{"types": ["docs"]}')
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("commit message lint", r.stdout)
        os.remove(os.path.join(self.tmp, ".commit-lint.json"))
        self.assertEqual(self.check("1.4.0", "--stage", "final").returncode, 0)

    def test_final_verifies_fixes_trailers(self):
        self.cmake_repo()
        self.release_commit('chore(release): v1.4.0\n\nBump.\n\nFixes: 0123456789ab ("feat: missing commit")')
        r = self.check("1.4.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found in this repository", r.stdout)

    def test_other_mentions_reported(self):
        self.cmake_repo()
        self.write("README.md", "Install demo 1.3.0 today\n")
        self.commit_all("docs: mention version\n")
        r = self.check("1.4.0")
        self.assertIn("README.md", r.stdout)

    def test_rust_lock_tracked(self):
        self.write("Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
        self.write("Cargo.lock", '[[package]]\nname = "serde"\nversion = "1.0.0"\n\n[[package]]\nname = "demo"\nversion = "0.1.0"\n')
        self.commit_all()
        r = self.check("0.2.0")
        self.assertIn("Cargo.lock = 0.1.0", r.stdout)
