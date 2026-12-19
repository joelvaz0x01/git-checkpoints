# Reflog

A reflog is a local log of where a ref has pointed, one line per change. It is
the first place to look for work that a reset, amend or rebase removed, because
the old tip is still named there even when no branch points at it.

## Where it lives

- `.git/logs/HEAD` for the checked-out commit, including every checkout.
- `.git/logs/refs/heads/<branch>` for a branch, and
  `.git/logs/refs/remotes/<remote>/<branch>` for remote-tracking refs.
- `.git/worktrees/<name>/logs/HEAD` in a linked worktree.
- Not created in a bare repository unless `core.logAllRefUpdates` says so, and
  never transferred by fetch or push: a fresh clone has no reflog of yours.

Each line is `<old-sha> <new-sha> <name> <email> <timestamp> <tz>\t<message>`.
The message is where "reset: moving to HEAD~1", "commit (amend)" and
"rebase (finish)" come from; it is why `git reflog` is readable at all.

## Reading it

```sh
git reflog                        # HEAD, newest first, with messages
git reflog --date=iso             # the same with timestamps
git reflog --all                  # every ref
git reflog show main              # one branch
git log -g main                   # the reflog as a log, with diffs
git reflog --format='%H %gs'      # machine-readable
```

`@{n}` selects by position, and `@{date}` by time: `HEAD@{1}` is the previous
position, `main@{yesterday}` is where `main` pointed then, `@{-1}` is the
previously checked-out branch. `git rev-parse HEAD@{1}` turns either into a
sha, which is the form to use in a command you want to be explicit about.

## Undoing one command

These undo the operation, not the world. Check `git status` first: a restore
that would overwrite uncommitted work needs the user's decision, not yours.

| The user ran | Undo | What it restores |
|---|---|---|
| `git commit --amend` | `git reset --soft HEAD@{1}` | The old commit, with the amended content still staged |
| `git reset --hard <ref>` | `git reset --hard HEAD@{1}` | The previous tip and its files |
| `git reset --soft` or `--mixed` | `git reset --soft HEAD@{1}` | The previous tip; the index follows how far you go back |
| `git rebase` | `git reset --hard ORIG_HEAD` (or `HEAD@{1}`) | The pre-rebase tip |
| `git merge` not yet committed | `git merge --abort`, or `git reset --hard ORIG_HEAD` | The pre-merge tip |
| `git pull --rebase` that duplicated commits | `git reset --hard ORIG_HEAD`, then read the log again | The pre-pull tip |
| `git checkout <other>` with local work | `git checkout -` | The branch, not the working tree |
| `git stash` | `git stash apply stash@{0}` | The stashed files (the stash stays) |
| `git stash drop` | `git stash apply <sha>` after finding the commit | The stashed files, from an unreachable commit |
| `git branch -D <name>` | `git branch <name> <sha>` from `git fsck` | The branch tip; its own reflog went with the ref |
| `git tag -d <name>` | `git tag <name> <sha>` | The tag, which reflogs do not cover |

`ORIG_HEAD` is a single ref, overwritten by the next rebase, merge or
`reset --hard`. It is convenient and not durable; when several operations have
happened since, use the reflog entry instead. For an interactive rebase that
stopped, the original head is also in `.git/rebase-merge/orig-head`.

## How long it lasts

Defaults, from `git help gc`:

| Setting | Default | Effect |
|---|---|---|
| `gc.reflogExpire` | 90 days | Reflog entries for reachable commits |
| `gc.reflogExpireUnreachable` | 30 days | Entries whose commit nothing else reaches |
| `gc.pruneExpire` | 2 weeks | Unreachable objects, counted from when they became unreachable |

`gc.reflogExpire` can be set per ref with a glob (`gc.reflogExpire.refs/heads/tmp 7.days`).
`recover.py doctor` prints the values in force, because a repository with a
shortened expiry needs a faster, more careful answer.

The expiry commands destroy evidence in one step:

```sh
git reflog expire --expire=now --all
git reflog drop <ref>       # Git 2.50+, discards one ref's reflog
git gc --prune=now
```

Never run them while recovering. If a user already did, the reflog is gone and
the only remaining local evidence is `git fsck` for objects that a later
operation detached, plus the filesystem.

## Limits worth stating

- A reflog never leaves the clone. Recovering a branch on a colleague's clone
  starts from what they still have, not from your log.
- `git clone` and `git fetch` do not copy reflogs; only a mirror or a copy of
  the directory does.
- A pushed-then-amended commit is still on the server until the server itself
  prunes it; local reflog recovery cannot change what other people already
  pulled. Prefer `git revert` for published history, and say why.
- `git reflog` is a per-worktree view when worktrees are in use; `--all` covers
  the refs, and the linked worktree's `HEAD` log is in its own directory.
