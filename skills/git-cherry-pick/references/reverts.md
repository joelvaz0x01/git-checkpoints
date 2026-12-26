# Reverting published commits

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

`git revert` makes a new commit whose diff is the inverse of an existing
commit. It does not remove the original, so anyone who already pulled it keeps
a consistent history and can pull the revert. That is why it is the safe undo
for commits that have left your machine: rebasing or resetting them is a
history rewrite that breaks other clones.

When a mainline regression is found after commit, the kernel's regression
policy (`Documentation/process/handling-regressions.rst`) says to restore the
known-good state first and fix forward on a branch with a reproducer test.
`git revert` is that first step; it is quick, reviewable and reversible.

## A plain revert

```sh
git revert <sha>
git revert --no-edit <sha>       # accept the prepared message
git revert -n <sha1> <sha2>      # apply both inverses to the index, no commit
```

The new commit message names the reverted commit:

```
Revert "fix(parser): reject a truncated header"

This reverts commit 0123456789abcdef0123456789abcdef01234567.
```

The revert applies to the tree where it runs. If code has changed around the
reverted lines, Git stops on a conflict just like a cherry-pick; resolve,
`git add`, then `git revert --continue` per
[`conflicts.md`](conflicts.md).

A range is applied **newest commit first**, the reverse of cherry-pick:

```sh
git revert A..B      # reverts B first, then down to the commit after A
```

That order unwinds dependent changes one at a time, so a series that added a
feature in several commits is removed in the order it was built. Explicit
shas on the command line are applied in the order given, which is rarely what
a range should do.

An explicit commit or range listing also accepts `--empty=drop|keep|stop` on
Git 2.45+, and older Git has `--allow-empty` and the deprecated `--keep-redundant-commits`
fallback. A revert that is already present stops by default
and offers `--skip`.

## Reverting a merge commit

A merge commit has two parents and no single diff of its own, so Git needs to
know which parent is the mainline:

```sh
git show --no-patch --format='%P%n%s' <merge-sha>
git revert -m 1 <merge-sha>
```

Parents are numbered in the order Git records them, left to right in `%P`.
For a normal merge of `topic` into `main`, the first parent is `main` (the
branch that was checked out) and the second is `topic`. `-m 1` keeps parent 1
as the mainline and applies the inverse of what the merge brought from parent
2, which removes `topic`'s changes from the result. `-m 2` would keep `topic`
as the mainline and remove the changes that `main` had relative to it — almost
never what someone asking to "revert the merge" means.

Check both facts before running it:

1. the parent order (`%P`);
2. `git show --stat -m <merge-sha>` for what the merge actually changed.

A merge that brought in hundreds of files is worth a second thought before
one command removes all of them.

## Reverting a revert

After `git revert -m 1 <merge>`, the side branch's commits are still reachable
from the merge, so Git considers the branch merged and a later
`git merge topic` does nothing. To restore the branch's changes, revert the
revert itself:

```sh
git revert <revert-sha>
```

That applies the original patch again as a new commit. The same idea applies
to an ordinary reverted commit: revert the revert rather than rebasing the
original back in.

`verify --revert <original-sha>` checks that the inverse of `<original-sha>`
is in `HEAD`, which is the evidence that the revert landed. The revert commit
itself is a normal new commit; review it with `git show` and the project's
tests.

## Revert is not reset or recover

| You want | Use | Why |
|---|---|---|
| Undo a commit others may have pulled | `git revert` | Adds a commit; nobody's clone breaks |
| Remove a commit from a private branch | `git rebase` or `git reset` | Rewrites only your unpublished history |
| Get back work a reset or drop removed | `git-recover` skill | The old objects still exist in the reflog and object database |
| Undo a merge that was never pushed | `git reset --hard <pre-merge>` | Nothing else refers to the merge yet |

Never force-push a reverted branch as part of this skill. If a commit must
disappear from public history, that is a separate, explicit decision by the
repository owner — not an undo.
