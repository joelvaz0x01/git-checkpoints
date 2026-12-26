#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""`checkpoint.py gates`: candidate build/test/lint commands from manifests, CI and docs."""
import json
import os
import shutil
import sys
import tempfile

from support import STUB, Repo, cp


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

    def test_malformed_manifests_do_not_crash(self):
        self.write("package.json", "[]")
        r = cp(self.tmp, "gates")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.write("package.json", '{"scripts": ["not", "a", "mapping"]}')
        self.assertEqual(cp(self.tmp, "gates").returncode, 0)
        self.write("CMakePresets.json", json.dumps({"configurePresets": [
            1, {"hidden": True}, {"name": ""}, {"name": "dev"}]}))
        cmds = self.commands()
        self.assertIn("cmake --preset dev", cmds)
        self.assertNotIn("cmake --preset ", cmds)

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

    def test_tool_installs_and_version_checks_are_not_gates(self):
        self.write(".github/workflows/ci.yml",
                   "jobs:\n  t:\n    steps:\n"
                   "      - run: curl -fsSL https://example.com/tool.tar.gz | tar -xz -C /tmp tool\n"
                   "      - run: /tmp/tool version\n"
                   "      - run: gitleaks git --staged .\n"
                   "      - run: python -m unittest discover -s tests -p \"test_*.py\"\n")
        cmds = self.commands()
        self.assertNotIn("curl -fsSL https://example.com/tool.tar.gz | tar -xz -C /tmp tool", cmds)
        self.assertNotIn("/tmp/tool version", cmds)
        self.assertEqual(cmds["gitleaks git --staged ."], "lint")
        self.assertEqual(cmds['python -m unittest discover -s tests -p "test_*.py"'], "test")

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
                   "    - shell: bash\n      run: git config set --global core.autocrlf input\n"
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

    def test_secrets_candidate_requires_a_supported_scanner(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        stub = os.path.join(d, "gitleaks")
        with open(stub, "w") as fh:
            fh.write("#!%s\n%s" % (sys.executable, STUB))
        os.chmod(stub, 0o755)
        for version, offered in (("8.10.0", True), ("9.0.0", True), ("7.6.1", False)):
            r = cp(self.tmp, "gates", "--json", env={"GITLEAKS_BIN": stub, "STUB_VERSION": version})
            self.assertEqual(r.returncode, 0, r.stderr)
            kinds = {c["kind"] for c in json.loads(r.stdout)["candidates"]}
            self.assertEqual("secrets" in kinds, offered, version)

    def test_outside_repo_exits_2(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cp(d, "gates").returncode, 2)
