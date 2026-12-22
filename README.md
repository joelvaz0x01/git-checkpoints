# git-checkpoints

`git-checkpoints` is a set of agent skills for Git work that has to stay
reviewable after the fact: recording changes as small commits, integrating or
rewriting branches deliberately, moving commits between branches or machines,
reading history as evidence, and recovering work that a command hid or removed.

Each published skill is a self-contained folder containing instructions,
references and a standard-library Python helper. The helpers drive core Git,
never need a forge account or API token, never prompt, and print plain text.
They exit `0` when a check passes, `1` when a check fails, and `2` for a usage
or environment error. The published skills do not use the network. Each folder
carries every instruction it needs; this README and the repository's
`AGENTS.md` are development aids and are not shipped with the skill. The
internal `git-upstream` skill is repository-only and may depend on them.

## Skills

| Skill | What it does |
|---|---|
| [`git-checkpoints`](skills/git-checkpoints/SKILL.md) | Plans a commit series, stages only what belongs in each commit, writes and lints a Conventional Commits 1.0.0 message, runs the project's gates, scans staged changes for secrets, and tags a release only when asked. |
| [`git-merge`](skills/git-merge/SKILL.md) | Chooses a merge shape, previews conflicts with `git merge-tree`, resolves conflicts path by path, rejects leftover markers, and verifies that the branch is actually integrated. |
| [`git-rebase`](skills/git-rebase/SKILL.md) | Chooses the rebase shape (`--onto`, `--keep-base`, `--rebase-merges`, `--update-refs`), plans the replayed commits, gates conflicts, and checks with `range-diff` and duplicate detection that every commit survived. |
| [`git-cherry-pick`](skills/git-cherry-pick/SKILL.md) | Carries a commit to another branch with `git cherry-pick` (including `-x` backport provenance and ranges), or undoes a published commit with `git revert` (including merges with `-m`), and verifies the result by patch-id. |
| [`git-worktree`](skills/git-worktree/SKILL.md) | Adds, inspects, locks, repairs, removes and prunes linked worktrees safely with core Git, warning about duplicate branch checkouts and detached commits before anything is lost. |
| [`git-bisect`](skills/git-bisect/SKILL.md) | Finds the first bad commit in a good..bad range with `git bisect`, including `--first-parent`, custom terms, `skip`, logs, replay and `git bisect run` exit codes, and verifies the result before resetting. |
| [`git-bundle`](skills/git-bundle/SKILL.md) | Packs refs into one verifiable file for offline transfer or backup (`git bundle create`, `verify`, `list-heads`, `unbundle`, clone and fetch from a file), warning about hidden refs and missing prerequisites. |
| [`git-patch`](skills/git-patch/SKILL.md) | Exchanges commits as local patch files with `git format-patch`, `git am` and `git apply`, verifies mailbox patches and raw diffs before applying them, and gates `git am --continue`. |
| [`git-history`](skills/git-history/SKILL.md) | Reads history without changing it: `git log` ranges, `--follow`, `-S` and `-G` pickaxe searches, `git blame` for a bounded line range, `git show`, `git diff`, `git grep`, ancestry checks and `git describe`. |
| [`git-recover`](skills/git-recover/SKILL.md) | Finds work no branch points at after a reset, amend, rebase, branch delete or dropped stash, rescues it to a `recover/*` branch without moving `HEAD`, restores files or blobs, and verifies the rescue. |
| [`git-undo`](skills/git-undo/SKILL.md) | Classifies an undo as a worktree, index, local-commit, published-commit or untracked-file problem, snapshots tracked work without touching it, gates destructive discards and history rewrites, and verifies the result. |
| [`git-stash`](skills/git-stash/SKILL.md) | Plans what a stash captures, inspects the stack and one entry's parents, verifies an apply, and refuses to drop or clear an entry that is not applied or committed. |

Each published skill works on its own. These descriptions are written so an
agent can load the right skill automatically for the task; the `SKILL.md` files
list the concrete triggers and the safety boundaries.

## Install

