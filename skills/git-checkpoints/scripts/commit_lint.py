#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

# -*- coding: utf-8 -*-
"""commit_lint.py - commit message linter for the git-checkpoints skill.

Checks a commit message against
  * Conventional Commits 1.0.0   https://www.conventionalcommits.org/en/v1.0.0/
  * Linux kernel patch rules     Documentation/process/submitting-patches.rst
    (imperative mood, ~75 column wrapping, the exact `Fixes:` tag format)
  * the house rules of the git-checkpoints skill (no agent attribution
    trailers, bug-fix provenance, explicit body for substantive changes).

Per-repository settings live in `.commit-lint.json` (found by walking up from
the working directory); command-line flags win over the file. See
references/commit-rules.md.

Python 3.8+, standard library only. Exit codes:
  0  message(s) pass          1  lint errors (or warnings with --strict)
  2  usage / input error

Rule ids (see --list-rules and references/commit-rules.md):
  CCnn  Conventional Commits 1.0.0 spec rules   (errors)
  LKnn  Linux-kernel / house rules              (errors or warnings)
"""
from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

DEFAULT_TYPES = (
    "feat", "fix", "docs", "style", "refactor", "perf",
    "test", "build", "ci", "chore", "revert", "security",
)
DEFAULT_MAX_HEADER = 72
DEFAULT_MAX_BODY = 75
DEFAULT_BODY_TYPES = ("feat", "fix", "perf", "security", "revert")

# id -> (default severity, description)
RULES: Dict[str, Tuple[str, str]] = {
    "CC01": ("error", "Header is '<type>[(<scope>)][!]: <description>' (spec #1, #4, #5)"),
    "CC02": ("error", "Type is a noun from the allowed list (spec #1, #15)"),
    "CC03": ("error", "Scope is a non-empty noun in parentheses (spec #4)"),
    "CC04": ("error", "Description is non-empty and follows ': ' with one space (spec #5)"),
    "CC05": ("error", "Blank line between header and body (spec #6)"),
    "CC06": ("error", "Footers are token/value pairs after a blank line (spec #8, #9, #10)"),
    "CC07": ("error", "BREAKING CHANGE is uppercase and has a description (spec #12, #13, #16)"),
    "LK01": ("error", "Header is at most --max-header display columns (kernel: 70-75)"),
    "LK02": ("error", "Header does not end with a period"),
    "LK03": ("warning", "Description is in imperative mood (kernel: 'make xyzzy do frotz')"),
    "LK04": ("warning", "Description starts with a lowercase letter"),
    "LK05": ("error", "Body lines are wrapped at --max-body columns (kernel: 75)"),
    "LK06": ("error", "Fixes: <commit> tag is exactly 'Fixes: <12+ hex sha> (\"<subject>\")' (issue refs like #12 are fine)"),
    "LK07": ("warning", "fix commits name the introducing commit (or say it is unknown)"),
    "LK08": ("warning", "Substantive commit types have a body explaining why"),
    "LK09": ("error", "No Co-authored-by / Signed-off-by trailers (skill rule; off for --range audits)"),
    "LK10": ("error", "No trailing whitespace"),
    "LK11": ("warning", "No consecutive blank lines"),
    "LK12": ("warning", "No 'Generated with <AI tool>' attribution lines"),
    "LK13": ("warning", "Revert commits say 'This reverts commit <sha>.'"),
    "LK14": ("warning", "Fixes: sha exists in the repository and the quoted subject matches (--check-fixes)"),
    "LK15": ("warning", "Type is lowercase (house convention; Conventional Commits is case-insensitive)"),
}

# ---------------------------------------------------------------------------
# data types
# ---------------------------------------------------------------------------


@dataclass
class Options:
    types: Tuple[str, ...] = DEFAULT_TYPES
    scopes: Tuple[str, ...] = ()
    require_scope: bool = False
    max_header: int = DEFAULT_MAX_HEADER
    max_body: int = DEFAULT_MAX_BODY
    body_types: Tuple[str, ...] = DEFAULT_BODY_TYPES
    allow_attribution: bool = False
    strip_comments: bool = False
    comment_char: str = "#"
    ignore: Tuple[str, ...] = ()
    check_fixes: bool = False
    repo_dir: Optional[str] = None


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    line: Optional[int] = None


@dataclass
class LintResult:
    header: str = ""
    findings: List[Finding] = field(default_factory=list)
    skipped: Optional[str] = None

    @property
    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def failed(self, strict: bool) -> bool:
        return bool(self.errors) or (strict and bool(self.warnings))


