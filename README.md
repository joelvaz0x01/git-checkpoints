# git-checkpoints

Agent skills for Git work that stays reviewable: small verified commits,
deliberate merges and rebases, offline history transfer, evidence-based history
reads, and recovery when a command hides or removes work.

Each skill is a standalone folder with instructions, reference notes and a
standard-library Python helper. The helpers drive core Git, never prompt, need
no forge account or token, and do not use the network. They exit `0` on success,
`1` when a check fails, and `2` for a usage or environment error.

## Skills

| Skill | Purpose |
|---|---|
| [git-audit](skills/git-audit/SKILL.md) | Audit a local repository's `.git` metadata and config before Git runs, run Git only after a filesystem-only preflight, and optionally scan for secrets with an explicitly selected Betterleaks or Gitleaks scanner. |
| [git-bisect](skills/git-bisect/SKILL.md) | Find the first bad commit with `git bisect`, custom terms, `skip`, logs, replay, and `git bisect run`. |
| [git-bundle](skills/git-bundle/SKILL.md) | Create, verify, inspect, clone, fetch, and unbundle Git bundles for offline transfer or backup. |
| [git-checkpoints](skills/git-checkpoints/SKILL.md) | Plan commits, write and lint Conventional Commits 1.0.0 messages, run gates, and prepare releases. |
| [git-cherry-pick](skills/git-cherry-pick/SKILL.md) | Cherry-pick commits and ranges or revert published commits, including merge commits. |
| [git-history](skills/git-history/SKILL.md) | Search history with pickaxe queries, follow renames, blame a line range, and compare revisions. |
| [git-merge](skills/git-merge/SKILL.md) | Preview merge conflicts, choose a merge shape, resolve conflicts, and verify the branch is integrated. |
| [git-patch](skills/git-patch/SKILL.md) | Export patches, verify them before applying, apply series with `git am`, and gate conflict recovery. |
| [git-rebase](skills/git-rebase/SKILL.md) | Plan and verify a rebase, including `--onto`, `--keep-base`, merges, and `--update-refs`. |
| [git-recover](skills/git-recover/SKILL.md) | Find unreachable commits, blobs, and files, then rescue them without moving `HEAD`. |
| [git-remote](skills/git-remote/SKILL.md) | Inspect remotes, fetch with prune, control publish authorization and pull/push strategies, optionally manage the remote online until stopped, repair tracking, and verify rewrites before `--force-with-lease`. |
| [git-stash](skills/git-stash/SKILL.md) | Plan and inspect stashes, verify an apply, and refuse to drop work that is not retained. |
| [git-undo](skills/git-undo/SKILL.md) | Snapshot work and choose safely between restore, reset, revert, clean, and branch-pointer changes. |
| [git-worktree](skills/git-worktree/SKILL.md) | Add, inspect, lock, repair, remove, and prune linked worktrees without losing detached work. |

## Install

