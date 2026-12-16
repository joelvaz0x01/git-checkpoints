#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""`checkpoint.py gates`: discover candidate build/test/lint commands (read-only)."""
from __future__ import annotations

import argparse
import json
import os
import re
from typing import Dict, List, Optional, Sequence, Tuple

from checkpoint_common import read_text, toplevel
from checkpoint_secrets import find_gitleaks, gitleaks_style, gitleaks_version


# ---------------------------------------------------------------------------
# gates: discover candidate commands (read-only)
# ---------------------------------------------------------------------------

KIND_ORDER = ["build", "test", "lint", "format", "types", "check", "secrets", "setup"]
_TARGET_KINDS = {
    "build": "build", "all": "build", "compile": "build", "test": "test", "tests": "test",
    "check": "check", "verify": "check", "ci": "ci", "lint": "lint", "vet": "lint", "tidy": "lint",
    "fmt": "format", "format": "format", "typecheck": "types", "types": "types",
}
_NODE_SCRIPTS = (("build", "build"), ("test", "test"), ("lint", "lint"), ("format:check", "format"),
                 ("format", "format"), ("fmt", "format"), ("typecheck", "types"), ("type-check", "types"),
                 ("check", "check"), ("verify", "check"), ("ci", "ci"))
_CI_FILES = (".github/workflows", ".gitlab-ci.yml", ".circleci/config.yml", ".travis.yml",
             "azure-pipelines.yml", "Jenkinsfile")
DOC_FILES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "DEVELOPMENT.md", "README.md", "docs/DEVELOPMENT.md")


def _exists(root: str, *parts: str) -> bool:
    return os.path.exists(os.path.join(root, *parts))