@dataclass
class Trailer:
    token: str
    sep: str
    value: str
    line: int
    first_line: str
    extra_lines: int = 0


# ---------------------------------------------------------------------------
# patterns and vocabularies
# ---------------------------------------------------------------------------

HEADER_RE = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9_-]*)"
    r"(?:\((?P<scope>[^()]*)\))?"
    r"(?P<bang>!)?"
    r":(?P<rest>.*)$"
)
_SCOPE_ITEM = r"[A-Za-z0-9][A-Za-z0-9._/-]*"
SCOPE_RE = re.compile(r"^%s(?:,\s?%s)*$" % (_SCOPE_ITEM, _SCOPE_ITEM))  # 'api' or 'api,cli' (monorepos)
DEP_SCOPES = frozenset(("deps", "deps-dev", "dev-deps", "dependencies"))  # bumps have no introducing commit
# `Fixes #12`, `Fixes: #12`, `Fixes: org/repo#12`, `Fixes: https://...`, `Fixes: JIRA-12` close an issue; they are
# not the kernel's commit reference
ISSUE_REF = r"(?:#\d+|[\w.-]+/[\w.-]+#\d+|https?://\S+|[A-Z][A-Z0-9]+-\d+)"
ISSUE_REFS_RE = re.compile(r"^%s(?:[,\s]+%s)*$" % (ISSUE_REF, ISSUE_REF))

# Conventional Commits footer: a word token (hyphens instead of whitespace,
# except BREAKING CHANGE) followed by ': ' or ' #' and a value.
TRAILER_RE = re.compile(
    r"^(?P<token>(?i:BREAKING[ -]CHANGE)|[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*)"
    r"(?P<sep>:(?: |$)| #)(?P<value>.*)$"
)
KNOWN_TRAILERS = frozenset((
    "fixes", "closes", "resolves", "refs", "ref", "link", "reviewed-by",
    "reported-by", "tested-by", "acked-by", "suggested-by", "helped-by", "cc",
    "co-authored-by", "signed-off-by", "change-id", "bug", "depends-on",
    "see-also", "reverts", "breaking change", "breaking-change",
))
# trailers that must live in the footer, never glued to body text
ATTRIBUTION = frozenset(("co-authored-by", "signed-off-by"))

FIXES_RE = re.compile(r'^Fixes: (?P<sha>[0-9a-f]{12,64}) \("(?P<subj>.+)"\)$')
UNKNOWN_ORIGIN_RE = re.compile(r"introducing commit unknown", re.I)
REVERTS_RE = re.compile(r"This reverts commit [0-9a-f]{7,64}", re.I)
URL_RE = re.compile(r"https?://\S+")
GENERATED_RE = re.compile(
    r"^\W*generated\s+(?:with|by)\b.*\b(claude|chatgpt|gpt|copilot|gemini|cursor|codex|ai)\b",
    re.I,
)
SKIP_PREFIXES = ("fixup! ", "squash! ", "amend! ")

