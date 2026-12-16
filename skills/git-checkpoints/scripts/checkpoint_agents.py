#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""Setup helpers: draft-path, doctor, install-hook and agent-rules."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys

import commit_lint
from checkpoint_common import DOC_FILES, CheckpointError, Report, finish, git, read_text, toplevel
from checkpoint_secrets import find_gitleaks, gitleaks_style, gitleaks_version

HERE = os.path.dirname(os.path.abspath(__file__))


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
        return finish(rep, a.json)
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
    docs = [d for d in DOC_FILES if os.path.isfile(os.path.join(root, d))]
    if docs:
        rep.info("project docs", ", ".join(docs))
    return finish(rep, a.json)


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
    if a.vendor is not None and not a.vendor.strip():
        raise CheckpointError("--vendor needs a directory")
    if a.write is not None and not a.write.strip():
        raise CheckpointError("--write needs a file path")
    root = None
    if a.vendor or (a.target and not a.write):
        root = toplevel()
    if a.vendor:
        dest = os.path.normpath(os.path.join(root, a.vendor))
        real_root, real_dest = os.path.realpath(root), os.path.realpath(dest)
        root_key, dest_key = os.path.normcase(real_root), os.path.normcase(real_dest)
        try:
            inside = os.path.commonpath([root_key, dest_key]) == root_key
        except ValueError:  # different drives on Windows
            inside = False
        if not inside or dest_key == root_key:
            raise CheckpointError("--vendor must name a directory inside the repository (not %s)" % a.vendor)
        skill_key = os.path.normcase(os.path.realpath(skill_root))
        try:
            overlap = os.path.commonpath([skill_key, dest_key]) in (skill_key, dest_key)
        except ValueError:  # different drives on Windows
            overlap = False
        if overlap:
            raise CheckpointError("--vendor %s overlaps the skill folder; choose a directory outside %s"
                                  % (a.vendor, os.path.basename(skill_root)))
        if os.path.exists(dest) and not os.path.isdir(dest):
            raise CheckpointError("--vendor %s exists and is not a directory" % a.vendor)
        try:
            shutil.copytree(skill_root, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "__pycache__", "test_*.py", ".git"))
        except OSError as e:
            raise CheckpointError("cannot vendor into %s: %s" % (a.vendor, e))
        skill_path = os.path.relpath(dest, root).replace(os.sep, "/")
        print("agent-rules: vendored the skill into %s (not committed; commit it if the team should share it)" % dest)
    else:
        skill_path = skill_root.replace(os.sep, "/")
    block = "%s\n%s\n%s\n" % (RULES_BEGIN, template.replace("{{SKILL}}", skill_path).strip(), RULES_END)
    if a.write is not None:
        target_file = a.write
    elif a.target:
        target_file = os.path.join(root, RULE_TARGETS[a.target])
    else:
        target_file = None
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
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target_file)), exist_ok=True)
        with open(target_file, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except OSError as e:
        raise CheckpointError("cannot write %s: %s" % (target_file, e))
    print("agent-rules: %s %s" % (verb, target_file))
    return 0


def add_parser(sub) -> None:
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
    dest = ar.add_mutually_exclusive_group()
    dest.add_argument("--target", choices=sorted(RULE_TARGETS),
                      help="well-known instruction file in the repo root")
    dest.add_argument("--write", metavar="FILE",
                      help="write to this file instead (e.g. a user-level file)")
    ar.add_argument("--vendor", metavar="DIR", help="copy the skill into DIR (relative to the repo root)")
