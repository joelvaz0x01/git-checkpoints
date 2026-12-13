#!/usr/bin/env python3
"""Self-tests for checkpoint.py (commit, gates, release-check).

Run from the repository root:  python3 -m unittest discover -s tests -p "test_*.py"
Needs Python 3.8+ and git; writes only to temp dirs.
"""
import json
import os
import random
import shutil
import string
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "skills", "git-checkpoints")
SCRIPTS = os.path.join(SKILL, "scripts")
CP = os.path.join(SCRIPTS, "checkpoint.py")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)
import checkpoint  # noqa: E402
import checkpoint_common  # noqa: E402
import checkpoint_gates  # noqa: E402
import checkpoint_release  # noqa: E402
import checkpoint_secrets  # noqa: E402

ENV = dict(os.environ, GITLEAKS_BIN="/nonexistent/gitleaks",  # hermetic: never pick up a real scanner by accident
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
           GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="T",
           GIT_COMMITTER_EMAIL="t@example.com", PYTHONDONTWRITEBYTECODE="1")


def run(cmd, cwd, input_text=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=dict(ENV, **(env or {})), input=input_text, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True)


def git(cwd, *args):
    return run(["git"] + list(args), cwd)


def cp(cwd, *args, input_text=None, env=None):
    return run([sys.executable, CP] + list(args), cwd, input_text, env)


