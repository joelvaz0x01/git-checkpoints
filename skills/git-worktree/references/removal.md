# Removing and pruning worktrees safely

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

There are two operations and they are not interchangeable. `git worktree
remove` removes a working tree and its admin entry after checking it is clean;
`git worktree prune` removes admin entries whose working trees are already
missing. Running the wrong one either deletes uncommitted work or disconnects a
moved worktree.

## Remove a linked worktree

```sh
git worktree remove ../feature
git worktree remove --force ../feature
git worktree remove --force --force ../locked-tree
```

Git refuses the main worktree, a locked worktree, an operation in progress,
and a worktree with modified, staged, untracked or unmerged files. `--force`
overrides the dirty check and also removes known submodule directories; it
can discard untracked and modified files. A locked worktree needs `--force`
twice; prefer `git worktree unlock ../tree` followed by a normal remove so the
lock is an explicit decision, not an accident.

Before using `--force`, inspect what would be lost:

```sh
git -C ../feature status --short
git -C ../feature diff
git -C ../feature status --porcelain --untracked-files=all
```

Commit or stash wanted changes, move untracked files out, or finish/abort any
merge, rebase, cherry-pick, revert or bisect inside the worktree. Removing a
worktree does not delete its branch; the branch stays in `refs/heads` and can
be checked out again elsewhere. A detached worktree's commits are another
matter (see below).

The helper `worktree_guard.py remove <path>` adds gates around this command:
it accepts only an exact registered linked worktree, rejects symlink
arguments and the main worktree, refuses locked trees and in-progress
operations, reports every dirty path before `--force`, and refuses a detached
`HEAD` not contained in any branch or tag unless `--allow-detached` is given.
It then runs `git worktree remove` and checks that the entry disappeared,
listing from the common git directory so it still works if you ran the helper
from inside the tree being removed.

## Detached worktrees and unreachable commits

When `HEAD` is detached, commits created there are not on a branch. Removing
the worktree deletes the only convenient ref to them. Git's reflog may keep
the old head reachable until gc, and `git fsck` / `git-recover` can still find
it if needed, but do not count on it for work you care about. `verify` warns
and `remove` refuses unless the commit is already contained in some ref
(branch, tag or remote-tracking branch), or you pass `--allow-detached`.

If you want the commits, create a branch first:

```sh
git branch saved-detached-work <sha>
```

Then remove the worktree normally; the branch remains.

## Prune stale admin entries

A linked worktree directory that was deleted without `git worktree remove`
leaves an entry in `$GIT_COMMON_DIR/worktrees/`. `git worktree list` marks it
`prunable`. Clean it with:

```sh
git worktree prune --dry-run --verbose
git worktree prune --verbose
git worktree prune --expire 3.months.ago
```

An explicit `git worktree prune` without `--expire` removes every stale entry
immediately, including one whose directory disappeared moments ago. `--expire
<time>` only removes missing worktrees older than that time; `git gc` uses
`gc.worktreePruneExpire`, whose default is `3.months.ago`. Locked worktrees
are never pruned, even when their directories are gone, which is why locking
is the right protection for a portable drive or network share.

`worktree_guard.py prune` defaults to a dry run and prints what would be
removed; `--apply` actually removes entries with `--verbose`; `--expire
<time>` is passed through. Read the dry-run output first. The helper points
out the repair path when entries are stale because a tree was moved.

## Repair before pruning

A moved worktree can look exactly like a missing one. Do not prune until you
have checked whether the working tree exists at a new path and can be
reconnected:

```sh
git worktree repair /new/path/to/tree
git worktree list
```

Run `repair` from the moved tree (or the main worktree with each moved path)
before any prune. If the entry has already been pruned, the moved tree's
`.git` file points into a missing admin directory; it is no longer a working
worktree of this repository. Its files are still on disk, and commits that
are not in the repository's object database cannot be recovered by repair.
Check the moved directory's files and commits before recreating anything.

## After removal

Confirm the registry no longer mentions the tree and that the intended refs
remain:

```sh
python3 skills/git-worktree/scripts/worktree_guard.py verify
git worktree list --porcelain
git branch --list
```

Removing a worktree never pushes, never deletes branches, and never runs gc.
If work was lost despite the checks, stop using the object database before
rescuing it and follow [`skills/git-recover/SKILL.md`](../../git-recover/SKILL.md).
