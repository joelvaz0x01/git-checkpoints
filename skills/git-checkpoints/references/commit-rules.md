# Commit message rules enforced by `scripts/commit_lint.py`

`<skill>` below is the folder containing this skill's `SKILL.md`.

Sources:

- **Conventional Commits 1.0.0** — https://www.conventionalcommits.org/en/v1.0.0/
  (the latest stable version)
- **Linux kernel** `Documentation/process/submitting-patches.rst` — imperative
  mood, ~75 column wrapping, the exact `Fixes:` tag format and bug-introducing
  commit guidance.
- **House rules** of the git-checkpoints skill (attribution trailers,
  bug-fix provenance).

Run `python3 <skill>/scripts/commit_lint.py --list-rules` for the live table.
Severity: **error** fails the lint; **warning** fails only with `--strict`
(agents run with `--strict`, so for them warnings are errors too).

## Message anatomy

```
<type>[(<scope>)][!]: <description>      <- header, line 1
                                          <- blank line
<body paragraph 1>                        <- human-readable prose wrapped at
                                             75 columns; house style opens
                                             with `Why: ` (a plain body is
                                             also valid)
                                          <- blank line
<body paragraph 2>                        <- separate why, what changed and
                                             verification with blank lines
                                          <- blank line
<token>: <value>                          <- footers (last paragraph)
BREAKING CHANGE: <what breaks>
Fixes: <12+ hex sha> ("<subject of the introducing commit>")
```

Write the body for a human reader, like README and CHANGELOG prose: clear
sentences in short paragraphs separated by blank lines (real line breaks), not
one dense block. Keep the Conventional Commits 1.0.0 structure intact: one
blank line after the header, body paragraphs separated by blank lines, and a
blank line before any footers.

## Conventional Commits 1.0.0 rules (all errors)

| Id | Rule | Spec item |
|---|---|---|
| CC01 | Header has the shape `type[(scope)][!]: description`; message is not empty | 1, 4, 5 |
| CC02 | Type is a noun from the allowed list (`feat fix docs style refactor perf test build ci chore revert security`; change with `--types`); the spec treats case as insignificant, so uppercase is only a house-style warning (LK15) | 1, 14, 15 |
| CC03 | Scope, if present, is a non-empty noun (`parser`, `api/v2`); several are written `api,cli` (monorepo style, used widely although the spec does not define it). `--require-scope` / `--scopes a,b` tighten it | 4 |
| CC04 | Description is non-empty and follows `: ` with exactly one space | 5 |
| CC05 | One blank line between header and body | 6, 7 |
| CC06 | Footers are `Token: value` or `Token #value` lines in the last paragraph, after a blank line; tokens use `-` instead of spaces; the separator is `: ` or ` #`; values are non-empty and may continue over newlines until the next valid footer token/separator | 8, 9, 10 |
| CC07 | `BREAKING CHANGE` (or `BREAKING-CHANGE`) is uppercase and has a description; `!` before the colon is the alternative marker | 11, 12, 13, 15, 16 |

For kernel-style `Fixes:` tags, name the commit that introduced the bug. If
`git blame` lands on a commit that only moved the code, trace the bug to the
older commit; if a later commit exposed an older bug, tag both; if several
commits introduced the same bug separately, add one `Fixes:` trailer for each.
Do not tag commits that are only suspected. The linter accepts multiple
well-formed `Fixes:` footers and `--check-fixes` verifies each one.

Item 2 and 3 (`feat` for features, `fix` for bug fixes) are about meaning and
cannot be checked mechanically. Item 14 allows types beyond `feat`/`fix`, which
is why the type list is configurable.

## Linux kernel and house rules

