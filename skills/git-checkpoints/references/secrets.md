# Secret scanning with gitleaks

If [gitleaks](https://github.com/gitleaks/gitleaks) is installed, the skill uses it
automatically; if not, secret scans are skipped with a one-line note (never an
error). `<skill>` is the folder that contains `SKILL.md`.

```sh
python3 <skill>/scripts/checkpoint.py secrets                    # staged changes (default)
python3 <skill>/scripts/checkpoint.py secrets --since-last-tag   # commits since the latest tag
python3 <skill>/scripts/checkpoint.py secrets --range origin/main..HEAD
python3 <skill>/scripts/checkpoint.py secrets --history          # everything (slow; only on request)
python3 <skill>/scripts/checkpoint.py doctor                     # is gitleaks found? which version?
```

`checkpoint.py commit` runs the staged scan by itself after the message lint and
before `git commit`; you only run `secrets` directly for the release scan or an audit.

## What "efficient" means here

| Technique | Why |
|---|---|
| Scan **only what is about to change**: the staged diff for a commit, commits since the last tag for a release | Time scales with the change, not the repository. The full history is scanned only with `--history` |
| Skip instantly when nothing is staged | No scan process is started |
| **Cache clean results** keyed by the staged tree hash (`git write-tree`) and base `HEAD` tree, or the revision list, plus the scanner identity (absolute path, size, mtime) and digests of every configuration source: `--config`, `GITLEAKS_CONFIG`, inline `GITLEAKS_CONFIG_TOML`, `.gitleaks.toml`, `.gitleaksignore`, `--baseline` | `secrets` followed by `commit` on the same content scans once. Moving `HEAD` to a different tree while keeping the index (for example `git reset --soft`), replacing the binary, editing a config or adding an ignore entry invalidates old results. Leaks and errors are never cached. The cache is `<git-dir>/checkpoint-secrets-cache.json` (never tracked); `--no-cache` bypasses it |
| Bare `--redact` (100% on every 8.x) and a JSON report summarised to rule, `file:line`, commit and fingerprint | Secret values never reach the agent's context, logs or terminal scrollback; output stays a few lines long |
| One scan per checkpoint, hard `--timeout` (default 120 s) | A hung scan cannot stall the session, and a timeout is reported as *not verified*, never as clean |
| Version-aware command choice, with a capability probe of the actual subcommand | Old releases lack `--baseline-path`, `--no-banner` or `--no-color`, and 8.0 can accept an unknown flag and exit 0 — probing `<subcommand> --help` prevents both a wrong scan and a false "clean" |

## gitleaks versions and commands

| Version | Staged scan | Range/history scan | Notes |
|---|---|---|---|
| 8.0 – 8.18.x | `protect --staged` | `detect --log-opts` | `detect`/`protect` are the visible commands; aliases stay functional in later releases |
| 8.19.x | `protect --staged` | `detect --log-opts` | 8.19.0 has a known regression; use 8.19.1+. These releases **ignore** `git --staged`, so the skill does not use it |
| 8.20+ and 9.x | `git --staged` | `git --log-opts` | The modern commands; `--pre-commit` is also available |
| Unknown (source build) | `git --staged`, then `protect --staged` if gitleaks says "unknown command" | `git --log-opts`, then `detect --log-opts` | Capability detection decides the flags |
| Older than 8.0 | not used | not used | Reported as unavailable, so a commit proceeds only when gitleaks was optional |

The skill never relies on the deprecated aliases being present forever, and never
uses `--redact=100`: the typed form starts in 8.18.1, while bare `--redact` means
100% on every 8.x. `--no-banner` is used from 8.13, `--no-color` from 8.16.2, and
`--baseline-path` from 8.13, but only when the subcommand advertises them (8.15.1,
for example, has no `--no-color`).

Merge commits normally produce no diff in `git log -p`, which would hide a secret
resolved in a merge. Every range scan therefore passes `-m` inside `--log-opts`.

## Exit codes and states

| State | `secrets` exit | `commit` |
|---|---|---|
| clean / nothing to scan / gitleaks not installed | 0 | proceeds |
| leaks found | 1 | **refuses; nothing is committed** |
| scan error or timeout (bad config, crash) | 1 | **refuses; nothing is committed** |
| gitleaks missing and `--require` given | 2 | — |

gitleaks itself exits 1 on errors, so the skill asks it to use exit code 99 for
"leaks found" to tell the two apart. `--require` makes a missing scanner a hard
error (exit 2) instead of a skip.

If a pre-commit hook changes the staged tree during the commit, `commit` re-scans
the resulting commit; a hook that adds a secret (or content the hygiene rules
refuse) leaves a commit that exists but is reported untrusted — do not push it.

## When the scan finds something

1. **Do not commit it.** `git restore --staged <file>`, then remove the secret from
   the file: read it from an environment variable or a secret store, or use a
   placeholder in examples and fixtures.
2. Tell the user to **rotate the credential** if it was ever pushed, shared or pasted
   anywhere; assume a pushed secret is compromised.
3. If the secret is already in a **local, unpushed** commit, ask the user before
   touching history; never rewrite published history or a commit that carries a tag.
4. **False positive?** That is the user's decision. They can add the finding's
   *fingerprint* (printed in the output) to `.gitleaksignore`, add an allowlist to
   `.gitleaks.toml`, or mark a line with a `gitleaks:allow` comment. Land that as its
   own checkpoint. The agent does not bypass the scan and `commit` offers no switch
   for it.

## Configuration

gitleaks resolves its configuration in this order: `--config` (pass it to
`secrets`), `GITLEAKS_CONFIG` (a file path), `GITLEAKS_CONFIG_TOML` (inline TOML,
8.24.3+), then `.gitleaks.toml` in the repository root; `.gitleaksignore` in the
root lists accepted fingerprints. There is no `GITLEAKS_ENABLE_RULES` or
`GITLEAKS_DISABLE_RULES`; use the config file (or `--enable-rule` on newer
releases). Use `--baseline <report.json>` to ignore findings that already existed
when scanning was introduced. `GITLEAKS_BIN` or `--gitleaks PATH` points at a
binary that is not on `PATH`.

For human commits, gitleaks' own pre-commit integration gives the same protection:
`gitleaks git --pre-commit --staged` on 8.20+, `gitleaks protect --staged` on
older releases. This skill's `commit-msg` hook only lints messages.
