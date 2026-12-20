# Adding, moving and repairing worktrees

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

`git worktree add` creates a working directory linked to the current
repository. Decide first what the new directory is for: a feature branch, an
existing branch checked out elsewhere, a throwaway detached probe, or a
branch with no files yet.

## What `add` will check out

| Form | Result |
|---|---|
| `git worktree add ../feature` | Creates or checks out branch `feature` (the path basename), based on `HEAD` if it is new |
| `git worktree add ../feature main` | Checks out local branch `main` if it is not checked out elsewhere |
| `git worktree add ../feature <sha>` | Detached `HEAD` at that commit |
| `git worktree add ../feature <tag>` | Detached `HEAD` at the tag |
| `git worktree add -b new ../dir main` | Creates `new` from `main` and checks it out |
| `git worktree add -B existing ../dir main` | Resets `existing` to `main` and checks it out |
| `git worktree add --detach ../probe main` | Detached `HEAD` at `main` |
| `git worktree add --orphan -b docs ../docs` | New worktree on unborn branch `docs`, empty index and tree |
| `git worktree add --no-checkout ../sparse main` | Worktree with empty tree and no checkout, ready for sparse-checkout |

If `-b` names an existing branch, Git refuses; choose another name or check
out the existing branch without `-b`. `-B` resets the branch tip. Any commits
that were reachable only from the old tip become unreachable from the branch
(they stay in the reflog until gc), so `plan` warns before suggesting it. `-b`
and `-B` cannot be combined with `--detach`, and `--orphan` cannot be combined
with `--detach`, `-B` or an explicit commit-ish.

The path may be relative or absolute and is resolved against the current
directory, not the repository top; from a subdirectory `../wt` means the
sibling of that subdirectory. Git creates missing parent directories, accepts
an existing empty directory, and refuses a non-empty directory or a plain
file. A symlink path resolves to its target, so the registered path is the
target's real path; the helper's `plan` warns about this rather than letting
you think you created a separate directory. A path inside the git directory
also works in Git but is bad practice because backups, grep tools and cleanup
often skip it; `plan` warns.

## Detached worktrees

A detached worktree has a `HEAD` commit but no branch checked out. It is ideal
for reading an old release, reproducing a bug or running a bisect without
disturbing other branches. Commits made while detached are not on any branch:
if you remove the worktree without creating a branch, those commits become
unreachable. Git keeps them in the object database until gc, and
`git-recover` can usually rescue them, but that is a recovery path, not a
workflow.

Before removing a detached worktree with commits of your own, save them:

```sh
git branch save-probe <sha>
```

`worktree_guard.py verify` warns about a detached head reachable from no ref,
and `worktree_guard.py remove` refuses to remove one without
`--allow-detached`. `--detach` and `-b`/`-B` are mutually exclusive.

## Branches already checked out elsewhere

Git normally refuses to check out the same branch in two worktrees:

```text
fatal: 'feature' is already used by worktree at '/path/to/feature'
```

That safeguard prevents two working trees from moving one branch's tip and
leaving each other's index inconsistent. The fix is a new branch (`-b`), the
existing branch in its current worktree, or `--detach` for a read-only copy.
Do not pass `--force`: Git permits a second checkout, both worktrees show the
same branch, and a commit in either moves the ref under the other. Resetting a
branch with `-B` while another worktree has it checked out is refused even
with `--force`.

## Orphan and no-checkout worktrees

`--orphan` (Git 2.42+) creates an empty working tree associated with a new
unborn branch. It works with `-b <name>` or derives the name from the path
basename, and refuses an existing branch name. Commit in the new worktree to
create the root commit; until then `git worktree list` shows an all-zero
`HEAD` for it. Use `--no-checkout` instead when you want an ordinary branch
whose files are populated later, for example after configuring sparse
checkout:

```sh
git worktree add --no-checkout ../sparse main
git -C ../sparse sparse-checkout set --cone path/to/subdir
git -C ../sparse checkout
```

## Guessing remotes and relative paths

With `worktree.guessRemote=true` (or `--guess-remote`), a path-only add
looks for a unique remote-tracking branch with the same basename and branches
from it, setting its upstream. The helper's `doctor` reports the config and
`plan` warns when it is enabled, because the base may be a remote branch
rather than `HEAD`. `--no-guess-remote` restores the local behavior.

`worktree.useRelativePaths=true` (Git 2.48+) stores relative paths in the
`.git` link and admin `gitdir`, and `--relative-paths` / `--no-relative-paths`
override it per command. It enables `extensions.relativeWorktrees`, which
older Git versions refuse to open. See [`layout.md`](layout.md).

## Moving and repairing

Use `git worktree move <old> <new>` to relocate a linked worktree. It refuses
the main worktree, a locked worktree unless `--force` is given twice, and a
worktree with submodules. It updates the `.git` file, the admin `gitdir` and
the registry in one step; move the whole directory, not files inside it.

If the directory was moved manually, Git still points at the old path and
`git worktree list` may mark the entry `prunable`. Do **not** prune yet. Run
`git worktree repair` from inside the moved worktree, or from the main
worktree with the new path:

```sh
git -C /new/location status
git worktree repair /new/location
```

`git worktree repair` (Git 2.29+) also reconnects linked worktrees when the
main worktree or bare repository was moved, and fixes relative/absolute path
mismatches. Run `git worktree repair` in the main worktree after moving the
main directory yourself. Repair can update links in both directions when
paths are given. If a moved tree's admin entry has already been pruned, its
`.git` file points to a directory that no longer exists; the worktree is no
longer linked and its refs must be recovered before you create a new one, so
check carefully before pruning.