| Id | Sev | Rule | Origin |
|---|---|---|---|
| LK01 | error | Header ≤ 72 display columns (`--max-header`; wide CJK characters count 2) | kernel: summary ≤ 70–75 |
| LK02 | error | Header has no trailing period | kernel / common practice |
| LK03 | warning | Description is imperative: "add", not "added", "adds", "adding", and not a noun/adjective such as "new" or "broken". A **heuristic on the first word only**; non-ASCII words are never judged. Non-English projects should `ignore` it | kernel: "describe your changes in imperative mood" |
| LK04 | warning | Description starts lowercase (acronyms and `CMake`-style names are fine) | kernel subject style |
| LK05 | error | Body lines ≤ 75 display columns (`--max-body`). Exempt: indented (4 spaces / tab) text, `>` quotes, fenced code, single long ASCII tokens such as URLs, `Link: <url>` lines, lines that are only long because of a URL, all footers | kernel: wrap at 75 |
| LK06 | error | A `Fixes:` commit reference is exactly `Fixes: <12–64 lowercase hex> ("<subject>")`, on one line. Issue references (`Fixes #12`, `Fixes: #12`, `Fixes: org/repo#12`, a URL, `JIRA-12`) close an issue instead and are accepted | kernel: Fixes tag |
| LK07 | warning | `fix` commits carry a `Fixes: <sha> ("…")` trailer for each introducing commit (an issue reference does not count), or say "introducing commit unknown" in the body. Dependency bumps (scope `deps`, `deps-dev`, `dev-deps`, `dependencies`) are exempt | skill: bug-fix provenance |
| LK08 | warning | `feat fix perf security revert` commits have a body (a `BREAKING CHANGE:` footer counts; dependency bumps are exempt); `--body-types` changes the list | skill: body states why |
| LK09 | error | No `Co-authored-by:` / `Signed-off-by:` trailers (`--ignore LK09` or `--allow-attribution` lifts this for humans who sign off). **Off by default for `--range` audits**, because existing history legitimately has co-authors (`--audit-attribution` turns it on) | skill: assistance is not co-authorship |
| LK10 | error | No trailing whitespace | git hygiene |
| LK11 | warning | No two consecutive blank lines | git hygiene |
| LK12 | warning | No "Generated with <AI tool>" lines | skill: same reason as LK09 |
| LK13 | warning | `Revert "…"` messages say `This reverts commit <sha>.` | kernel / git convention |
| LK14 | warning | With `--check-fixes`: the `Fixes:` sha exists in this repository and the quoted subject equals that commit's subject (a shallow clone can trigger a false alarm; outside a repository nothing is checked) | kernel: Fixes tag |
| LK15 | warning | The type is lowercase (`Feat:` → `feat:`). Conventional Commits itself is case-insensitive; this is the project's readability convention | house style |

## Special cases

- **Skipped, not linted:** merge commits (`Merge …`) and autosquash commits
  (`fixup! `, `squash! `, `amend! `).
