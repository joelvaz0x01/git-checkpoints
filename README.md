# git-checkpoints

Agent-neutral skills for Git work that has to be reviewable afterwards: one for
recording changes as small commits, one for integrating branches deliberately.
Both are standard-library Python plus core Git; neither needs a forge account,
an API token or the network.

## Skills

| Skill | What it does |
|---|---|
| [`git-checkpoints`](skills/git-checkpoints/SKILL.md) | Plans a commit series, stages only the change that belongs in each commit, writes a Conventional Commits 1.0.0 message, runs the project's gates, scans staged content for secrets, and tags a release only when asked. |
| [`git-merge`](skills/git-merge/SKILL.md) | Chooses the merge shape, previews conflicts with `git merge-tree`, resolves them path by path, refuses to commit leftover markers, and verifies that the branch is actually integrated. |

They work from Claude, OpenCode, Codex, Cursor, Copilot, Gemini, aider or a plain
script. Each skill is self-contained: copy or symlink its folder into your
agent's skills directory.

## Requirements

- Python 3.8+ (standard library only; no network)
- Git 2.38+ for the merge conflict preview (`git merge-tree --write-tree`); the
  rest of `git-merge` works on older Git and says what it skipped
- Optional: [gitleaks](https://github.com/gitleaks/gitleaks) 8.x for secret scans

The helpers never prompt and never modify anything outside the repository and
its git directory. They print plain text and exit `0` ok, `1` check failed, or
`2` usage/environment error.

## Platform support

The helpers are standard-library Python plus git and do not depend on a POSIX
shell. The workflows use one command per step, so they work in bash, zsh,
PowerShell and cmd.

| Platform | What has been verified |
|---|---|
| Linux | Full suite, real gitleaks 8.x, and the PowerShell 7 end-to-end flow |
| macOS | Not run in this repository; only portable Python and POSIX git are used |
| Windows | PowerShell 7 flow tested on Linux; actual Windows and Windows PowerShell 5.1 are not yet verified. The code handles UTF-8/UTF-16 drafts, CRLF, quoted paths, and `python`/`py -3` |

The only platform-specific pieces are optional: the `commit-msg` hook uses
`sh` (Git for Windows provides it), and gitleaks must be installed for secret
scanning.

## Use

### git-checkpoints

Make a repository self-sufficient, then ask the agent to checkpoint, commit,
save progress, or make a release:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py agent-rules --vendor tools/git-checkpoints --target agents
```

The full procedure is in [`skills/git-checkpoints/SKILL.md`](skills/git-checkpoints/SKILL.md).
For an agent without a skill loader, see
[`references/other-agents.md`](skills/git-checkpoints/references/other-agents.md).

Manual helpers:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py doctor
python3 skills/git-checkpoints/scripts/checkpoint.py gates
python3 skills/git-checkpoints/scripts/checkpoint.py draft-path
python3 skills/git-checkpoints/scripts/checkpoint.py commit -F <draft>
python3 skills/git-checkpoints/scripts/checkpoint.py secrets --since-last-tag
python3 skills/git-checkpoints/scripts/checkpoint.py release-check 1.4.0 --stage pre
```

### git-merge

Ask the agent to merge a branch, land a topic branch, bring `main` into the
current branch, or resolve a conflict; it follows
[`skills/git-merge/SKILL.md`](skills/git-merge/SKILL.md).

```sh
python3 skills/git-merge/scripts/merge_guard.py doctor
python3 skills/git-merge/scripts/merge_guard.py preflight <ref>
python3 skills/git-merge/scripts/merge_guard.py conflicts
python3 skills/git-merge/scripts/merge_guard.py check
python3 skills/git-merge/scripts/merge_guard.py continue
python3 skills/git-merge/scripts/merge_guard.py verify <ref>
```

`preflight` is read-only: it reports the merge base, the divergence and every
path whose merge would conflict, without touching the worktree or the index.

## Releases

Publishing a GitHub release for a tag such as `v1.0.0` runs
[`.github/workflows/release.yml`](.github/workflows/release.yml). The job checks
the annotated tag with `release-check`, builds `git-checkpoints-v1.0.0.zip` from
`skills/` only (both skill folders sit at the archive root), writes a SHA-256
checksum, and attaches both to the release. Repository files outside `skills/`
(tests, workflows, this README) are never packaged. The release commit still
follows the skill's own procedure in
[`references/release.md`](skills/git-checkpoints/references/release.md).

## Security audits

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs after
changes under `skills/`, weekly, and on demand. It finds every folder under
`skills/` that has a `SKILL.md`, audits each one separately, and writes one
badge and one Markdown report per provider to the `badges` branch, under
`security/badges/<skill>/` and `security/audits/<skill>/`. Each badge links to
its own report.

### git-checkpoints

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/gen.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-checkpoints/gen.md)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/socket.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-checkpoints/socket.md)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/snyk.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-checkpoints/snyk.md)