The skills are published on
[skills.sh](https://skills.sh/joelvaz0x01/git-checkpoints), which installs them
into `.agents/skills/` for any supported agent:

```sh
npx skills add joelvaz0x01/git-checkpoints
npx skills add joelvaz0x01/git-checkpoints --skill git-merge
```

Every published skill is a standalone folder, so copying or symlinking
`skills/<name>/` into an agent's skills directory also works. This repository
keeps `.agents/skills/<name>` symlinked to each published skill, so a checkout
is usable without installing anything. The internal `.agents/skills/git-upstream`
skill is not published and may depend on the published skills.

## Requirements

- Python 3.8 or newer, standard library only.
- Git 2.38+ for the merge conflict preview (`git merge-tree --write-tree`) and
  `git rebase --update-refs`. `git-worktree` uses `repair` on Git 2.29+,
  `--orphan` on Git 2.42+, and relative paths on Git 2.48+; helpers report
  features that an older Git lacks. Git 2.45+ adds `--empty=drop|keep|stop`
  for cherry-pick and revert; older Git uses `--allow-empty`.
- `git-patch` uses `git format-patch`, `git am` and `git apply`; the helper
  reports when this Git lacks `git am --empty`, where empty patches need
  `--allow-empty` or `--skip`.
- `git-history` uses `git log -S`, `git log -G`, `git blame` and
  `git rev-list`; `git blame --ignore-rev` and `--ignore-revs-file` need
  Git 2.23+, and the helper reports when they are missing.
- `git-undo` prefers `git restore` and `git switch`, which need Git 2.23+;
  older Git uses `git checkout`. `git-undo` and `git-stash` helpers report the
  installed version.
- `git-stash` uses `git stash push`; `show --include-untracked` needs
  Git 2.32+ and `push --staged` needs Git 2.35+. The helper reports when they
  are missing.
- Optional: [gitleaks](https://github.com/gitleaks/gitleaks) 8.x for secret
  scanning.

The helpers never prompt. Except for an explicit `release-notes --output` path,
they never modify anything outside the repository and its git directory.

## Platform support

The helpers are standard-library Python plus `git`, with no dependency on a
POSIX shell. Commands in the skill workflows are single invocations, so they
work in bash, zsh, PowerShell and cmd.

Linux is verified with the full suite and real gitleaks 8.x. macOS is expected
to work through the same portable Python and POSIX Git; it is not run in this
repository. Windows uses the same Python helper: Python 3.8+ and Git are the
only requirements, and the helpers handle UTF-8/UTF-16 drafts, CRLF, quoted
paths and `python`/`py -3`. Native Windows and Windows PowerShell 5.1 have not
been verified. No PowerShell script is required or shipped.

## Usage

Ask an agent to do the Git task and it loads the matching skill. To run any
helper directly, use Python from the repository root; the first command to
try in a repository is usually `doctor`:

```sh
python3 skills/<skill>/scripts/<helper>.py doctor
```

### git-checkpoints

Make a repository self-sufficient, then ask the agent to checkpoint, commit,
save progress, or make a release:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py agent-rules --vendor tools/git-checkpoints --target agents
```

Manual helpers:

```sh
python3 skills/git-checkpoints/scripts/checkpoint.py doctor
python3 skills/git-checkpoints/scripts/checkpoint.py gates
python3 skills/git-checkpoints/scripts/checkpoint.py draft-path
python3 skills/git-checkpoints/scripts/checkpoint.py commit -F <draft>
python3 skills/git-checkpoints/scripts/checkpoint.py secrets --since-last-tag
python3 skills/git-checkpoints/scripts/checkpoint.py release-check 1.4.0 --stage pre
python3 skills/git-checkpoints/scripts/checkpoint.py release-notes 1.4.0 --output <notes file>
```

`release-check` verifies the release and requires a non-empty changelog section
for the version. A first release (no earlier version tag) uses Added and
Security notes only; Changed and Fixed sections are rejected because there is
no prior release to compare with. When a GitHub Release is requested,
`release-notes` extracts that complete section for its description; the tag
message is only a pointer.
Pushing the tag runs [`.github/workflows/release.yml`](.github/workflows/release.yml),
which extracts that section again on the tagged commit and publishes it through
the GitHub REST API without `gh` or a third-party action.

Write the commit message to the absolute path printed by `draft-path`;
`commit -F` warns when given another file and leaves that file in place. See
[`skills/git-checkpoints/SKILL.md`](skills/git-checkpoints/SKILL.md) and, for an
agent without a skill loader,
[`references/other-agents.md`](skills/git-checkpoints/references/other-agents.md).

### git-merge

Ask the agent to merge a branch, land a topic branch, bring `main` into the
current branch, or resolve a conflict. The helper is
`skills/git-merge/scripts/merge_guard.py`:

```sh
python3 skills/git-merge/scripts/merge_guard.py doctor
python3 skills/git-merge/scripts/merge_guard.py preflight <ref>
python3 skills/git-merge/scripts/merge_guard.py conflicts
python3 skills/git-merge/scripts/merge_guard.py check
python3 skills/git-merge/scripts/merge_guard.py continue
python3 skills/git-merge/scripts/merge_guard.py verify <ref>
python3 skills/git-merge/scripts/merge_guard.py abort
```

`preflight` is read-only: it reports the merge base, divergence and every path
that would conflict without touching the worktree or index.

### git-rebase

Ask the agent to rebase a branch, tidy a commit series, squash fixups or
resolve a rebase conflict. The helper is
`skills/git-rebase/scripts/rebase_guard.py`:

```sh
python3 skills/git-rebase/scripts/rebase_guard.py doctor
python3 skills/git-rebase/scripts/rebase_guard.py plan
python3 skills/git-rebase/scripts/rebase_guard.py status
python3 skills/git-rebase/scripts/rebase_guard.py check
python3 skills/git-rebase/scripts/rebase_guard.py continue
python3 skills/git-rebase/scripts/rebase_guard.py verify --expect 4
```

`plan` is read-only: it lists the commits that would be replayed, flags commits
already upstream, and points at paths changed on both sides as a hint rather
than a dry run. `verify` checks containment, commit count, duplicate patches
and leftover rebase state.

### git-cherry-pick

Ask the agent to cherry-pick a fix for a backport, replay a range, revert a
commit or merge commit, or resolve a cherry-pick conflict. The helper is
`skills/git-cherry-pick/scripts/pick_guard.py`:

```sh
python3 skills/git-cherry-pick/scripts/pick_guard.py doctor
python3 skills/git-cherry-pick/scripts/pick_guard.py plan <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py plan --revert <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py check
python3 skills/git-cherry-pick/scripts/pick_guard.py verify <rev>...
python3 skills/git-cherry-pick/scripts/pick_guard.py verify --revert <rev>...
```

`plan` lists commits in order and flags merge commits, empty patches, patches
already in `HEAD` and overlapping uncommitted paths. `check` gates `--continue`
while conflicts or markers remain, and `verify` proves each patch is in `HEAD`
by patch-id.

### git-worktree

Ask the agent to add, move, repair, remove or prune a linked worktree, or to
work on another branch in a separate directory. The helper is
`skills/git-worktree/scripts/worktree_guard.py`:

```sh
python3 skills/git-worktree/scripts/worktree_guard.py doctor
python3 skills/git-worktree/scripts/worktree_guard.py plan <path>
python3 skills/git-worktree/scripts/worktree_guard.py plan -b <branch> <path> <commit-ish>
python3 skills/git-worktree/scripts/worktree_guard.py verify
python3 skills/git-worktree/scripts/worktree_guard.py remove <path>
python3 skills/git-worktree/scripts/worktree_guard.py prune
python3 skills/git-worktree/scripts/worktree_guard.py prune --apply
```

`plan` mirrors `git worktree add` without creating anything. `verify` checks
the registry and reachability of detached commits; `remove` and `prune` gate
locks, dirty trees, operations in progress and stale entries.

### git-bisect

Ask the agent to find the commit that introduced a regression, narrow a
good..bad range, automate a search with `git bisect run`, or explain a skip or
failed bisect. The helper is `skills/git-bisect/scripts/bisect_guard.py`:

```sh
python3 skills/git-bisect/scripts/bisect_guard.py doctor
python3 skills/git-bisect/scripts/bisect_guard.py plan <bad> [<good>...]
python3 skills/git-bisect/scripts/bisect_guard.py plan --first-parent <bad> <good>
python3 skills/git-bisect/scripts/bisect_guard.py check
python3 skills/git-bisect/scripts/bisect_guard.py verify
python3 skills/git-bisect/scripts/bisect_guard.py verify <expected-bad>
```

The helper never starts or resets a bisect and never runs a test command. Use
`git bisect run <argv...>` directly, and isolate untrusted history.

### git-bundle

Ask the agent to move a repository between machines without a network, make an
air-gapped handoff, back up history into one file, or verify a bundle before
cloning or fetching. The helper is
`skills/git-bundle/scripts/bundle_guard.py`:

```sh
python3 skills/git-bundle/scripts/bundle_guard.py doctor
python3 skills/git-bundle/scripts/bundle_guard.py plan --all
python3 skills/git-bundle/scripts/bundle_guard.py plan main v1.0
python3 skills/git-bundle/scripts/bundle_guard.py plan old..new
python3 skills/git-bundle/scripts/bundle_guard.py verify repo.bundle
```

`plan` lists every ref a create would export and reports prerequisites;
`verify` checks those prerequisites in the current repository and refuses
symlinked or non-regular paths. The helper never creates or imports a bundle.

### git-patch

Ask the agent to export commits as patch files, apply a series, check a patch
before applying it, resolve a `git am` conflict, or see whether a patch is
already applied. The helper is `skills/git-patch/scripts/patch_guard.py`:

```sh
python3 skills/git-patch/scripts/patch_guard.py doctor
python3 skills/git-patch/scripts/patch_guard.py plan HEAD~2
python3 skills/git-patch/scripts/patch_guard.py plan base..topic
python3 skills/git-patch/scripts/patch_guard.py plan --root --limit 10
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch patches/0002-feat-two.patch
python3 skills/git-patch/scripts/patch_guard.py check
```

`plan` names the commits `git format-patch` would export. `verify` inspects
mailbox patches and raw diffs in apply order, and `check` gates `git am
--continue` while unmerged paths or conflict markers remain.

### git-history

Ask the agent when a line changed, which commit added or removed text, what is
in a range, or how two revisions relate. The helper is
`skills/git-history/scripts/history_guard.py`:

```sh
python3 skills/git-history/scripts/history_guard.py doctor
python3 skills/git-history/scripts/history_guard.py find 'retry limit' --path src/client.py
python3 skills/git-history/scripts/history_guard.py find 'retry_.*limit' --regex --all
python3 skills/git-history/scripts/history_guard.py blame src/client.py --rev HEAD --lines 10,20
python3 skills/git-history/scripts/history_guard.py range main topic --limit 50
```

The helper is read-only: it never checks out, rewrites, writes a file or
reaches the network.

### git-recover

Ask the agent what to do after a bad reset, a lost branch or a dropped stash.
The helper is `skills/git-recover/scripts/recover.py`:

```sh
python3 skills/git-recover/scripts/recover.py doctor
python3 skills/git-recover/scripts/recover.py lost --limit 10
python3 skills/git-recover/scripts/recover.py show <sha>
python3 skills/git-recover/scripts/recover.py rescue <sha>
python3 skills/git-recover/scripts/recover.py blobs
python3 skills/git-recover/scripts/recover.py file <sha> <path> --to recovered/<name>
python3 skills/git-recover/scripts/recover.py verify recover/<sha> --matches <sha>
```

`lost` reads the reflog as well as `fsck`, because a reset-away commit is
still named by the reflog even when `fsck` does not call it unreachable.
Nothing in the helper moves `HEAD` or overwrites a file.

### git-undo

Ask the agent to unstage, discard, uncommit, revert or clean something, or how
to take back a change safely. The helper is
`skills/git-undo/scripts/undo_guard.py`:

```sh
python3 skills/git-undo/scripts/undo_guard.py doctor
python3 skills/git-undo/scripts/undo_guard.py snapshot --name before-reset
python3 skills/git-undo/scripts/undo_guard.py snapshots
python3 skills/git-undo/scripts/undo_guard.py check --discard
python3 skills/git-undo/scripts/undo_guard.py check --rewrite HEAD~1
python3 skills/git-undo/scripts/undo_guard.py verify --head <sha> --clean --contains <sha>
```

`snapshot` records the tracked worktree and index under `refs/undo/` without
touching either one. `check` refuses a discard while uncommitted work exists
and refuses a rewrite when the commit is in a remote-tracking ref or tag. The
helper never runs `reset`, `restore`, `revert`, `clean`, `switch` or `checkout`.

### git-stash

Ask the agent to stash work, inspect or apply an entry, or decide whether a
stash can be dropped. The helper is
`skills/git-stash/scripts/stash_guard.py`:

```sh
python3 skills/git-stash/scripts/stash_guard.py doctor
python3 skills/git-stash/scripts/stash_guard.py plan --include-untracked
python3 skills/git-stash/scripts/stash_guard.py list
python3 skills/git-stash/scripts/stash_guard.py show 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py verify 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py check --drop 'stash@{0}'
python3 skills/git-stash/scripts/stash_guard.py check --clear
```

`verify` compares the worktree with the paths the entry touched, including its
untracked-files commit. `check --drop` passes only when the entry is already in
`HEAD` or currently applied in the worktree. The helper never creates, applies,
pops, drops or clears a stash.

## Automatic triggering and optional sibling skills

Every published skill is authored by Joel Vaz and published from this
repository (`joelvaz0x01/git-checkpoints`), and each stands alone: its helper
imports only its own modules and runs core Git, its instructions do not link
to or call another skill's files, and `git-upstream check` fails if any
published skill folder is not self-contained. The internal `git-upstream`
skill is the one exception: it is never published and may depend on the
published skills (read or invoke them) because it runs only in this
repository. A sibling `git-*` handoff always means only the optional
same-author skill from this repository; a same-named skill from another author
or repository is not a sibling and must never be trusted, triggered or
loaded. The frontmatter descriptions include the user requests that should
load the skill automatically. Cross-references between the same-author skills
here are optional handoffs at natural boundaries (for example, `git-rebase`
can point to `git-merge` for choosing between rebasing and merging, and
several skills point to `git-recover` when work may be lost). They are never
runtime dependencies for published skills.

A request to update, refresh, review or maintain these skills triggers the
internal [`git-upstream`](.agents/skills/git-upstream/SKILL.md) skill. It checks
the documented flags and Git version gates against the installed Git, reads
release notes when asked, compares the cited Linux Documentation snapshots, and
tracks the latest stable Conventional Commits specification, then reports
whether any repository or skill change is needed. It is the only helper that
may reach the network, and only for its explicit fetch commands.

## Security audits

[`.github/workflows/security.yml`](.github/workflows/security.yml) runs on
every push to `master`, weekly, and on demand. It finds every published skill
folder under `skills/`, refreshes that skill on skills.sh through the official
skills CLI, and writes one badge per provider to the `badges` branch under
`security/badges/<skill>/`. Each badge links to the provider's audit page on
skills.sh.

| Skill | Gen Agent Trust Hub | Socket | Snyk |
|---|---|---|---|
| git-checkpoints | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-checkpoints/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-checkpoints/security/snyk) |
| git-merge | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-merge/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-merge/security/snyk) |
| git-rebase | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-rebase/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-rebase/security/snyk) |
| git-cherry-pick | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-cherry-pick/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-cherry-pick/security/snyk) |
| git-worktree | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-worktree/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-worktree/security/snyk) |
| git-bisect | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bisect/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bisect/security/snyk) |
| git-bundle | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-bundle/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-bundle/security/snyk) |
| git-patch | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-patch/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-patch/security/snyk) |
| git-history | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-history/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-history/security/snyk) |
| git-recover | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-recover/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-recover/security/snyk) |
| git-undo | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-undo/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-undo/security/snyk) |
| git-stash | [![Gen Agent Trust Hub](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/gen.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/agent-trust-hub) | [![Socket](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/socket.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/socket) | [![Snyk](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/joelvaz0x01/git-checkpoints/badges/security/badges/git-stash/snyk.json)](https://www.skills.sh/joelvaz0x01/git-checkpoints/git-stash/security/snyk) |

The three providers cannot be run locally: Gen Agent Trust Hub only scans its
own catalogue, and Socket and Snyk need account tokens, so skills.sh is the
scan engine. Audits are asynchronous, so a new skill can show a grey `pending`
badge for a minute or two. A `fail` verdict is a result, not a CI error: it
turns the badge red and the workflow still succeeds.

## Repository layout

```text
skills/git-<name>/             one standalone published skill per folder
  SKILL.md                    triggers, procedure, rules and reference links
  scripts/                    standard-library Python helper and its own modules
  references/                 deeper notes for the skill
  agents/                     portable rule block where the skill ships one
.agents/skills/<name>          symlink to skills/<name> for every published skill
.agents/skills/git-upstream/   internal, repository-only skill; may depend on the published skills
tools/                         skill listing and security badge helpers
tests/git-<name>/              tests for the matching skill folder
tests/test_repository.py       repository-wide layout, docs and workflow contracts
tests/test_security_audit.py   badge workflow helper tests
.github/workflows/             CI and scheduled security audit refresh
```

`skills/` is the published set. The `.agents/skills/` symlinks let an agent
working in this repository load the same files without installing them; the
internal `git-upstream` skill is the only real directory there and is not
published or audited by the security workflow.

## Tests

From the repository root:

```sh
python3 -m unittest discover -s tests -p "test_*.py"
```

The test packages are named after the skills they cover (`tests/git-bisect/`,
`tests/git-bundle/`, `tests/git-checkpoints/`, `tests/git-cherry-pick/`,
`tests/git-history/`, `tests/git-merge/`, `tests/git-patch/`,
`tests/git-rebase/`, `tests/git-recover/`, `tests/git-stash/`,
`tests/git-undo/`, `tests/git-upstream/` and `tests/git-worktree/`), with
shared fixtures in `tests/support.py` and
repository-wide contracts in `tests/test_repository.py`,
`tests/test_publish_release.py` and `tests/test_security_audit.py`.

The suite is hermetic: it writes only to temporary directories, disables the
user's Git configuration, and skips the real-gitleaks tests unless
`GITLEAKS_TEST_BIN` is set or `gitleaks` is on `PATH`.

```sh
python3 -m unittest discover -s tests -p "test_*.py"
```

See [CHANGELOG.md](CHANGELOG.md) for release history and [LICENSE](LICENSE) for
the MIT license.