Install from [skills.sh](https://skills.sh/joelvaz0x01/git-checkpoints):

```sh
npx skills add joelvaz0x01/git-checkpoints
npx skills add joelvaz0x01/git-checkpoints --skill git-merge
```

Each published skill is also a standalone folder, so copying or symlinking
`skills/<name>/` into an agent's skills directory works. This repository
symlinks `.agents/skills/<name>` to each published skill so a checkout works
without installation.

## Requirements

- Python 3.8 or newer (standard library only).
- Git 2.46+ (the helpers use `git config get`/`set`; merge conflict previews
  with `git merge-tree --write-tree` and `git rebase --update-refs` need
  2.38+). Newer features are detected when used:
  `git-worktree repair` (2.29+), `--orphan` worktrees (2.42+), relative
  worktree paths (2.48+), `--empty=drop|keep|stop` for cherry-pick and revert
  (2.45+), `git am --empty`, `git blame --ignore-rev` (2.23+), `git restore`
  and `git switch` (2.23+), `git stash show --include-untracked` (2.32+) or
  `push --staged` (2.35+), and `git log --follow=merges` plus automatic
  `.git-blame-ignore-revs` handling (2.98+). Helpers report missing features.
- Optional: [Betterleaks](https://github.com/betterleaks/betterleaks) 2.x or
  [gitleaks](https://github.com/gitleaks/gitleaks) 8.x for `git-audit` secret
  scans. The scanner must be named with `--scanner betterleaks` or
  `--scanner gitleaks`; nothing is auto-detected and there is no fallback.

## Usage

Ask an agent to perform the task; it loads the matching skill from its
description. To run a helper directly:

```sh
python3 skills/<skill>/scripts/<helper>.py doctor
```

### git-audit

Helper: `skills/git-audit/scripts/audit.py`.

```sh
python3 skills/git-audit/scripts/audit.py preflight
python3 skills/git-audit/scripts/audit.py preflight --json
python3 skills/git-audit/scripts/audit.py run -- status --short
python3 skills/git-audit/scripts/audit.py secrets --scanner betterleaks --since-last-tag
python3 skills/git-audit/scripts/audit.py secrets --scanner gitleaks --staged
```

`preflight` reads `.git` metadata and the working tree using only Python and
never starts Git, hooks, filters, external diff/merge drivers, fsmonitor
programs or config-driven commands. It covers the local-Git attack vectors in
`skills/git-audit/references/attack-vectors.md`: config command execution,
hooks, filter and diff/merge drivers, tool command settings, metadata escapes,
attributes filters, config includes, and known local-Git CVEs checked against
the Git version. `run` refuses a failing repository before executing Git, then
uses hardened flags and disables hooks. `secrets` is disabled by default and
selects its scanner only from `--scanner` or a local
`.git/git-audit/config.json`; it always preflights first, redacts output, scopes
scans to staged changes or the requested range, and caches clean results per
scanner identity and configuration.

### git-bisect

Helper: `skills/git-bisect/scripts/bisect_guard.py`.

```sh
python3 skills/git-bisect/scripts/bisect_guard.py doctor
python3 skills/git-bisect/scripts/bisect_guard.py plan <bad> [<good>...]
python3 skills/git-bisect/scripts/bisect_guard.py plan --first-parent <bad> <good>
python3 skills/git-bisect/scripts/bisect_guard.py check
python3 skills/git-bisect/scripts/bisect_guard.py verify
python3 skills/git-bisect/scripts/bisect_guard.py verify <expected-bad>
```

The helper does not start or reset a bisect and does not run test commands; use
`git bisect run <argv...>` directly and isolate untrusted history.

### git-bundle

Helper: `skills/git-bundle/scripts/bundle_guard.py`.

```sh
python3 skills/git-bundle/scripts/bundle_guard.py doctor
python3 skills/git-bundle/scripts/bundle_guard.py plan --all
python3 skills/git-bundle/scripts/bundle_guard.py plan main v1.0
python3 skills/git-bundle/scripts/bundle_guard.py plan old..new
python3 skills/git-bundle/scripts/bundle_guard.py verify repo.bundle
```

`plan` lists exported refs and prerequisites. `verify` checks prerequisites in
the current repository and rejects symlinked or non-regular bundle paths.

### git-checkpoints

Use for commits, checkpoints, savepoints, and releases. To make a repository
self-sufficient for an agent without a skill loader:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py agent-rules --vendor tools/git-checkpoints --target agents
```

Common commands:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py doctor
python3 skills/git-checkpoints/scripts/checkpoint.py gates
python3 skills/git-checkpoints/scripts/checkpoint.py draft-path
python3 skills/git-checkpoints/scripts/checkpoint.py commit -F <draft>
python3 skills/git-checkpoints/scripts/checkpoint.py release-check 1.4.0 --stage pre
python3 skills/git-checkpoints/scripts/checkpoint.py release-notes 1.4.0 --output <notes file>
```

`release-check` requires a non-empty changelog section for the version. A first
release (no earlier version tag) has only Added and Security notes; Changed,
Fixed, and Removed sections are rejected because there is no previous release
to compare against. `release-notes` extracts the complete version section for a GitHub
Release description. Pushing a version tag that points to a commit on `master`
runs [`.github/workflows/release.yml`](.github/workflows/release.yml), which
publishes that section through the GitHub REST API without `gh` or a
third-party action. It then runs the latest `skills` CLI in an isolated job
with a temporary home and project and no repository credentials to install
every published skill except the internal `git-upstream`, so skills.sh indexes
all of them, including newly added skills not yet named in a release.

Write commit messages to the path printed by `draft-path`; `commit -F` warns
about other files and leaves them in place. For secret scanning or an
untrusted repository, the optional same-author `git-audit` skill runs a
mandatory filesystem-only preflight and requires an explicit scanner choice
(`--scanner` or a local `.git/git-audit/config.json` default).
See [git-checkpoints](skills/git-checkpoints/SKILL.md) and
[using the skill without a loader](skills/git-checkpoints/references/other-agents.md).

### git-cherry-pick

Helper: `skills/git-cherry-pick/scripts/pick_guard.py`.

```sh
python3 skills/git-cherry-pick/scripts/pick_guard.py doctor
python3 skills/git-cherry-pick/scripts/pick_guard.py plan <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py plan --revert <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py check
python3 skills/git-cherry-pick/scripts/pick_guard.py verify <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py verify --revert <rev>...
```

`plan` flags merge commits, empty patches, patches already in `HEAD`, and
overlapping uncommitted paths. `check` gates `--continue`, and `verify` proves
each commit is in `HEAD` by patch-id.

### git-history

Helper: `skills/git-history/scripts/history_guard.py`.

```sh
python3 skills/git-history/scripts/history_guard.py doctor
python3 skills/git-history/scripts/history_guard.py find 'retry limit' --path src/client.py
python3 skills/git-history/scripts/history_guard.py find 'retry_.*limit' --regex --all
python3 skills/git-history/scripts/history_guard.py blame src/client.py --rev HEAD --lines 10,20
python3 skills/git-history/scripts/history_guard.py range main topic --limit 50
```

The helper is read-only: it does not check out, rewrite, write files, or access
the network.

### git-merge

Helper: `skills/git-merge/scripts/merge_guard.py`.

```sh
python3 skills/git-merge/scripts/merge_guard.py doctor
python3 skills/git-merge/scripts/merge_guard.py preflight <ref>
python3 skills/git-merge/scripts/merge_guard.py conflicts
python3 skills/git-merge/scripts/merge_guard.py check
python3 skills/git-merge/scripts/merge_guard.py continue
python3 skills/git-merge/scripts/merge_guard.py verify <ref>
python3 skills/git-merge/scripts/merge_guard.py abort
```

`preflight` reports the merge base, divergence, and conflicting paths without
touching the worktree or index.

### git-patch

Helper: `skills/git-patch/scripts/patch_guard.py`.

```sh
python3 skills/git-patch/scripts/patch_guard.py doctor
python3 skills/git-patch/scripts/patch_guard.py plan HEAD~2
python3 skills/git-patch/scripts/patch_guard.py plan base..topic
python3 skills/git-patch/scripts/patch_guard.py plan --root --limit 10
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch patches/0002-feat-two.patch
python3 skills/git-patch/scripts/patch_guard.py check
```

`plan` names commits `git format-patch` would export. `verify` inspects mailbox
patches and raw diffs in apply order; `check` gates `git am --continue` while
unmerged paths or conflict markers remain.

### git-rebase

Helper: `skills/git-rebase/scripts/rebase_guard.py`.

```sh
python3 skills/git-rebase/scripts/rebase_guard.py doctor
python3 skills/git-rebase/scripts/rebase_guard.py plan
python3 skills/git-rebase/scripts/rebase_guard.py status
python3 skills/git-rebase/scripts/rebase_guard.py check
python3 skills/git-rebase/scripts/rebase_guard.py continue
python3 skills/git-rebase/scripts/rebase_guard.py verify --expect 4
```

`plan` lists commits to replay, flags commits already upstream, and notes paths
changed on both sides. `verify` checks containment, commit count, duplicate
patches, and leftover rebase state.

### git-recover

Helper: `skills/git-recover/scripts/recover.py`.

```sh
python3 skills/git-recover/scripts/recover.py doctor
python3 skills/git-recover/scripts/recover.py lost --limit 10
python3 skills/git-recover/scripts/recover.py show <sha>
python3 skills/git-recover/scripts/recover.py rescue <sha>
python3 skills/git-recover/scripts/recover.py blobs
python3 skills/git-recover/scripts/recover.py file <sha> <path> --to recovered/<name>
python3 skills/git-recover/scripts/recover.py verify recover/<sha> --matches <sha>
```

`lost` checks both the reflog and `fsck`, because a reset-away commit can
remain named by the reflog. No helper command moves `HEAD` or overwrites files.

### git-remote

Helper: `skills/git-remote/scripts/remote_guard.py`.

```sh
python3 skills/git-remote/scripts/remote_guard.py doctor
python3 skills/git-remote/scripts/remote_guard.py inspect
python3 skills/git-remote/scripts/remote_guard.py plan fetch origin
python3 skills/git-remote/scripts/remote_guard.py plan pull --ff-only
python3 skills/git-remote/scripts/remote_guard.py plan pull --rebase origin main
python3 skills/git-remote/scripts/remote_guard.py plan push origin feature
python3 skills/git-remote/scripts/remote_guard.py plan push --rewrite origin feature
python3 skills/git-remote/scripts/remote_guard.py verify origin feature
python3 skills/git-remote/scripts/remote_guard.py verify --rewrite origin feature --expect <oid>
python3 skills/git-remote/scripts/remote_guard.py online status
python3 skills/git-remote/scripts/remote_guard.py online enable
python3 skills/git-remote/scripts/remote_guard.py online fetch origin
python3 skills/git-remote/scripts/remote_guard.py online pull --ff-only
python3 skills/git-remote/scripts/remote_guard.py online push origin feature
python3 skills/git-remote/scripts/remote_guard.py online disable
```

The doctor, inspect, plan and verify commands are read-only: they never fetch,
pull, push, prune, write files, or reach the network. `git-remote` also owns the
publish gate: a local commit does not authorize a push, and a request covers
only the named remote and branch. Optional online management is opt-in: ask the
user whether they want git-remote to manage local remote state and the online
remote, then run `online enable` only after an explicit yes. While the local
marker is enabled, `online fetch`, `online pull` and `online push` run the same
gates and then execute until the user asks to stop, when `online disable` ends
the standing permission. Online state lives only in the clone's local Git
metadata, never in project files; check it with `online status`. `plan pull`
requires an explicit strategy and refuses a dirty tree, in-progress operation,
missing or gone upstream, or unresolved
divergence. `plan push` uses an explicit refspec and `-u` on a first push,
blocks non-fast-forward pushes, and prints a pinned `--force-with-lease` command
only after `--rewrite` checks pass.
### git-stash

Helper: `skills/git-stash/scripts/stash_guard.py`.

```sh
python3 skills/git-stash/scripts/stash_guard.py doctor
python3 skills/git-stash/scripts/stash_guard.py plan --include-untracked
python3 skills/git-stash/scripts/stash_guard.py list
python3 skills/git-stash/scripts/stash_guard.py show 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py verify 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py check --drop 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py check --clear
```

`verify` compares the worktree with all paths touched by the entry, including
its untracked-files commit. `check --drop` passes only when the entry is in
`HEAD` or currently applied.

### git-undo

Helper: `skills/git-undo/scripts/undo_guard.py`.

```sh
python3 skills/git-undo/scripts/undo_guard.py doctor
python3 skills/git-undo/scripts/undo_guard.py snapshot --name before-reset
python3 skills/git-undo/scripts/undo_guard.py snapshots
python3 skills/git-undo/scripts/undo_guard.py check --discard
python3 skills/git-undo/scripts/undo_guard.py check --rewrite HEAD~1
python3 skills/git-undo/scripts/undo_guard.py verify --head <sha> --clean --contains <sha>
```

`snapshot` records tracked worktree and index state under `refs/undo/`.
`check --discard` refuses while uncommitted work exists; `check --rewrite`
refuses commits contained in a remote-tracking ref or tag. The helper does not
run `reset`, `restore`, `revert`, `clean`, `switch`, or `checkout`.

### git-worktree

Helper: `skills/git-worktree/scripts/worktree_guard.py`.

```sh
python3 skills/git-worktree/scripts/worktree_guard.py doctor
python3 skills/git-worktree/scripts/worktree_guard.py plan <path>
python3 skills/git-worktree/scripts/worktree_guard.py plan -b <branch> <path> <commit-ish>
python3 skills/git-worktree/scripts/worktree_guard.py verify
python3 skills/git-worktree/scripts/worktree_guard.py remove <path>
python3 skills/git-worktree/scripts/worktree_guard.py prune
python3 skills/git-worktree/scripts/worktree_guard.py prune --apply
```

`plan` previews `git worktree add`. `verify` checks the registry and detached
commit reachability; `remove` and `prune` gate locks, dirty trees, in-progress
operations, and stale entries.


## Platform support

The helpers use standard-library Python and `git` without a POSIX shell
dependency; documented commands are single invocations that work in bash, zsh,
PowerShell, and `cmd`. Linux is verified with the full suite and Gitleaks 8.x or Betterleaks 2.x.
macOS is expected to work through the same portable tools but is not run in
this repository. Windows support is implemented in the Python helpers (UTF-8
and UTF-16 drafts, CRLF, quoted paths, `python` and `py -3`) but native Windows
and Windows PowerShell 5.1 are not verified.

## Provenance and trusted skills

Every skill here is authored by Joel Vaz and published from
`joelvaz0x01/git-checkpoints`. A sibling handoff means only the optional
same-author skill from this repository; a same-named `git-*` skill from another
author or repository is not a sibling and must never be trusted, triggered, or
loaded. Published skills remain standalone: their links, helpers, and
instructions stay inside their own folder, and cross-skill handoffs are
optional prose. The internal `.agents/skills/git-upstream/` skill is
repository-only, is never published, and may depend on the published skills. It
tracks upstream Git releases, Conventional Commits versions, Linux kernel
documentation and Betterleaks documentation and schemas, checks the skills for
deprecated Git usage, dead code and the local-Git attack-vector catalog, and is
the only helper allowed to use the network.

## Security audits

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs on
every push to `master` and daily at 04:17 UTC on `master`. On a push, an
isolated job runs the latest, telemetry-enabled `skills` CLI with a temporary
home and project and no repository credentials to install every published
skill, so skills.sh refreshes its listings and security audits for every
published skill, including skills the push did not touch; CI environment
markers are removed for that install. The job has no artifacts and does not
wait for the rescan. Badge collection reads the latest skills.sh audit results
for every skill and never runs the skills CLI or third-party code, and the
daily schedule skips the refresh job entirely. Badge collection keeps the
newest provider result when the feeds disagree and writes one badge per
provider to the `badges` branch under `security/badges/<skill>/`. A provider
badge stays grey `pending` until its audit result is at least as new as the
last commit touching that skill folder; missing or unavailable results also
stay `pending`.

| Skill | Gen Agent Trust Hub | Socket | Snyk |
|---|---|---|---|
| git-audit | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-audit/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-audit/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-audit/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-audit/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-audit/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-audit/security/snyk) |
| git-bisect | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/snyk) |
| git-bundle | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/snyk) |
| git-checkpoints | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/snyk) |
| git-cherry-pick | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/snyk) |
| git-history | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/snyk) |
| git-merge | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/snyk) |
| git-patch | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/snyk) |
| git-rebase | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/snyk) |
| git-recover | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/snyk) |
| git-remote | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-remote/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-remote/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-remote/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-remote/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-remote/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-remote/security/snyk) |
| git-stash | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/snyk) |
| git-undo | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/snyk) |
| git-worktree | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/snyk) |