class Repo(unittest.TestCase):
    """Base: a fresh git repository in a temp dir."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        git(self.tmp, "init", "-q", "-b", "main")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)

    def commit_all(self, msg="chore: init"):
        git(self.tmp, "add", "-A")
        r = git(self.tmp, "commit", "-q", "-m", msg)
        self.assertEqual(r.returncode, 0, r.stderr)

    def head(self):
        return git(self.tmp, "rev-parse", "HEAD").stdout.strip()


class Gates(Repo):
    def gates(self):
        r = cp(self.tmp, "gates", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def commands(self):
        return {c["command"]: c["kind"] for c in self.gates()["candidates"]}

    def test_nothing_found(self):
        r = cp(self.tmp, "gates")
        self.assertEqual(r.returncode, 0)
        self.assertIn("none found", r.stdout)

    def test_node_with_pnpm(self):
        self.write("package.json", json.dumps({"scripts": {"build": "x", "test": "y", "lint": "z", "typecheck": "t"}}))
        self.write("pnpm-lock.yaml", "")
        cmds = self.commands()
        self.assertEqual(cmds["pnpm test"], "test")
        self.assertEqual(cmds["pnpm run lint"], "lint")
        self.assertEqual(cmds["pnpm run typecheck"], "types")
        self.assertNotIn("npx tsc --noEmit", cmds)

    def test_cmake_presets_and_tools(self):
        self.write("CMakeLists.txt", "project(x)\nenable_testing()\n")
        self.write("CMakePresets.json", json.dumps({"version": 6,
            "configurePresets": [{"name": "dev"}, {"name": "base", "hidden": True}],
            "buildPresets": [{"name": "dev", "configurePreset": "dev"}],
            "testPresets": [{"name": "dev", "configurePreset": "dev"}]}))
        self.write(".clang-format", "")
        self.write(".clang-tidy", "")
        cmds = self.commands()
        self.assertEqual(cmds["cmake --preset dev"], "build")
        self.assertEqual(cmds["cmake --build --preset dev"], "build")
        self.assertEqual(cmds["ctest --preset dev"], "test")
        self.assertNotIn("cmake --preset base", cmds)
        self.assertTrue(any(k.startswith("clang-format") for k in cmds))
        self.assertTrue(any(k.startswith("clang-tidy") for k in cmds))

    def test_plain_cmake(self):
        self.write("CMakeLists.txt", "project(x)\nadd_test(NAME t COMMAND t)\n")
        cmds = self.commands()
        self.assertIn("cmake -S . -B build", cmds)
        self.assertIn("ctest --test-dir build --output-on-failure", cmds)

    def test_make_and_just_targets(self):
        self.write("Makefile", "build:\n\tcc x.c\ntest: build\n\t./a.out\nclean:\n\trm a.out\nVAR := 1\n")
        self.write("justfile", "lint:\n  echo hi\nrelease version:\n  echo x\n")
        cmds = self.commands()
        self.assertEqual(cmds["make build"], "build")
        self.assertEqual(cmds["make test"], "test")
        self.assertEqual(cmds["just lint"], "lint")
        self.assertNotIn("make clean", cmds)

    def test_python_rust_go(self):
        self.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n[tool.mypy]\nstrict = true\n[tool.pytest.ini_options]\n")
        self.write("Cargo.toml", "[package]\nname='x'\nversion='0.1.0'\n")
        self.write("go.mod", "module x\n")
        cmds = self.commands()
        for expected in ("pytest", "ruff check .", "ruff format --check .", "mypy .", "cargo test",
                         "cargo clippy -- -D warnings", "go test -race ./...", "gofmt -l ."):
            self.assertIn(expected, cmds)

    def sources(self):
        return {c["command"]: c["source"] for c in self.gates()["candidates"]}

    def test_ci_commands_are_classified_by_what_they_do(self):
        self.write(".github/workflows/ci.yml",
                   "jobs:\n  b:\n    steps:\n      - uses: actions/checkout@v4\n      - run: make lint\n"
                   "      - name: tests\n        run: |\n          make build\n          # comment\n          make test\n")
        self.write(".gitlab-ci.yml", "test:\n  script:\n    - npm ci\n    - npm test\n")
        cmds = self.commands()
        expected = {"make lint": "lint", "make build": "build", "make test": "test", "npm ci": "setup", "npm test": "test"}
        for c, kind in expected.items():
            self.assertEqual(cmds[c], kind, c)
        self.assertNotIn("# comment", cmds)
        self.assertTrue(self.sources()["make lint"].startswith("CI: "))

    def test_ci_first_within_a_kind(self):
        self.write("Makefile", "test:\n\t./run\n")
        self.write(".github/workflows/ci.yml", "jobs:\n  t:\n    steps:\n      - run: pytest -x\n")
        tests = [c["command"] for c in self.gates()["candidates"] if c["kind"] == "test"]
        self.assertEqual(tests[0], "pytest -x")
        self.assertIn("make test", tests)

    def test_ci_noise_deploy_and_plumbing_are_not_gates(self):
        self.write(".github/workflows/doc.yml",
                   "jobs:\n  d:\n    steps:\n      - run: sudo apt install doxygen\n"
                   "      - run: echo \"KEY=1\" >> $GITHUB_ENV\n      - run: cmake --build build\n"
                   "      - run: git push https://$KEY@github.com/org/site.git\n"
                   "      - run: |\n          gh release create v1 dist/*\n          npm publish\n")
        data = self.gates()
        cmds = {c["command"] for c in data["candidates"]}
        self.assertIn("cmake --build build", cmds)
        self.assertFalse([c for c in cmds if "apt" in c or "push" in c or "release" in c or "publish" in c])
        self.assertEqual(data["omitted_ci_steps"]["ci_deploy"], 3)
        self.assertGreaterEqual(data["omitted_ci_steps"]["ci_other"], 2)
        out = cp(self.tmp, "gates").stdout
        self.assertIn("never run those", out)

    def test_continuation_lines_are_joined(self):
        self.write(".github/workflows/ci.yml",
                   "jobs:\n  t:\n    steps:\n      - run: |\n          cmake -S . -B build \\\n"
                   "            -DFOO=ON \\\n            -DBAR=OFF\n          ctest --test-dir build \\\n"
                   "            --output-on-failure\n")
        cmds = self.commands()
        self.assertIn("cmake -S . -B build -DFOO=ON -DBAR=OFF", cmds)
        self.assertIn("ctest --test-dir build --output-on-failure", cmds)

    def test_real_world_workflow_shapes_do_not_leak_into_commands(self):
        # shapes taken from real projects: a `defaults: run:` mapping, a block followed by a sibling
        # `- run:` at the same indent, and JavaScript in actions/github-script `script:` blocks
        self.write(".github/workflows/test.yml",
                   "jobs:\n  win:\n    defaults:\n      run:\n        shell: msys2 {0}\n    steps:\n"
                   "    - shell: bash\n      run: git config --global core.autocrlf input\n"
                   "    - name: setup\n      run: |\n        export GOBIN=$HOME/go/bin\n"
                   "        go install example.com/tool@latest\n\n"
                   "    - run: RICHGO_FORCE_COLOR=1 make richtest\n"
                   "    - uses: actions/github-script@v7\n      with:\n        script: |\n"
                   "          const body = 'Please run make test and cmake --build build first';\n"
                   "          github.rest.issues.createComment({body})\n")
        cmds = self.commands()
        self.assertEqual(cmds["RICHGO_FORCE_COLOR=1 make richtest"], "test")
        joined = " ".join(cmds)
        for junk in ("shell:", "msys2", "run:", "const body", "createComment", "Please run"):
            self.assertNotIn(junk, joined, junk)

    def test_tool_names_must_be_whole_tokens(self):
        self.write(".github/workflows/lint.yml",
                   "jobs:\n  l:\n    steps:\n      - run: find . -name '*.cmake' | xargs cmake-format -i\n"
                   "      - run: xargs clang-format-21 -i\n      - run: cmake -E make_directory out\n"
                   "      - run: cmake -P gen.cmake\n")
        cmds = self.commands()
        self.assertEqual(cmds["find . -name '*.cmake' | xargs cmake-format -i"], "format")
        self.assertEqual(cmds["xargs clang-format-21 -i"], "format")
        self.assertNotIn("cmake -E make_directory out", cmds)
        self.assertNotIn("cmake -P gen.cmake", cmds)

    def test_per_kind_cap_and_main_workflows_first(self):
        for n in range(12):
            self.write(".github/workflows/zz%02d.yml" % n, "jobs:\n  j:\n    steps:\n      - run: make build%d\n" % n)
        self.write(".github/workflows/ci.yml", "jobs:\n  j:\n    steps:\n      - run: make all\n")
        data = self.gates()
        ci_builds = [c["command"] for c in data["candidates"] if c["kind"] == "build" and c["source"].startswith("CI:")]
        self.assertEqual(len(ci_builds), 8)
        self.assertEqual(ci_builds[0], "make all")                 # ci.yml is read before zz*.yml
        self.assertGreaterEqual(data["omitted_ci_steps"]["ci_capped"], 5)

    def test_docs_listed_and_text_output(self):
        self.write("CLAUDE.md", "x")
        self.write("package.json", json.dumps({"scripts": {"test": "y"}}))
        out = cp(self.tmp, "gates").stdout
        self.assertIn("CLAUDE.md", out)
        self.assertIn("NOT executed", out)

    def test_outside_repo_exits_2(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cp(d, "gates").returncode, 2)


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

    def test_final_fails_when_tag_not_on_head(self):
        self.cmake_repo()
        self.write("CMakeLists.txt", "project(demo VERSION 1.4.0)\n")
        self.write("CHANGELOG.md", "## 1.4.0\n")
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

    def test_changelog_heading_styles_found_in_real_projects(self):
        self.cmake_repo()
        yes = ["## 1.4.0", "## [1.4.0] - 2026-12-01", "## v1.4.0", "# Version 1.4.0", "## Version 1.4.0\n\nUnreleased",
               "Release 1.4.0\n-----------", "1.4.0 (2026-12-01)\n==================", "### Changes in 1.4.0",
               "=== 1.4.0 ===", "**1.4.0**", "[1.4.0]: https://example.com/compare"]
        no = ["## 1.4.01", "## 11.4.0", "## 1.4.0-rc.1", "## [Unreleased]", "Fixed a bug in version 1.4.0 of the parser",
              "- see 1.4.0 for details", "## 1.4"]
        for text in yes:
            self.write("CHANGELOG.md", "# Changelog\n\n%s\n- thing\n" % text)
            self.assertTrue(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0"), text)
        for text in no:
            self.write("CHANGELOG.md", "# Changelog\n\n%s\n- thing\n" % text)
            self.assertFalse(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0"), text)
        self.write("CHANGELOG.md", "## 1.4.0rc1\n- thing\n")
        self.assertTrue(checkpoint_release.changelog_has(self.tmp, "CHANGELOG.md", "1.4.0-rc.1"))  # PEP 440 spelling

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
        self.write("CHANGELOG.md", "# c\n\n## 0.10.0\n")
        r = self.check("0.10.0", "--stage", "bump")
        self.assertEqual(r.returncode, 0, r.stdout)          # stale lockfile is only a warning
        self.assertIn("package-lock.json", r.stdout)
        self.assertIn("warn", r.stdout)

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


class Commit(Repo):
    def staged(self, name="a.txt", text="1\n"):
        self.write(name, text)
        git(self.tmp, "add", name)

    def log_count(self):
        r = git(self.tmp, "rev-list", "--count", "HEAD")
        return int(r.stdout.strip()) if r.returncode == 0 else 0

    def test_good_message_from_file_removes_draft(self):
        self.staged()
        path = git(self.tmp, "rev-parse", "--git-path", "CHECKPOINT_MSG").stdout.strip()
        self.write(path, "docs: add the first file\n\nWhy.\n")
        r = cp(self.tmp, "commit", "-F", path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.log_count(), 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, path)))
        self.assertIn("a.txt", r.stdout)

    def test_bad_message_commits_nothing(self):
        self.staged()
        r = cp(self.tmp, "commit", "-m", "Added a file.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rejected", r.stdout)
        self.assertEqual(self.log_count(), 0)

    def test_warning_blocks_because_strict(self):
        self.staged()
        r = cp(self.tmp, "commit", "-m", "feat: add file")           # LK08: no body
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.log_count(), 0)

    def test_stdin_message(self):
        self.staged()
        r = cp(self.tmp, "commit", "-F", "-", input_text="docs: add the first file\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_blocked_git_options(self):
        self.staged()
        for opt in (["--no-verify"], ["-n"], ["-s"], ["--signoff"], ["-sn"], ["--no-gpg-sign"],
                    ["--trailer", "X: y"], ["-m", "other"]):
            r = cp(self.tmp, "commit", "-m", "docs: add the first file", "--", *opt)
            self.assertEqual(r.returncode, 2, opt)
            self.assertIn("refusing", r.stderr)
        self.assertEqual(self.log_count(), 0)

    def test_options_that_could_change_what_was_scanned_are_refused(self):
        self.staged()
        self.write("spec", "a.txt\n")
        # --dry-run would "verify" the previous commit; pathspecs/patches would commit unscanned content;
        # an abbreviated long option must not slip through an allowlist.
        for opt in (["--dry-run"], ["--pathspec-from-file=spec"], ["--pathspec-file-nul=spec"],
                    ["-p"], ["--patch"], ["--interactive"], ["--no-verif"]):
            r = cp(self.tmp, "commit", "-m", "docs: add the first file", "--", *opt)
            self.assertEqual(r.returncode, 2, opt)
            self.assertIn("refusing", r.stderr)
        self.assertEqual(self.log_count(), 0)

    @unittest.skipUnless(os.name == "posix", "fake git wrapper is a POSIX script")
    def test_a_commit_that_does_not_move_head_is_not_reported_as_success(self):
        self.write("a.txt", "1\n")
        self.commit_all()
        before = self.head()
        self.write("a.txt", "2\n")
        git(self.tmp, "add", "a.txt")
        real = shutil.which("git")
        fake_bin = tempfile.mkdtemp()
        try:
            fake = os.path.join(fake_bin, "git")
            with open(fake, "w") as fh:
                fh.write('#!/bin/sh\nif [ "$1" = commit ]; then exit 0; fi\nexec "%s" "$@"\n' % real)
            os.chmod(fake, 0o755)
            r = cp(self.tmp, "commit", "-m", "docs: change a line", env={"PATH": fake_bin + os.pathsep
                                                                        + os.environ.get("PATH", "")})
        finally:
            shutil.rmtree(fake_bin, ignore_errors=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HEAD did not move", r.stdout)
        self.assertEqual(self.head(), before)

    def test_allowed_passthrough(self):
        r = cp(self.tmp, "commit", "-m", "docs: record an empty checkpoint", "--", "--allow-empty")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_amend_of_tagged_commit_refused(self):
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "docs: add the first file").returncode, 0)
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        before = self.head()
        r = cp(self.tmp, "commit", "-m", "docs: reword the first file", "--", "--amend")
        self.assertEqual(r.returncode, 2)
        self.assertIn("tag", r.stderr)
        self.assertEqual(self.head(), before)

    def test_fixes_trailer_is_verified(self):
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "feat: add the flag\n\nWhy.\nTested.").returncode, 0)
        sha = git(self.tmp, "rev-parse", "--short=12", "HEAD").stdout.strip()
        self.staged("b.txt")
        bad = 'fix(io): stop the leak\n\nWhy.\n\nFixes: %s ("feat: another subject")' % sha
        self.assertEqual(cp(self.tmp, "commit", "-m", bad).returncode, 1)
        good = 'fix(io): stop the leak\n\nWhy.\n\nFixes: %s ("feat: add the flag")' % sha
        r = cp(self.tmp, "commit", "-m", good)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_repo_config_is_honoured(self):
        self.write(".commit-lint.json", '{"types": ["chore"]}')
        self.staged()
        self.assertEqual(cp(self.tmp, "commit", "-m", "docs: add the first file").returncode, 1)
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: add the first file").returncode, 0)

    def test_windows_style_message_files_commit_without_bom_or_nuls(self):
        for name, data in (("bom", b"\xef\xbb\xbfdocs: add the first file\r\n\r\nWhy: bom.\r\n"),
                           ("utf16", "docs: add the first file\n\nWhy: utf16.\n".encode("utf-16"))):
            self.staged("%s.txt" % name, name)
            path = os.path.join(self.tmp, "draft-%s.txt" % name)
            with open(path, "wb") as fh:
                fh.write(data)
            r = cp(self.tmp, "commit", "-F", path)
            self.assertEqual(r.returncode, 0, "%s: %s%s" % (name, r.stdout, r.stderr))
            raw = git(self.tmp, "log", "-1", "--format=%B").stdout
            self.assertTrue(raw.startswith("docs: add the first file"), repr(raw))
            self.assertNotIn("\ufeff", raw)
            self.assertNotIn("\x00", raw)

    def test_hook_rejection_reported(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "commit-msg")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        self.staged()
        r = cp(self.tmp, "commit", "-m", "docs: add the first file")
        self.assertEqual(r.returncode, 1)
        self.assertIn("hook", r.stdout)


STUB = textwrap.dedent("""
    import json, os, sys, time
    args = sys.argv[1:]
    if os.environ.get("STUB_LOG"):
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(json.dumps(args) + "\\n")
    if args and args[0] == "version":
        print(os.environ.get("STUB_VERSION", "8.30.1")); sys.exit(0)
    if args and args[-1] == "--help":
        if args[0] == "git" and os.environ.get("STUB_LEGACY") == "1":
            print('Error: unknown command "git" for "gitleaks"', file=sys.stderr); sys.exit(1)
        import re
        m = re.match(r"(\\d+)\\.(\\d+)\\.(\\d+)", os.environ.get("STUB_VERSION", "8.30.1"))
        v = tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
        caps = ["--exit-code", "--redact", "--log-opts"]
        if v >= (8, 4, 0) or args[0] != "protect":
            pass
        else:
            caps.remove("--log-opts")
        if v >= (8, 13, 0):
            caps += ["--baseline-path", "--no-banner"]
        if v >= (8, 16, 2):
            caps.append("--no-color")
        print(" ".join(caps)); sys.exit(0)
    if args and args[0] == "git" and os.environ.get("STUB_LEGACY") == "1":
        print('Error: unknown command "git" for "gitleaks"', file=sys.stderr); sys.exit(1)
    report = None
    for i, a in enumerate(args):
        if a in ("-r", "--report-path"):
            report = args[i + 1]
    code = int(args[args.index("--exit-code") + 1]) if "--exit-code" in args else 1
    mode = os.environ.get("STUB_MODE", "clean")
    if mode == "sleep":
        time.sleep(30)
    if mode == "error":
        print("FTL unable to load gitleaks config", file=sys.stderr); sys.exit(1)
    if mode == "badreport":
        if report:
            open(report, "w").write("this is not json")
        sys.exit(code)
    if mode == "many":
        if report:
            json.dump([{"RuleID": "generic-api-key", "File": "f%d.py" % i, "StartLine": i + 1, "Commit": "",
                        "Fingerprint": "f%d.py:generic-api-key:%d" % (i, i + 1)} for i in range(25)], open(report, "w"))
        sys.exit(code)
    if mode == "leaks":
        if report:
            json.dump([{"RuleID": "github-pat", "File": "cfg.py", "StartLine": 3, "Commit": "abcdef1234567890",
                        "Fingerprint": "cfg.py:github-pat:3", "Secret": "SENTINEL-SECRET-VALUE-123",
                        "Match": "token = SENTINEL-SECRET-VALUE-123",
                        "Description": "GitHub PAT"}], open(report, "w"))
        sys.exit(code)
    if report:
        open(report, "w").write("[]")
