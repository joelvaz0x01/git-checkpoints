# git-checkpoints

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/gen.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/gen.md)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/socket.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/socket.md)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/snyk.json)](https://github.com/joelvaz0x01/git-checkpoints/blob/badges/security/audits/snyk.md)

An agent-neutral skill for recording work as small, reviewable Git commits.

The skill teaches an agent to plan a commit series, stage only the change that
belongs in each commit (whole files, selected hunks, or selected lines), write a
Conventional Commits 1.0.0 message with Linux-kernel-style details, run the
project's gates, scan staged changes for secrets with gitleaks when it is
installed, and create annotated version tags only for releases the user asked for.
It works the same from Claude, OpenCode, Codex, Cursor, Copilot, Gemini, aider or
a plain script.

## Requirements

- Python 3.8+ (standard library only; no network)
- Git
- Optional: [gitleaks](https://github.com/gitleaks/gitleaks) 8.x for secret scans

The helpers never prompt and never modify anything outside the repository and
its git directory. They print plain text and exit `0` ok, `1` check failed, or
`2` usage/environment error.

## Platform support

The helpers are standard-library Python plus git and do not depend on a POSIX
shell. The workflow uses one command per step, so it works in bash, zsh,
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

Copy or symlink `skills/git-checkpoints/` into your agent's skills directory, or
make a repository self-sufficient:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py agent-rules --vendor tools/git-checkpoints --target agents
```

Then ask the agent to checkpoint, commit, save progress, or make a release. The
full procedure is in [`skills/git-checkpoints/SKILL.md`](skills/git-checkpoints/SKILL.md).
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

## Releases

Publishing a GitHub release for a tag such as `v1.0.0` runs
[`.github/workflows/release.yml`](.github/workflows/release.yml). The job checks
the annotated tag with `release-check`, builds `git-checkpoints-v1.0.0.zip` from
`skills/` only, writes a SHA-256 checksum, and attaches both to the release.
Repository files outside `skills/` (tests, workflows, this README) are never
packaged. The release commit still follows the skill's own procedure in
[`references/release.md`](skills/git-checkpoints/references/release.md).

## Security audits

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs after
changes under `skills/`, weekly, and on demand. It reads the Gen Agent Trust
Hub, Socket and Snyk results published by [skills.sh](https://www.skills.sh)
and writes one badge and one Markdown report per provider to the `badges`
branch; each badge above links to its report.

The three providers cannot be run locally: Gen Agent Trust Hub only scans its
own catalogue, and Socket and Snyk need account tokens, so skills.sh is the
scan engine. Audits are asynchronous, so a new skill can show a grey `pending`
badge for a minute or two while the job waits for the result. A `fail` verdict
is a result, not a CI error: it turns the badge red and the workflow still
succeeds.

### Renaming the repository or adding skills

skills.sh indexes a skill by `owner/repo` plus its `skills/<slug>/SKILL.md`.
The workflow and the badges take the source from `GITHUB_REPOSITORY`, so a
rename only needs the badge URLs in this README updated; skills.sh may keep the
old listing and install counts until it reindexes. Author requests to hide,
redirect or correct a listing go through a pull request to
[`vercel-labs/skills`](https://github.com/vercel-labs/skills), as described on
[skills.sh/contact](https://skills.sh/contact). A second skill under
`skills/<slug>/` is indexed separately, so it needs its own badges and its own
security job run.

## Layout

```text
skills/git-checkpoints/           the installable skill (SKILL.md, scripts, references, agents)
  scripts/checkpoint.py           the command line: parses arguments and dispatches
  scripts/checkpoint_commit.py    commit: message gate, hygiene, secret scan, then git
  scripts/checkpoint_gates.py     gates: find candidate project commands (read-only)
  scripts/checkpoint_release.py   release-check: version sources, changelog, stages
  scripts/checkpoint_secrets.py   secrets: gitleaks selection, cache and redaction
  scripts/checkpoint_agents.py    doctor, draft-path, install-hook, agent-rules
  scripts/checkpoint_common.py    shared git, file and report helpers
  scripts/commit_lint.py          the commit message linter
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
