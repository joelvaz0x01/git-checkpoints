# git-checkpoints

Agent-neutral skills for Git work that has to be reviewable afterwards:
recording changes as small commits, integrating branches deliberately,
rewriting a branch without losing commits, carrying a commit onto another
branch or undoing a published one, working in linked worktrees, finding the
first bad commit in a regression range, moving history offline in a verifiable
bundle, exchanging commits as local patch files, reading history as evidence,
and getting work back when a command removes it. They are standard-library
Python plus core Git; none of them needs a forge account, an API token or the
network.

## Skills

| Skill | What it does |
|---|---|
| [`git-checkpoints`](skills/git-checkpoints/SKILL.md) | Plans a commit series, stages only the change that belongs in each commit, writes a Conventional Commits 1.0.0 message, runs the project's gates, scans staged content for secrets, and tags a release only when asked. |
| [`git-merge`](skills/git-merge/SKILL.md) | Chooses the merge shape, previews conflicts with `git merge-tree`, resolves them path by path, refuses to commit leftover markers, and verifies that the branch is actually integrated. |
| [`git-rebase`](skills/git-rebase/SKILL.md) | Chooses the rebase shape (`--onto`, `--keep-base`, `--rebase-merges`, `--update-refs`), plans which commits are replayed, gates the conflicts, and proves with `range-diff` and a duplicate check that every commit survived. |
| [`git-cherry-pick`](skills/git-cherry-pick/SKILL.md) | Carries a commit onto another branch for a backport (`git cherry-pick`, with `-x` provenance and ranges), or undoes a published commit with `git revert` including merge commits (`-m`). Plans the sequence, gates conflicts before `--continue`, and proves with patch-id that the patch (or its inverse) is in `HEAD`. |
| [`git-worktree`](skills/git-worktree/SKILL.md) | Creates and removes linked worktrees safely with core Git (parallel branches from one clone, detached probes, orphan and no-checkout adds), plans the add, gates locks, dirty trees, in-progress operations and unreachable detached commits, and previews stale-entry pruning before applying it. |
| [`git-bisect`](skills/git-bisect/SKILL.md) | Finds the first bad commit in a good..bad regression range with `git bisect` (binary search, `--first-parent`, custom terms, `git bisect run` exit codes, `skip`, `log` and `replay`). Plans the range, gates dirty trees and unexpected checkouts, and verifies the result before `git bisect reset`. |
| [`git-bundle`](skills/git-bundle/SKILL.md) | Packs refs and their history into one verifiable file for offline transfer or backup (`git bundle create`, `verify`, `list-heads`, `unbundle`, clone and fetch from a file). Plans which refs would be exported, warns about `--all` hidden refs and missing prerequisites, and treats every bundle as untrusted data. |
| [`git-patch`](skills/git-patch/SKILL.md) | Exchanges commits as local patch files with core Git (`git format-patch`, `git am`, `git apply`, raw diffs and `range-diff`). Plans which commits would be exported, verifies mailbox and raw-diff files in apply order, warns about cover letters, binary files, symlinks and merges, detects already-applied patches, and gates `git am --continue` on conflicts and markers. |
| [`git-history`](skills/git-history/SKILL.md) | Reads history as evidence with core Git: `git log` ranges, `--follow`, `-S` and `-G` pickaxe searches, `git blame` line attribution, `git show`, `git diff`, `git grep` at a revision, `merge-base` ancestry and `git describe`. Searches added or removed text, blames a bounded line range and summarizes a range without checkout, rewrite or network. |
| [`git-recover`](skills/git-recover/SKILL.md) | Finds work that no branch points at after a reset, amend, rebase, deleted branch or dropped stash, rescues it to a `recover/*` branch without moving `HEAD`, restores single files or staged blobs, and verifies that the rescue matches the source. |

They work from Claude, OpenCode, Codex, Cursor, Copilot, Gemini, aider or a plain
script.

## Install

