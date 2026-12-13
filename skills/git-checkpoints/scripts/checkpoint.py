#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""checkpoint.py - cross-platform helpers for the git-checkpoints skill.

Python 3.8+, standard library only, no shell needed (works the same on Linux,
macOS and Windows). Subcommands:

  commit         lint a commit message, then `git commit -F` it, with guard rails
  gates          list candidate build/test/lint commands found in the repository
                 (read-only: nothing is executed)
  release-check  verify a release: preconditions (--stage pre), the version bump
                 before committing (--stage bump) and the final commit + tag
                 (--stage final). Read-only.
  secrets        scan for secrets with gitleaks - only if gitleaks is installed;
                 scoped to the smallest target (staged changes by default),
                 cached, output redacted
  draft-path     print the ABSOLUTE path of the commit-message draft (safe for any file-writing tool)
  doctor         one-call environment check (git identity, signing, hooks, gitleaks)
  install-hook   install/remove the commit-msg hook that runs the linter
  agent-rules    write the skill's rules into AGENTS.md, CLAUDE.md, GEMINI.md, ...

Exit codes: 0 ok, 1 check failed / commit refused, 2 usage or environment error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import commit_lint  # noqa: E402

__version__ = "1.0.0"


class CheckpointError(Exception):
    """Environment or usage problem; exit status 2."""


# ---------------------------------------------------------------------------
# git helpers
# ---------------------------------------------------------------------------