_PAST_IRREGULAR = frozenset(
    "made ran got took built wrote did went broke found kept left lost sent "
    "gave began drew held saw said told brought caught chose fell felt flew "
    "forgot hid knew led met paid sold spent stood taught thought threw "
    "understood won".split()
)
_ED_OK = frozenset("embed feed seed speed proceed succeed exceed bleed breed need shed shred sled bed red".split())
_ING_OK = frozenset(
    "string spring thing nothing something anything everything sibling ceiling morning evening".split()
)
_NOT_VERBS = frozenset(
    "new broken bug bugfix hotfix wip misc minor small various some more better improved quick "
    "another several".split()
)
_S_OK = frozenset(
    "this its is was as always perhaps alias bias canvas status series analysis basis lens "
    "news bonus focus corpus plus minus versus across whereas various previous bus gas yes".split()
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _strip_comments(text: str, char: str) -> str:
    """Mimic git's cleanup=strip: drop comment lines and everything after the scissors line."""
    scissors = char + " " + "-" * 24 + " >8 "
    out = []
    for line in text.split("\n"):
        if line.startswith(scissors):
            break
        if line.startswith(char):
            continue
        out.append(line)
    return "\n".join(out)


def _non_imperative_reason(word: str) -> Optional[str]:
    """Heuristic only: returns a short reason if `word` is clearly not an imperative verb."""
    w = word.lower()
    if not w.isalpha() or not w.isascii() or word.isupper():
        return None  # non-English words and acronyms are not judged
    if w in _NOT_VERBS:
        return "a noun or adjective, not a verb"
    if w in _PAST_IRREGULAR:
        return "past tense"
    if len(w) > 3 and w.endswith("ed") and w not in _ED_OK:
        return "past tense"
    if len(w) > 5 and w.endswith("ing") and w not in _ING_OK:
        return "a gerund"
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is", "ous")) and w not in _S_OK:
        return "third person"
    return None


def _is_issue_ref(t: "Trailer") -> bool:
    return t.sep == " #" or bool(ISSUE_REFS_RE.match(t.value.strip()))


def _width(text: str) -> int:
    """Display columns: wide East Asian characters count 2, combining marks 0."""
    cols = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        cols += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return cols


def _verify_fixes(sha: str, subject: str, cwd: Optional[str]) -> Optional[str]:
    """Return a problem description for a Fixes: tag, or None (ok / cannot tell)."""
    try:
        def run(args: List[str]):
            return subprocess.run(["git"] + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if run(["rev-parse", "--git-dir"]).returncode != 0:
            return None  # not a repository: nothing to verify against
        found = run(["rev-parse", "--verify", "--quiet", sha + "^{commit}"])
        if found.returncode != 0:
            return "commit %s not found in this repository (shallow clone?)" % sha
        actual = run(["log", "-1", "--format=%s", found.stdout.decode().strip()]).stdout
        actual_subject = actual.decode("utf-8", "replace").strip()
        if actual_subject != subject.strip():
            return 'quoted subject differs from that commit\'s subject ("%s")' % actual_subject
    except OSError:
        return None
    return None


def _skip_reason(header: str) -> Optional[str]:
    if header.startswith("Merge "):
        return "merge commit"
    for p in SKIP_PREFIXES:
        if header.startswith(p):
            return "autosquash commit (%s)" % p.strip()
    return None


def _split_paragraphs(rest: Sequence[Tuple[int, str]]) -> List[List[Tuple[int, str]]]:
    paras: List[List[Tuple[int, str]]] = []
    cur: List[Tuple[int, str]] = []
    for item in rest:
        if item[1].strip():
            cur.append(item)
        elif cur:
            paras.append(cur)
            cur = []
    if cur:
        paras.append(cur)
    return paras


def _parse_footer(par: Sequence[Tuple[int, str]], only_paragraph: bool) -> Optional[List[Trailer]]:
    """Return the trailers if `par` is a footer paragraph, else None.

    Every line must be a `token: value` / `token #value` line or a continuation
    of the previous footer's value (the spec lets values span newlines until the
    next valid token/separator pair). A lone paragraph directly after the header
    only counts as a footer if it holds a well-known trailer, so a body that
    starts with e.g. 'Why: ...' stays a body.
    """
    trailers: List[Trailer] = []
    for lineno, text in par:
        m = TRAILER_RE.match(text)
        if m and (m.group("value").strip() or m.group("token").lower() in KNOWN_TRAILERS):
            trailers.append(Trailer(m.group("token"), m.group("sep"), m.group("value"), lineno, text))
            continue
        if not trailers:
            return None
        prev = trailers[-1]
        prev.extra_lines += 1
        prev.value += "\n" + text.strip()
    if only_paragraph and not any(t.token.lower() in KNOWN_TRAILERS for t in trailers):
        return None
    return trailers


# ---------------------------------------------------------------------------
# the linter
# ---------------------------------------------------------------------------


def lint_message(text: str, o: Optional[Options] = None) -> LintResult:
    o = o or Options()
    res = LintResult()

    ignored = set(o.ignore)
    if o.allow_attribution:
        ignored.update(("LK09", "LK12"))

    def add(rule: str, msg: str, line: Optional[int] = None) -> None:
        if rule not in ignored:
            res.findings.append(Finding(rule, RULES[rule][0], msg, line))

    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if o.strip_comments and o.comment_char:
        text = _strip_comments(text, o.comment_char)
    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        add("CC01", "commit message is empty")
        return res
    header = lines[0]
    res.header = header
    if not header.strip():
        add("CC01", "first line is empty; the header must be on line 1", 1)
        return res

    skip = _skip_reason(header)
    if skip:
        res.skipped = skip
        return res

    for n, line in enumerate(lines, 1):
        if line != line.rstrip():
            add("LK10", "trailing whitespace", n)

    # ---- header -----------------------------------------------------------
    ctype: Optional[str] = None
    scope_names: List[str] = []
    is_revert_form = header.startswith('Revert "') and header.endswith('"')
    if not is_revert_form:
        m = HEADER_RE.match(header)
        if not m:
            if re.match(r"^[A-Za-z][A-Za-z0-9_-]*!\([^()]*\):", header):
                add("CC01", "put the '!' right before the colon: '<type>(<scope>)!: <description>'", 1)
            else:
                add("CC01", "header must be '<type>[(<scope>)][!]: <description>', "
                            "e.g. 'fix(parser): handle empty input'", 1)
        else:
            ctype_raw = m.group("type")
            ctype = ctype_raw.lower()
            if ctype_raw != ctype:
                add("LK15", "type '%s' should be lowercase ('%s') by project convention; the spec treats "
                            "case as insignificant" % (ctype_raw, ctype), 1)
            if ctype not in o.types:
                add("CC02", "type '%s' is not allowed; use one of: %s" % (ctype_raw, ", ".join(o.types)), 1)
            scope = m.group("scope")
            if scope is None:
                if o.require_scope:
                    add("CC03", "a scope is required, e.g. '%s(<scope>): ...'" % ctype, 1)
            else:
                if not scope or not SCOPE_RE.match(scope):
                    add("CC03", "scope '(%s)' must be a noun such as 'parser' or 'api/v2' "
                                "(several: 'api,cli')" % scope, 1)
                else:
                    scope_names = [x.strip().lower() for x in scope.split(",")]
                    allowed_scopes = {s.lower() for s in o.scopes}
                    unknown = [x for x in scope.split(",") if o.scopes and x.strip().lower() not in allowed_scopes]
                    if unknown:
                        add("CC03", "scope '%s' is not allowed; use one of: %s" % (
                            ",".join(unknown), ", ".join(o.scopes)), 1)
            rest = m.group("rest")
            desc = rest.strip()
            if not desc:
                add("CC04", "description is empty", 1)
            elif not rest.startswith(" "):
                add("CC04", "the ':' must be followed by a space", 1)
            elif rest.startswith("  "):
                add("CC04", "use exactly one space after the ':'", 1)
            if desc:
                first = desc.split()[0]
                reason = _non_imperative_reason(first)
                if reason:
                    add("LK03", "'%s' looks like %s; use the imperative (e.g. 'add', 'fix', 'bump')"
                        % (first, reason), 1)
                if first[0].isupper() and first[1:].islower():
                    add("LK04", "description should start lowercase ('%s' -> '%s')"
                        % (first, first[0].lower() + first[1:]), 1)
        if _width(header) > o.max_header:
            add("LK01", "header is %d columns; the limit is %d" % (_width(header), o.max_header), 1)
        if header.rstrip().endswith("."):
            add("LK02", "header must not end with a period", 1)

    # ---- body / footer structure -----------------------------------------
    rest_lines: List[Tuple[int, str]] = [(i + 1, t) for i, t in enumerate(lines) if i > 0]
    if len(lines) > 1 and lines[1].strip():
        add("CC05", "leave one blank line between the header and the body", 2)
    paras = _split_paragraphs(rest_lines)
    footer: List[Trailer] = []
    footer_lines = set()
    if paras:
        parsed = _parse_footer(paras[-1], only_paragraph=len(paras) == 1)
        if parsed:
            footer = parsed
            footer_lines = {ln for ln, _ in paras[-1]}
    body_lines = [(ln, t) for ln, t in rest_lines if ln not in footer_lines]
    has_body = any(t.strip() for _, t in body_lines)

    # ---- footer checks ----------------------------------------------------
    for t in footer:
        key = t.token.lower().replace("-", " ") if t.token.lower().replace("-", " ") == "breaking change" else t.token.lower()
        if key == "breaking change":
            if t.token not in ("BREAKING CHANGE", "BREAKING-CHANGE"):
                add("CC07", "'%s' must be written in uppercase: 'BREAKING CHANGE:'" % t.token, t.line)
            if t.sep not in (": ", " #"):
                add("CC07", "BREAKING CHANGE needs ': ' followed by a description", t.line)
            elif t.sep == " #":
                add("CC07", "BREAKING CHANGE needs ': ' and a description, not ' #'", t.line)
            if not t.value.strip():
                add("CC07", "BREAKING CHANGE needs a description of the break", t.line)
        elif t.sep not in (": ", " #"):
            add("CC06", "footer '%s' must use ': ' or ' #' after the token" % t.token, t.line)
        elif not t.value.strip():
            add("CC06", "footer '%s' has no value" % t.token, t.line)
        if key == "fixes":
            fm = FIXES_RE.match(t.first_line)
            if _is_issue_ref(t):
                pass  # closes an issue (GitHub/GitLab/Jira style): not a commit reference, nothing to check
            elif t.extra_lines:
                add("LK06", "do not split the Fixes: tag across lines", t.line)
            elif not fm:
                add("LK06", 'use: Fixes: <12+ lowercase hex sha> ("<subject of the introducing commit>")', t.line)
            elif o.check_fixes:
                problem = _verify_fixes(fm.group("sha"), fm.group("subj"), o.repo_dir)
                if problem:
                    add("LK14", problem, t.line)
    if not o.allow_attribution:
        for i, line in enumerate(lines, 1):
            m = TRAILER_RE.match(line)
            if m and m.group("token").lower() in ATTRIBUTION:
                add("LK09", "'%s:' trailers are not allowed; assistance is not co-authorship and the "
                            "human committer stays solely responsible" % m.group("token"), i)
            elif GENERATED_RE.match(line):
                add("LK12", "drop the AI-tool attribution line", i)

    # a footer glued onto body text (no blank line) is silently not a footer: flag that mistake only
    if paras and not footer:
        last = paras[-1]
        for idx, (ln, t) in enumerate(last):
            m = TRAILER_RE.match(t)
            if idx and m:
                token = m.group("token").lower().replace("-", " ")
                if token in KNOWN_TRAILERS or m.group("token").lower() in KNOWN_TRAILERS:
                    if not TRAILER_RE.match(last[idx - 1][1]):
                        add("CC06", "footer '%s' must be in its own paragraph, after a blank line"
                            % m.group("token"), ln)

    # ---- body checks ------------------------------------------------------
    in_fence = False
    prev_blank = False
    for ln, t in body_lines:
        stripped = t.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            prev_blank = False
            continue
        blank = not stripped
        if blank and prev_blank and not in_fence and ln > 2:
            add("LK11", "more than one consecutive blank line", ln)
        prev_blank = blank
        if in_fence or blank or _width(t) <= o.max_body:
            continue
        if t[:1] == "\t" or t.startswith("    ") or stripped.startswith(">"):
            continue  # quoted logs, code, replies
        if len(stripped.split()) == 1 and stripped.isascii():
            continue  # a single long token such as a URL or path
        m = TRAILER_RE.match(t)
        if m and len(m.group("value").split()) == 1:
            continue  # 'Link: https://...'
        if _width(URL_RE.sub("", t)) <= o.max_body:
            continue  # only long because of a URL, which must not be broken across lines
        add("LK05", "line is %d columns; wrap the body at %d" % (_width(t), o.max_body), ln)

    explained = has_body or any(
        t.token.lower().replace("-", " ") == "breaking change" and t.value.strip() for t in footer)
    dep_bump = bool(scope_names) and all(n in DEP_SCOPES for n in scope_names)
    if ctype in o.body_types and not explained and not is_revert_form and not dep_bump:
        add("LK08", "'%s' commits should explain why and how it was verified in a body" % ctype, None)
    if ctype == "fix" and not dep_bump:
        has_fixes = any(t.token.lower() == "fixes" and not _is_issue_ref(t) for t in footer)
        unknown = any(UNKNOWN_ORIGIN_RE.search(t) for _, t in body_lines)
        if not has_fixes and not unknown:
            add("LK07", 'add \'Fixes: <sha> ("<introducing subject>")\' or write "introducing '
                        'commit unknown" in the body', None)
    if is_revert_form and not any(REVERTS_RE.search(t) for _, t in body_lines):
        add("LK13", "add 'This reverts commit <sha>.' to the body", None)

    res.findings.sort(key=lambda f: (f.line if f.line is not None else 10 ** 9, f.rule))
    return res


# ---------------------------------------------------------------------------
# input sources
# ---------------------------------------------------------------------------


class InputError(Exception):
    """Bad input (unreadable file, unknown revision, git failure); exit status 2."""


def _validate_rev(value: str, label: str) -> str:
    """Reject revision/range values that Git could interpret as options."""
    if (not value or value.startswith("-") or any(char.isspace() for char in value)
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)):
        raise InputError("invalid %s: %r" % (label, value))
    return value


def _git_messages(args: List[str]) -> List[Tuple[str, str]]:
    cmd = ["git", "log", "--no-merges", "--format=%H%x1f%B%x1e"] + args
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise InputError("cannot run git: %s" % e)
    if p.returncode != 0:
        raise InputError("git log failed: %s" % p.stderr.decode("utf-8", "replace").strip())
    out = []
    for rec in p.stdout.decode("utf-8", "replace").split("\x1e"):
        rec = rec.lstrip("\n")
        if not rec.strip():
            continue
        sha, _, msg = rec.partition("\x1f")
        out.append((sha[:10], msg))
    out.reverse()  # oldest first
    return out


def decode_message(data: bytes) -> str:
    """UTF-8 with or without BOM, or UTF-16 with BOM (what `echo msg > file` writes in Windows PowerShell 5)."""
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8", "replace")


def _read_file(path: str) -> str:
    try:
        if path == "-":
            return decode_message(sys.stdin.buffer.read())
        with open(path, "rb") as fh:
            return decode_message(fh.read())
    except OSError as e:
        raise InputError("cannot read %s: %s" % (path, e))


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------


def _render_text(items, strict: bool, quiet: bool, config_path: Optional[str] = None) -> str:
    out: List[str] = []
    if config_path and not quiet:
        out.append("config: %s" % config_path)
    failed = warned = 0
    for label, res in items:
        bad = res.failed(strict)
        failed += bad
        warned += len(res.warnings)
        if res.skipped:
            if not quiet:
                out.append("skip  %s  (%s)" % (label, res.skipped))
            continue
        if not bad and quiet:
            continue
        subject = res.header if len(res.header) <= 60 else res.header[:57] + "..."
        out.append("%s  %s  %s" % ("FAIL" if bad else "ok  ", label, subject))
        for f in res.findings:
            where = "line %d" % f.line if f.line else "message"
            sev = f.severity if not (strict and f.severity == "warning") else "error*"
            out.append("      %-8s %-7s %s  %s" % (where, sev, f.rule, f.message))
    n = len(items)
    summary = "%d message%s checked, %d failed, %d warning%s" % (
        n, "" if n == 1 else "s", failed, warned, "" if warned == 1 else "s")
    if strict and warned:
        summary += "  (* warning promoted to error by --strict)"
    out.append(summary)
    return "\n".join(out)


def _render_json(items, strict: bool, config_path: Optional[str] = None) -> str:
    return json.dumps({
        "ok": not any(r.failed(strict) for _, r in items),
        "strict": strict,
        "config": config_path,
        "results": [{
            "label": label,
            "header": r.header,
            "skipped": r.skipped,
            "ok": not r.failed(strict),
            "findings": [{"rule": f.rule, "severity": f.severity, "line": f.line, "message": f.message}
                         for f in r.findings],
        } for label, r in items],
    }, indent=2)


def _csv(value: str) -> Tuple[str, ...]:
    return tuple(v.strip() for v in value.split(",") if v.strip())


# ---------------------------------------------------------------------------
# per-repository configuration (.commit-lint.json)
# ---------------------------------------------------------------------------

CONFIG_NAME = ".commit-lint.json"
_LIST_KEYS = ("types", "scopes", "body_types", "ignore", "allow_paths", "block_paths")  # last two: checkpoint.py
_BOOL_KEYS = ("require_scope", "allow_attribution", "strict", "check_fixes")
_INT_KEYS = ("max_header", "max_body", "max_file_mb", "max_files_per_commit",
             "max_lines_per_commit")  # last three: used by checkpoint.py commit


class ConfigError(Exception):
    """Invalid configuration file; exit status 2."""


def find_config(start: str) -> Optional[str]:
    """Walk up from `start` to the repository root looking for .commit-lint.json."""
    d = os.path.abspath(start)
    while True:
        cand = os.path.join(d, CONFIG_NAME)
        if os.path.isfile(cand):
            return cand
        if os.path.exists(os.path.join(d, ".git")):
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def repo_options(repo_dir: str, check_fixes: bool = False) -> Tuple[Options, bool, Optional[str]]:
    """Options for linting commits in `repo_dir`, including .commit-lint.json.

    Returns (options, strict, config_path). Raises ConfigError for a broken config.
    Used by checkpoint.py so its post-commit verification and release check honor the repository config.
    """
    path = find_config(repo_dir)
    conf = load_config(path) if path else {}
    opts = Options(
        types=tuple(t.lower() for t in conf.get("types", DEFAULT_TYPES)),
        scopes=tuple(conf.get("scopes", ())),
        require_scope=conf.get("require_scope", False),
        max_header=conf.get("max_header", DEFAULT_MAX_HEADER),
        max_body=conf.get("max_body", DEFAULT_MAX_BODY),
        body_types=tuple(t.lower() for t in conf.get("body_types", DEFAULT_BODY_TYPES)),
        allow_attribution=conf.get("allow_attribution", False),
        ignore=tuple(sorted(conf.get("ignore", ()))),
        check_fixes=check_fixes or conf.get("check_fixes", False),
        repo_dir=repo_dir,
    )
    return opts, bool(conf.get("strict", False)), path


def load_config(path: str) -> dict:
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError("%s: %s" % (path, e))
    if not isinstance(data, dict):
        raise ConfigError("%s: top level must be a JSON object" % path)
    cfg = {}
    for key, val in data.items():
        if key.startswith("_") or key == "$schema":
            continue  # "_comment": "..." is allowed
        if key in _LIST_KEYS:
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ConfigError("%s: '%s' must be a list of strings" % (path, key))
            if key in ("types", "scopes", "body_types") and not val:
                raise ConfigError("%s: '%s' must not be empty" % (path, key))
        elif key in _BOOL_KEYS:
            if not isinstance(val, bool):
                raise ConfigError("%s: '%s' must be true or false" % (path, key))
        elif key in _INT_KEYS:
            floor = 0 if key in ("max_files_per_commit", "max_lines_per_commit") else 1
            if isinstance(val, bool) or not isinstance(val, int) or val < floor:
                raise ConfigError("%s: '%s' must be a %s integer"
                                  % (path, key, "non-negative" if floor == 0 else "positive"))
        else:
            known = ", ".join(_LIST_KEYS + _BOOL_KEYS + _INT_KEYS)
            raise ConfigError("%s: unknown key '%s' (known: %s)" % (path, key, known))
        cfg[key] = val
    unknown_rules = [r for r in cfg.get("ignore", []) if r not in RULES]
    if unknown_rules:
        raise ConfigError("%s: unknown rule id(s) in 'ignore': %s" % (path, ", ".join(unknown_rules)))
    return cfg


EXAMPLES = """\
examples:
  commit_lint.py --strict msg.txt             lint a message file before 'git commit -F msg.txt'
  commit_lint.py -m 'fix(io): handle EOF'     lint a message given inline
  commit_lint.py --commit HEAD --strict       lint the commit you just made
  commit_lint.py --range origin/main..HEAD    audit every commit on a branch
  git log -1 --format=%B | commit_lint.py -   read the message from stdin

repository config: .commit-lint.json (see references/commit-rules.md), e.g.
  {"types": ["feat", "fix", "docs", "chore"], "require_scope": true, "ignore": ["LK08"]}
"""


def use_safe_output() -> None:
    """Never crash on a console that cannot encode a commit subject (e.g. cp1252 on Windows)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    use_safe_output()
    ap = argparse.ArgumentParser(
        prog="commit_lint.py",
        description="Lint commit messages: Conventional Commits 1.0.0 + Linux-kernel-style rules.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    src = ap.add_argument_group("input (default: --commit HEAD)")
    src.add_argument("file", nargs="?", help="commit message file; '-' reads stdin")
    src.add_argument("-m", "--message", help="commit message given inline")
    src.add_argument("--commit", metavar="REV", help="lint the message of one commit")
    src.add_argument("--range", metavar="REV_RANGE", help="lint every non-merge commit in a range")
    cfg = ap.add_argument_group("configuration (flags override .commit-lint.json)")
    cfg.add_argument("--config", metavar="PATH", help="use this config file instead of searching for %s" % CONFIG_NAME)
    cfg.add_argument("--no-config", action="store_true", help="ignore any %s" % CONFIG_NAME)
    cfg.add_argument("--strict", action="store_true", help="treat warnings as errors")
    cfg.add_argument("--types", type=_csv, default=None, metavar="LIST",
                     help="allowed types, comma separated (default: %s)" % ",".join(DEFAULT_TYPES))
    cfg.add_argument("--scopes", type=_csv, default=None, metavar="LIST",
                     help="restrict scopes to this comma separated list")
    cfg.add_argument("--require-scope", action="store_true", help="every header needs a (scope)")
    cfg.add_argument("--max-header", type=int, default=None, metavar="N",
                     help="max header width in columns (default %d)" % DEFAULT_MAX_HEADER)
    cfg.add_argument("--max-body", type=int, default=None, metavar="N",
                     help="max body line width in columns (default %d)" % DEFAULT_MAX_BODY)
    cfg.add_argument("--body-types", type=_csv, default=None, metavar="LIST",
                     help="types that should have a body (default: %s)" % ",".join(DEFAULT_BODY_TYPES))
    cfg.add_argument("--ignore", type=_csv, default=None, metavar="RULES",
                     help="rule ids to switch off, e.g. LK08,LK03 (see --list-rules)")
    cfg.add_argument("--allow-attribution", action="store_true",
                     help="same as --ignore LK09,LK12 (Co-authored-by / Signed-off-by / 'Generated with')")
    cfg.add_argument("--check-fixes", action="store_true",
                     help="verify that Fixes: shas exist in this repository and the subject matches (LK14)")
    cfg.add_argument("--strip-comments", action="store_true",
                     help="drop '#' comment lines first, as git does for edited messages (used by the hook)")
    cfg.add_argument("--comment-char", default="#", help="comment character (default '#')")
    out = ap.add_argument_group("output")
    out.add_argument("--format", choices=("text", "json"), default="text")
    out.add_argument("-q", "--quiet", action="store_true", help="only print failing messages")
    out.add_argument("--audit-attribution", action="store_true",
                     help="with --range: also report Co-authored-by/Signed-off-by (off by default: history has co-authors)")
    out.add_argument("--list-rules", action="store_true", help="print the rule table and exit")
    ap.add_argument("--version", action="version", version="commit_lint %s" % __version__)
    a = ap.parse_args(argv)

    if a.list_rules:
        for rid, (sev, desc) in RULES.items():
            print("%s  %-7s %s" % (rid, sev, desc))
        return 0

    chosen = [x for x in (a.file, a.message, a.commit, a.range) if x is not None]
    if len(chosen) > 1:
        ap.error("choose one input: FILE, --message, --commit or --range")
    for flag, value in (("FILE", a.file), ("--config", a.config), ("--commit", a.commit),
                        ("--range", a.range)):
        if value is not None and not value.strip():
            ap.error("%s needs a non-empty value" % flag)
    for flag, value in (("--types", a.types), ("--scopes", a.scopes), ("--body-types", a.body_types)):
        if value is not None and not value:
            ap.error("%s needs at least one value" % flag)
    for flag, value in (("--max-header", a.max_header), ("--max-body", a.max_body)):
        if value is not None and value < 1:
            ap.error("%s must be a positive integer" % flag)
    if not a.comment_char or len(a.comment_char) != 1:
        ap.error("--comment-char must be exactly one character")

    config_path: Optional[str] = None
    conf: dict = {}
    try:
        if a.config:
            config_path = a.config
        elif not a.no_config:
            config_path = find_config(os.getcwd())
        if config_path:
            conf = load_config(config_path)
        ignore = set(a.ignore if a.ignore is not None else conf.get("ignore", ()))
        if a.range is not None and not a.audit_attribution and a.ignore is None:
            ignore |= {"LK09", "LK12"}  # those rules police new messages; old history legitimately has co-authors
        bad_ids = sorted(r for r in ignore if r not in RULES)
        if bad_ids:
            raise ConfigError("unknown rule id(s) to ignore: %s" % ", ".join(bad_ids))
    except ConfigError as e:
        print("commit_lint: %s" % e, file=sys.stderr)
        return 2

    def pick(cli, key, default):
        return cli if cli is not None else conf.get(key, default)

    strict = a.strict or conf.get("strict", False)
    opts = Options(
        types=tuple(t.lower() for t in pick(a.types, "types", DEFAULT_TYPES)),
        scopes=tuple(pick(a.scopes, "scopes", ())),
        require_scope=a.require_scope or conf.get("require_scope", False),
        max_header=pick(a.max_header, "max_header", DEFAULT_MAX_HEADER),
        max_body=pick(a.max_body, "max_body", DEFAULT_MAX_BODY),
        body_types=tuple(t.lower() for t in pick(a.body_types, "body_types", DEFAULT_BODY_TYPES)),
        allow_attribution=a.allow_attribution or conf.get("allow_attribution", False),
        strip_comments=a.strip_comments, comment_char=a.comment_char,
        ignore=tuple(sorted(ignore)),
        check_fixes=a.check_fixes or conf.get("check_fixes", False),
        repo_dir=os.getcwd(),
    )

    messages: List[Tuple[str, str]]
    try:
        if a.message is not None:
            messages = [("<message>", a.message)]
        elif a.file is not None:
            messages = [("<stdin>" if a.file == "-" else a.file, _read_file(a.file))]
        elif a.range is not None:
            revs = _validate_rev(a.range, "revision range")
            messages = _git_messages(["--end-of-options", revs])
            if not messages:
                print("commit_lint: no commits in range %s" % revs)
                return 0
        else:
            commit = _validate_rev(a.commit or "HEAD", "commit")
            messages = _git_messages(["-1", "--end-of-options", commit])
            if not messages:
                raise InputError("no such commit: %s" % commit)
    except InputError as e:
        print("commit_lint: %s" % e, file=sys.stderr)
        return 2

    items = [(label, lint_message(text, opts)) for label, text in messages]
    if a.format == "json":
        print(_render_json(items, strict, config_path))
    else:
        print(_render_text(items, strict, a.quiet, config_path))
    return 1 if any(r.failed(strict) for _, r in items) else 0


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
