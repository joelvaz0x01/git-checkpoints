# Using this skill from any code agent

The skill is plain Markdown plus standard-library Python 3.8+ and git. The
`SKILL.md` front matter (`name`, `description`) is the format of agents that load
skills automatically; every other agent can use the same procedure through its
instruction file. Nothing else differs: the commands are identical.

## What the skill assumes of the agent

- It can run a command and read its exit status and text output.
- It can write a file (the commit message draft, and a release notes file with
  `release-notes --output`).
- It does **not** need: a TTY, interactive prompts (there are none), network access,
  a specific shell (no pipes, heredocs or `&&` in any documented command), colour
  (output is plain text, safe on narrow consoles), or a tool named in any particular way.

Output is human-readable by default; `--json` is available on `gates`,
`release-check`, `secrets`, `doctor` and `commit_lint.py`.

## Exit codes (all commands)

| Code | Meaning |
|---|---|
| 0 | success (including "nothing to do" and "gitleaks not installed") |
| 1 | a check failed: lint error, leaks, release-check `FAIL`, missing/empty release notes, commit refused or failed |
| 2 | usage, environment or configuration error (not a repository, bad flag, bad config, `--require` without gitleaks) |

## Getting the rules into an agent that has no skill loader

```sh
python3 <skill>/scripts/checkpoint.py agent-rules --target agents       # repo AGENTS.md
python3 <skill>/scripts/checkpoint.py agent-rules --target claude       # repo CLAUDE.md
python3 <skill>/scripts/checkpoint.py agent-rules --target gemini       # repo GEMINI.md
python3 <skill>/scripts/checkpoint.py agent-rules --target copilot      # .github/copilot-instructions.md
python3 <skill>/scripts/checkpoint.py agent-rules --target cursor       # .cursor/rules/git-checkpoints.mdc
python3 <skill>/scripts/checkpoint.py agent-rules --target aider        # CONVENTIONS.md
python3 <skill>/scripts/checkpoint.py agent-rules --write ~/some/user-level/file.md
python3 <skill>/scripts/checkpoint.py agent-rules                       # just print the block
```

The block is a short (about 40 lines) rule list that points at the full skill; it is
written between `<!-- git-checkpoints:begin -->` / `<!-- git-checkpoints:end -->`
markers, so re-running updates it in place and leaves the rest of the file alone.
The file names above are the commonly used locations; check your agent's
documentation if it reads instructions from somewhere else and use `--write`.

By default the block contains the **absolute path** of this skill folder, which is right
for user-level files and machine-local setups. For a repository shared by a team:

```sh
python3 <skill>/scripts/checkpoint.py agent-rules --vendor tools/git-checkpoints --target agents
```

copies the skill (scripts without tests, references, `agents/`, `SKILL.md`) into the repository and
writes repo-relative paths. Commit `tools/git-checkpoints/` and the instruction file
(as a `chore:` checkpoint) so everyone, human or agent, gets the same behaviour.
Updating means re-running the command from a newer copy of the skill.

## Environment facts an agent should check once (`doctor`)

`python3 <skill>/scripts/checkpoint.py doctor` reports, in one call:

- **Git identity** missing → commits will fail; ask the user, never invent one.
- **Signing** (`commit.gpgsign`, `tag.gpgsign`) → a passphrase prompt blocks a
  non-interactive agent; check the key is unlocked or ask the user.
- Whether a `commit-msg` hook, `.commit-lint.json`, a pre-commit framework config,
  gitleaks (and which command generation) and project docs are present.

## PowerShell

Verified with real PowerShell 7.7 (on Linux): `tests/git-checkpoints/test_powershell.ps1` drives the whole
flow the way a PowerShell agent would (`python3 tests/git-checkpoints/test_powershell.py` runs it when `pwsh` is
installed; the tests live next to the skill, not inside it). It covers paths with spaces and non-ASCII characters, drafts written with
`Set-Content -Encoding utf8` / `utf8BOM`, `Out-File -Encoding unicode` (UTF-16, what Windows
PowerShell 5 writes for `>`), `Out-File`, `>`, CRLF here-strings and line-by-line `Add-Content`,
inline `-m` with quotes and non-ASCII text, `$LASTEXITCODE` (0 ok, 1 refused, 2 usage), the
`--json` output through `ConvertFrom-Json`, and the gitleaks scan.

- **Get the draft path from `checkpoint.py draft-path`** and write the message there with any
  cmdlet. It is absolute on purpose: .NET APIs such as `[IO.File]::WriteAllText` resolve
  relative paths against the *process* directory, not PowerShell's current location
  (`Set-Location` does not change it), so the relative path that `git rev-parse --git-path`
  prints can land in the wrong directory, or in another repository's `.git`. `commit -F`
  warns if the file is not that draft path and leaves the other file in place.
- **Check `$LASTEXITCODE`.** `checkpoint.py commit` exits 1 when a check refuses the commit
  (lint, hygiene, secrets, hook). With `$PSNativeCommandUseErrorActionPreference = $true`
  (PowerShell 7.4+) that becomes a terminating error: catch it or switch the preference off.
- **Prefer `-F <draft>` for multi-line messages.** `-m` works for short one-liners.
- **No `&&` needed or used** (Windows PowerShell 5.1 does not have it); every command is one call.
  Use `python`, or `py -3`, if `python3` does not exist.
- **Not verified:** Windows PowerShell 5.1 itself and Windows. Its other quirks (native-argument
  quoting of embedded double quotes, stderr lines turning into error records under
  `$ErrorActionPreference = 'Stop'` when you add `2>&1`) could not be run on Linux; the file
  encodings it produces are covered above.

## Things a harness can get in the way of

- **Automatic attribution.** Some harnesses append `Co-authored-by:` or "Generated
  with …" to commits. Turn that off for the repository; `checkpoint.py commit` rejects
  such messages (`LK09`/`LK12`).
- **Commit tools that bypass the helper.** A harness-level "commit" action that does not
  go through `checkpoint.py commit` also skips the lint and the secrets scan. Prefer the
  helper; if a different mechanism must be used, run `commit_lint.py --strict` and
  `checkpoint.py secrets` first.
- **Windows.** Use `python` or `py -3` where `python3` does not exist. The helper
  never needs a POSIX shell itself; git runs the optional `commit-msg` hook through
  its own bundled `sh`.