The skills are published on
[skills.sh](https://skills.sh/joelvaz0x01/git-checkpoints), which installs them
into `.agents/skills/` for any supported agent:

```sh
npx skills add joelvaz0x01/git-checkpoints
npx skills add joelvaz0x01/git-checkpoints --skill git-merge
```

Each skill is a self-contained folder, so copying or symlinking
`skills/<name>/` works too. This repository symlinks every published skill into
`.agents/skills/`, which is why a checkout is usable without installing
anything.

## Requirements

- Python 3.8+ (standard library only; no network)
- Git 2.38+ for the merge conflict preview (`git merge-tree --write-tree`) and
  for `rebase --update-refs`. `git-worktree` uses `repair` on Git 2.29+,
  `--orphan` on Git 2.42+, and relative paths on Git 2.48+; the helpers report
  the features an older Git lacks. Git 2.45+ adds `--empty=drop|keep|stop` for
  cherry-pick and revert; older Git uses `--allow-empty`
- `git-patch` uses `git format-patch`, `git am` and `git apply`; the helper
  reports when this Git lacks `git am --empty`, where empty patches need
  `--allow-empty` or `--skip`
- `git-history` uses `git log -S`, `git log -G`, `git blame` and
  `git rev-list`; `git blame --ignore-rev` and `--ignore-revs-file` need
  Git 2.23+, and the helper reports when they are missing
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

No production helper is a PowerShell script: `tests/git_checkpoints/test_powershell.ps1`
is a test harness that drives the Python helpers under `pwsh`, so Python on
Windows does not remove the need to check PowerShell quoting and file writing.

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

Write the commit message to the path printed by `draft-path`; `commit -F` warns
when it is another file and leaves that file in place.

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

### git-rebase

Ask the agent to rebase a branch, tidy a commit series, squash fixups or
resolve a rebase conflict; it follows
[`skills/git-rebase/SKILL.md`](skills/git-rebase/SKILL.md).

```sh
python3 skills/git-rebase/scripts/rebase_guard.py doctor
python3 skills/git-rebase/scripts/rebase_guard.py plan
python3 skills/git-rebase/scripts/rebase_guard.py status
python3 skills/git-rebase/scripts/rebase_guard.py check
python3 skills/git-rebase/scripts/rebase_guard.py continue
python3 skills/git-rebase/scripts/rebase_guard.py verify --expect 4
```

`plan` is read-only: it names the merge base, lists the commits that would be
replayed, flags the ones already upstream, and points at paths changed on both
sides. That last list is a hint, not a dry run, and the report says so.

### git-cherry-pick

Ask the agent to cherry-pick a fix for a backport, replay a commit range,
revert a commit or a merge commit, or resolve a cherry-pick conflict; it follows
[`skills/git-cherry-pick/SKILL.md`](skills/git-cherry-pick/SKILL.md).

```sh
python3 skills/git-cherry-pick/scripts/pick_guard.py doctor
python3 skills/git-cherry-pick/scripts/pick_guard.py plan <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py plan --revert <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py check
python3 skills/git-cherry-pick/scripts/pick_guard.py verify <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py verify --revert <rev>...
```

`plan` is read-only: it lists the commits in order and flags merge commits,
empty patches, patches already in `HEAD`, and uncommitted paths the pick would
touch. `check` gates `--continue` while conflicts or markers remain, and
`verify` proves each patch is in `HEAD` by patch-id.

### git-worktree

Ask the agent to add a linked worktree, work on a branch in a separate
directory, remove or prune a worktree, or repair one that was moved; it follows
[`skills/git-worktree/SKILL.md`](skills/git-worktree/SKILL.md).

```sh
python3 skills/git-worktree/scripts/worktree_guard.py doctor
python3 skills/git-worktree/scripts/worktree_guard.py plan <path>
python3 skills/git-worktree/scripts/worktree_guard.py plan -b <branch> <path> <commit-ish>
python3 skills/git-worktree/scripts/worktree_guard.py verify
python3 skills/git-worktree/scripts/worktree_guard.py remove <path>
python3 skills/git-worktree/scripts/worktree_guard.py prune
python3 skills/git-worktree/scripts/worktree_guard.py prune --apply
```

`plan` is read-only: it mirrors `git worktree add` and flags path, branch,
detached and orphan risks before anything is created. `verify` checks the
registry and reachability of detached commits; `remove` and `prune` gate locks,
dirty trees, in-progress operations and stale entries.

### git-bisect

Ask the agent to find the commit that introduced a regression, narrow a
good..bad range, automate the search with `git bisect run`, or explain a skip
or a failed bisect; it follows
[`skills/git-bisect/SKILL.md`](skills/git-bisect/SKILL.md).

```sh
python3 skills/git-bisect/scripts/bisect_guard.py doctor
python3 skills/git-bisect/scripts/bisect_guard.py plan <bad> [<good>...]
python3 skills/git-bisect/scripts/bisect_guard.py plan --first-parent <bad> <good>
python3 skills/git-bisect/scripts/bisect_guard.py check
python3 skills/git-bisect/scripts/bisect_guard.py verify
python3 skills/git-bisect/scripts/bisect_guard.py verify <expected-bad>
```

`plan` is read-only: it counts the range, flags bad/good ancestry and merge
commits, and warns about a dirty tree or an operation in progress. `check`
gates each candidate against `BISECT_EXPECTED_REV` and the worktree; `verify`
confirms the first bad commit before `git bisect reset`. The helper never
starts or resets a bisect and never runs a test command; use
`git bisect run <argv...>` directly and isolate untrusted history.

### git-bundle

Ask the agent to move a repository between machines with no network, make an
air-gapped handoff, back up Git history into one file, or verify a bundle
before cloning it; it follows
[`skills/git-bundle/SKILL.md`](skills/git-bundle/SKILL.md).

```sh
python3 skills/git-bundle/scripts/bundle_guard.py doctor
python3 skills/git-bundle/scripts/bundle_guard.py plan --all
python3 skills/git-bundle/scripts/bundle_guard.py plan main v1.0
python3 skills/git-bundle/scripts/bundle_guard.py plan old..new
python3 skills/git-bundle/scripts/bundle_guard.py verify repo.bundle
```

`plan` is read-only: it counts commits and objects, lists every ref the create
would export (including remote-tracking, stash and notes refs under `--all`),
and reports prerequisites. `verify` lists the tips, checks prerequisites in the
current repository, and refuses symlinked or non-regular paths. The helper never
creates or imports a bundle; use `git bundle create`, `git clone`, `git fetch`
and `git bundle unbundle` directly.

### git-patch

Ask the agent to export commits as patch files, apply a patch series, check a
patch before applying it, resolve a `git am` conflict, or check whether a
patch is already applied; it follows
[`skills/git-patch/SKILL.md`](skills/git-patch/SKILL.md).

```sh
python3 skills/git-patch/scripts/patch_guard.py doctor
python3 skills/git-patch/scripts/patch_guard.py plan HEAD~2
python3 skills/git-patch/scripts/patch_guard.py plan base..topic
python3 skills/git-patch/scripts/patch_guard.py plan --root --limit 10
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch patches/0002-feat-two.patch
python3 skills/git-patch/scripts/patch_guard.py check
```

`plan` is read-only: it names the commits `git format-patch` would export and
flags merges, empty commits, a dirty worktree and shallow history. `verify`
inspects mailbox patches and raw diffs, warns about cover letters, binary
files and symlinks, checks a whole series in order with `git apply --check`
and reports when the reverse check says it is already applied. `check` gates
`git am --continue` while unmerged paths or conflict markers remain. The
helper never runs `format-patch`, `am` or `apply` and never reaches the
network.

### git-history

Ask the agent when a line changed, which commit added or removed text, or what
is in a range; it follows
[`skills/git-history/SKILL.md`](skills/git-history/SKILL.md).

```sh
python3 skills/git-history/scripts/history_guard.py doctor
python3 skills/git-history/scripts/history_guard.py find 'retry limit' --path src/client.py
python3 skills/git-history/scripts/history_guard.py find 'retry_.*limit' --regex --all
python3 skills/git-history/scripts/history_guard.py blame src/client.py --rev HEAD --lines 10,20
python3 skills/git-history/scripts/history_guard.py range main topic --limit 50
```

`find` uses pickaxe `-S` or `-G` and can follow one path across renames.
`blame` attributes a bounded line range to commits. `range` reports ancestry,
commits, merges, authors, dates and diffstat. The helper is read-only: it
never checks out, rewrites history, writes a file or reaches the network.

### git-recover

Ask the agent what to do after a bad reset, a lost branch or a dropped stash;
it follows [`skills/git-recover/SKILL.md`](skills/git-recover/SKILL.md).

```sh
python3 skills/git-recover/scripts/recover.py doctor
python3 skills/git-recover/scripts/recover.py lost --limit 10
python3 skills/git-recover/scripts/recover.py show <sha>
python3 skills/git-recover/scripts/recover.py rescue <sha>
python3 skills/git-recover/scripts/recover.py blobs
python3 skills/git-recover/scripts/recover.py file <sha> <path> --to recovered/<name>
python3 skills/git-recover/scripts/recover.py verify recover/<sha> --matches <sha>
```

`lost` reads the reflog as well as `fsck`, because a reset-away commit is still
named by the reflog and fsck does not call it unreachable. Nothing in the
helper moves `HEAD` or overwrites a file.

## Releases

A release is an annotated tag on a release commit. There is no archive asset:
the skill folders are the distribution, and skills.sh serves them. The release
commit still follows the skill's own procedure in
[`references/release.md`](skills/git-checkpoints/references/release.md).

## Security audits

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs on
every push to `master`, weekly, and on demand. It finds every folder under
`skills/` that has a `SKILL.md`, refreshes that skill on skills.sh through the
official skills CLI, and writes one badge per provider to the `badges` branch
under `security/badges/<skill>/`. Each badge links to the provider's audit page
on skills.sh; the workflow keeps the audited skills listed there current.

### git-checkpoints

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/snyk)