""")


@unittest.skipUnless(os.name == "posix", "stub scanner is a POSIX script")
class Secrets(Repo):
    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp()
        self.stub = os.path.join(self.bin, "gitleaks")
        with open(self.stub, "w") as fh:
            fh.write("#!%s\n%s" % (sys.executable, STUB))
        os.chmod(self.stub, 0o755)
        self.log = os.path.join(self.bin, "calls.log")
        self.write("a.txt", "1\n")
        self.commit_all()
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")

    def tearDown(self):
        shutil.rmtree(self.bin, ignore_errors=True)
        super().tearDown()

    def env(self, mode="clean", version="8.30.1", legacy=False, binary=None):
        return {"GITLEAKS_BIN": binary or self.stub, "STUB_LOG": self.log, "STUB_MODE": mode,
                "STUB_VERSION": version, "STUB_LEGACY": "1" if legacy else "0"}

    def sc(self, *args, **kw):
        return cp(self.tmp, "secrets", *args, env=self.env(**kw))

    def scans(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as fh:
            calls = [json.loads(line) for line in fh]
        return [c for c in calls if c and c[0] != "version" and c[-1] != "--help"]

    def stage(self, text="x = 1\n", name="n.py"):
        self.write(name, text)
        git(self.tmp, "add", name)

    # --- availability and scope ------------------------------------------------
    def test_missing_gitleaks_is_skipped_not_failed(self):
        self.stage()
        r = self.sc(binary="/nonexistent/gitleaks")
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped", r.stdout)
        self.assertEqual(self.sc("--require", binary="/nonexistent/gitleaks").returncode, 2)

    def test_too_old_is_unavailable(self):
        self.stage()
        r = self.sc(version="7.6.1")
        self.assertEqual(r.returncode, 0)
        self.assertIn("too old", r.stdout)
        self.assertEqual(self.scans(), [])

    def test_nothing_staged_does_not_run_the_scanner(self):
        r = self.sc()
        self.assertEqual(r.returncode, 0)
        self.assertIn("nothing staged", r.stdout)
        self.assertEqual(self.scans(), [])

    # --- command construction per gitleaks generation --------------------------
    def test_modern_staged_command(self):
        self.stage()
        self.assertEqual(self.sc().returncode, 0)
        args = self.scans()[0]
        self.assertEqual(args[:2], ["git", "--staged"])
        for needed in ("--redact", "--no-banner", "--no-color"):
            self.assertIn(needed, args)
        self.assertNotIn("--redact=100", args)  # bare --redact is 100% on every 8.x
        self.assertEqual(args[args.index("--exit-code") + 1], "99")
        self.assertEqual(args[-1], ".")
        self.assertNotIn("--log-opts", " ".join(args))

    def test_legacy_commands(self):
        self.stage()
        self.assertEqual(self.sc(version="8.18.4").returncode, 0)
        self.assertEqual(self.scans()[0][:2], ["protect", "--staged"])
        self.assertEqual(self.scans()[0][-2:], ["-s", "."])
        self.write("b.txt", "2\n")
        self.commit_all("chore: more")
        self.sc("--range", "HEAD~1..HEAD", version="8.18.4")
        self.assertEqual(self.scans()[-1][0], "detect")
        self.assertIn("--log-opts=-m HEAD~1..HEAD", self.scans()[-1])

    def test_8_19_uses_the_working_legacy_alias_for_staged_scans(self):
        self.stage()
        self.assertEqual(self.sc(version="8.19.1").returncode, 0)
        self.assertEqual(self.scans()[0][:2], ["protect", "--staged"])

    def test_old_gitleaks_gets_no_unsupported_flags(self):
        self.stage()
        self.assertEqual(self.sc(version="8.0.0").returncode, 0)
        args = self.scans()[0]
        for unsupported in ("--redact=100", "--no-color"):
            self.assertNotIn(unsupported, args)

    def test_unknown_version_falls_back_to_legacy_commands(self):
        self.stage()
        r = self.sc(version="dev-build", legacy=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual([c[0] for c in self.scans()], ["git", "protect"])

    def test_config_and_baseline_are_passed_through(self):
        self.stage()
        self.sc("--config", "my.toml", "--baseline", "base.json")
        args = self.scans()[0]
        self.assertEqual(args[args.index("-c") + 1], "my.toml")
        self.assertEqual(args[args.index("-b") + 1], "base.json")

    # --- results ----------------------------------------------------------------
    def test_leaks_are_reported_without_secret_values(self):
        self.stage()
        r = self.sc(mode="leaks")
        self.assertEqual(r.returncode, 1)
        self.assertIn("github-pat", r.stdout)
        self.assertIn("cfg.py:3", r.stdout)
        self.assertIn("fingerprint: cfg.py:github-pat:3", r.stdout)
        self.assertIn("rotate", r.stdout)
        self.assertNotIn("SENTINEL-SECRET-VALUE-123", r.stdout + r.stderr)   # defense in depth: even if gitleaks
        self.assertNotIn("token =", r.stdout)                                # emitted Secret/Match, we never copy them

    def test_tool_error_and_timeout_are_failures_not_clean(self):
        self.stage()
        r = self.sc(mode="error")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unable to load gitleaks config", r.stdout)
        r = self.sc("--timeout", "1", mode="sleep")
        self.assertEqual(r.returncode, 1)
        self.assertIn("did not finish", r.stdout)

    def test_an_unreadable_report_still_fails_with_the_scanner_output(self):
        self.stage()
        r = self.sc(mode="badreport")
        self.assertEqual(r.returncode, 1)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("report unreadable", r.stdout)

    def test_many_findings_are_capped_in_the_output(self):
        self.stage()
        r = self.sc(mode="many")
        self.assertEqual(r.returncode, 1)
        self.assertIn("25 findings", r.stdout)
        self.assertIn("and 5 more", r.stdout)
        self.assertLess(len(r.stdout.splitlines()), 40)

    def test_range_mode_requires_a_range_at_the_api_level(self):
        with self.assertRaises(checkpoint_common.CheckpointError):
            checkpoint_secrets.run_secrets(self.tmp, "range", None, exe=self.stub)

    def test_json_output(self):
        self.stage()
        out = self.sc("--json", mode="leaks").stdout
        data = json.loads(out)
        self.assertEqual(data["status"], "leaks")
        self.assertEqual(data["findings"][0]["rule"], "github-pat")
        self.assertNotIn("SENTINEL-SECRET-VALUE-123", out)
        self.assertEqual(sorted(data["findings"][0]), ["commit", "description", "file", "fingerprint", "line", "rule"])

    # --- efficiency: scope and caching -------------------------------------------
    def test_identical_content_is_scanned_once(self):
        self.stage()
        self.assertIn("no leaks", self.sc().stdout)
        r = self.sc()
        self.assertIn("cached", r.stdout)
        self.assertEqual(len(self.scans()), 1)
        self.stage("x = 2\n")                                # content changed -> scan again
        self.sc()
        self.assertEqual(len(self.scans()), 2)
        self.sc("--no-cache")
        self.assertEqual(len(self.scans()), 3)

    def test_leaks_are_never_cached(self):
        self.stage()
        self.sc(mode="leaks")
        self.sc(mode="leaks")
        self.assertEqual(len(self.scans()), 2)

    def test_cache_invalidated_by_gitleaks_config_change(self):
        self.stage()
        self.sc()
        self.write(".gitleaksignore", "some-fingerprint\n")
        self.sc()
        self.assertEqual(len(self.scans()), 2)

    def test_since_last_tag_scans_only_new_commits(self):
        r = self.sc("--since-last-tag")                      # HEAD is the tag: nothing to scan
        self.assertIn("no commits since v1.0.0", r.stdout)
        self.assertEqual(self.scans(), [])
        self.write("b.txt", "2\n")
        self.commit_all("chore: more")
        self.assertEqual(self.sc("--since-last-tag").returncode, 0)
        self.assertIn("--log-opts=-m v1.0.0..HEAD", self.scans()[0])

    def test_since_last_tag_without_tags_scans_history(self):
        git(self.tmp, "tag", "-d", "v1.0.0")
        r = self.sc("--since-last-tag")
        self.assertIn("no tag found", r.stdout)
        self.assertNotIn("--log-opts", " ".join(self.scans()[0]))

    def test_history_and_range_modes(self):
        self.assertEqual(self.sc("--history").returncode, 0)
        self.assertEqual(self.sc("--range", "v1.0.0..HEAD").returncode, 0)
        self.assertEqual(self.sc("--staged", "--history").returncode, 2)

    # --- integration with commit, gates, release-check ---------------------------
    def commit(self, *extra, mode="clean", binary=None, message="chore: add the file"):
        return cp(self.tmp, "commit", "-m", message, *(["--"] + list(extra) if extra else []),
                  env=self.env(mode=mode, binary=binary))

    def test_commit_is_blocked_by_leaks_and_writes_nothing(self):
        self.stage()
        before = self.head()
        r = self.commit(mode="leaks")
        self.assertEqual(r.returncode, 1)
        self.assertIn("LEAKS FOUND", r.stdout)
        self.assertIn("nothing was committed", r.stdout)
        self.assertEqual(self.head(), before)

    def test_commit_is_blocked_by_scan_errors(self):
        self.stage()
        before = self.head()
        self.assertEqual(self.commit(mode="error").returncode, 1)
        self.assertEqual(self.head(), before)

    def test_commit_proceeds_when_clean_or_scanner_missing(self):
        self.stage()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("== secrets ==", r.stdout)
        self.stage("y = 1\n", "m.py")
        r = self.commit(binary="/nonexistent/gitleaks", message="chore: add another file")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("secrets scan skipped", r.stdout)

    @unittest.skipUnless(os.name == "posix", "hook is a POSIX script")
    def test_a_hook_that_changes_the_staged_tree_forces_a_rescan(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "pre-commit")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\nprintf 'x = 1\\n' > extra.py\ngit add extra.py\n")
        os.chmod(hook, 0o755)
        self.stage()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Re-scanning the new commit", r.stdout)
        range_scans = [c for c in self.scans() if any("--log-opts" in a for a in c)]
        self.assertEqual(len(range_scans), 1)
        self.assertIn("HEAD", " ".join(range_scans[0]))
        extra = git(self.tmp, "ls-tree", "--name-only", "HEAD", "extra.py")
        self.assertEqual(extra.stdout.strip(), "extra.py")  # the hook really changed what was committed

    def test_commit_cannot_bypass_the_staged_scan(self):
        self.stage()
        for opt in (["-a"], ["--all"], ["-o"], ["-ai"], ["somefile.txt"], ["--author", "A <a@b.c>"]):
            r = self.commit(*opt)
            self.assertEqual(r.returncode, 2, opt)
        r = self.commit("--author=A <a@example.com>")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_gates_offers_the_secrets_scan(self):
        data = json.loads(cp(self.tmp, "gates", "--json", env=self.env()).stdout)
        self.assertTrue(any(c["kind"] == "secrets" for c in data["candidates"]))
        none = json.loads(cp(self.tmp, "gates", "--json").stdout)
        self.assertFalse(any(c["kind"] == "secrets" for c in none["candidates"]))

    def test_release_check_mentions_the_scan_when_installed(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all("chore: cmake")
        out = cp(self.tmp, "release-check", "1.1.0", env=self.env()).stdout
        self.assertIn("since-last-tag", out)

    def test_parallel_runs_and_a_corrupt_cache(self):
        import threading
        self.stage()
        codes = []
        threads = [threading.Thread(target=lambda: codes.append(self.sc().returncode)) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(codes, [0] * 6)
        cache = git(self.tmp, "rev-parse", "--git-path", "checkpoint-secrets-cache.json").stdout.strip()
        cache = cache if os.path.isabs(cache) else os.path.join(self.tmp, cache)
        with open(cache) as fh:
            json.load(fh)                                         # still valid JSON after concurrent writers
        with open(cache, "w") as fh:
            fh.write("{corrupt")
        self.assertEqual(self.sc().returncode, 0)                 # corrupt cache is ignored, not fatal

    def test_unwritable_cache_directory_does_not_break_the_scan(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        self.stage()
        gitdir = os.path.join(self.tmp, ".git")
        os.chmod(gitdir, 0o555)
        try:
            self.assertEqual(self.sc().returncode, 0)
        finally:
            os.chmod(gitdir, 0o755)


def make_token():
    rnd = random.Random(7)  # generated at runtime so this file never contains a secret-looking literal
    return "ghp_" + "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(36))


REAL_GITLEAKS = os.environ.get("GITLEAKS_TEST_BIN") or shutil.which("gitleaks")


@unittest.skipUnless(REAL_GITLEAKS, "gitleaks not installed (set GITLEAKS_TEST_BIN to run against a real binary)")
class RealGitleaks(Repo):
    def setUp(self):
        super().setUp()
        self.write("a.txt", "1\n")
        self.commit_all()
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        self.env = {"GITLEAKS_BIN": REAL_GITLEAKS}

    def test_staged_secret_found_and_clean_file_passes(self):
        token = make_token()
        self.write("cfg.py", 'token = "%s"\n' % token)
        git(self.tmp, "add", "cfg.py")
        r = cp(self.tmp, "secrets", env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue("github-pat" in r.stdout or "generic-api-key" in r.stdout, r.stdout)
        self.assertIn("cfg.py:1", r.stdout)
        self.assertNotIn(token, r.stdout + r.stderr)
        git(self.tmp, "reset", "-q", "cfg.py")
        self.write("ok.py", "x = 1\n")
        git(self.tmp, "add", "ok.py")
        self.assertEqual(cp(self.tmp, "secrets", env=self.env).returncode, 0)

    def test_commit_blocked_then_allowed(self):
        token = make_token()
        self.write("cfg.py", 'token = "%s"\n' % token)
        git(self.tmp, "add", "cfg.py")
        before = self.head()
        msg = "feat(cfg): add the config module\n\nWhy: needed.\nTested.\n"
        r = cp(self.tmp, "commit", "-m", msg, env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.head(), before)
        self.assertNotIn(token, r.stdout + r.stderr)
        git(self.tmp, "reset", "-q", "cfg.py")
        self.write("ok.py", "x = 1\n")
        git(self.tmp, "add", "ok.py")
        r = cp(self.tmp, "commit", "-m", msg, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_since_last_tag_finds_a_committed_secret(self):
        self.write("cfg.py", 'token = "%s"\n' % make_token())
        self.commit_all("feat(cfg): add the config module\n\nWhy: needed.\nTested.\n")
        r = cp(self.tmp, "secrets", "--since-last-tag", env=self.env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("commit ", r.stdout)


class Doctor(Repo):
    def doctor(self, **env):
        r = cp(self.tmp, "doctor", "--json", env=env)
        return r, {c["check"]: c for c in json.loads(r.stdout)["checks"]}

    CLEARED = {k: "" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}

    def test_identity_missing_then_present(self):
        r, checks = self.doctor(**self.CLEARED)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(checks["git identity"]["level"], "FAIL")
        git(self.tmp, "config", "user.name", "T")
        git(self.tmp, "config", "user.email", "t@example.com")
        r, checks = self.doctor(**self.CLEARED)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(checks["git identity"]["level"], "ok")

    def test_identity_from_the_environment_is_accepted(self):
        r, checks = self.doctor()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(checks["git identity"]["level"], "ok")
        self.assertIn("environment", checks["git identity"]["detail"])

    def test_signing_warning(self):
        git(self.tmp, "config", "commit.gpgsign", "true")
        _, checks = self.doctor()
        self.assertEqual(checks["signing"]["level"], "warn")
        self.assertIn("non-interactive", checks["signing"]["detail"])

    def test_reports_scanner_config_and_hook(self):
        self.write(".commit-lint.json", "{}")
        _, checks = self.doctor()
        self.assertIn("not installed", checks["secrets scanner"]["detail"])
        self.assertEqual(checks["commit-lint config"]["level"], "ok")
        self.assertIn("none", checks["commit-msg hook"]["detail"])
        self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
        _, checks = self.doctor()
        self.assertIn("installed by git-checkpoints", checks["commit-msg hook"]["detail"])

    @unittest.skipUnless(os.name == "posix", "stub scanner is a POSIX script")
    def test_reports_installed_scanner(self):
        d = tempfile.mkdtemp()
        try:
            stub = os.path.join(d, "gitleaks")
            with open(stub, "w") as fh:
                fh.write("#!%s\n%s" % (sys.executable, STUB))
            os.chmod(stub, 0o755)
            _, checks = self.doctor(GITLEAKS_BIN=stub, STUB_VERSION="8.30.1")
            self.assertEqual(checks["secrets scanner"]["level"], "ok")
            self.assertIn("gitleaks 8.30.1", checks["secrets scanner"]["detail"])
            _, checks = self.doctor(GITLEAKS_BIN=stub, STUB_VERSION="8.18.4")
            self.assertIn("legacy", checks["secrets scanner"]["detail"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            r = cp(d, "doctor")
            self.assertEqual(r.returncode, 0)
            self.assertIn("not inside a git repository", r.stdout)


class AgentRules(Repo):
    def test_stdout_block_has_real_paths(self):
        r = cp(self.tmp, "agent-rules")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("git-checkpoints:begin", r.stdout)
        self.assertIn("git-checkpoints:end", r.stdout)
        self.assertNotIn("{{SKILL}}", r.stdout)
        self.assertIn('"' + SKILL.replace(os.sep, "/") + '/scripts/checkpoint.py"', r.stdout)

    def test_write_is_idempotent_and_preserves_other_content(self):
        target = os.path.join(self.tmp, "AGENTS.md")
        with open(target, "w") as fh:
            fh.write("# Project rules\n\nBe nice.\n")
        self.assertIn("appended", cp(self.tmp, "agent-rules", "--target", "agents").stdout)
        first = open(target).read()
        self.assertIn("Be nice.", first)
        self.assertIn("git-checkpoints:begin", first)
        self.assertIn("updated", cp(self.tmp, "agent-rules", "--target", "agents").stdout)
        self.assertEqual(open(target).read(), first)               # second run changes nothing
        with open(target, "a") as fh:
            fh.write("\nTrailing section.\n")
        cp(self.tmp, "agent-rules", "--target", "agents")
        text = open(target).read()
        self.assertEqual(text.count("git-checkpoints:begin"), 1)
        self.assertIn("Trailing section.", text)
        self.assertIn("Be nice.", text)

    def test_cursor_file_gets_frontmatter_once(self):
        cp(self.tmp, "agent-rules", "--target", "cursor")
        cp(self.tmp, "agent-rules", "--target", "cursor")
        text = open(os.path.join(self.tmp, ".cursor", "rules", "git-checkpoints.mdc")).read()
        self.assertTrue(text.startswith("---\n"))
        self.assertEqual(text.count("alwaysApply: true"), 1)
        self.assertEqual(text.count("git-checkpoints:begin"), 1)

    def test_all_targets_land_in_their_files(self):
        expected = {"agents": "AGENTS.md", "claude": "CLAUDE.md", "gemini": "GEMINI.md",
                    "copilot": ".github/copilot-instructions.md", "aider": "CONVENTIONS.md"}
        for target, rel in expected.items():
            self.assertEqual(cp(self.tmp, "agent-rules", "--target", target).returncode, 0)
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, rel)), rel)

    def test_write_to_a_user_level_file_outside_any_repository(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "sub", "GLOBAL.md")
            r = cp(d, "agent-rules", "--write", target)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("git-checkpoints:begin", open(target).read())

    def test_vendor_makes_the_repo_self_sufficient(self):
        r = cp(self.tmp, "agent-rules", "--vendor", "tools/gc", "--target", "agents")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        vendored = os.path.join(self.tmp, "tools", "gc")
        self.assertTrue(os.path.isfile(os.path.join(vendored, "scripts", "checkpoint.py")))
        self.assertTrue(os.path.isfile(os.path.join(vendored, "references", "release.md")))
        self.assertFalse(os.path.exists(os.path.join(vendored, "scripts", "test_checkpoint.py")))
        rules = open(os.path.join(self.tmp, "AGENTS.md")).read()
        self.assertIn('python3 "tools/gc/scripts/checkpoint.py"', rules)
        self.assertNotIn(SKILL.replace(os.sep, "/"), rules)
        ok = run([sys.executable, os.path.join(vendored, "scripts", "checkpoint.py"), "doctor"], self.tmp)
        self.assertIn("python", ok.stdout)

    def test_vendor_cannot_write_outside_the_repository(self):
        outside = os.path.join(os.path.dirname(self.tmp), "escaped-vendor")
        shutil.rmtree(outside, ignore_errors=True)
        try:
            for dest in ("../escaped-vendor", outside):
                r = cp(self.tmp, "agent-rules", "--vendor", dest, "--target", "agents")
                self.assertEqual(r.returncode, 2, dest)
                self.assertIn("inside the repository", r.stderr)
                self.assertFalse(os.path.exists(outside), dest)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

    def test_target_needs_a_repository_or_write(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cp(d, "agent-rules", "--target", "agents").returncode, 2)


MSG = "feat(app): add the first module\n\nWhy: bootstrap.\nTested manually.\n"


OK_MSG = "chore(app): add the file\n\nWhy: test.\nTested manually.\n"


class AutomaticCheckpoints(Repo):
    """What an unattended agent needs: idempotent no-ops, hygiene guard, absolute draft path."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "user.name", "T")
        git(self.tmp, "config", "user.email", "t@example.com")

    def stage_bytes(self, rel, data=b"x\n"):
        path = os.path.join(self.tmp, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        git(self.tmp, "add", "-f", rel)

    def count(self):
        r = git(self.tmp, "rev-list", "--count", "HEAD")
        return int(r.stdout.strip()) if r.returncode == 0 else 0

    def commit(self, *extra):
        return cp(self.tmp, "commit", "-m", OK_MSG, *extra)

    # --- nothing to checkpoint ------------------------------------------------------
    def test_nothing_staged_is_clear_and_if_changes_makes_it_a_noop(self):
        self.stage_bytes("a.txt")
        self.assertEqual(self.commit().returncode, 0)
        r = self.commit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing is staged", r.stdout)
        self.assertNotIn("hook", r.stdout)                       # the old message blamed a hook
        r = cp(self.tmp, "commit", "-m", OK_MSG, "--if-changes")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("no checkpoint needed", r.stdout)
        self.assertEqual(self.count(), 1)

    def test_if_changes_still_commits_when_there_are_changes_and_allow_empty_still_works(self):
        self.stage_bytes("a.txt")
        self.assertEqual(cp(self.tmp, "commit", "-m", OK_MSG, "--if-changes").returncode, 0)
        self.assertEqual(self.count(), 1)
        self.assertEqual(cp(self.tmp, "commit", "-m", OK_MSG, "--", "--allow-empty").returncode, 0)
        self.assertEqual(self.count(), 2)

    # --- hygiene guard ----------------------------------------------------------------
    def refused(self, rel, data=b"x\n"):
        before = self.count()
        self.stage_bytes(rel, data)
        r = self.commit()
        self.assertEqual(r.returncode, 1, "%s was committed: %s" % (rel, r.stdout))
        self.assertIn("hygiene", r.stdout)
        self.assertIn("nothing was committed", r.stdout)
        self.assertEqual(self.count(), before)
        git(self.tmp, "reset", "-q")
        return r.stdout

    def test_dependency_and_cache_directories_are_refused(self):
        for rel in ("node_modules/left-pad/index.js", "pkg/__pycache__/m.cpython-312.pyc", ".venv/bin/python",
                    "venv/lib/x.py", ".tox/py/log.txt", "a/b/node_modules/x.js"):
            self.refused(rel)

    def test_credential_like_files_are_refused_but_examples_are_fine(self):
        for rel in (".env", ".env.local", ".env.production", "config/.env", "id_rsa", "keys/id_ed25519", "x.p12",
                    "x.pfx", "release.jks", "app.keystore", ".netrc", ".pgpass", "terraform.tfstate",
                    "terraform.tfstate.backup", "m.pyc", ".DS_Store", "docs/Thumbs.db"):
            self.refused(rel)
        for rel in (".env.example", ".env.sample", ".env.template", ".env.dist", "id_rsa.pub", "certs/ca.pem"):
            self.stage_bytes(rel)
            r = self.commit()
            self.assertEqual(r.returncode, 0, "%s should be allowed: %s" % (rel, r.stdout))

    def test_oversized_files_are_refused_and_the_limit_is_configurable(self):
        out = self.refused("dump.bin", os.urandom(1024) * 6 * 1024)          # ~6 MB
        self.assertIn("MB", out)
        self.write(".commit-lint.json", '{"max_file_mb": 10}')
        self.stage_bytes("dump.bin", os.urandom(1024) * 6 * 1024)
        self.assertEqual(self.commit().returncode, 0)

    def test_size_limit_covers_paths_with_unusual_characters(self):
        self.write(".commit-lint.json", '{"max_file_mb": 1}')
        self.stage_bytes("big\nname.bin", b"x" * (2 * 1024 * 1024))
        r = self.commit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("over the 1 MB limit", r.stdout)

    def test_a_large_checkpoint_warns_but_still_commits(self):
        for i in range(21):
            self.stage_bytes("f%02d.txt" % i)
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("21 files", r.stdout)
        self.assertIn("review warning", r.stdout)
        self.assertIn("split it into a series", r.stdout)

    def test_review_limits_are_configurable_and_zero_disables_the_warning(self):
        self.write(".commit-lint.json", '{"max_files_per_commit": 50, "max_lines_per_commit": 0}')
        for i in range(21):
            self.stage_bytes("f%02d.txt" % i)
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("review warning", r.stdout)

    def test_allow_and_block_paths_in_the_repo_config(self):
        self.write(".commit-lint.json", '{"allow_paths": ["vendor/node_modules/*", "fixtures/*.pyc"],'
                                        ' "block_paths": ["*.secret"]}')
        self.stage_bytes("vendor/node_modules/x.js")
        self.stage_bytes("fixtures/a.pyc")
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)
        out = self.refused("prod.secret")
        self.assertIn("block_paths", out)

    def test_removing_such_files_is_always_allowed(self):
        self.stage_bytes("node_modules/x.js")
        git(self.tmp, "commit", "-q", "-m", "chore: oops")               # it got in somehow
        git(self.tmp, "rm", "-q", "-r", "--cached", "node_modules")
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_hygiene_scales_to_thousands_of_files(self):
        for i in range(2000):
            path = os.path.join(self.tmp, "gen", "d%d" % (i % 20), "f%d.txt" % i)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("x%d\n" % i)
        git(self.tmp, "add", "-A")
        started = time.time()
        r = self.commit()
        self.assertEqual(r.returncode, 0, r.stdout[-300:])
        self.assertLess(time.time() - started, 30)

    # --- the draft path -----------------------------------------------------------------
    def test_draft_path_is_absolute_inside_the_git_dir_and_usable(self):
        out = cp(self.tmp, "draft-path")
        self.assertEqual(out.returncode, 0, out.stderr)
        path = out.stdout.strip()
        self.assertTrue(os.path.isabs(path), path)
        self.assertTrue(path.endswith("CHECKPOINT_MSG"))
        self.assertTrue(os.path.isdir(os.path.dirname(path)))
        self.assertEqual(os.path.realpath(os.path.dirname(path)), os.path.realpath(os.path.join(self.tmp, ".git")))
        sub = os.path.join(self.tmp, "a", "b")
        os.makedirs(sub)
        self.assertEqual(cp(sub, "draft-path").stdout.strip(), path)     # same from a subdirectory
        self.stage_bytes("a.txt")
        with open(path, "w") as fh:
            fh.write(OK_MSG)
        r = cp(sub, "commit", "-F", path)                                # absolute path works from anywhere
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(path))

    def test_draft_path_differs_per_linked_worktree(self):
        self.stage_bytes("a.txt")
        self.assertEqual(self.commit().returncode, 0)
        wt = os.path.join(tempfile.mkdtemp(), "wt")
        try:
            git(self.tmp, "worktree", "add", "-q", wt, "-b", "wt")
            main_path = cp(self.tmp, "draft-path").stdout.strip()
            wt_path = cp(wt, "draft-path").stdout.strip()
            self.assertNotEqual(main_path, wt_path)
            self.assertTrue(os.path.isabs(wt_path))
            self.assertTrue(os.path.isdir(os.path.dirname(wt_path)))
        finally:
            shutil.rmtree(os.path.dirname(wt), ignore_errors=True)


