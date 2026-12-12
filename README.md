# git-checkpoints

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

## Layout

```text
skills/git-checkpoints/   the installable skill (SKILL.md, scripts, references, agents)
tests/                    the skill's test suite; not copied by --vendor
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
