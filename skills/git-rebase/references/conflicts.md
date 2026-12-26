# Conflicts during a rebase

A rebase applies each commit separately, so the same textual conflict can
appear once per commit as the series walks past it. That is normal and it is
why a rebase is more work than a merge: the resolution is needed at each step,
and each step produces a new commit that must compile on its own.

## Read the state before resolving

```sh
git status
git log --oneline -1 REBASE_HEAD
git show REBASE_HEAD            # the commit being applied
git rebase --show-current-patch # the patch that failed
```

`REBASE_HEAD` is the commit whose application stopped, which is not `HEAD`:
`HEAD` is the last commit already replayed, so it belongs to the *new* base.
That inversion is the source of most confusion in a rebase.

Which side is which:

| During a rebase | Means |
|---|---|
| "ours" / stage 2 | the new base, including commits already replayed |
| "theirs" / stage 3 | the commit being applied right now |

This is the opposite of a merge, and it is why `git rebase -Xours` throws away
the commit's own changes instead of keeping them. Resolve by hand, or use
`git checkout --theirs <path>` knowing it means "the commit being replayed".

## The loop

1. `git status -s` names the unmerged paths; `rebase_guard.py status` adds what
   kind of unmerged each one is (both modified, deleted by them, and so on).
2. Edit each path. Keep both sides' intent where both are real; do not keep
   markers because the file "looks busy".
3. `git add <path>`. On Git 2.56+, `git add --resolved` stages every unmerged
   path whose working copy has no conflict markers and refuses the whole set if
   any still has one; the guard's `check` still scans the staged result before
   `continue`.
4. `rebase_guard.py continue`.

`continue` refuses while a path is unmerged or a marker is staged, then runs
`git rebase --continue` with `GIT_EDITOR=true` so the prepared message is
accepted. Use `--edit` only when the message must change, because an editor in
the middle of an automated sequence is where rebases get abandoned.

Markers are checked for all three styles: `<<<<<<<`, `>>>>>>>` and the
`|||||||` base marker written by `merge.conflictStyle=zdiff3`. Set that style
before a long series:

```sh
git config set merge.conflictStyle zdiff3
```

It shows the common ancestor inside the conflict, which is usually enough to
see what each side actually changed.

## When the same conflict keeps coming back

`rerere` records a resolution and replays it when the identical conflict
appears again — the normal case when rebasing a long series onto a base that
changed in the same place, and when the rebase is aborted and retried.

```sh
git config set rerere.enabled true
git rerere status     # what it has recorded
git rerere diff       # the resolution it will apply
git rerere forget <path>   # discard a resolution that is now wrong
```

`rerere.autoupdate=true` stages the recorded resolution for you. Both are worth
having on for a branch that will be rebased more than once; neither replaces
reading the file, because a stale resolution is applied silently.

## Empty and already-applied commits

A commit that becomes empty during a rebase usually means its change is already
in the new base. The useful question is whether it is *really* upstream:

```sh
git cherry -v <new-base> <branch>   # "-" marks commits whose patch is upstream
git range-diff <old-base>..<old-tip> <new-base>..<new-tip>
```

Then choose:

- The change is upstream: dropping the commit is correct, and `continue`
  reports it.
- The change is not upstream, but the resolution removed it: the earlier
  resolution was wrong. Abort, or `edit` the commit that introduced it.
- The commit was empty on purpose (`git commit --allow-empty`, a marker commit):
  keep it with `--empty=keep` (Git 2.45) or by making it non-empty.

`--empty=drop|keep|stop` controls commits that start non-empty and become empty
after rebasing; commits that started empty are kept unless `drop` is chosen.
Before Git 2.45 the same job is `--keep-empty` (keep) and the default (drop).
`stop` is the careful choice: it turns a silent disappearance into a decision.

## Stopping, skipping and leaving

| Command | Effect | When |
|---|---|---|
| `continue` | commit the resolution, apply the next step | the conflict is resolved |
| `skip` | drop the stopped commit, apply the next step | its change is already upstream |
| `abort` | restore the branch tip from before the rebase | the plan was wrong |
| `quit` | forget the rebase, keep `HEAD`, the index and conflict markers as they are | the work should continue by hand |
| `edit-todo` | change the remaining steps | a later step is wrong |

`skip` is the dangerous one: the commit's changes leave the result and only
`ORIG_HEAD` still points at them. `rebase_guard.py skip` therefore refuses while
conflicts are unresolved; `--force` is for the case where the stopped commit is
known to be obsolete and its resolution is deliberately discarded.

`quit` is not `abort`. It leaves `HEAD` at the last successfully replayed
commit, removes the rebase state, and leaves the index and worktree exactly as
the rebase stopped: conflict paths stay unmerged with their markers in the
worktree rather than being staged as a resolution. That is useful when the
series should be rebuilt by hand, and confusing when someone expected the old
branch back. `rebase_guard.py quit` says which one happened.

## When the resolution needs an earlier commit

A later commit sometimes conflicts because an earlier one was resolved
differently. Three options, in order of preference:

1. `abort`, fix the earlier commit in the source branch, and replay again with
   `rerere` on. The result is a series that was correct at every step.
2. Stop at the earlier commit with `edit`, amend it, `continue`, and resolve the
   later conflict against the corrected history.
3. Resolve the later conflict on top. This works, but the earlier commit no
   longer builds on its own, and `git rebase -i --exec "make test"` will say so
   on the next run.

## Merges inside a rebase

With `--rebase-merges`, a conflict can come from a recreated merge rather than
from a replayed commit. `git status` shows the same unmerged paths, and the
resolution is a normal merge resolution; the difference is only that the merge
commit is synthesized from the todo list's `merge` line. If the merge itself is
unwanted, `--edit-todo` can remove it, which is usually better than resolving a
merge the branch should not contain.
