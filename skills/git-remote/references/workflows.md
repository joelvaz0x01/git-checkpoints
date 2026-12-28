# Remote workflows

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

Examples use `skills/git-remote/scripts/remote_guard.py`. Replace that prefix
with the folder containing this `SKILL.md` when the skill is installed alone.
The planning commands are read-only; every Git command below is run by you
after reading the plan. Run a command only for the remote and branch the user
or project rules authorized; a local commit alone is not permission to push.

If the user explicitly asks for ongoing online management, ask/confirm that
scope once, run `online enable`, and then use `online fetch`, `online pull` and
`online push` instead of the manual Git commands below while the local marker
is enabled. While enabled, manage all remote operations for the task through
these commands, not only local Git work; they run the same gates and execute
only a passing plan. Check state with `online status`. When the user asks to
stop, run `online disable` immediately and return to planning plus per-action
permission. See [`online.md`](online.md).

## Sync a branch from its upstream

```sh
python3 skills/git-remote/scripts/remote_guard.py inspect
python3 skills/git-remote/scripts/remote_guard.py plan fetch origin
git fetch --prune --atomic origin
python3 skills/git-remote/scripts/remote_guard.py plan pull --ff-only
git pull --ff-only origin main
python3 skills/git-remote/scripts/remote_guard.py verify origin main
```

If `plan pull --ff-only` reports divergence, do not force a fast-forward.
Inspect the local-only commits with `git log --oneline origin/main..HEAD`, then
choose one explicit integration:

```sh
# Private local commits replayed on top:
git pull --rebase origin main
# Or keep the history and create a merge commit:
git pull --no-rebase origin main
```

Resolve conflicts in the normal way and verify the result.

## First push of a new branch

```sh
git switch -c feature
# make and commit changes
python3 skills/git-remote/scripts/remote_guard.py plan push origin feature
git push -u origin refs/heads/feature:refs/heads/feature
python3 skills/git-remote/scripts/remote_guard.py verify origin feature
```

The missing remote-tracking ref makes this a first push, and `plan push` adds
`-u` when the branch has no upstream. The full refspec avoids guessing a
destination from `push.default`. If the remote branch already exists, a normal
non-force push fails instead of overwriting it; fetch and inspect before
deciding whether the histories differ.

## Commit to a feature branch after a first push

```sh
# commit the next change
python3 skills/git-remote/scripts/remote_guard.py plan push origin feature
git push origin refs/heads/feature:refs/heads/feature
python3 skills/git-remote/scripts/remote_guard.py verify origin feature
```

`plan push` reports `ahead N` for a fast-forward push and `behind N` if the
remote has commits you have not fetched or integrated. It never emits a force
option unless `--rewrite` was passed and the rewrite checks pass.

## Work with a fork: origin and upstream

A fork usually has two remotes with different roles:

- `origin` — your fork, where you push branches.
- `upstream` — the canonical project, where you fetch updates from.

```sh
git remote add upstream https://example.invalid/project.git
python3 skills/git-remote/scripts/remote_guard.py inspect
python3 skills/git-remote/scripts/remote_guard.py plan fetch upstream
git fetch --prune --atomic upstream
git switch main
git pull --ff-only upstream main
git push origin refs/heads/main:refs/heads/main
```

Feature branches normally track `origin/feature` while `main` tracks
`upstream/main`. `plan pull --ff-only upstream main` works for an explicit
pull; repair `main` tracking with:

```sh
git branch --set-upstream-to=upstream/main main
```

Keep `origin` and `upstream` separate: do not push to `upstream` unless you have
permission and intend to publish there, and never use `git push --mirror` to
copy everything from a fork.

## Repair or change tracking

Use `inspect` to see what a branch actually tracks. If a branch points at a
deleted remote branch it shows `gone`; if it tracks a local branch it shows
`local`, not a remote-tracking branch.

```sh
git branch --set-upstream-to=origin/feature feature
python3 skills/git-remote/scripts/remote_guard.py verify origin feature
```

`verify` checks both that the local and remote-tracking refs are in sync and
that the branch's upstream config points at the intended remote branch. It
fails with the exact repair command when they differ.

## Clean up gone and stale branches

```sh
python3 skills/git-remote/scripts/remote_guard.py plan fetch origin
git fetch --prune --atomic origin
python3 skills/git-remote/scripts/remote_guard.py inspect
git branch --merged
git branch -d old-feature
```

The pruned fetch removes only stale `refs/remotes/origin/*` refs. It never
removes local branches. `git branch -d` refuses to delete a branch whose commits
are not merged, which is the safe default; use `git branch -D` only after
confirming the branch is obsolete and no unmerged work needs recovery. If the
remote branch was moved rather than deleted, repair tracking instead of
deleting the local branch.

## Verify and force-with-lease a deliberate rewrite

Use this only for history you own and other people have not based work on. A
rebase, amend or reset changes commit ids, so a normal push is rejected.

```sh
python3 skills/git-remote/scripts/remote_guard.py plan fetch origin
git fetch --prune --atomic origin
python3 skills/git-remote/scripts/remote_guard.py inspect
python3 skills/git-remote/scripts/remote_guard.py verify --rewrite origin feature --expect <fetched-remote-oid>
python3 skills/git-remote/scripts/remote_guard.py plan push --rewrite origin feature
git push --force-with-lease=refs/heads/feature:<fetched-remote-oid> origin refs/heads/feature:refs/heads/feature
python3 skills/git-remote/scripts/remote_guard.py verify origin feature
```

Replace `<fetched-remote-oid>` with the exact full commit id printed by
`verify --rewrite` (or read it with `git rev-parse origin/feature`). The
verification passes only when both sides have commits the other lacks and share
a merge base; it lists the remote-only commits that the push would drop. The
pinned lease makes the server reject the push if the remote changed after your
fetch. Do not use bare `--force` or an unpinned `--force-with-lease` after a
stale inspection. If the branch is only behind the remote, the plan blocks the
rewrite; fetch and integrate instead.

## Recovery after a wrong remote operation

- **Wrong upstream tracking:** run `git branch --set-upstream-to=<remote>/<branch>
  <local-branch>` and `verify`.
- **Accidentally pruned only locally?** The remote-tracking ref can be fetched
  again with `git fetch --prune --atomic <remote>` while the remote branch
  exists. A deleted local branch is a local recovery problem; inspect the
  reflog or use the optional same-author `git-recover` skill if available.
- **Bad merge or rebase started by a pull:** resolve conflicts and continue, or
  abort the in-progress merge/rebase with the command Git printed, then re-plan
  with `plan pull`. The helper refuses to plan while an operation is in
  progress.
- **Need to back out a local reset:** use the reflog or the optional
  same-author `git-undo` skill if available; do not force push to repair local
  state.
