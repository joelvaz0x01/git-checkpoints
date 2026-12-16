#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Every ecosystem the docs advertise: version sources and gate commands."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "git-checkpoints", "scripts"))
sys.dont_write_bytecode = True

import checkpoint_gates  # noqa: E402
import checkpoint_release  # noqa: E402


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