def git(args: Sequence[str], cwd: Optional[str] = None, input_bytes: Optional[bytes] = None):
    try:
        p = subprocess.run(["git"] + list(args), cwd=cwd, input=input_bytes,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise CheckpointError("cannot run git: %s" % e)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def toplevel(cwd: Optional[str] = None) -> str:
    rc, out, _ = git(["rev-parse", "--show-toplevel"], cwd)
    if rc != 0:
        raise CheckpointError("not inside a git repository")
    return os.path.normpath(out.strip())


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return None


# ---------------------------------------------------------------------------
# commit
# ---------------------------------------------------------------------------

_STAGE_MSG = ("stage explicitly first - whole files with `git add`, selected hunks with `git apply --cached` "
              "or `git add -p` - because the lint and secrets checks cover exactly the staged changes")
# `commit` accepts only git options that cannot change what is committed or bypass the checks. This is an
# allowlist on purpose: git accepts unambiguous abbreviations (`--no-verif`), so a denylist is bypassable.
_ALLOWED_FLAGS = frozenset((
    "--amend", "--allow-empty", "--reset-author", "--no-edit",
    "--quiet", "-q", "--verbose", "-v", "--no-status", "--status", "--no-post-rewrite",
    "--gpg-sign", "-S",
))
_ALLOWED_VALUE_PREFIXES = ("--author=", "--date=", "--gpg-sign=", "--cleanup=")
_BLOCKED_ARGS = {
    "--no-verify": "never skip hooks",
    "-n": "never skip hooks",
    "--no-gpg-sign": "never skip signing",
    "-s": "agents must not add Signed-off-by",
    "--signoff": "agents must not add Signed-off-by",
    "-m": "give the message with -F/-m of checkpoint.py, not to git",
    "--message": "give the message with -F/-m of checkpoint.py, not to git",
    "-F": "give the message with -F/-m of checkpoint.py, not to git",
    "--file": "give the message with -F/-m of checkpoint.py, not to git",
    "-a": _STAGE_MSG, "--all": _STAGE_MSG, "-i": _STAGE_MSG, "--include": _STAGE_MSG,
    "-o": _STAGE_MSG, "--only": _STAGE_MSG,
    "-p": "interactive hunk selection inside `commit` would commit hunks that were not scanned; "
          "stage them first (git add -p or git apply --cached)",
    "--patch": "interactive hunk selection inside `commit` would commit hunks that were not scanned; "
               "stage them first (git add -p or git apply --cached)",
    "--interactive": "interactive staging inside `commit` would commit hunks that were not scanned",
    "--dry-run": "it would verify the previous commit without creating a new one; use `git status` to preview",
    "-e": "it would open an editor and block a non-interactive agent",
    "--edit": "it would open an editor and block a non-interactive agent",
    "-C": "it conflicts with the linted message given by -F",
    "--reuse-message": "it conflicts with the linted message given by -F",
    "-c": "it conflicts with the linted message given by -F",
    "--reedit-message": "it conflicts with the linted message given by -F",
    "--fixup": "the message is controlled by the linted draft; make a normal checkpoint instead",
    "--squash": "the message is controlled by the linted draft; make a normal checkpoint instead",
    "--template": "the message is controlled by the linted draft",
    "--trailer": "trailers are controlled by the linted message",
}
_BLOCKED_PREFIXES = (
    ("--message", "give the message with -F/-m of checkpoint.py, not to git"),
    ("--file", "give the message with -F/-m of checkpoint.py, not to git"),
    ("--trailer", "trailers are controlled by the linted message"),
    ("--pathspec-from-file", "a pathspec file would commit files that were not scanned; stage first"),
    ("--pathspec-file-nul", "a pathspec file would commit files that were not scanned; stage first"),
    ("--reuse-message", "it conflicts with the linted message given by -F"),
    ("--reedit-message", "it conflicts with the linted message given by -F"),
    ("--fixup", "the message is controlled by the linted draft; make a normal checkpoint instead"),
    ("--squash", "the message is controlled by the linted draft; make a normal checkpoint instead"),
    ("--template", "the message is controlled by the linted draft"),
)


def _check_passthrough(extra: Sequence[str]) -> None:
    for arg in extra:
        if arg in _ALLOWED_FLAGS or arg.startswith(_ALLOWED_VALUE_PREFIXES) or re.fullmatch(r"-S\S+", arg):
            continue
        why = _BLOCKED_ARGS.get(arg)
        if why is None:
            for prefix, reason in _BLOCKED_PREFIXES:
                if arg == prefix or arg.startswith(prefix + "="):
                    why = reason
                    break
        if why is None and not arg.startswith("-"):
            why = ("paths and loose values would bypass the staged-changes checks; stage with git add / "
                   "git apply --cached (write --author=<value>, not --author <value>)")
        if why is None:
            why = ("unsupported git commit option; only --amend, --allow-empty, --reset-author, --no-edit, "
                   "--author=, --date=, --cleanup=, -S/--gpg-sign, -q/-v and --[no-]status are allowed")
        raise CheckpointError("refusing git option '%s' (%s)" % (arg, why))


# ---------------------------------------------------------------------------
# hygiene guard: things that must never be checkpointed, whatever the content
# ---------------------------------------------------------------------------

HYGIENE_DIRS = {
    "node_modules": "dependency directory", "__pycache__": "Python bytecode cache", ".venv": "virtualenv",
    "venv": "virtualenv", ".tox": "tox environment", ".mypy_cache": "tool cache", ".pytest_cache": "tool cache",
    ".gradle": "build cache", ".terraform": "Terraform provider cache",
}
HYGIENE_NAMES = (
    (".env", "environment file that usually holds credentials"),
    (".env.*", "environment file that usually holds credentials"),
    ("id_rsa", "private SSH key"), ("id_dsa", "private SSH key"), ("id_ecdsa", "private SSH key"),
    ("id_ed25519", "private SSH key"),
    ("*.p12", "keystore"), ("*.pfx", "keystore"), ("*.jks", "keystore"), ("*.keystore", "keystore"),
    (".netrc", "credentials file"), (".pgpass", "credentials file"),
    ("terraform.tfstate", "Terraform state (contains secrets)"), ("terraform.tfstate.*", "Terraform state (contains secrets)"),
    ("*.pyc", "Python bytecode"), ("*.pyo", "Python bytecode"), (".DS_Store", "OS metadata"), ("Thumbs.db", "OS metadata"),
)
HYGIENE_ALLOW_NAMES = (".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults")
DEFAULT_MAX_FILE_MB = 5


def _staged_sizes(root: str, paths: Sequence[str]) -> Dict[str, int]:
    """Sizes of the staged blobs, from one `git cat-file --batch-check` process.

    Blob ids, not paths, are fed to cat-file: a path may contain a newline or a tab, and this must still
    enforce the size limit for it.
    """
    if not paths:
        return {}
    wanted = set(paths)
    rc, out, _ = git(["ls-files", "-s", "-z"], root)
    if rc != 0:
        return {}
    blobs: Dict[str, str] = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, sep, path = rec.partition("\t")
        parts = meta.split()
        if sep and path in wanted and len(parts) >= 2:
            blobs[path] = parts[1]
    order = [p for p in paths if p in blobs]
    if not order:
        return {}
    try:
        p = subprocess.run(["git", "cat-file", "--batch-check=%(objectsize)"], cwd=root,
                           input=("\n".join(blobs[x] for x in order) + "\n").encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        return {}
    sizes: Dict[str, int] = {}
    for path, line in zip(order, p.stdout.decode("utf-8", "replace").splitlines()):
        if line.strip().isdigit():
            sizes[path] = int(line)
    return sizes


def hygiene_problems(root: str, conf: Optional[dict] = None) -> List[Tuple[str, str]]:
    """Staged files that should not be committed: [(path, reason)]. Deletions are always fine."""
    import fnmatch
    conf = conf or {}
    allow = list(conf.get("allow_paths", []))
    block = list(conf.get("block_paths", []))
    limit = int(conf.get("max_file_mb", DEFAULT_MAX_FILE_MB)) * 1024 * 1024
    rc, out, _ = git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], root)
    paths = [x for x in out.split("\0") if x]
    sizes = _staged_sizes(root, paths)
    problems: List[Tuple[str, str]] = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g) for g in allow):
            continue
        reason = None
        for part in path.split("/")[:-1]:
            if part in HYGIENE_DIRS:
                reason = "%s (%s/)" % (HYGIENE_DIRS[part], part)
                break
        if reason is None and name not in HYGIENE_ALLOW_NAMES:
            for pattern, why in HYGIENE_NAMES:
                if fnmatch.fnmatchcase(name, pattern):
                    reason = why
                    break
        if reason is None and any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(name, g) for g in block):
            reason = "blocked by block_paths in .commit-lint.json"
        if reason is None and sizes.get(path, 0) > limit:
            reason = "%.1f MB, over the %d MB limit" % (sizes[path] / 1048576.0, limit // 1048576)
        if reason:
            problems.append((path, reason))
    return problems


def _render_hygiene(problems: List[Tuple[str, str]]) -> str:
    lines = ["hygiene: %d staged file%s should not be checkpointed:" % (len(problems), "" if len(problems) == 1 else "s")]
    for path, why in problems[:15]:
        lines.append("  %-44s %s" % (path if len(path) <= 44 else "..." + path[-41:], why))
    if len(problems) > 15:
        lines.append("  ... and %d more" % (len(problems) - 15))
    lines.append("Unstage them (git restore --staged <path>) and add them to .gitignore. If the project really "
                 "tracks such a file, the user can allow it in .commit-lint.json (\"allow_paths\", \"max_file_mb\").")
    return "\n".join(lines)


def _repo_config(root: str) -> dict:
    path = commit_lint.find_config(root)
    if not path:
        return {}
    try:
        return commit_lint.load_config(path)
    except commit_lint.ConfigError as e:
        raise CheckpointError(str(e))


DEFAULT_MAX_FILES_PER_COMMIT = 20
DEFAULT_MAX_LINES_PER_COMMIT = 800


def _staged_stats(root: str) -> Tuple[int, int, int]:
    """(files, insertions, deletions) for the staged diff, from one numstat call."""
    rc, out, _ = git(["diff", "--cached", "--numstat"], root)
    files = added = deleted = 0
    if rc != 0:
        return 0, 0, 0
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        files += 1
        if parts[0].isdigit():
            added += int(parts[0])
        if parts[1].isdigit():
            deleted += int(parts[1])
    return files, added, deleted


def _review_staged(root: str, conf: dict) -> None:
    """Show the size of the checkpoint and warn when it is big enough to hide several concerns."""
    files, added, deleted = _staged_stats(root)
    print("staged: %d file%s, %d insertion%s(+), %d deletion%s(-)" % (
        files, "" if files == 1 else "s", added, "" if added == 1 else "s", deleted, "" if deleted == 1 else "s"))
    max_files = int(conf.get("max_files_per_commit", DEFAULT_MAX_FILES_PER_COMMIT))
    max_lines = int(conf.get("max_lines_per_commit", DEFAULT_MAX_LINES_PER_COMMIT))
    over_files = bool(max_files) and files > max_files
    over_lines = bool(max_lines) and (added + deleted) > max_lines
    if over_files or over_lines:
        print("review warning: this checkpoint is larger than the reviewable default (%s%s%s). If it mixes "
              "independent changes, split it into a series of atomic commits (references/commit-series.md); "
              "set max_files_per_commit / max_lines_per_commit in .commit-lint.json to tune this."
              % ("%d files" % files if over_files else "",
                 " and " if over_files and over_lines else "",
                 "%d changed lines" % (added + deleted) if over_lines else ""))


def cmd_commit(a: argparse.Namespace, extra: List[str]) -> int:
    root = toplevel()
    _check_passthrough(extra)
    if "--amend" in extra:
        rc, out, _ = git(["tag", "--points-at", "HEAD"])
        if rc == 0 and out.strip():
            raise CheckpointError("refusing to amend HEAD: it carries tag(s) %s" % ", ".join(out.split()))

    if a.message is not None:
        text = a.message
        msg_file = None
    else:
        msg_file = a.file
        if msg_file == "-":
            text = commit_lint.decode_message(sys.stdin.buffer.read())
        else:
            try:
                with open(msg_file, "rb") as fh:
                    text = commit_lint.decode_message(fh.read())  # BOM / UTF-16 safe (Windows PowerShell)
            except OSError:
                raise CheckpointError("cannot read message file %s" % msg_file)

    if "--allow-empty" not in extra and "--amend" not in extra and git(["diff", "--cached", "--quiet"], root)[0] == 0:
        if a.if_changes:
            print("nothing staged: no checkpoint needed")
            return 0
        print("checkpoint: nothing is staged, so there is nothing to commit. Stage the files first "
              "(git add <paths>), or use --if-changes to treat this as a no-op.")
        return 1

    print("== staged change ==")
    try:
        conf = _repo_config(root)
    except CheckpointError:
        conf = {}  # the linter below reports the broken config precisely, once
    _review_staged(root, conf)

    print("== lint message ==")
    lint_rc = commit_lint.main(["--strict", "--check-fixes", "--message=" + text])
    if lint_rc == 1:
        print("checkpoint: message rejected; nothing was committed. Fix it and run again.")
        return 1
    if lint_rc != 0:  # 2: the linter could not run (bad .commit-lint.json, bad input) - not a verdict on the message
        print("checkpoint: the linter could not run (configuration or input error, see above); "
              "nothing was committed.")
        return 2

    print("== hygiene ==")
    problems = hygiene_problems(root, conf)
    if problems:
        print(_render_hygiene(problems))
        print("checkpoint: nothing was committed (hygiene).")
        return 1
    print("ok: no dependency/build directories, credential files or oversized files staged")

    # Remember exactly what was scanned. After `git commit`, the new tree must still be that tree; a pre-commit
    # hook that stages extra content would otherwise slip unscanned bytes into the commit.
    rc, old_head, _ = git(["rev-parse", "--verify", "HEAD"], root)
    old_head = old_head.strip() if rc == 0 else ""
    rc, scanned_tree, _ = git(["write-tree"], root)
    scanned_tree = scanned_tree.strip() if rc == 0 else ""

    print("== secrets ==")
    sres = run_secrets(root, "staged")
    print(_render_secrets(sres, brief=True))
    if sres.status in ("leaks", "error"):
        print("checkpoint: nothing was committed (secrets scan: %s)." % sres.status)
        return 1

    print("== git commit ==")
    sys.stdout.flush()
    try:
        p = subprocess.run(["git", "commit", "-F", "-"] + extra, input=text.encode("utf-8"))
    except OSError as e:
        raise CheckpointError("cannot run git: %s" % e)
    if p.returncode != 0:
        print("checkpoint: git commit failed (exit %d); a hook may have rejected it." % p.returncode)
        return 1

    rc, new_head, _ = git(["rev-parse", "--verify", "HEAD"], root)
    new_head = new_head.strip() if rc == 0 else ""
    if not new_head or new_head == old_head:
        print("checkpoint: git commit reported success but HEAD did not move (dry run or a hook?); "
              "no checkpoint was created.")
        return 1

    if scanned_tree:
        rc, committed_tree, _ = git(["rev-parse", "HEAD^{tree}"], root)
        if rc == 0 and committed_tree.strip() != scanned_tree:
            print("checkpoint: the commit was created, but a hook changed the staged content during the commit. "
                  "Re-scanning the new commit before trusting it...")
            rescan = run_secrets(root, "range", (old_head + "..HEAD") if old_head else "HEAD", use_cache=False)
            print(_render_secrets(rescan))
            if rescan.status in ("leaks", "error"):
                print("checkpoint: the commit EXISTS but was NOT verified clean; do not push it. Fix the content "
                      "and amend or revert it as the user decides.")
                return 1

    print("== verify HEAD ==")
    rc = commit_lint.main(["--commit", "HEAD", "--strict", "--check-fixes"])
    if rc != 0:
        print("checkpoint: the commit was created but its stored message does not pass the linter "
              "(a hook may have rewritten it). Do not push it; fix the message before continuing.")
        return 1

    if msg_file and msg_file != "-":  # tidy the draft only after the checkpoint is fully verified
        rc, gitdir, _ = git(["rev-parse", "--absolute-git-dir"])
        if rc == 0 and os.path.normcase(os.path.abspath(msg_file)).startswith(
                os.path.normcase(os.path.normpath(gitdir.strip())) + os.sep):
            try:
                os.remove(msg_file)
            except OSError:
                pass

    sys.stdout.flush()
    subprocess.run(["git", "show", "--stat", "--oneline", "HEAD"])
    return 0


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
_DOC_FILES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "DEVELOPMENT.md", "README.md", "docs/DEVELOPMENT.md")


