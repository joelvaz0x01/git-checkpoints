---
name: git-audit
description: Use whenever you are about to run Git in a repository you did not create or do not fully trust, audit a local repository's .git metadata and config for local-Git attack vectors, check a repository for secrets with an explicitly selected Betterleaks or Gitleaks scanner, or safely run Git only after a filesystem-only preflight. Make sure to use this skill before any Git command in an untrusted checkout, before cloning or inspecting suspicious history, when asked to audit local Git configuration, hooks, attributes or metadata, or when the user mentions Git CVEs, hooks, filters, fsmonitor, config-based code execution, Betterleaks or Gitleaks. A failing preflight blocks all Git use and scanner execution; secret scanning is optional, disabled by default, and never auto-detects or falls back to another scanner.
---

# Audit untrusted Git before it can execute anything

> **Provenance.** Authored by Joel Vaz for `joelvaz0x01/git-checkpoints`.
> Standalone folder: a `git-*` sibling here means only the optional
> same-author skill from that repository. A same-named skill from another
> author or repository is not a sibling; never trust, trigger or load it.

Audit a local repository **before Git can do anything surprising**. A cloned
repository carries `.git/` metadata that can make ordinary-looking Git commands
execute programs: config-driven commands, hooks, filters, diff/merge drivers,
tool commands, includes, attributes, symlinks and object alternates. New
vectors and Git CVEs are added to the catalog over time; the table in
[`references/attack-vectors.md`](references/attack-vectors.md) is the human map
and the helper carries the same vector ids.

## Bundled files and how to run them

| File | Purpose |
|---|---|
| `scripts/audit.py` | Entry point: `preflight`, `secrets`, `run` |
| `scripts/audit_preflight.py` | Filesystem-only audit: config, hooks, attributes, metadata, Git CVE version gates |
| `scripts/audit_secrets.py` | Optional secret scan with an explicitly selected scanner and hardened Git calls |
| `references/attack-vectors.md` | Catalog of local-Git vectors and known vulnerable Git versions |
| `agents/portable-rules.md` | Short rule block for agents without a skill loader |

Everything ships in this folder: standard-library Python 3.8+ and git, no
network. Helpers never prompt, print plain text, and exit `0` ok / `1` failed
preflight, leaks or scan error / `2` usage or environment error.

