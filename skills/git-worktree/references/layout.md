# Worktree layout, state and configuration

A linked worktree shares the repository's object database, refs under
`refs/`, hooks and config, but has its own `HEAD`, index, working tree and
per-worktree state. Understanding which path is shared explains why some
changes are visible everywhere and others are local to one directory.

## Shared and per-worktree state

| State | Location | Shared? |
|---|---|---|
| Objects, `refs/heads/*`, `refs/tags/*`, `refs/remotes/*` | `$GIT_COMMON_DIR` | Yes, all worktrees see the same branches and commits |
| `config` | `$GIT_COMMON_DIR/config` | Yes, unless `extensions.worktreeConfig` splits it |
| `HEAD`, index, `MERGE_HEAD`, `CHERRY_PICK_HEAD`, rebase state | `$GIT_DIR` for that worktree | No, each worktree can be on a different commit or operation |
| `refs/bisect`, `refs/worktree`, `refs/rewritten` | per worktree | No, pseudo refs and these namespaces stay local |
| Hooks, worktrees registry | `$GIT_COMMON_DIR` | Yes |
| Working files | each worktree directory | No, separate checkouts |

For the main worktree, `$GIT_DIR` and `$GIT_COMMON_DIR` are the same
directory. For a linked worktree, `$GIT_DIR` is
`$GIT_COMMON_DIR/worktrees/<id>` and `$GIT_COMMON_DIR` points back to the main
repository's git directory. Git records that link in a plain file named
`.git` at the top of the linked worktree:

```text
gitdir: /path/to/main/.git/worktrees/feature
```

Do not edit that file while the worktree is attached; use `git worktree move`
or `git worktree repair`. Direct ref access is also unsafe: ask
`git rev-parse --git-path <name>` or use a Git command, because a path may
belong to `$GIT_DIR` or to `$GIT_COMMON_DIR`.

Inside a linked worktree, `git rev-parse --show-toplevel` names that worktree,
`--absolute-git-dir` names its private admin directory, and
`--git-common-dir` names the shared repository directory. The helper uses
these instead of assuming `.git/`. In a bare repository there is no working
tree, `--show-toplevel` fails, but linked worktrees can still be added and
listed.

## The worktrees registry

The shared git directory has a `worktrees/` folder, one subdirectory per
linked worktree. Its name is usually the basename of the worktree path, with
a number appended when two basenames collide:

```text
$GIT_COMMON_DIR/worktrees/feature/
  gitdir      # points back to the working tree's .git file
  HEAD        # this worktree's current commit or symbolic ref
  index       # this worktree's index
  locked      # present only while locked; contains the lock reason
  ...
```

The main worktree has no entry in `worktrees/`; it is the first record in
`git worktree list`. A linked worktree is stale when its directory is gone or
its `.git` link no longer resolves. `git worktree list` marks it `prunable`
(with the reason in verbose and porcelain output), and `git worktree repair`
or `git worktree prune` deals with it. Never delete the `worktrees/<id>`
folder by hand while the linked tree still exists; it holds that tree's
`HEAD`, index and in-progress operation state.

## Locking

```sh
git worktree lock --reason 'usb drive' ../portable
git worktree list --porcelain
git worktree lock ../portable
git worktree unlock ../portable
```

Locking writes a `locked` file into the admin directory and prevents
automatic pruning, `git worktree prune`, `git worktree move` and
`git worktree remove` from touching it. It does not make the working tree
read-only and does not stop you editing or committing inside it. `git
worktree add --lock` creates the lock without a race; `--reason` stores a
plain-text explanation shown by `list --verbose` and porcelain `locked`.

A locked worktree with a missing directory is retained by prune. The main
worktree cannot be locked or unlocked. To move or remove a locked tree with
Git directly, pass `--force` twice; the helper refuses it and asks you to
unlock first, which is harder to do by accident.

## Configuration

`worktree.guessRemote` (default false) makes `git worktree add <path>`
without a commit-ish look for a remote-tracking branch matching the path
basename and base the new branch on it, instead of branching from `HEAD`.
The `--guess-remote` and `--no-guess-remote` options override one command.
If several remotes match, `checkout.defaultRemote` resolves the ambiguity.

`worktree.useRelativePaths` (Git 2.48+) makes the `.git` link and admin
`gitdir` files store relative paths instead of absolute ones. It implies the
`extensions.relativeWorktrees` repository extension, so older Git versions
refuse to open the repository; know what Git your collaborators run before
turning it on. `--relative-paths` and `--no-relative-paths` override the
setting per command, and `git worktree repair` updates a mismatch between the
two. Relative links make a checkout relocatable as a unit, but are easy to
break if only one side is moved.

`extensions.worktreeConfig` (Git 2.20+) enables per-worktree config in
`$GIT_DIR/config.worktree`, read after the shared config. Use
`git config set --worktree <key> <value>` to set it. When enabled, move
`core.worktree` and `core.bare=true` out of the shared config into the main
worktree's `config.worktree`; shared `core.sparseCheckout` is also usually a
mistake because sparse checkout is per worktree.

## Bare repositories and submodules

A bare repository can be the main repository for linked worktrees. It has no
main working tree of its own, so `git worktree list` shows it as `bare`, and
`git worktree add` can create linked worktrees that share its refs. Commit-ish
`HEAD` may not resolve in a fresh bare repository until a branch is set, so
pass an explicit branch or commit. The bare repository directory is the main
record and cannot be removed or moved as a worktree.

Linked worktrees with submodules cannot be moved with `git worktree move`.
Git refuses rather than leaving submodule gitlinks pointing at the old path.
`git worktree repair` can reestablish links after some manual moves, but
submodule working directories may still need `git submodule update`. Test a
submodule worktree after moving or repairing it. `git worktree remove --force`
can remove a worktree with submodules, deleting its submodule checkouts; treat
that as destructive to any uncommitted submodule work.