def _exists(root: str, *parts: str) -> bool:
    return os.path.exists(os.path.join(root, *parts))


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
                cmds.append(rest.strip("\"'"))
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
                    cmds.append(body[2:].strip())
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
    ("test", re.compile(r"(?<![\w.-])(ctest|pytest|tox|nox|cargo (?:test|nextest|miri test)|go test|dotnet test|"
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
            scripts = json.loads(read_text(pkg) or "{}").get("scripts", {}) or {}
        except ValueError:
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
        presets_seen = True
        for p in data.get("configurePresets", []):
            if not p.get("hidden"):
                add("build", "cmake --preset %s" % p["name"], pf)
        for p in data.get("buildPresets", []):
            if not p.get("hidden"):
                add("build", "cmake --build --preset %s" % p["name"], pf)
        for p in data.get("testPresets", []):
            if not p.get("hidden"):
                add("test", "ctest --preset %s" % p["name"], pf)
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
    if gl:
        add("secrets", "checkpoint.py secrets   (gitleaks: staged changes; --since-last-tag for releases)",
            "gitleaks installed" + (", .gitleaks.toml" if _exists(root, ".gitleaks.toml") else ""))

    docs = [d for d in _DOC_FILES if os.path.isfile(os.path.join(root, d))]
    return found, docs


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


# ---------------------------------------------------------------------------
# release-check
# ---------------------------------------------------------------------------

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "poetry.lock", "uv.lock",
             "composer.lock", "bun.lockb", "bun.lock")
CHANGELOGS = ("CHANGELOG.md", "CHANGELOG", "CHANGES.md", "NEWS.md", "HISTORY.md", "RELEASES.md",
              "docs/CHANGELOG.md")
DEFAULT_BRANCHES = ("main", "master", "trunk", "develop")


def _semver_key(v: str):
    m = SEMVER_RE.match(v)
    if not m:
        return None
    pre = m.group(4)
    ids = []
    if pre:
        for part in pre.split("."):
            ids.append((0, int(part), "") if part.isdigit() else (1, 0, part))
    # a release (no prerelease) sorts after any prerelease of the same core
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1 if not pre else 0, ids)