### git-merge

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/snyk)

### git-patch

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/snyk)

### git-recover

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/snyk)

### git-rebase

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/snyk)

### git-cherry-pick

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/snyk)

### git-worktree

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/snyk)

### git-bisect

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/snyk)

### git-bundle

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/snyk)

### git-history

[![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/agent-trust-hub)
[![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/socket)
[![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/snyk)

The three providers cannot be run locally: Gen Agent Trust Hub only scans its
own catalogue, and Socket and Snyk need account tokens, so skills.sh is the
scan engine. Audits are asynchronous, so a new skill can show a grey `pending`
badge for a minute or two while the job waits for the result. A `fail` verdict
is a result, not a CI error: it turns the badge red and the workflow still
succeeds.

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
skills/git-rebase/                rewrite a branch and prove the commits survived
  scripts/rebase_guard.py         doctor, plan, status, check, continue, skip, abort, quit, verify
  references/shapes.md            --onto, --keep-base, --rebase-merges, --update-refs, todo commands
  references/conflicts.md         why rebase conflicts repeat, rerere, empty commits, skip vs abort
  references/safety.md            published history, --force-with-lease, range-diff, ORIG_HEAD
skills/git-cherry-pick/           carry a commit forward or undo a published one
  scripts/pick_guard.py           doctor, plan, check, verify
  references/conflicts.md         sequencer state, continue/skip/abort/quit, markers, rerere, --empty
  references/reverts.md           reverting merges with -m, reverting a revert, published history
skills/git-worktree/              work in parallel branches with linked worktrees
  scripts/worktree_guard.py       doctor, plan, verify, remove, prune
  references/layout.md            shared vs per-worktree state, locks, relative paths, bare repos, submodules
  references/creation.md          add forms, detached/orphan, branches checked out elsewhere, move, repair
  references/removal.md           remove vs prune, locks/dirty/detached gates, --expire, gc.worktreePruneExpire
skills/git-bisect/                find the first bad commit in a regression range
  scripts/bisect_guard.py         doctor, plan, check, verify
  references/layout.md            BISECT_* files, per-worktree refs/bisect, terms, --no-checkout, reset
  references/automation.md        git bisect run exit codes, custom terms, skip, log and replay
  references/safety.md            dirty trees, merges, detached HEAD, cleanup, untrusted history
skills/git-bundle/                move history offline in one verifiable file
  scripts/bundle_guard.py         doctor, plan, verify
  references/format.md            header, prerequisites, refs and HEAD, hash algorithms
  references/workflows.md         create, clone, fetch, unbundle, incremental, backup rotation
  references/safety.md            untrusted bundles, --all hidden refs, shallow repos, limits
skills/git-patch/                 exchange commits as local patch files
  scripts/patch_guard.py          doctor, plan, verify, check
  references/format.md            mailbox versus raw diff, headers, cover letters, binary and empty patches
  references/workflows.md         export and apply, raw diffs, am conflicts, range-diff, troubleshooting
  references/safety.md            untrusted patches, paths, hooks and identity, limits
skills/git-recover/               find and rescue work that no branch points at
  scripts/recover.py              doctor, lost, blobs, find, show, rescue, file, blob, verify
  references/reflog.md            how reflogs are stored, expire and undo each command
  references/lost-objects.md      fsck reports, dangling blobs and trees, stashes, the index
skills/git-history/               read history as evidence without changing it
  scripts/history_guard.py        doctor, find, blame, range
  references/queries.md           ranges, paths, pickaxe, show/diff/grep, ancestry, describe
  references/blame.md             line ranges, porcelain, ignore-rev, moves, boundary commits
  references/safety.md            read-only boundaries, untrusted history, shallow, replace/grafts, limits
.agents/skills/<name>             symlink to skills/<name> for each published skill
.agents/skills/git-upstream/      internal skill, not published: tracks Git and the Linux docs the skills cite
  scripts/upstream.py             doctor, latest, notes, check, linux
  references/release-notes.md     where RelNotes live, what the sections mean, reading deprecations
  references/linux-docs.md        the kernel Documentation files the skills paraphrase, and snapshots
  references/updating-skills.md   the checklist after a Git release or a kernel doc change
tools/                            skill listing and audit badge helpers
tests/                            one package per skill, repo-wide contracts at the top, fixtures in support.py
```

`.agents/skills/` exists so the agent working in this repository finds the
skills without installing them; `skills/` is still the set that skills.sh
publishes. The published skills are symlinks there, and `git-upstream` is a
real folder in the same list, so an agent sees it too. It is not published by
skills.sh and the security workflow does not audit it. It is the only helper
that reaches the network: `latest`, an uncached `notes`, and `linux` without a
local clone, all against `git.kernel.org`.

## Tests

From the repository root:

```sh
python3 -m unittest discover -s tests -p "test_*.py"
```

The tests are grouped by skill (`tests/git_checkpoints/`, `tests/git_merge/`,
`tests/git_rebase/`, `tests/git_cherry_pick/`, `tests/git_worktree/`,
`tests/git_bisect/`, `tests/git_bundle/`, `tests/git_patch/`,
`tests/git_history/`, `tests/git_recover/`, `tests/git_upstream/`), with the
repository-wide contracts in `tests/test_repository.py` and
`tests/test_security_audit.py`. The suite is hermetic: it writes only to
temporary directories, disables the user's git config, and skips the
real-gitleaks tests unless `GITLEAKS_TEST_BIN` is set or `gitleaks` is on
`PATH`. The PowerShell end-to-end test runs when `pwsh` 7+ is installed (set
`PWSH_BIN` to choose one).

## License

See [LICENSE](LICENSE).