- **`Revert "<subject>"`** (git's default revert header) is accepted as a valid
  header; the conventional form `revert: <description>` is accepted too.
- **A body that starts with `Why: …`** is still a body: a lone paragraph right
  after the header only counts as a footer if it contains a well-known trailer
  (`Fixes`, `Closes`, `Refs`, `Link`, `Reviewed-by`, `BREAKING CHANGE`, …).
  The `Why:` label is house style, not a required trailer; a plain body is also
  valid.
- **Message encodings:** message files may be UTF-8, UTF-8 with BOM, UTF-16 with BOM (what `echo msg > file` writes in Windows PowerShell 5) or use CRLF line endings; all are decoded to the same clean text, and `checkpoint.py commit` commits the cleaned message.
- **Footers only where they belong:** a known footer (such as `Fixes:`,
  `Closes:`, `Reviewed-by:` or `BREAKING CHANGE:`) glued directly onto body
  text (no blank line) is flagged (CC06) because it silently is not a footer.
  Such lines in their own paragraph earlier in the body, as in GitHub squash
  merges, are left alone.
- **Footer values may span lines:** a line after a footer that is not itself a
  valid `Token: value` or `Token #value` line continues the previous footer's
  value, indented or not, as the specification's footer parsing requires.
- **`feat!(scope):`** is rejected with a precise hint: the `!` goes right before the colon, `feat(scope)!:`.
- **Editor comments:** with `--strip-comments` (used by the installed hook)
  `#` lines and everything after git's scissors line are ignored, like git does.
  When linting a file you will pass to `git commit -F`, do not use the flag —
  `-F` keeps `#` lines.

## Configuration: `.commit-lint.json`

Put it at the repository root (it is found by walking up from the working
directory and stops at the repository root). Command-line flags override it;
`--no-config` ignores it; `--config PATH` names another file. All keys are
optional; unknown keys or wrong types make the linter exit with status 2, and
keys starting with `_` are ignored (use `"_comment"`).

```json
{
  "_comment": "Team conventions",
  "types": ["feat", "fix", "docs", "refactor", "test", "chore", "revert"],
  "scopes": ["api", "cli", "parser"],
  "require_scope": true,
  "max_header": 72,
  "max_body": 75,
  "body_types": ["feat", "fix"],
  "ignore": ["LK03", "LK08"],
  "check_fixes": true,
  "strict": false,
  "allow_attribution": false,
  "max_file_mb": 5,
  "max_files_per_commit": 20,
  "max_lines_per_commit": 800,
  "allow_paths": ["vendor/node_modules/*"],
  "block_paths": ["*.secret"]
}
```

| Key | Meaning | Default |
|---|---|---|
| `types` | allowed commit types | `feat fix docs style refactor perf test build ci chore revert security` |
| `scopes` | allowed scopes (empty = any noun) | any |
| `require_scope` | every header needs `(scope)` | false |
| `max_header`, `max_body` | width limits in display columns | 72, 75 |
| `body_types` | types that should have a body (LK08) | `feat fix perf security revert` |
| `ignore` | rule ids to switch off, e.g. `["LK03"]` | none |
| `check_fixes` | verify `Fixes:` shas (LK14) | false |
| `strict` | warnings fail too | false |
| `allow_attribution` | same as ignoring LK09 and LK12 | false |
| `max_file_mb` | `checkpoint.py commit` refuses staged files larger than this (hygiene guard; the linter ignores it) | 5 |
| `max_files_per_commit`, `max_lines_per_commit` | `checkpoint.py commit` warns above these reviewable sizes (0 disables a warning) | 20, 800 |
| `allow_paths` | globs the hygiene guard lets through, e.g. a vendored `node_modules` or a test `.pyc` | none |
| `block_paths` | extra globs the hygiene guard refuses | none |

`checkpoint.py commit` always lints with `--strict --check-fixes`; use `ignore` for
any rule the project does not want, rather than relaxing the whole run.

### Hygiene guard (`checkpoint.py commit`)

Before committing, `commit` refuses staged files that should never be checkpointed
whatever their content: dependency and cache directories (`node_modules/`, `__pycache__/`,
`.venv/`, `venv/`, `.tox/`, `.mypy_cache/`, `.pytest_cache/`, `.gradle/`, `.terraform/`),
credential-bearing files (`.env`, `.env.*` except `.example/.sample/.template/.dist`,
`id_rsa`/`id_ed25519` and friends, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `.netrc`, `.pgpass`,
`terraform.tfstate*`), bytecode and OS metadata (`*.pyc`, `.DS_Store`, `Thumbs.db`), and anything
over `max_file_mb`. Deletions are always allowed. This guard is filename- and
size-based: it catches common credential-bearing files (a `.env` with a plain
database password, a dependency tree, a 60 MB dump) but does not scan file
content for secrets. Public certificates (`*.pem`) and `id_rsa.pub` are not refused.

## Using the linter

```sh
python3 <skill>/scripts/commit_lint.py --strict msg.txt                    # a message file
python3 <skill>/scripts/commit_lint.py --strict -m 'fix(io): handle EOF'   # inline
python3 <skill>/scripts/commit_lint.py --commit HEAD --strict              # the commit you just made
python3 <skill>/scripts/commit_lint.py --range origin/main..HEAD           # audit a branch
python3 <skill>/scripts/commit_lint.py --format json msg.txt               # machine-readable
python3 <skill>/scripts/commit_lint.py --list-rules                        # live rule table
```

Exit status: `0` pass, `1` lint failure, `2` usage, input or config error.

For the agent flow prefer `python3 <skill>/scripts/checkpoint.py commit -F <draft>`, which
lints and commits in one call and refuses unsafe git options (see `SKILL.md` §3).
Write the draft to the absolute path from `python3 <skill>/scripts/checkpoint.py draft-path`;
`commit` warns if `-F` points elsewhere and does not remove that other file.

Optional enforcement for everyone who commits in a repository:

```sh
python3 <skill>/scripts/checkpoint.py install-hook              # copies the linter into the hooks dir, adds commit-msg
python3 <skill>/scripts/checkpoint.py install-hook --uninstall
COMMIT_LINT_ARGS="--strict --require-scope" git commit ...
```

The hook carries its own copy of `commit_lint.py`, so it keeps working if this
skill folder moves, and it reads `.commit-lint.json` like everything else.
`git commit --no-verify` bypasses it, so it is a convenience for humans, not the
agent's gate (the agent lints itself and never uses `--no-verify`).

Self-tests: `python3 -m unittest discover -s tests -p "test_*.py"` from the repository root.