def _core(v: str) -> Tuple[int, ...]:
    m = re.match(r"v?(\d+(?:\.\d+)*)", v.strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def _pad(t: Tuple[int, ...], n: int = 4) -> Tuple[int, ...]:
    return tuple(t) + (0,) * (n - len(t))


@dataclass
class Source:
    path: str
    kind: str
    version: str


def _toml_value(text: str, sections: Sequence[str], key: str) -> Optional[str]:
    cur = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[([^\[\]]+)\]\s*(#.*)?$", s)
        if m:
            cur = m.group(1).strip()
            continue
        if cur in sections:
            m = re.match(r"^%s\s*=\s*[\"']([^\"']+)[\"']" % re.escape(key), s)
            if m:
                return m.group(1)
    return None


def find_sources(root: str) -> List[Source]:
    """Detect where the project's own version lives (root-level files only)."""
    out: List[Source] = []

    def rd(rel: str) -> Optional[str]:
        return read_text(os.path.join(root, rel))

    t = rd("CMakeLists.txt")
    if t is not None:
        t = re.sub(r"(?m)^\s*#.*$", "", t)
        m = re.search(r"\bproject\s*\(\s*[^)]*?\bVERSION\s+([0-9]+(?:\.[0-9]+){0,3})", t, re.I | re.S)
        if m:
            out.append(Source("CMakeLists.txt", "cmake", m.group(1)))
    t = rd("package.json")
    if t is not None:
        try:
            v = json.loads(t).get("version")
            if isinstance(v, str):
                out.append(Source("package.json", "node", v))
        except ValueError:
            pass
        lock = rd("package-lock.json")
        if lock is not None:
            try:
                v = json.loads(lock).get("version")
                if isinstance(v, str):
                    out.append(Source("package-lock.json", "node-lock", v))
            except ValueError:
                pass
    t = rd("pyproject.toml")
    if t is not None:
        v = _toml_value(t, ("project", "tool.poetry"), "version")
        if v:
            out.append(Source("pyproject.toml", "python", v))
    t = rd("setup.cfg")
    if t is not None:
        v = _toml_value(t, ("metadata",), "version")
        if v is None:
            m = re.search(r"(?ms)^\[metadata\].*?^version\s*=\s*([0-9][^\s#]*)", t)
            v = m.group(1) if m else None
        if v:
            out.append(Source("setup.cfg", "python", v))
    for rel in _glob_python_version_files(root):
        t = rd(rel)
        m = re.search(r"(?m)^__version__\s*=\s*[\"']([^\"']+)[\"']", t or "")
        if m:
            out.append(Source(rel, "python", m.group(1)))
    t = rd("Cargo.toml")
    if t is not None:
        v = _toml_value(t, ("package", "workspace.package"), "version")
        if v:
            out.append(Source("Cargo.toml", "rust", v))
            name = _toml_value(t, ("package",), "name")
            lock = rd("Cargo.lock")
            if lock and name:
                for block in lock.split("[[package]]"):
                    if re.search(r'(?m)^name\s*=\s*"%s"\s*$' % re.escape(name), block):
                        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', block)
                        if m:
                            out.append(Source("Cargo.lock", "rust-lock", m.group(1)))
                        break
    t = rd("vcpkg.json")
    if t is not None:
        try:
            data = json.loads(t)
            for key in ("version", "version-semver", "version-string"):
                if isinstance(data.get(key), str):
                    out.append(Source("vcpkg.json", "vcpkg", data[key]))
                    break
        except ValueError:
            pass
    t = rd("conanfile.py")
    if t is not None:
        m = re.search(r"(?m)^\s*version\s*=\s*[\"']([^\"']+)[\"']", t)
        if m:
            out.append(Source("conanfile.py", "conan", m.group(1)))
    t = rd("Doxyfile")
    if t is not None:
        m = re.search(r"(?m)^PROJECT_NUMBER\s*=\s*\"?([^\"\n#]*?)\"?\s*$", t)
        if m and m.group(1):
            out.append(Source("Doxyfile", "doxygen", m.group(1)))
    t = rd("meson.build")
    if t is not None:
        m = re.search(r"\bproject\s*\([^)]*?version\s*:\s*['\"]([^'\"]+)['\"]", t, re.S)
        if m:
            out.append(Source("meson.build", "meson", m.group(1)))
    t = rd("gradle.properties")
    if t is not None:
        m = re.search(r"(?m)^version\s*=\s*(\S+)", t)
        if m:
            out.append(Source("gradle.properties", "gradle", m.group(1)))
    t = rd("Chart.yaml")
    if t is not None:
        m = re.search(r"(?m)^version:\s*[\"']?([^\s\"'#]+)", t)
        if m:
            out.append(Source("Chart.yaml", "helm", m.group(1)))
    for rel in ("VERSION", "version.txt"):
        t = rd(rel)
        if t is not None and t.strip() and SEMVER_RE.match(t.strip().lstrip("vV")):
            out.append(Source(rel, "file", t.strip()))
    return out


def _glob_python_version_files(root: str) -> List[str]:
    found = []
    for base in ("", "src"):
        d = os.path.join(root, base)
        if not os.path.isdir(d):
            continue
        for pkg in sorted(os.listdir(d)):
            for fn in ("__init__.py", "_version.py"):
                rel = "/".join(x for x in (base, pkg, fn) if x)
                if os.path.isfile(os.path.join(root, rel)):
                    found.append(rel)
    return found


def _matches(src: Source, expected: str) -> bool:
    cur = src.version.strip().lstrip("vV")
    if src.kind in ("cmake",):  # numeric only: compare the numeric core
        return _pad(_core(cur)) == _pad(_core(expected))
    if src.kind in ("python",):  # tolerate PEP 440 spelling (1.4.0rc1 vs 1.4.0-rc.1)
        norm = lambda v: re.sub(r"[-._]", "", v.lower())  # noqa: E731
        return norm(cur) == norm(expected)
    return cur == expected


_CHANGELOG_NAME = re.compile(r"^(?:change[-_]?log|changes|history|news|releases?|release[-_]?notes)"
                             r"(?:\.(?:md|markdown|rst|txt))?$", re.I)


def find_changelog(root: str) -> Optional[str]:
    """First changelog-like file in the root, then docs/ or doc/ (case-insensitive: ChangeLog.md, CHANGES.rst ...)."""
    for base in ("", "docs", "doc"):
        try:
            names = sorted(os.listdir(os.path.join(root, base)), key=lambda n: (n.lower() != "changelog.md", n))
        except OSError:
            continue
        for name in names:
            if _CHANGELOG_NAME.match(name) and os.path.isfile(os.path.join(root, base, name)):
                return base + "/" + name if base else name
    return None


_PEP440_RE = re.compile(
    r"^(?P<core>\d+(?:\.\d+)*)"
    r"(?:[-._]?(?P<pre>a|alpha|b|beta|c|rc|pre|preview)[-._]?(?P<pre_n>\d+)?)?"
    r"(?:[-._]?(?:post|rev|r)[-._]?(?P<post>\d+)?)?"
    r"(?:[-._]?dev[-._]?(?P<dev>\d+)?)?$", re.I)
_PRE_ALIASES = {
    "a": ("a", "alpha"), "alpha": ("a", "alpha"), "b": ("b", "beta"), "beta": ("b", "beta"),
    "c": ("c", "rc", "pre", "preview"), "rc": ("c", "rc", "pre", "preview"),
    "pre": ("c", "rc", "pre", "preview"), "preview": ("c", "rc", "pre", "preview"),
}


def _version_pattern(version: str) -> str:
    """Regex for a version heading: PEP 440 spellings are equivalent (1.4.0rc1 == 1.4.0-rc.1)."""
    v = version.strip().lstrip("vV").split("+", 1)[0]
    m = _PEP440_RE.match(v)
    if not m:
        core = re.match(r"\d+(?:\.\d+)*", v)
        if not core:
            return re.escape(v)
        return re.escape(core.group(0)) + "".join(
            "[-._]?" if part in "-._" else re.escape(part) for part in re.split(r"([-._])", v[core.end():]) if part)
    pat = re.escape(m.group("core"))
    if m.group("pre"):
        names = "|".join(sorted(_PRE_ALIASES[m.group("pre").lower()], key=len, reverse=True))
        pat += r"[-._]?(?:%s)[-._]?%s" % (names, m.group("pre_n") or "")
    if m.group("post"):
        pat += r"[-._]?(?:post|rev|r)[-._]?%s" % m.group("post")
    if m.group("dev"):
        pat += r"[-._]?dev[-._]?%s" % m.group("dev")
    return pat


def changelog_has(root: str, rel: str, version: str) -> bool:
    text = read_text(os.path.join(root, rel)) or ""
    # `## 1.4.0`, `## [1.4.0] - 2026-01-02`, `v1.4.0`, `Version 1.4.0`, `Release 1.4.0`, `Changes in 1.4.0`,
    # `1.4.0 (2026-01-02)`, `=== 1.4.0 ===`; but not `1.4.01`, `11.4.0` or (for 1.4.0) `1.4.0-rc.1`
    pat = re.compile(r"^\s*(?:#{1,6}\s*|=+\s*|\*\*)?(?:(?:version|release|changes in)\s+)?\[?v?%s\]?(?![\w.-])"
                     % _version_pattern(version), re.M | re.I)
    return bool(pat.search("\n".join(text.splitlines()[:400])))


class Report:
    def __init__(self) -> None:
        self.rows: List[Tuple[str, str, str]] = []

    def add(self, level: str, name: str, detail: str = "") -> None:
        self.rows.append((level, name, detail))

    ok = lambda self, n, d="": self.add("ok", n, d)  # noqa: E731
    fail = lambda self, n, d="": self.add("FAIL", n, d)  # noqa: E731
    warn = lambda self, n, d="": self.add("warn", n, d)  # noqa: E731
    info = lambda self, n, d="": self.add("info", n, d)  # noqa: E731

    @property
    def failed(self) -> bool:
        return any(level == "FAIL" for level, _, _ in self.rows)


def _status(root: str) -> Tuple[List[str], List[str]]:
    """(tracked changes, untracked files) from NUL-separated porcelain output.

    `-z` matters on every platform: without it git quotes non-ASCII path names (core.quotepath), so a
    file such as `café.py` would come back as `"caf\\303\\251.py"` and never match the real path.
    """
    rc, out, _ = git(["status", "--porcelain", "-z"], root)
    tracked, untracked = [], []
    entries = out.split("\0")
    i = 0
    while i < len(entries):
        line = entries[i]
        i += 1
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if code[0] in "RC" or code[1] in "RC":
            i += 1  # the original path follows the new one; report the new path only
        (untracked if code == "??" else tracked).append(path)
    return tracked, untracked


def _infer_prefix(tags: Sequence[str]) -> str:
    """Follow the newest version tag: projects change convention over time (v1.0 ... 12.2.1)."""
    keyed = [(_semver_key(t.lstrip("vV")), t) for t in tags]
    keyed = [(k, t) for k, t in keyed if k is not None]
    if not keyed:
        return "v"
    newest = max(keyed, key=lambda kt: kt[0])[1]
    return "" if not newest.startswith(("v", "V")) else newest[0]


def cmd_release_check(a: argparse.Namespace) -> int:
    root = toplevel()
    rep = Report()
    version = a.version[1:] if a.version[:1] in ("v", "V") else a.version
    if not SEMVER_RE.match(version):
        rep.fail("version", "'%s' is not a valid SemVer version (X.Y.Z[-pre][+build])" % a.version)
        return _finish(rep, a)
    rc, out, _ = git(["tag", "--list"], root)
    tags = out.split()
    tag = a.tag if a.tag is not None else (_infer_prefix(tags) + version)
    rep.info("release", "version %s, tag %s, stage %s" % (version, tag, a.stage))
    if not tag or tag.startswith("-") or git(["check-ref-format", "refs/tags/" + tag], root)[0] != 0:
        rep.fail("tag name", "'%s' is not a valid git tag name" % tag)
        return _finish(rep, a)
    sources = [] if a.tag_only else find_sources(root)
    changelog = find_changelog(root)

    tag_exists = tag in tags
    tracked, untracked = _status(root)

    if a.stage == "pre":
        _stage_pre(rep, root, version, tag, tags, tag_exists, tracked, untracked, sources, changelog, a.tag_only)
    elif a.stage == "bump":
        _stage_bump(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, a.tag_only)
    else:
        _stage_final(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, a.tag_only)
    return _finish(rep, a)


def _stage_pre(rep, root, version, tag, tags, tag_exists, tracked, untracked, sources, changelog, tag_only):
    rep.fail("tag is new", "tag %s already exists" % tag) if tag_exists else rep.ok("tag is new", tag)
    mine = _semver_key(version)
    prior = sorted(((_semver_key(t.lstrip("vV")), t) for t in tags if _semver_key(t.lstrip("vV"))),
                   key=lambda kt: kt[0])
    if not prior:
        rep.warn("version is newest", "no earlier version tags found (first release?)")
    elif mine <= prior[-1][0]:
        rep.fail("version is newest", "%s is not higher than the latest release tag %s" % (version, prior[-1][1]))
    else:
        rep.ok("version is newest", "latest existing tag is %s" % prior[-1][1])

    rc, branch, _ = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    branch = branch.strip()
    if rc != 0:
        rep.fail("on a branch", "HEAD is detached")
    else:
        rc2, head, _ = git(["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], root)
        default = head.strip().split("/", 1)[-1] if rc2 == 0 and head.strip() else None
        if branch == default or (default is None and branch in DEFAULT_BRANCHES):
            rep.ok("on the release branch", branch)
        else:
            rep.warn("on the release branch", "'%s' is not the default branch (%s); confirm with the user"
                     % (branch, default or "/".join(DEFAULT_BRANCHES)))
    if tracked:
        rep.fail("working tree clean", "uncommitted changes: " + ", ".join(tracked[:8]))
    else:
        rep.ok("working tree clean")
    if untracked:
        rep.warn("untracked files", ", ".join(untracked[:8]) + (" ..." if len(untracked) > 8 else ""))

    if tag_only:
        rep.info("version sources", "--tag-only: the tag is the version; no files to bump")
    elif not sources:
        rep.warn("version sources", "none detected at the repository root. If the tag is the version "
                 "(e.g. Go), re-run with --tag-only; otherwise ask the user where the version lives")
    else:
        rep.ok("version sources", "; ".join("%s = %s" % (s.path, s.version) for s in sources))
        base = [s for s in sources if not s.kind.endswith("lock")]
        if len({_pad(_core(s.version)) for s in base}) > 1:
            rep.warn("sources agree", "current versions differ between files - check before bumping")
        for s in sources:
            cur, new = _pad(_core(s.version)), _pad(_core(version))
            if cur == new and not s.kind.endswith("lock"):
                rep.warn("bump needed", "%s already says %s" % (s.path, s.version))
            elif cur > new:
                rep.fail("bump needed", "%s is already higher (%s) than %s" % (s.path, s.version, version))
        rep.info("to update", ", ".join(s.path for s in sources)
                 + " (lockfiles usually update when you run the build/install step)")
        cur_versions = {s.version for s in sources if not s.kind.endswith("lock")}
        if len(cur_versions) == 1:
            cur = next(iter(cur_versions))
            skip = {s.path for s in sources} | set(LOCKFILES) | set(CHANGELOGS) | ({changelog} if changelog else set())
            rc, out, _ = git(["grep", "-nIF", "--", cur], root)
            hits = [h for h in out.splitlines() if h.split(":", 1)[0] not in skip]
            if hits:
                rep.info("other mentions of %s" % cur,
                         "review, update only if it is THIS project's version: " + "; ".join(hits[:10]))
    if changelog:
        if changelog_has(root, changelog, version):
            rep.warn("changelog", "%s already has an entry for %s" % (changelog, version))
        else:
            rep.info("changelog", "%s: move Unreleased entries under a '%s' heading" % (changelog, version))
    else:
        rep.info("changelog", "none found; release notes are up to the project")
    _secrets_hint(rep)
    rep.info("next", "edit the version files, then: release-check %s --stage bump" % version)


def _stage_bump(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, tag_only):
    rep.fail("tag is new", "tag %s already exists" % tag) if tag_exists else rep.ok("tag is new", tag)
    if not tag_only:
        if not sources:
            rep.warn("version sources", "none detected; nothing was verified (use --tag-only if intended)")
        for s in sources:
            if _matches(s, version):
                rep.ok("version in %s" % s.path, s.version)
            elif s.kind.endswith("lock"):
                rep.warn("version in %s" % s.path,
                         "still %s; refresh the lockfile with the project's build/install command" % s.version)
            else:
                rep.fail("version in %s" % s.path, "is %s, expected %s" % (s.version, version))
    if changelog:
        if changelog_has(root, changelog, version):
            rep.ok("changelog", "%s has a %s entry" % (changelog, version))
        else:
            rep.fail("changelog", "%s has no heading for %s" % (changelog, version))
    if tag_only:
        rep.info("version bump", "--tag-only: the tag is the version, so there is nothing to bump")
    else:
        allowed = {s.path for s in sources} | set(LOCKFILES) | set(CHANGELOGS) | (
            {changelog} if changelog else set())
        unexpected = [p for p in tracked if p not in allowed]
        if not tracked:
            rep.fail("changes present", "no tracked changes - was the version actually bumped?")
        elif unexpected:
            rep.warn("only release files changed", "also modified: " + ", ".join(unexpected[:10]))
        else:
            rep.ok("only release files changed", ", ".join(tracked))
    _secrets_hint(rep)
    rep.info("next", "rebuild + run the gates on this tree, stage ONLY these files, then "
             "`checkpoint.py commit` with a chore(release): %s message, then tag" % tag)


def _stage_final(rep, root, version, tag, tag_exists, tracked, untracked, sources, changelog, tag_only):
    if not tag_exists:
        rep.fail("tag exists", "tag %s not found" % tag)
    else:
        rc, kind, _ = git(["cat-file", "-t", "refs/tags/" + tag], root)
        rep.ok("tag is annotated", tag) if kind.strip() == "tag" else rep.fail(
            "tag is annotated", "%s is a lightweight tag; create it with git tag -a" % tag)
        rc1, tcommit, _ = git(["rev-parse", tag + "^{commit}"], root)
        rc2, head, _ = git(["rev-parse", "HEAD"], root)
        if tcommit.strip() == head.strip():
            rep.ok("tag points at HEAD", head.strip()[:10])
        else:
            rep.fail("tag points at HEAD", "tag is on %s but HEAD is %s" % (tcommit.strip()[:10], head.strip()[:10]))
    rep.fail("working tree clean", "uncommitted changes: " + ", ".join(tracked[:8])) if tracked else rep.ok(
        "working tree clean")
    if not tag_only:
        for s in sources:
            if _matches(s, version):
                rep.ok("version in %s" % s.path, s.version)
            elif s.kind.endswith("lock"):
                rep.warn("version in %s" % s.path, "is %s; the lockfile was not refreshed" % s.version)
            else:
                rep.fail("version in %s" % s.path, "is %s, expected %s" % (s.version, version))
    if changelog:
        rep.ok("changelog", "%s has a %s entry" % (changelog, version)) if changelog_has(
            root, changelog, version) else rep.fail("changelog", "%s has no heading for %s" % (changelog, version))
    rc, subject, _ = git(["log", "-1", "--format=%s", "HEAD"], root)
    subject = subject.strip()
    rep.ok("release commit subject", subject) if tag in subject or version in subject else rep.warn(
        "release commit subject", "'%s' does not mention %s" % (subject, tag))
    rc, msg, _ = git(["log", "-1", "--format=%B", "HEAD"], root)
    try:
        opts, _strict, _cfg = commit_lint.repo_options(root, check_fixes=True)
        res = commit_lint.lint_message(msg, opts)
    except commit_lint.ConfigError as e:
        rep.fail("commit message lint", str(e))
    else:
        if res.skipped or not res.failed(True):
            rep.ok("commit message lint")
        else:
            rep.fail("commit message lint", "; ".join("%s %s" % (f.rule, f.message) for f in res.findings))
    rc, branch, _ = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    rep.info("not pushed", "nothing was pushed. When the user asks: git push origin %s %s"
             % (branch.strip() or "<branch>", tag))


def _finish(rep: Report, a: argparse.Namespace) -> int:
    if a.json:
        print(json.dumps({"ok": not rep.failed, "checks": [
            {"level": l, "check": n, "detail": d} for l, n, d in rep.rows]}, indent=2))
    else:
        for level, name, detail in rep.rows:
            print("%-5s %s%s" % (level, name, ": " + detail if detail else ""))
        fails = sum(1 for l, _, _ in rep.rows if l == "FAIL")
        warns = sum(1 for l, _, _ in rep.rows if l == "warn")
        print("\nRESULT: %s (%d failed, %d warning%s)" % ("FAIL" if fails else "ok", fails, warns,
                                                          "" if warns == 1 else "s"))
    return 1 if rep.failed else 0


# ---------------------------------------------------------------------------
# secrets scanning with gitleaks (optional: runs only when it is installed)
# ---------------------------------------------------------------------------

LEAK_EXIT = 99  # gitleaks exits 1 on errors, so "leaks found" gets its own code
SECRETS_CACHE = "checkpoint-secrets-cache.json"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@dataclass
class SecretsResult:
    status: str  # clean | leaks | error | unavailable | skipped
    detail: str = ""
    mode: str = ""
    tool: str = ""
    findings: List[Dict[str, object]] = field(default_factory=list)
    seconds: float = 0.0
    cached: bool = False
    command: List[str] = field(default_factory=list)


def find_gitleaks(explicit: Optional[str] = None) -> Optional[str]:
    cand = explicit or os.environ.get("GITLEAKS_BIN") or "gitleaks"
    if os.sep in cand or (os.altsep and os.altsep in cand):
        return cand if os.path.isfile(cand) and os.access(cand, os.X_OK) else None
    return shutil.which(cand)


def gitleaks_version(exe: str) -> Optional[Tuple[int, int, int]]:
    try:
        p = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", (p.stdout + p.stderr).decode("utf-8", "replace"))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def gitleaks_style(ver: Optional[Tuple[int, int, int]]) -> Optional[str]:
    # `git --staged` only works from 8.20.0 (it is ignored in 8.19.x), while the hidden `detect`/`protect`
    # aliases still work there. Use the new commands from 8.20/9.x; unknown builds try modern and fall back.
    if ver is None:
        return "modern"
    if ver >= (9, 0, 0):
        return "modern"
    if ver >= (8, 20, 0):
        return "modern"
    return "legacy" if ver >= (8, 0, 0) else None


_CAPS_CACHE: Dict[Tuple[str, int, int, str], frozenset] = {}


def gitleaks_caps(exe: str, style: str, staged: bool = False) -> frozenset:
    """Long options this gitleaks build really has for the subcommand in use (8.0-8.12 lack
    --baseline-path and suppressible banners, 8.15.1 lacks --no-color), detected once per binary identity."""
    try:
        st = os.stat(exe)
        key = (os.path.abspath(exe), st.st_size, st.st_mtime_ns, "help")
    except OSError:
        key = (exe, 0, 0, "help")
    subcmd = "git" if style == "modern" else ("protect" if staged else "detect")
    key = key[:3] + (subcmd,)
    if key in _CAPS_CACHE:
        return _CAPS_CACHE[key]
    try:
        p = subprocess.run([exe, subcmd, "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        text = (p.stdout + p.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        text = ""
    caps = frozenset(name for name in (
        "--baseline-path", "--log-opts", "--no-banner", "--no-color", "--exit-code", "--redact")
        if name in text)
    _CAPS_CACHE[key] = caps
    return caps


def gitleaks_command(exe: str, style: str, mode: str, report: str, revs: Optional[str],
                     config: Optional[str], baseline: Optional[str], caps: frozenset) -> List[str]:
    # Bare --redact means 100% on every 8.x (bool on old builds, optional uint on 8.18+); json report ->
    # compact, parseable summary that never contains the secret; custom exit code to tell leaks from errors.
    common = ["--redact", "--exit-code", str(LEAK_EXIT), "-f", "json", "-r", report]
    if "--no-banner" in caps:
        common.append("--no-banner")
    if "--no-color" in caps:
        common.append("--no-color")
    if config:
        common += ["-c", config]
    if baseline:
        common += ["-b", baseline]
    if style == "modern":
        cmd = [exe, "git"] + (["--staged"] if mode == "staged" else [])
        if revs:
            cmd.append("--log-opts=-m " + revs)  # -m: merge commits normally show no diff, hiding resolutions
        return cmd + common + ["."]
    cmd = [exe, "protect", "--staged"] if mode == "staged" else [exe, "detect"]
    if revs:
        cmd.append("--log-opts=-m " + revs)
    return cmd + common + ["-s", "."]


def _tool_identity(path: str) -> str:
    """Cache identity of the scanner binary itself, so upgrading gitleaks cannot reuse old clean results."""
    try:
        st = os.stat(path)
        return "%s|%d|%d" % (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return path


def _file_digest(root: str, rel: Optional[str]) -> str:
    if not rel:
        return "-"
    path = rel if os.path.isabs(rel) else os.path.join(root, rel)
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return "-"


def _secrets_cache_key(root: str, mode: str, revs: Optional[str], tool: str, identity: str,
                       config: Optional[str], baseline: Optional[str]) -> Optional[str]:
    h = hashlib.sha256()
    h.update(("%s\0%s\0%s\0%s\0" % (mode, revs or "", tool, identity)).encode("utf-8"))
    if mode == "staged":
        rc, out, _ = git(["write-tree"], root)  # hash of exactly what would be committed
    elif mode == "history":
        rc, out, _ = git(["rev-list", "--all"], root)
    else:
        rc, out, _ = git(["rev-list", revs or "HEAD"], root)
    if rc != 0:
        return None
    h.update(out.encode("utf-8"))
    for rel in (config, baseline, os.environ.get("GITLEAKS_CONFIG"), ".gitleaks.toml", ".gitleaksignore"):
        h.update(_file_digest(root, rel).encode("utf-8"))
    h.update(os.environ.get("GITLEAKS_CONFIG_TOML", "").encode("utf-8"))  # inline TOML, not a path
    return h.hexdigest()


def _cache_file(root: str) -> Optional[str]:
    rc, out, _ = git(["rev-parse", "--git-path", SECRETS_CACHE], root)
    if rc != 0 or not out.strip():
        return None
    p = out.strip()
    return p if os.path.isabs(p) else os.path.join(root, p)


def _cache_load(path: Optional[str]) -> Dict[str, dict]:
    if not path:
        return {}
    try:
        data = json.loads(read_text(path) or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _cache_store(path: Optional[str], key: str, mode: str) -> None:
    if not path:
        return
    data = _cache_load(path)
    data[key] = {"ts": time.time(), "mode": mode}
    for old in sorted(data, key=lambda k: data[k].get("ts", 0))[:-40]:
        data.pop(old, None)
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
    except OSError:
        pass


def _read_report(path: str) -> Optional[List[Dict[str, object]]]:
    try:
        data = json.loads(read_text(path) or "[]")
    except ValueError:
        return None
    out: List[Dict[str, object]] = []
    for f in data if isinstance(data, list) else []:
        # never copy Secret / Match into our output, even though --redact is on
        out.append({"rule": f.get("RuleID", ""), "file": f.get("File", ""), "line": f.get("StartLine"),
                    "commit": (f.get("Commit") or "")[:10], "fingerprint": f.get("Fingerprint", ""),
                    "description": f.get("Description", "")})
    return out


def _excerpt(text: str, lines: int = 6) -> str:
    kept = [_ANSI_RE.sub("", ln).rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(kept[-lines:])


def run_secrets(root: str, mode: str = "staged", revs: Optional[str] = None, exe: Optional[str] = None,
                config: Optional[str] = None, baseline: Optional[str] = None, timeout: int = 120,
                use_cache: bool = True) -> SecretsResult:
    path = find_gitleaks(exe)
    if not path:
        return SecretsResult("unavailable", "gitleaks not found (install it, or point GITLEAKS_BIN at it)", mode)
    ver = gitleaks_version(path)
    style = gitleaks_style(ver)
    identity = _tool_identity(path)
    tool = "gitleaks " + (".".join(str(x) for x in ver) if ver else "(unknown version)")
    if style is None:
        return SecretsResult("unavailable", "%s is too old; gitleaks 8.x is required" % tool, mode, tool)

    note = ""
    if mode == "staged":
        if git(["diff", "--cached", "--quiet"], root)[0] == 0:
            return SecretsResult("skipped", "nothing staged", mode, tool)
    elif mode == "since-last-tag":
        rc, out, _ = git(["describe", "--tags", "--abbrev=0"], root)
        if rc != 0 or not out.strip():
            mode, note = "history", "no tag found, scanning the full history"
        else:
            tag = out.strip()
            rc, cnt, _ = git(["rev-list", "--count", "%s..HEAD" % tag], root)
            if rc == 0 and cnt.strip() == "0":
                return SecretsResult("skipped", "no commits since %s" % tag, mode, tool)
            revs = "%s..HEAD" % tag
    elif mode == "range" and not revs:
        raise CheckpointError("--range needs a revision range such as origin/main..HEAD")

    caps = gitleaks_caps(path, style, mode == "staged")
    if revs and "--log-opts" not in caps:
        return SecretsResult("error", "%s cannot scan a revision range (no --log-opts; use a newer gitleaks "
                             "or scan the staged changes)" % tool, mode, tool)
    if baseline and "--baseline-path" not in caps:
        return SecretsResult("error", "%s does not support --baseline (use gitleaks 8.13+)" % tool, mode, tool)

    key = _secrets_cache_key(root, mode, revs, tool, identity, config, baseline) if use_cache else None
    cache_path = _cache_file(root) if key else None
    if key and key in _cache_load(cache_path):
        return SecretsResult("clean", "identical content was already scanned clean", mode, tool, cached=True)

    fd, report = tempfile.mkstemp(prefix="gitleaks-", suffix=".json")
    os.close(fd)
    try:
        cmd = gitleaks_command(path, style, mode, report, revs, config, baseline, caps)
        started = time.time()
        try:
            p = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            out = (p.stdout + p.stderr).decode("utf-8", "replace")
            if ver is None and style == "modern" and p.returncode == 1 and "unknown command" in out:
                caps = gitleaks_caps(path, "legacy", mode == "staged")
                cmd = gitleaks_command(path, "legacy", mode, report, revs, config, baseline, caps)
                p = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
                out = (p.stdout + p.stderr).decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return SecretsResult("error", "scan did not finish within %ds, so the change is NOT verified clean "
                                 "(raise --timeout or scan a narrower range)" % timeout, mode, tool, command=cmd)
        except OSError as e:
            return SecretsResult("error", "cannot run gitleaks: %s" % e, mode, tool, command=cmd)
        elapsed = time.time() - started
        if p.returncode == 0:
            if key:
                _cache_store(cache_path, key, mode)
            return SecretsResult("clean", note, mode, tool, seconds=elapsed, command=cmd)
        if p.returncode == LEAK_EXIT:
            findings = _read_report(report)
            detail = note
            if findings is None:
                findings, detail = [], "report unreadable; gitleaks said:\n" + _excerpt(out)
            return SecretsResult("leaks", detail, mode, tool, findings, elapsed, command=cmd)
        return SecretsResult("error", "gitleaks failed (exit %d):\n%s" % (p.returncode, _excerpt(out)),
                             mode, tool, seconds=elapsed, command=cmd)
    finally:
        try:
            os.remove(report)
        except OSError:
            pass


def _render_secrets(res: SecretsResult, brief: bool = False) -> str:
    if res.status in ("unavailable", "skipped"):
        return "secrets scan skipped: %s" % res.detail
    if res.status == "clean":
        if res.cached:
            return "%s: no leaks in %s (cached: identical content was already scanned clean)" % (res.tool, res.mode)
        return "%s: no leaks in %s (%.1fs)%s" % (res.tool, res.mode, res.seconds,
                                                 " - " + res.detail if res.detail else "")
    if res.status == "error":
        return "%s: scan error in %s: %s" % (res.tool, res.mode, res.detail)
    lines = ["%s (%s): LEAKS FOUND - %d finding%s (values redacted)" % (
        res.tool, res.mode, len(res.findings), "" if len(res.findings) == 1 else "s")]
    if res.detail:
        lines.append("  " + res.detail.replace("\n", "\n  "))
    for f in res.findings[:20]:
        where = "%s:%s" % (f.get("file"), f.get("line"))
        commit = " commit %s" % f.get("commit") if f.get("commit") else ""
        lines.append("  %-24s %-28s%s  fingerprint: %s" % (f.get("rule"), where, commit, f.get("fingerprint")))
    if len(res.findings) > 20:
        lines.append("  ... and %d more" % (len(res.findings) - 20))
    lines.append("Do not commit these. Remove the secret from the change; rotate it if it was ever pushed or shared.")
    lines.append("Confirmed false positive? Tell the user: they can add the fingerprint to .gitleaksignore or an "
                 "allowlist in .gitleaks.toml. Do not bypass the scan.")
    return "\n".join(lines)


def _secrets_hint(rep: "Report") -> None:
    if find_gitleaks():
        rep.info("secrets", "gitleaks is installed: run `checkpoint.py secrets --since-last-tag` before tagging "
                 "(the release commit itself is scanned by `checkpoint.py commit`)")


def cmd_secrets(a: argparse.Namespace) -> int:
    root = toplevel()
    mode = ("since-last-tag" if a.since_last_tag else "range" if a.range else "history" if a.history else "staged")
    res = run_secrets(root, mode, a.range, a.gitleaks, a.config, a.baseline, a.timeout, not a.no_cache)
    if a.json:
        print(json.dumps({"status": res.status, "mode": res.mode, "tool": res.tool, "detail": res.detail,
                          "cached": res.cached, "seconds": round(res.seconds, 2), "findings": res.findings}, indent=2))
    else:
        print(_render_secrets(res))
    if res.status == "unavailable" and a.require:
        return 2
    return 1 if res.status in ("leaks", "error") else 0


def cmd_draft_path(a: argparse.Namespace) -> int:
    root = toplevel()
    rc, out, _ = git(["rev-parse", "--git-path", "CHECKPOINT_MSG"], root)  # relative to `root` because of cwd=root
    if rc != 0 or not out.strip():
        raise CheckpointError("cannot locate the git directory")
    path = out.strip()
    print(os.path.normpath(path if os.path.isabs(path) else os.path.join(root, path)))
    return 0


# ---------------------------------------------------------------------------
# doctor: one-call environment check
# ---------------------------------------------------------------------------


def _git_ident(root: str, kind: str) -> str:
    """The identity git itself would use ('Name <email>'), including GIT_*_NAME/EMAIL and EMAIL overrides."""
    rc, out, _ = git(["var", "GIT_%s_IDENT" % kind], root)
    return out.strip() if rc == 0 else ""


def cmd_doctor(a: argparse.Namespace) -> int:
    rep = Report()
    v = sys.version_info
    rep.ok("python", "%d.%d.%d (%s)" % (v[0], v[1], v[2], sys.executable))
    rc, out, _ = git(["--version"])
    gv = re.search(r"(\d+)\.(\d+)", out)
    if rc != 0:
        rep.fail("git", "git is not runnable")
    elif gv and (int(gv.group(1)), int(gv.group(2))) < (2, 13):
        rep.warn("git", "%s is old; 2.13+ is needed for some checks" % out.strip())
    else:
        rep.ok("git", out.strip())
    try:
        root = toplevel()
    except CheckpointError:
        rep.warn("repository", "not inside a git repository; repository checks skipped")
        return _finish(rep, a)
    rep.ok("repository", root)
    rc, branch, _ = git(["symbolic-ref", "--short", "-q", "HEAD"], root)
    rep.ok("branch", branch.strip()) if rc == 0 else rep.warn("branch", "HEAD is detached")
    name = git(["config", "user.name"], root)[1].strip()
    email = git(["config", "user.email"], root)[1].strip()
    author = _git_ident(root, "AUTHOR")
    committer = _git_ident(root, "COMMITTER")
    if name and email:
        rep.ok("git identity", "%s <%s>" % (name, email))
    elif author and committer:
        rep.ok("git identity", "%s (%s)" % (author, "from environment, not git config"
                                             if author == committer else "author; committer %s" % committer))
    else:
        missing = " and ".join(x for x, v in (("author", author), ("committer", committer)) if not v)
        rep.fail("git identity", "%s identity not available (user.name/user.email or GIT_*_NAME/EMAIL); "
                 "commits will fail. Ask the user; never invent an identity" % missing)
    for key, what in (("commit.gpgsign", "commits"), ("tag.gpgsign", "tags")):
        if git(["config", "--bool", "--get", key], root)[1].strip() == "true":
            rep.warn("signing", "%s are signed (%s=true): a passphrase prompt would block a non-interactive "
                     "agent. Make sure the key is unlocked (gpg-agent/ssh-agent) or ask the user" % (what, key))
    cfg = commit_lint.find_config(root)
    rep.ok("commit-lint config", cfg) if cfg else rep.info("commit-lint config", "none (.commit-lint.json); defaults apply")
    hooks = git(["rev-parse", "--git-path", "hooks"], root)[1].strip()
    hooks = hooks if os.path.isabs(hooks) else os.path.join(root, hooks)
    hook = os.path.join(hooks, "commit-msg")
    if os.path.isfile(hook):
        text = read_text(hook) or ""
        rep.ok("commit-msg hook", "installed by git-checkpoints") if HOOK_MARKER in text else rep.info(
            "commit-msg hook", "a project hook exists; it may reject messages the linter accepts")
    else:
        rep.info("commit-msg hook", "none (optional: checkpoint.py install-hook)")
    gl = find_gitleaks()
    if gl:
        ver = gitleaks_version(gl)
        style = gitleaks_style(ver)
        label = "gitleaks %s" % (".".join(str(x) for x in ver) if ver else "(unknown version)")
        if style is None:
            rep.warn("secrets scanner", "%s is too old (8.x needed); scans are skipped" % label)
        else:
            extra = [f for f in (".gitleaks.toml", ".gitleaksignore") if os.path.isfile(os.path.join(root, f))]
            rep.ok("secrets scanner", "%s at %s, %s commands%s" % (
                label, gl, style, "; repo files: " + ", ".join(extra) if extra else ""))
    else:
        rep.info("secrets scanner", "gitleaks not installed: secret scans are skipped "
                 "(https://github.com/gitleaks/gitleaks)")
    if os.path.isfile(os.path.join(root, ".pre-commit-config.yaml")):
        rep.info("pre-commit", ".pre-commit-config.yaml present; project hooks may run on commit")
    docs = [d for d in _DOC_FILES if os.path.isfile(os.path.join(root, d))]
    if docs:
        rep.info("project docs", ", ".join(docs))
    return _finish(rep, a)


# ---------------------------------------------------------------------------
# install-hook (cross-platform; git runs the generated hook through its own sh)
# ---------------------------------------------------------------------------

HOOK_MARKER = "# managed-by: git-checkpoints commit-lint"
HOOK_TEXT = """#!/bin/sh
# managed-by: git-checkpoints commit-lint
# Lints the commit message with the bundled commit_lint.py (Python 3.8+, stdlib only).
# Extra flags: COMMIT_LINT_ARGS="--strict --require-scope" git commit ...
dir=$(cd "$(dirname "$0")" && pwd)
for py in python3 python py; do
    if command -v "$py" >/dev/null 2>&1 &&
       "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
        # shellcheck disable=SC2086  # COMMIT_LINT_ARGS is intentionally word-split
        "$py" "$dir/commit_lint.py" --strip-comments ${COMMIT_LINT_ARGS:-} "$1" >&2
        exit $?
    fi
done
echo "commit-msg: Python 3.8+ not found; commit message was not linted" >&2
exit 0
"""


def cmd_install_hook(a: argparse.Namespace) -> int:
    root = toplevel(a.repo)
    hooks = git(["rev-parse", "--git-path", "hooks"], root)[1].strip()
    hooks = hooks if os.path.isabs(hooks) else os.path.join(root, hooks)
    hook = os.path.join(hooks, "commit-msg")
    copy = os.path.join(hooks, "commit_lint.py")

    def managed(path: str) -> bool:
        return os.path.isfile(path) and HOOK_MARKER in (read_text(path) or "")

    if a.uninstall:
        if not os.path.exists(hook):
            print("install-hook: no commit-msg hook to remove")
            return 0
        if not managed(hook):
            print("install-hook: %s was not installed by git-checkpoints; leaving it alone" % hook, file=sys.stderr)
            return 1
        os.remove(hook)
        if os.path.exists(copy):
            os.remove(copy)
        if os.path.exists(hook + ".bak"):
            os.replace(hook + ".bak", hook)
            print("install-hook: removed hook and restored the previous commit-msg (commit-msg.bak)")
        else:
            print("install-hook: removed hook")
        return 0

    if os.path.exists(hook) and not managed(hook):
        if not a.force:
            print("install-hook: %s already exists and is not managed by git-checkpoints.\n"
                  "              re-run with --force to back it up to commit-msg.bak and replace it." % hook,
                  file=sys.stderr)
            return 1
        shutil.copyfile(hook, hook + ".bak")
        print("install-hook: existing hook saved as commit-msg.bak")
    os.makedirs(hooks, exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "commit_lint.py"), copy)
    os.chmod(copy, 0o755)
    with open(hook, "w", encoding="utf-8", newline="\n") as fh:  # git runs hooks through sh: keep LF endings
        fh.write(HOOK_TEXT)
    os.chmod(hook, 0o755)
    print("install-hook: installed %s\n              (bypass once with 'git commit --no-verify'; "
          "remove with: checkpoint.py install-hook --uninstall)" % hook)
    return 0


# ---------------------------------------------------------------------------
# agent-rules: adapt the skill for agents that have no skill loader
# ---------------------------------------------------------------------------

RULES_BEGIN = "<!-- git-checkpoints:begin (generated by checkpoint.py agent-rules; re-run to update) -->"
RULES_END = "<!-- git-checkpoints:end -->"
RULE_TARGETS = {
    "agents": "AGENTS.md",
    "claude": "CLAUDE.md",
    "gemini": "GEMINI.md",
    "copilot": ".github/copilot-instructions.md",
    "cursor": ".cursor/rules/git-checkpoints.mdc",
    "aider": "CONVENTIONS.md",
}
_CURSOR_FRONTMATTER = ("---\ndescription: Git checkpoint commits, secret scanning and releases\n"
                       "alwaysApply: true\n---\n\n")


def cmd_agent_rules(a: argparse.Namespace) -> int:
    skill_root = os.path.dirname(HERE)
    template = read_text(os.path.join(skill_root, "agents", "portable-rules.md"))
    if template is None:
        raise CheckpointError("agents/portable-rules.md is missing from the skill folder")
    root = None
    if a.vendor or (a.target and not a.write):
        root = toplevel()
    if a.vendor:
        dest = os.path.normpath(os.path.join(root, a.vendor))
        real_root, real_dest = os.path.realpath(root), os.path.realpath(dest)
        try:
            inside = os.path.commonpath([real_root, real_dest]) == real_root
        except ValueError:  # different drives on Windows
            inside = False
        if not inside or real_dest == real_root:
            raise CheckpointError("--vendor must name a directory inside the repository (not %s)" % a.vendor)
        shutil.copytree(skill_root, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
            "__pycache__", "test_*.py", ".git"))
        skill_path = os.path.relpath(dest, root).replace(os.sep, "/")
        print("agent-rules: vendored the skill into %s (not committed; commit it if the team should share it)" % dest)
    else:
        skill_path = skill_root.replace(os.sep, "/")
    block = "%s\n%s\n%s\n" % (RULES_BEGIN, template.replace("{{SKILL}}", skill_path).strip(), RULES_END)
    target_file = a.write or (os.path.join(root, RULE_TARGETS[a.target]) if a.target else None)
    if not target_file:
        sys.stdout.write(block)
        return 0
    target_file = os.path.expanduser(target_file)
    existing = read_text(target_file)
    if existing is None:
        text = (_CURSOR_FRONTMATTER if target_file.replace(os.sep, "/").endswith(".mdc") else "") + block
        verb = "created"
    elif RULES_BEGIN.split(" (")[0] in existing and RULES_END in existing:
        head = existing[:existing.index(RULES_BEGIN.split(" (")[0])]
        tail = existing[existing.index(RULES_END) + len(RULES_END):].lstrip("\n")
        text = head + block + ("\n" + tail if tail else "")
        verb = "updated"
    else:
        text = existing.rstrip("\n") + ("\n\n" if existing.strip() else "") + block
        verb = "appended to"
    os.makedirs(os.path.dirname(os.path.abspath(target_file)), exist_ok=True)
    with open(target_file, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("agent-rules: %s %s" % (verb, target_file))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="checkpoint.py",
        description="Cross-platform helpers for the git-checkpoints skill (no shell, standard library only).",
    )
    ap.add_argument("--version", action="version", version="checkpoint %s" % __version__)
    sub = ap.add_subparsers(dest="cmd", metavar="{commit,gates,release-check,secrets,doctor,draft-path,install-hook,agent-rules}")
    sub.required = True

    c = sub.add_parser("commit", help="lint the message, then git commit -F it",
                       description="Checks, in order: staged changes exist, message lint (--strict --check-fixes, "
                                   ".commit-lint.json), hygiene (dependency dirs, credential files, oversized "
                                   "files), gitleaks if installed; then runs `git commit -F -`. Extra git options go after `--`, e.g. `-- -S`. "
                                   "Refuses --no-verify, -s/--signoff, --trailer and amending a tagged commit.")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("-F", "--file", help="message file ('-' reads stdin)")
    g.add_argument("-m", "--message", help="message text")
    c.add_argument("--if-changes", action="store_true",
                   help="exit 0 without committing when nothing is staged (for automatic checkpoints)")

    gt = sub.add_parser("gates", help="list candidate build/test/lint commands (read-only)")
    gt.add_argument("--json", action="store_true")

    r = sub.add_parser("release-check", help="verify a release (read-only)",
                       description="Stages: pre (before the bump), bump (after editing version files, before "
                                   "committing), final (after the commit and tag).")
    r.add_argument("version", help="the requested version, e.g. 1.4.0 or v1.4.0")
    r.add_argument("--stage", choices=("pre", "bump", "final"), default="pre")
    r.add_argument("--tag", help="tag name (default: v<version>, or <version> if existing tags have no 'v')")
    r.add_argument("--tag-only", action="store_true",
                   help="the tag is the version (e.g. Go modules): skip version-file checks")
    r.add_argument("--json", action="store_true")

    sc = sub.add_parser("secrets", help="scan for secrets with gitleaks (skipped if it is not installed)",
                        description="Scans only what is needed: staged changes by default, commits since the last "
                                    "tag for releases, never the whole history unless --history. Output is "
                                    "redacted and compact. Results for identical content are cached. Exit 0 "
                                    "clean/skipped, 1 leaks or scan error, 2 gitleaks missing with --require.")
    g2 = sc.add_mutually_exclusive_group()
    g2.add_argument("--staged", action="store_true", help="staged changes (default)")
    g2.add_argument("--since-last-tag", action="store_true", help="commits since the latest tag")
    g2.add_argument("--range", metavar="REVS", help="a revision range such as origin/main..HEAD")
    g2.add_argument("--history", action="store_true", help="the full history (slow on big repositories)")
    sc.add_argument("--require", action="store_true", help="exit 2 if gitleaks is not installed")
    sc.add_argument("--gitleaks", metavar="PATH", help="gitleaks binary (default: GITLEAKS_BIN or PATH)")
    sc.add_argument("--config", metavar="FILE", help="gitleaks config (default: .gitleaks.toml if present)")
    sc.add_argument("--baseline", metavar="FILE", help="gitleaks baseline report of known findings")
    sc.add_argument("--timeout", type=int, default=120, metavar="SECONDS", help="give up after this long (default 120)")
    sc.add_argument("--no-cache", action="store_true", help="always scan, even if identical content was clean")
    sc.add_argument("--json", action="store_true")

    sub.add_parser("draft-path", help="print the absolute path of the commit message draft file")

    d = sub.add_parser("doctor", help="check git identity, signing, hooks, gitleaks and config in one call")
    d.add_argument("--json", action="store_true")

    ih = sub.add_parser("install-hook", help="install or remove the commit-msg hook that runs the linter")
    ih.add_argument("--uninstall", action="store_true")
    ih.add_argument("--force", action="store_true", help="replace an existing foreign hook (backed up)")
    ih.add_argument("--repo", default=None, metavar="PATH", help="repository (default: current directory)")

    ar = sub.add_parser("agent-rules", help="write the skill's rules into AGENTS.md, CLAUDE.md, GEMINI.md, ...",
                        description="For agents without a skill loader. Prints the rule block, or writes it "
                                    "idempotently between markers. --vendor copies the skill into the repository "
                                    "so the rules can use repo-relative paths.")
    ar.add_argument("--target", choices=sorted(RULE_TARGETS), help="well-known instruction file in the repo root")
    ar.add_argument("--write", metavar="FILE", help="write to this file instead (e.g. a user-level file)")
    ar.add_argument("--vendor", metavar="DIR", help="copy the skill into DIR (relative to the repo root)")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    commit_lint.use_safe_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: List[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "commit":
            return cmd_commit(a, extra)
        if extra:
            raise CheckpointError("unexpected arguments after '--'")
        handlers = {"gates": cmd_gates, "release-check": cmd_release_check, "secrets": cmd_secrets,
                    "doctor": cmd_doctor, "draft-path": cmd_draft_path, "install-hook": cmd_install_hook,
                    "agent-rules": cmd_agent_rules}
        return handlers[a.cmd](a)
    except CheckpointError as e:
        print("checkpoint: %s" % e, file=sys.stderr)
        return 2


def run_cli() -> None:
    """Entry point: a reader that closes the pipe early (`... | head`) is not an error."""
    try:
        sys.exit(main())
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # silence the flush at shutdown
        except (OSError, ValueError):
            pass
        sys.exit(1)


if __name__ == "__main__":
    run_cli()