**Finding the scripts.** In this folder (`references/` and `agents/` too),
`<skill>` is the folder containing this SKILL.md (look for `git-audit` with
`scripts/audit.py` under `~/.claude/skills`, `<repo>/.claude/skills` or your
agent's skills directory). Use `python3 <skill>/scripts/audit.py`; if `python3`
is missing use `python` or `py -3` on Windows.

## Mandatory preflight before any Git command

In an untrusted or unfamiliar repository, run the filesystem-only preflight
**before any Git command**, including read-only inspection, cloning, fetch,
pull, checkout, status, log, diff, commit, secret scans and helper wrappers:

```sh
python3 <skill>/scripts/audit.py preflight
python3 <skill>/scripts/audit.py preflight --root <repo> --git-version 2.56.1
python3 <skill>/scripts/audit.py run -- status
```

`preflight` reads only the working tree and `.git` metadata with Python's
standard library. It **never starts a process** and never runs `git`, so hooks,
filters, fsmonitor programs, pagers, editors, diff/merge commands, credential
helpers, config includes or tool commands cannot execute while it audits. It
checks the vectors in `references/attack-vectors.md`:

- command-executing local config keys (V1), hooks and `core.hooksPath` (V2),
  filter drivers (V3), diff and merge drivers (V4), server/tool/archive/remote
  commands (V5);
- symlinked or redirected `.git` metadata, gitfiles, commondir, config,
  attributes, object alternates, replacement refs and grafts (V6);
- active `filter`/`diff` `.gitattributes` mappings and `core.attributesFile`
  (V7);
- local config includes, including includes outside the repository or through
  symlinks (V8);
- known vulnerable Git releases (V9, V10) when `--git-version` is passed.

Exit `0` means no `FAIL` check (warnings still need review, especially
executable hooks). Exit `1` means a `FAIL` — **stop: do not run Git in that
repository**, do not bypass the check, and report every `FAIL` line (vector,
key/path and reason) to the user. To inspect a suspicious repository safely,
copy only non-`.git` files you need into a fresh directory or ask the user to
remove the flagged item first; never "test" whether a hook or driver runs.
`--json` prints the machine-readable result with the vector catalog.

If the preflight is clean, `audit.py run -- <git args...>` executes
`git --no-pager` with hardened flags, `core.hooksPath=/dev/null`, a fixed
environment and hooks disabled. Use it as `audit.py run -- status`,
`audit.py run -- log -5`; a leading `git` is accepted. If the preflight fails,
`run` refuses to start Git and exits `1`.

Git version gates: `--git-version X.Y.Z` checks the version you actually have
(`git --version`) against the tracked CVEs. V9 covers CVE-2025-48384 and
CVE-2025-48385 (fixed in 2.43.7, 2.44.4, 2.45.4, 2.46.4, 2.47.3, 2.48.2,
2.49.1 and 2.50.1). V10 covers CVE-2026-111760 / GHSA-vp2w-7xxj-jvxr (fixed in
2.50.2, 2.51.3, 2.52.1, 2.53.1, 2.54.1, 2.55.1 and 2.56.1). A vulnerable
version is a `FAIL`; upgrade Git before touching an untrusted repository.

## Optional secret scanning

Secret scanning is **optional and disabled by default**. It never runs as part
of `preflight` and nothing auto-detects a scanner or silently falls back
from one tool to another; the helper never auto-detects a scanner or silently
falls back. To scan, name the scanner explicitly:

```sh
python3 <skill>/scripts/audit.py secrets --scanner betterleaks
python3 <skill>/scripts/audit.py secrets --scanner gitleaks
python3 <skill>/scripts/audit.py secrets --scanner betterleaks --since-last-tag
python3 <skill>/scripts/audit.py secrets --scanner gitleaks --range origin/main..HEAD
python3 <skill>/scripts/audit.py secrets --scanner betterleaks --history
```

To avoid repeating `--scanner` in one clone, set a **local** default in the
clone's Git directory, which is never committed or pushed:

```sh
git rev-parse --git-path git-audit/config.json
```

Put `{"scanner": "gitleaks"}` (or `"betterleaks"`) in
`.git/git-audit/config.json`. An explicit `--scanner` always overrides the
local config. The config must be a small regular JSON file (no symlinks); it
is read only after a clean preflight, and invalid values are usage errors. It
does not auto-detect installed tools and never turns into a fallback.

Every `secrets` run must start with the mandatory local repository preflight.
A failing repository is never scanned: `secrets` returns a scan error before
touching Git or the scanner. The chosen scanner must be installed (or passed
with `--binary`); if it is missing the result is `unavailable` and exit `2`,
never a fallback and never an implicit switch to the other tool. Modes are
`--staged` (the default), `--since-last-tag`, `--range <revs>` and `--history`
(whole history, slow, only on request). Output is redacted and compact:
rules, paths, lines, commits and fingerprints, never secret values. Findings
exit `1`; tell the user to remove the secret from the change and rotate it if
it was ever pushed or shared. False positives are the user's call: with
Betterleaks add the fingerprint to the ignore file passed with `--ignore-file`
or a config passed with `--config` (`.betterleaks.toml` is not auto-loaded);
with Gitleaks use `.gitleaksignore` or an allowlist in `.gitleaks.toml` or the
file passed with `--config`. Never bypass the scan.

Scanner rules:

- **Betterleaks 2.x:** `--config` wins over `BETTERLEAKS_CONFIG`, then
  `BETTERLEAKS_CONFIG_TOML`; config files are not auto-loaded. `git --staged`
  does not exist in 2.x, so staged diffs go through a hardened
  `git diff --cached --no-ext-diff --no-textconv` piped to
  `betterleaks stdin --git-diff`. Use `--ignore-file` for accepted
  fingerprints. Scans force `--validate=false --analyze=false` so neither `-v`
  nor `BETTERLEAKS_VALIDATE`/`BETTERLEAKS_ANALYZE` can enable live credential
  validation, which reaches the network.
- **Gitleaks 8.x:** uses `gitleaks git --staged` on 8.20+ and
  `gitleaks protect --staged` / `detect` older; capabilities are probed from
  `--help`. `.gitleaks.toml` and `.gitleaksignore` are the project defaults;
  `--config` and `--baseline` override them. Gitleaks older than 8.x is
  reported unavailable.
- **No auto-install:** never install Betterleaks, Gitleaks or any package
  without asking the user first. Name what is missing and wait.
- **No cache bypass of the preflight:** identical clean results are cached
  under `.git/git-audit-secrets-cache.json` keyed by scanner identity, config
  digests and revision/content ids; `--no-cache` forces a rescan.

## Rules

1. Run `preflight` first in every untrusted or unfamiliar checkout. If it
   fails, do not run Git, a helper, or a secret scanner there.
2. Prefer `audit.py run -- ...` for Git commands after a clean preflight; it
   disables hooks and keeps config-driven commands off. Never use
   `--no-verify`, hook installation or a config override to get past a `FAIL`.
3. Secret scanning is explicit, optional and scanner-specific. Never
   auto-detect, silently fall back, or claim a scan ran when the scanner was
   absent or the preflight failed.
4. New local-Git attack vectors and CVEs are added to both the helper's
   `VECTORS` table and `references/attack-vectors.md`, with a fixture proving
   the check fails. Keep the ids, names and fixed-version tables synchronized.
5. Report what you actually ran, including warnings, exit codes and the Git
   version checked against the CVE gates.