### git-merge

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/gen.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-merge/gen.md)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/socket.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-merge/socket.md)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/snyk.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/git-merge/snyk.md)

The three providers cannot be run locally: Gen Agent Trust Hub only scans its
own catalogue, and Socket and Snyk need account tokens, so skills.sh is the
scan engine. Audits are asynchronous, so a new skill can show a grey `pending`
badge for a minute or two while the job waits for the result. A `fail` verdict
is a result, not a CI error: it turns the badge red and the workflow still
succeeds.

### Renaming the repository or adding skills

skills.sh indexes a skill by `owner/repo` plus its `skills/<slug>/SKILL.md`. The
workflow, the audit matrix and the badges all take the source from
`GITHUB_REPOSITORY` and the folder list from `tools/package_skills.py
--list-skills`, so a rename only needs the badge URLs in this README updated;
skills.sh may keep the old listing and install counts until it reindexes. Author
requests to hide, redirect or correct a listing go through a pull request to
[`vercel-labs/skills`](https://github.com/vercel-labs/skills), as described on
[skills.sh/contact](https://skills.sh/contact). A new skill under
`skills/<slug>/` is audited automatically; add a subsection with its three
badges above so readers can find the reports.

## Layout

```text
skills/git-checkpoints/           record work as small, reviewable commits
  scripts/checkpoint.py           the command line: parses arguments and dispatches
  scripts/checkpoint_commit.py    commit: message gate, hygiene, secret scan, then git
  scripts/checkpoint_gates.py     gates: find candidate project commands (read-only)
  scripts/checkpoint_release.py   release-check: version sources, changelog, stages
  scripts/checkpoint_secrets.py   secrets: gitleaks selection, cache and redaction
  scripts/checkpoint_agents.py    doctor, draft-path, install-hook, agent-rules
  scripts/checkpoint_common.py    shared git, file and report helpers
  scripts/commit_lint.py          the commit message linter
skills/git-merge/                 integrate branches deliberately and verify it
  scripts/merge_guard.py          doctor, preflight, conflicts, check, continue, abort, verify
  references/conflicts.md         conflict kinds, markers, rerere, merge drivers
  references/strategies.md        fast-forward, --no-ff, squash and strategy options
  references/verification.md      what to run on a merged tree, and how to read it
tools/                            release packaging and audit badge helpers
tests/                            the suite; one file per command or concern, fixtures in support.py
```

## Tests

From the repository root:

```sh
python3 -m unittest discover -s tests -p "test_*.py"
```

The suite is hermetic: it writes only to temporary directories, disables the
user's git config, and skips the real-gitleaks tests unless `GITLEAKS_TEST_BIN`
is set or `gitleaks` is on `PATH`. The PowerShell end-to-end test runs when
`pwsh` 7+ is installed (set `PWSH_BIN` to choose one).

## License

See [LICENSE](LICENSE).