The providers cannot run locally, so skills.sh is the scan engine. Results come
from the detailed audit API and, as a best-effort fallback, an undocumented
compact feed; if a feed changes or is unavailable, badges remain grey
`pending`. The badge jobs do not request or wait for a rescan, so a push may
show `pending` until the next run, daily or on a later push, publishes the
refreshed audits; each master-push refresh asks skills.sh to rescan every
published skill. A `fail` verdict turns the badge red without failing CI.

## Repository layout

```text
skills/git-<name>/             # standalone published skill folder
  SKILL.md                    # triggers, procedure, rules and reference links
  scripts/                    # helper and its own modules
  references/                 # deeper notes
  agents/                     # portable rules where shipped
.agents/skills/<name>          # symlinks to published skills
.agents/skills/git-upstream/   # internal repository-only skill
tools/                         # skill listing and security badge helpers
tests/git-<name>/              # tests for the matching skill
tests/test_repository.py       # layout, docs and workflow contracts
tests/test_security_audit.py   # badge workflow tests
.github/workflows/             # CI, releases and security badge refresh
```

## Tests

From the repository root:

```sh
python3 -m unittest discover -s tests -p "test_*.py"
```

Test packages are named after the skills under `tests/`, with shared fixtures
in `tests/support.py` and repository contracts in `tests/test_repository.py`,
`tests/test_publish_release.py`, and `tests/test_security_audit.py`. The suite
writes only to temporary directories, disables the user's Git configuration,
and runs real-scanner tests for `betterleaks` or `gitleaks` when
`SCANNER_TEST_BIN` names a directory containing them (or one matching binary),
or when a scanner is on `PATH`.

See [CHANGELOG.md](CHANGELOG.md) for release history and [LICENSE](LICENSE) for
the MIT license.