class Detectors(unittest.TestCase):
    """Every ecosystem the docs advertise, one fixture each (version files and gate commands)."""

    def in_dir(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for rel, text in files.items():
            path = os.path.join(d, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        return d

    def test_every_documented_version_source_is_detected(self):
        cases = [
            ({"setup.cfg": "[metadata]\nname = x\nversion = 1.2.3\n"}, "setup.cfg", "python"),
            ({"vcpkg.json": '{"name": "x", "version": "1.2.3"}'}, "vcpkg.json", "vcpkg"),
            ({"vcpkg.json": '{"name": "x", "version-semver": "1.2.3"}'}, "vcpkg.json", "vcpkg"),
            ({"conanfile.py": 'class P:\n    name = "x"\n    version = "1.2.3"\n'}, "conanfile.py", "conan"),
            ({"Doxyfile": "PROJECT_NAME = x\nPROJECT_NUMBER = 1.2.3\n"}, "Doxyfile", "doxygen"),
            ({"Doxyfile": 'PROJECT_NUMBER         = "1.2.3"\n'}, "Doxyfile", "doxygen"),
            ({"meson.build": "project('x', 'c', version : '1.2.3', license : 'MIT')\n"}, "meson.build", "meson"),
            ({"gradle.properties": "group=a.b\nversion=1.2.3\n"}, "gradle.properties", "gradle"),
            ({"Chart.yaml": "apiVersion: v2\nname: x\nversion: 1.2.3\nappVersion: 9.9.9\n"}, "Chart.yaml", "helm"),
            ({"VERSION": "1.2.3\n"}, "VERSION", "file"),
            ({"version.txt": "v1.2.3\n"}, "version.txt", "file"),
            ({"pyproject.toml": "[tool.poetry]\nname = 'x'\nversion = '1.2.3'\n"}, "pyproject.toml", "python"),
            ({"src/pkg/__init__.py": '__version__ = "1.2.3"\n'}, "src/pkg/__init__.py", "python"),
            ({"pkg/_version.py": "__version__ = '1.2.3'\n"}, "pkg/_version.py", "python"),
            ({"Cargo.toml": "[workspace.package]\nversion = '1.2.3'\n"}, "Cargo.toml", "rust"),
            ({"CMakeLists.txt": "project(x\n  VERSION 1.2.3.4\n  LANGUAGES C)\n"}, "CMakeLists.txt", "cmake"),
        ]
        for files, path, kind in cases:
            found = {s.path: s for s in checkpoint_release.find_sources(self.in_dir(files))}
            self.assertIn(path, found, files)
            self.assertEqual(found[path].kind, kind, files)
            self.assertTrue(found[path].version.lstrip("vV").startswith("1.2.3"), "%s -> %s" % (files, found[path].version))

    def test_matching_rules_per_ecosystem(self):
        S = checkpoint_release.Source
        self.assertTrue(checkpoint_release._matches(S("a", "helm", "1.4.0"), "1.4.0"))
        self.assertTrue(checkpoint_release._matches(S("a", "file", "v1.4.0"), "1.4.0"))              # leading v tolerated
        self.assertFalse(checkpoint_release._matches(S("a", "gradle", "1.3.0"), "1.4.0"))
        self.assertTrue(checkpoint_release._matches(S("a", "cmake", "1.4.0.0"), "1.4.0"))            # numeric core only
        self.assertTrue(checkpoint_release._matches(S("a", "python", "1.4.0rc1"), "1.4.0-rc.1"))     # PEP 440 spelling
        self.assertFalse(checkpoint_release._matches(S("a", "python", "1.4.0.dev0"), "1.4.0"))

    def test_malformed_files_never_crash_detection(self):
        files = {"package.json": "{not json", "package-lock.json": "{", "vcpkg.json": "[1,", "CMakePresets.json": "{{",
                 "Cargo.toml": "\x00\x01 garbage", "pyproject.toml": "[[[[", "CMakeLists.txt": "project(",
                 "Chart.yaml": "\t:::", ".github/workflows/ci.yml": "run: |\n"}
        d = self.in_dir(files)
        self.assertEqual(checkpoint_release.find_sources(d), [])
        found, docs = checkpoint_gates.discover_gates(d)                  # must not raise
        self.assertIsInstance(found, list)

    def test_every_documented_gate_detector(self):
        cases = [
            ({"pom.xml": "<project/>"}, "mvn -B verify"),
            ({"gradlew": "#!/bin/sh"}, "./gradlew build"),
            ({"app.csproj": "<Project/>"}, "dotnet test"),
            ({"x.sln": ""}, "dotnet build"),
            ({".pre-commit-config.yaml": "repos: []"}, "pre-commit run --all-files"),
            ({"tox.ini": "[tox]"}, "tox"),
            ({"noxfile.py": "import nox"}, "nox"),
            ({"ruff.toml": "line-length = 100"}, "ruff check ."),
            ({"pyproject.toml": "[tool.black]\nline-length = 100\n"}, "black --check ."),
            ({"mypy.ini": "[mypy]"}, "mypy ."),
            ({"pyrightconfig.json": "{}"}, "pyright"),
            ({"package.json": "{}", "tsconfig.json": "{}"}, "npx tsc --noEmit"),
            ({"package.json": '{"scripts": {"lint": "x", "format:check": "y", "check": "z"}}', "yarn.lock": ""},
             "yarn run lint"),
            ({"package.json": '{"scripts": {"test": "x"}}', "bun.lockb": ""}, "bun test"),
            ({"Cargo.toml": "[package]\nname='x'\nversion='0.1.0'\n"}, "cargo clippy -- -D warnings"),
            ({"go.mod": "module x\n"}, "go vet ./..."),
            ({"justfile": "test:\n  echo hi\nci:\n  echo hi\n"}, "just ci"),
        ]
        for files, expected in cases:
            found, _ = checkpoint_gates.discover_gates(self.in_dir(files))
            self.assertIn(expected, [c for _, c, _ in found], files)


class EdgePaths(Repo):
    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "user.name", "T")
        git(self.tmp, "config", "user.email", "t@example.com")

    def test_uninstall_without_a_hook_and_unexpected_arguments(self):
        r = cp(self.tmp, "install-hook", "--uninstall")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no commit-msg hook", r.stdout)
        r = cp(self.tmp, "gates", "--", "--anything")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unexpected arguments", r.stderr)

    def test_release_check_stages_without_version_files_and_with_stale_locks(self):
        self.write("main.go", "package main\n")
        self.commit_all()
        r = cp(self.tmp, "release-check", "1.0.0", "--stage", "bump")
        self.assertIn("none detected", r.stdout)
        self.assertEqual(r.returncode, 1)                                  # no tracked changes: bump never happened
        self.write("package.json", '{"version": "1.0.0"}')
        self.write("package-lock.json", '{"version": "0.9.0"}')
        self.write("CHANGELOG.md", "## 1.0.0\n")
        self.commit_all("chore: add node files\n")
        git(self.tmp, "tag", "-a", "v1.0.0", "-m", "r")
        r = cp(self.tmp, "release-check", "1.0.0", "--stage", "final")
        self.assertIn("lockfile was not refreshed", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_untracked_files_are_a_warning_not_a_failure(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all()
        for i in range(10):
            self.write("scratch%d.tmp" % i, "x")
        r = cp(self.tmp, "release-check", "1.1.0")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("untracked files", r.stdout)
        self.assertIn("...", r.stdout)

    def test_status_reads_unicode_paths_and_renames(self):
        # git quotes non-ASCII names unless -z is used; a release check must see the real path on every OS.
        self.write("café.txt", "1\n")
        self.write("old name.txt", "1\n")
        self.commit_all()
        self.write("café.txt", "2\n")
        git(self.tmp, "mv", "old name.txt", "new name.txt")
        tracked, untracked = checkpoint_release._status(self.tmp)
        self.assertIn("café.txt", tracked)
        self.assertIn("new name.txt", tracked)
        self.assertNotIn("old name.txt", tracked)
        self.write("scratØ.txt", "x")
        tracked, untracked = checkpoint_release._status(self.tmp)
        self.assertIn("scratØ.txt", untracked)

    def test_hygiene_output_is_capped_for_big_mistakes(self):
        for i in range(20):
            self.write("node_modules/p%d/index.js" % i, "x")
        git(self.tmp, "add", "-f", "node_modules")
        r = cp(self.tmp, "commit", "-m", OK_MSG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("and 5 more", r.stdout)

    def test_an_invalid_repo_config_is_reported_not_crashed(self):
        self.write(".commit-lint.json", "{not json")
        self.write("a.txt", "x")
        git(self.tmp, "add", "a.txt")
        r = cp(self.tmp, "commit", "-m", OK_MSG)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("linter could not run", r.stdout)            # not "message rejected": that is a different problem
        self.assertNotIn("message rejected", r.stdout)
        self.assertNotIn("== hygiene ==", r.stdout)                # and nothing after it ran


class VisibleMessages(Repo):
    """User-visible warnings and failures that must stay accurate."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "user.name", "T")
        git(self.tmp, "config", "user.email", "t@example.com")

    def test_release_check_pre_warns_about_disagreeing_versions_and_existing_entries_and_extra_changes(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.write("package.json", '{"version": "1.1.0"}')
        self.write("CHANGELOG.md", "## 2.0.0\n- already here\n")
        self.commit_all()
        r = cp(self.tmp, "release-check", "2.0.0")
        self.assertIn("current versions differ", r.stdout)
        self.assertIn("already has an entry for 2.0.0", r.stdout)
        self.write("CMakeLists.txt", "project(x VERSION 2.0.0)\n")
        self.write("package.json", '{"version": "2.0.0"}')
        self.write("unrelated.txt", "x")
        git(self.tmp, "add", "-A")
        r = cp(self.tmp, "release-check", "2.0.0", "--stage", "bump")
        self.assertIn("also modified: unrelated.txt", r.stdout)

    def test_release_check_final_reports_a_wrong_version_and_a_bad_commit_message(self):
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        self.commit_all("Release stuff.\n")                       # message that fails the linter
        git(self.tmp, "tag", "-a", "v2.0.0", "-m", "r")
        r = cp(self.tmp, "release-check", "2.0.0", "--stage", "final")
        self.assertEqual(r.returncode, 1)
        self.assertIn("version in CMakeLists.txt: is 1.0.0, expected 2.0.0", r.stdout)
        self.assertIn("commit message lint", r.stdout)
        self.assertIn("CC01", r.stdout)

    def test_doctor_notes_project_hooks_docs_and_an_ancient_scanner(self):
        self.write(".pre-commit-config.yaml", "repos: []")
        self.write("CONTRIBUTING.md", "rules")
        d = tempfile.mkdtemp()
        try:
            stub = os.path.join(d, "gitleaks")
            with open(stub, "w") as fh:
                fh.write("#!%s\n%s" % (sys.executable, STUB))
            os.chmod(stub, 0o755)
            r = cp(self.tmp, "doctor", env={"GITLEAKS_BIN": stub, "STUB_VERSION": "7.6.1"})
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertIn("too old", r.stdout)
        self.assertIn(".pre-commit-config.yaml present", r.stdout)
        self.assertIn("CONTRIBUTING.md", r.stdout)

    def test_plain_uninstall_removes_the_hook_and_its_copy_of_the_linter(self):
        self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
        r = cp(self.tmp, "install-hook", "--uninstall")
        self.assertIn("removed hook", r.stdout)
        hooks = os.path.join(self.tmp, ".git", "hooks")
        self.assertFalse(os.path.exists(os.path.join(hooks, "commit-msg")))
        self.assertFalse(os.path.exists(os.path.join(hooks, "commit_lint.py")))

    def test_linter_input_errors_exit_2_with_a_clear_message(self):
        self.write("a.txt", "x")
        self.commit_all("docs: add a\n")
        lint = os.path.join(SCRIPTS, "commit_lint.py")
        for args in (["--commit", "no-such-revision"], ["--range", "nope..alsonope"]):
            r = run([sys.executable, lint] + args, self.tmp)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("git log failed", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_linter_quiet_mode_prints_only_failures(self):
        self.write("a.txt", "x")
        self.commit_all("docs: add a\n")
        lint = os.path.join(SCRIPTS, "commit_lint.py")
        ok = run([sys.executable, lint, "--commit", "HEAD", "-q"], self.tmp)
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(len(ok.stdout.strip().splitlines()), 1)           # just the summary
        git(self.tmp, "commit", "-q", "--allow-empty", "-m", "Bad message.")
        bad = run([sys.executable, lint, "--commit", "HEAD", "-q"], self.tmp)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("FAIL", bad.stdout)


class Environments(Repo):
    """Awkward but realistic setups: odd paths, subdirectories, worktrees, hooks, signing, encodings."""

    def setUp(self):
        super().setUp()
        git(self.tmp, "config", "user.name", "T")
        git(self.tmp, "config", "user.email", "t@example.com")

    def test_skill_and_repo_paths_with_spaces_and_non_ascii(self):
        skill = os.path.join(tempfile.mkdtemp(), "dir with spaces \u00fcn\u00ef", "git-checkpoints")
        try:
            shutil.copytree(SKILL, skill, ignore=shutil.ignore_patterns("__pycache__"))
            script = os.path.join(skill, "scripts", "checkpoint.py")
            weird = os.path.join(self.tmp, "r\u00e9po with spaces")
            os.makedirs(weird)
            git(weird, "init", "-q", "-b", "main")
            self.write("r\u00e9po with spaces/caf\u00e9 \u65e5\u672c.py", "x = 1\n")
            git(weird, "add", "-A")
            r = run([sys.executable, script, "commit", "-m", MSG], weird)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            rules = run([sys.executable, script, "agent-rules"], weird).stdout
            self.assertIn('python3 "%s/scripts/checkpoint.py"' % skill.replace(os.sep, "/"), rules)
        finally:
            shutil.rmtree(os.path.dirname(os.path.dirname(skill)), ignore_errors=True)

    def test_everything_works_from_a_subdirectory(self):
        self.write("a/b/f.py", "x = 1\n")
        self.write("CMakeLists.txt", "project(x VERSION 1.0.0)\n")
        git(self.tmp, "add", "-A")
        sub = os.path.join(self.tmp, "a", "b")
        r = cp(sub, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(self.tmp, "show", "--name-only", "--format=", "HEAD").stdout.split(),
                         ["CMakeLists.txt", "a/b/f.py"])
        for cmd in (["gates"], ["doctor"], ["secrets"], ["release-check", "1.1.0", "--tag-only"]):
            r = cp(sub, *cmd)
            self.assertEqual(r.returncode, 0, "%s: %s%s" % (cmd, r.stdout, r.stderr))

    def test_linked_worktree(self):
        self.write("a.txt", "1")
        self.commit_all()
        wt = os.path.join(tempfile.mkdtemp(), "wt")
        try:
            self.assertEqual(git(self.tmp, "worktree", "add", "-q", wt, "-b", "wt").returncode, 0)
            with open(os.path.join(wt, "w.py"), "w") as fh:
                fh.write("w = 1\n")
            git(wt, "add", "w.py")
            draft = git(wt, "rev-parse", "--git-path", "CHECKPOINT_MSG").stdout.strip()
            full = draft if os.path.isabs(draft) else os.path.join(wt, draft)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write("chore(wt): add the worktree file\n\nWhy: test.\n")
            r = cp(wt, "commit", "-F", draft)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(full))
            self.assertEqual(cp(wt, "install-hook").returncode, 0)
        finally:
            shutil.rmtree(os.path.dirname(wt), ignore_errors=True)

    def test_custom_hooks_path(self):
        hooks = os.path.join(tempfile.mkdtemp(), "my hooks")
        try:
            git(self.tmp, "config", "core.hooksPath", hooks)
            self.assertEqual(cp(self.tmp, "install-hook").returncode, 0)
            self.assertTrue(os.path.isfile(os.path.join(hooks, "commit-msg")))
            self.write("a.txt", "1")
            git(self.tmp, "add", "a.txt")
            r = git(self.tmp, "commit", "-q", "-m", "Added a thing.")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("CC01", r.stdout + r.stderr)
        finally:
            shutil.rmtree(os.path.dirname(hooks), ignore_errors=True)

    def test_unborn_branch_and_detached_head(self):
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", MSG).returncode, 0)          # very first commit
        git(self.tmp, "checkout", "-q", "--detach")
        self.write("b.py", "b = 1\n")
        git(self.tmp, "add", "b.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", MSG.replace("first", "second")).returncode, 0)
        r = cp(self.tmp, "release-check", "1.0.0", "--tag-only")
        self.assertEqual(r.returncode, 1)
        self.assertIn("detached", r.stdout)

    def test_failing_signing_fails_cleanly_and_doctor_warned(self):
        git(self.tmp, "config", "commit.gpgsign", "true")
        git(self.tmp, "config", "gpg.program", "/nonexistent/gpg")
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        self.assertIn("signing", cp(self.tmp, "doctor").stdout)
        r = cp(self.tmp, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotEqual(git(self.tmp, "rev-list", "--count", "HEAD").returncode, 0)   # nothing committed

    def test_message_files_from_every_kind_of_editor(self):
        def commit(data, name):
            self.write(name, name)
            git(self.tmp, "add", name)
            path = os.path.join(self.tmp, "draft.txt")
            with open(path, "wb") as fh:
                fh.write(data)
            return cp(self.tmp, "commit", "-F", path)
        self.assertEqual(commit(b"docs: add one\r\n\r\nWhy: crlf.\r\n", "one.txt").returncode, 0)
        for data in (b"", b"# only a comment\n", b"\n\n"):
            r = commit(data, "x%d.txt" % len(data))
            self.assertEqual(r.returncode, 1, data)
            self.assertNotIn("Traceback", r.stderr)
        big = ("feat(big): add a huge body\n\nWhy: stress.\n" + ("word " * 10 + "\n") * 20000).encode()
        r = commit(big, "big.txt")                                                   # ~1 MB: must not hang or crash
        self.assertIn(r.returncode, (0, 1))
        self.assertNotIn("Traceback", r.stderr)

    def test_states_other_than_plain_additions(self):
        self.write("a.py", "a = 1\n")
        self.commit_all()
        git(self.tmp, "rm", "-q", "a.py")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: remove the module").returncode, 0)
        with open(os.path.join(self.tmp, "bin.dat"), "wb") as fh:
            fh.write(bytes(range(256)) * 400)
        git(self.tmp, "add", "bin.dat")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: add a binary blob").returncode, 0)
        git(self.tmp, "mv", "bin.dat", "blob.dat")
        self.assertEqual(cp(self.tmp, "commit", "-m", "chore: rename the blob").returncode, 0)
        r = cp(self.tmp, "commit", "-m", "docs: record nothing at all")               # nothing staged
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)

    def test_project_pre_commit_hook_rejection_is_reported(self):
        hook = os.path.join(self.tmp, ".git", "hooks", "pre-commit")
        with open(hook, "w") as fh:
            fh.write("#!/bin/sh\necho 'lint failed' >&2\nexit 1\n")
        os.chmod(hook, 0o755)
        self.write("a.py", "a = 1\n")
        git(self.tmp, "add", "a.py")
        r = cp(self.tmp, "commit", "-m", MSG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("hook", r.stdout)
        self.assertNotEqual(git(self.tmp, "rev-list", "--count", "HEAD").returncode, 0)

    def test_hostile_locale_and_ascii_console(self):
        self.write("\u00fcber.py", "x = 1\n")
        git(self.tmp, "add", "-A")
        subject = "feat(app): add \u00fcber module \u2014 with a dash"
        r = cp(self.tmp, "commit", "-m", subject + "\n\nWhy: unicode.\nTested.\n",
               env={"LC_ALL": "C", "LANG": "C", "PYTHONIOENCODING": "ascii"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(git(self.tmp, "log", "-1", "--format=%s").stdout.strip(), subject)

    @unittest.skipUnless(os.name == "posix", "pipe semantics")
    def test_a_reader_that_closes_the_pipe_early_gets_no_traceback(self):
        self.write("a.py", "a = 1\n")
        self.commit_all()
        for script, args in ((CP, ["gates"]), (CP, ["doctor"]),
                            (os.path.join(SCRIPTS, "commit_lint.py"), ["--list-rules"])):
            proc = subprocess.Popen([sys.executable, script] + args, cwd=self.tmp, env=dict(ENV),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            proc.stdout.readline()
            proc.stdout.close()                                  # like `| head -1`
            err = proc.stderr.read()
            proc.wait()
            self.assertNotIn("Traceback", err, "%s %s" % (os.path.basename(script), args))
            self.assertNotIn("BrokenPipe", err)

    def test_empty_repositories_do_not_crash(self):
        self.assertEqual(cp(self.tmp, "gates", "--json").returncode, 0)
        r = cp(self.tmp, "release-check", "1.0.0")
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