def _unquote(text: str) -> str:
    """Strip one matching pair of surrounding quotes, leaving quotes inside the command alone."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _ci_raw_commands(text: str, keys: Sequence[str] = ("run", "script", "command")) -> List[str]:
    """Pull shell lines out of `run:` / `script:` / `command:` keys (line-based heuristic, not a YAML parser)."""
    lines = text.splitlines()
    cmds: List[str] = []
    key_re = re.compile(r"^(\s*)(- +)?(run|command|script):\s*(.*?)\s*$")
    i = 0
    while i < len(lines):
        m = key_re.match(lines[i])
        i += 1
        if not m:
            continue
        key_col = len(m.group(1)) + (len(m.group(2)) if m.group(2) else 0)
        key, rest = m.group(3), m.group(4)
        if key not in keys:  # e.g. `script:` in a GitHub workflow is JavaScript for actions/github-script
            continue
        if rest and rest[0] not in "|>":
            if not rest.startswith("#"):
                cmds.append(_unquote(rest))
            continue
        if rest:  # block scalar: every line indented deeper than the key belongs to it
            while i < len(lines):
                ln = lines[i]
                if not ln.strip():
                    i += 1
                    continue
                if len(ln) - len(ln.lstrip()) <= key_col:
                    break
                cmds.append(ln.strip())
                i += 1
        elif key in ("script", "command"):  # list form (GitLab, Travis, Azure, CircleCI)
            while i < len(lines):
                ln = lines[i]
                body = ln.strip()
                if not body:
                    i += 1
                    continue
                if body.startswith("- ") and len(ln) - len(ln.lstrip()) >= key_col:
                    cmds.append(_unquote(body[2:]))
                    i += 1
                    continue
                break
        # `run:` with nothing after it opens a mapping (e.g. `defaults: run: shell: bash`): not a command
    joined: List[str] = []
    for c in cmds:
        if c.startswith("#"):
            continue
        if joined and (joined[-1].endswith(("\\", "|", "&&", "||")) or c.startswith(("|", "&&", "||"))):
            joined[-1] = joined[-1].rstrip("\\").rstrip() + " " + c
        else:
            joined.append(c)
    return joined


_DEPLOY_RE = re.compile(
    r"\b(git push|gh release|npm publish|yarn publish|pnpm publish|twine upload|uv publish|poetry publish|"
    r"cargo publish|docker push|docker login|kubectl|terraform|helm (?:install|upgrade)|aws |gcloud|az |"
    r"vercel|netlify|firebase deploy|mkdocs (?:gh-)?deploy|semantic-release|mvn deploy|gradle(?:w)? publish|"
    r"rsync|scp |ssh |sftp )")
_SYSTEM_SETUP_RE = re.compile(r"^(?:sudo\s+)?(?:apt(?:-get)?|brew|choco|yum|dnf|apk|pacman|zypper|snap)\b")
_DOWNLOAD_RE = re.compile(r"^(?:sudo\s+)?(?:curl|wget)\b")
_TOOL_VERSION_RE = re.compile(r"^\S+\s+(?:--version|-V|version)$")
_LANG_SETUP_RE = re.compile(
    r"\b(npm (?:ci|install|i)|pnpm (?:install|i)|yarn(?: install)?$|pip3? install|python3? -m pip install|"
    r"uv (?:sync|pip install)|poetry install|bundle install|composer install|go mod download|cargo fetch)\b")
# first match wins; the order matters (types before lint, format before build, ...)
_END = r"(?![\w-])"  # whole tokens only (also not preceded by . or -): `cmake-format` is not `cmake`; `clang-format-21` is `clang-format`
_CI_CLASSES = (
    ("types", re.compile(r"(?<![\w.-])(mypy|pyright|tsc\b.*--noEmit|npm run type-?check|pnpm (?:run )?type-?check)" + _END)),
    ("format", re.compile(r"(?<![\w.-])(prettier|black|isort|gofmt|cargo fmt|ruff format|clang-format(?:-\d+)?|cmake-format|"
                          r"rustfmt|npm run format|pnpm (?:run )?format|yarn format|stylua|shfmt)" + _END)),
    ("lint", re.compile(r"(?<![\w.-])(eslint|flake8|pylint|ruff check|ruff(?! format)|cargo clippy|golangci-lint|go vet|"
                        r"clang-tidy(?:-\d+)?|shellcheck|hadolint|rubocop|markdownlint|yamllint|actionlint|gitleaks|"
                        r"npm run lint|pnpm (?:run )?lint|yarn lint|pre-commit)" + _END)),
    ("test", re.compile(r"(?<![\w.-])(ctest|pytest|tox|nox|python3? -m unittest|cargo (?:test|nextest|miri test)|go test|dotnet test|"
                        r"npm (?:run )?test|npm t|pnpm (?:run )?test|yarn test|jest|vitest|mocha|rspec|rake test|"
                        r"phpunit|bazel test|swift test|mvn\b.*\btest|gradlew?\b.*\btest|bun test|deno test)" + _END)),
    ("build", re.compile(r"(?<![\w.-])(cmake(?! +-[EP]\b)|ninja|meson|make|cargo (?:build|check|doc|clean)|go build|mvn|"
                         r"gradlew?|dotnet build|npm run build|pnpm (?:run )?build|yarn build|bazel build|"
                         r"swift build|zig build|uv build|python3? -m build|msbuild|just|tsc|next build|vite build)" + _END)),
)
_TARGETED_RE = re.compile(r"\b(make|just|rake|ninja)\s+(?:-\S+\s+)*([A-Za-z][\w:.-]*)")


def classify_ci(cmd: str) -> str:
    """Return a gate kind, or 'setup', 'deploy' or 'other' (never listed as a gate)."""
    c = cmd.strip()
    if _DEPLOY_RE.search(c):
        return "deploy"
    if _SYSTEM_SETUP_RE.match(c) or c.startswith(("echo ", "cd ", "mkdir ", "export ", "set ", "cat ", "ls ", "rm ")):
        return "other"
    if _DOWNLOAD_RE.match(c) or _TOOL_VERSION_RE.match(c):
        return "other"
    if _LANG_SETUP_RE.search(c):
        return "setup"
    m = _TARGETED_RE.search(c)
    if m:  # `make <target>`: the target name says what it does
        t = m.group(2).lower()
        for needle, kind in (("test", "test"), ("lint", "lint"), ("fmt", "format"), ("format", "format"),
                             ("type", "types"), ("check", "check"), ("verify", "check")):
            if needle in t:
                return kind
        return "build"
    for kind, rx in _CI_CLASSES:
        if rx.search(c):
            return kind
    return "other"


def discover_gates(root: str, omitted: Optional[Dict[str, int]] = None) -> Tuple[List[Tuple[str, str, str]], List[str]]:
    """Return ([(kind, command, source)], [convention docs present]); counts of skipped CI steps go in `omitted`."""
    found: List[Tuple[str, str, str]] = []
    omitted = omitted if omitted is not None else {}

    def add(kind: str, cmd: str, src: str) -> None:
        if not any(c == cmd for _, c, _ in found):
            found.append((kind, cmd, src))

    # --- CI (most authoritative; only commands that verify the project are kept) --------
    per_kind: Dict[str, int] = {}
    for entry in _CI_FILES:
        full = os.path.join(root, entry)
        files = []
        if os.path.isdir(full):
            main_like = re.compile(r"(ci|test|tests|build|lint|check|main|verify|pr|push)\b", re.I)
            names = sorted(os.listdir(full), key=lambda n: (0 if main_like.match(n) else 1, n))
            files = [os.path.join(full, f) for f in names if f.endswith((".yml", ".yaml"))]
        elif os.path.isfile(full):
            files = [full]
        for f in files:
            label = "CI: " + os.path.relpath(f, root).replace(os.sep, "/")
            keys = ("run",) if entry == ".github/workflows" else ("run", "script", "command")
            for c in _ci_raw_commands(read_text(f) or "", keys):
                kind = classify_ci(c)
                if kind in ("deploy", "other"):
                    omitted["ci_" + kind] = omitted.get("ci_" + kind, 0) + 1
                    continue
                if per_kind.get(kind, 0) >= 8:
                    omitted["ci_capped"] = omitted.get("ci_capped", 0) + 1
                    continue
                if not any(x == c for _, x, _ in found):
                    per_kind[kind] = per_kind.get(kind, 0) + 1
                add(kind, c if len(c) <= 160 else c[:157] + "...", label)

    # --- Node ----------------------------------------------------------------
    pkg = os.path.join(root, "package.json")
    if os.path.isfile(pkg):
        try:
            data = json.loads(read_text(pkg) or "{}")
        except ValueError:
            data = {}
        scripts = data.get("scripts", {}) if isinstance(data, dict) else {}
        if not isinstance(scripts, dict):
            scripts = {}
        pm = "npm"
        for lock, name in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun")):
            if _exists(root, lock):
                pm = name
                break
        for key, kind in _NODE_SCRIPTS:
            if key in scripts:
                add(kind, "%s test" % pm if key == "test" else "%s run %s" % (pm, key), "package.json")
        if _exists(root, "tsconfig.json") and not any(k in scripts for k in ("typecheck", "type-check")):
            add("types", "npx tsc --noEmit", "tsconfig.json")

    # --- Make / just ---------------------------------------------------------
    for name, tool in (("Makefile", "make"), ("GNUmakefile", "make"), ("makefile", "make"), ("justfile", "just")):
        text = read_text(os.path.join(root, name))
        if text is None:
            continue
        for m in re.finditer(r"(?m)^([A-Za-z][A-Za-z0-9_-]*)[^:=\n#]*:(?![=:])", text):
            if m.group(1) in _TARGET_KINDS:
                add(_TARGET_KINDS[m.group(1)], "%s %s" % (tool, m.group(1)), name)

    # --- CMake ---------------------------------------------------------------
    presets_seen = False
    for pf in ("CMakePresets.json", "CMakeUserPresets.json"):
        text = read_text(os.path.join(root, pf))
        if text is None:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        presets_seen = True
        for key, kind, label in (("configurePresets", "build", "cmake --preset %s"),
                                 ("buildPresets", "build", "cmake --build --preset %s"),
                                 ("testPresets", "test", "ctest --preset %s")):
            presets = data.get(key)
            if not isinstance(presets, list):
                continue
            for p in presets:
                if not isinstance(p, dict) or p.get("hidden"):
                    continue
                name = p.get("name")
                if isinstance(name, str) and name.strip():
                    add(kind, label % name, pf)
    cm = read_text(os.path.join(root, "CMakeLists.txt"))
    if cm is not None:
        if not presets_seen:
            add("build", "cmake -S . -B build", "CMakeLists.txt")
            add("build", "cmake --build build", "CMakeLists.txt")
        if re.search(r"\b(enable_testing|add_test|include\(CTest\))", cm, re.I):
            if not presets_seen:
                add("test", "ctest --test-dir build --output-on-failure", "CMakeLists.txt")
        if _exists(root, ".clang-format"):
            add("format", "clang-format --dry-run -Werror <tracked C/C++ files>", ".clang-format")
        if _exists(root, ".clang-tidy"):
            add("lint", "clang-tidy -p <build-dir> <tracked C/C++ files>", ".clang-tidy")

    # --- Python --------------------------------------------------------------
    pyproject = read_text(os.path.join(root, "pyproject.toml")) or ""
    if pyproject or any(_exists(root, f) for f in ("setup.cfg", "tox.ini", "pytest.ini", "noxfile.py", "setup.py",
                                                    "ruff.toml", ".ruff.toml", "mypy.ini", "pyrightconfig.json")):
        if "[tool.pytest" in pyproject or _exists(root, "pytest.ini") or _exists(root, "tests"):
            add("test", "pytest", "pyproject.toml/tests" if pyproject else "tests")
        if "[tool.ruff" in pyproject or _exists(root, "ruff.toml") or _exists(root, ".ruff.toml"):
            add("lint", "ruff check .", "ruff config")
            add("format", "ruff format --check .", "ruff config")
        if "[tool.black" in pyproject:
            add("format", "black --check .", "pyproject.toml")
        if "[tool.mypy" in pyproject or _exists(root, "mypy.ini"):
            add("types", "mypy .", "mypy config")
        if "[tool.pyright" in pyproject or _exists(root, "pyrightconfig.json"):
            add("types", "pyright", "pyright config")
        if _exists(root, "tox.ini"):
            add("check", "tox", "tox.ini")
        if _exists(root, "noxfile.py"):
            add("check", "nox", "noxfile.py")

    # --- Rust / Go / JVM / .NET ---------------------------------------------
    if _exists(root, "Cargo.toml"):
        for kind, cmd in (("build", "cargo build"), ("test", "cargo test"), ("format", "cargo fmt --check"),
                          ("lint", "cargo clippy -- -D warnings")):
            add(kind, cmd, "Cargo.toml")
    if _exists(root, "go.mod"):
        for kind, cmd in (("build", "go build ./..."), ("test", "go test -race ./..."), ("lint", "go vet ./..."),
                          ("format", "gofmt -l .")):
            add(kind, cmd, "go.mod")
    if _exists(root, "pom.xml"):
        add("check", "mvn -B verify", "pom.xml")
    if _exists(root, "gradlew"):
        add("check", "./gradlew build", "gradlew")
    try:
        names = os.listdir(root)
    except OSError:
        names = []
    if any(n.endswith((".sln", ".csproj")) for n in names):
        add("build", "dotnet build", "*.sln/*.csproj")
        add("test", "dotnet test", "*.sln/*.csproj")
    if _exists(root, ".pre-commit-config.yaml"):
        add("check", "pre-commit run --all-files", ".pre-commit-config.yaml")

    gl = find_gitleaks()
    if gl and gitleaks_style(gitleaks_version(gl)) is not None:
        add("secrets", "checkpoint.py secrets   (gitleaks: staged changes; --since-last-tag for releases)",
            "gitleaks installed" + (", .gitleaks.toml" if _exists(root, ".gitleaks.toml") else ""))

    docs = [d for d in DOC_FILES if os.path.isfile(os.path.join(root, d))]
    return found, docs


def add_parser(sub) -> None:
    gt = sub.add_parser("gates", help="list candidate build/test/lint commands (read-only)")
    gt.add_argument("--json", action="store_true")


def cmd_gates(a: argparse.Namespace) -> int:
    root = toplevel()
    omitted: Dict[str, int] = {}
    found, docs = discover_gates(root, omitted)
    # within a kind, what CI runs comes first: it is what actually gates merges
    found.sort(key=lambda t: (KIND_ORDER.index(t[0]) if t[0] in KIND_ORDER else 99, not t[2].startswith("CI:")))
    if a.json:
        print(json.dumps({"root": root, "candidates": [
            {"kind": k, "command": c, "source": s} for k, c, s in found], "docs": docs,
            "omitted_ci_steps": omitted}, indent=2))
        return 0
    print("Gate candidates for %s (discovered, NOT executed)" % root)
    if not found:
        print("  none found - read the project docs below, or ask the user how this project is verified")
    for kind in KIND_ORDER:
        rows = [(c, s) for k, c, s in found if k == kind]
        if not rows:
            continue
        note = "  (run first if dependencies are missing)" if kind == "setup" else ""
        print("\n%s:%s" % (kind, note))
        for c, s in rows:
            print("  %-62s [%s]" % (c, s))
    if omitted:
        parts = []
        if omitted.get("ci_other"):
            parts.append("%d setup/plumbing step(s)" % omitted["ci_other"])
        if omitted.get("ci_capped"):
            parts.append("%d more verification step(s) over the per-kind limit" % omitted["ci_capped"])
        if parts:
            print("\nCI steps not listed: %s - read the workflow files if you need them." % ", ".join(parts))
        if omitted.get("ci_deploy"):
            print("CI also has %d publish/deploy-type step(s) (push, release, upload, ...): never run those "
                  "as gates." % omitted["ci_deploy"])
    if docs:
        print("\nread for the project's own rules: %s" % ", ".join(docs))
    print("\nThese are candidates. Entries marked CI are what the project's pipeline runs and come first within "
          "each kind; use only commands that match how the project is actually verified.")
    return 0
