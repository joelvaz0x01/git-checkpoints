# Patch workflows

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

Every workflow uses only core Git and local files. The helper never runs the
export, apply, continue or abort command for you; use it to plan, inspect and
gate, then run the Git command yourself.

## Export and apply a mailbox series

Plan what will be exported, write the patches, verify them, and apply them in
the receiving repository.

On the source repository:

```sh
python3 skills/git-patch/scripts/patch_guard.py doctor
python3 skills/git-patch/scripts/patch_guard.py plan HEAD~2
git format-patch -o patches HEAD~2
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch patches/0002-feat-two.patch
```

Copy the `patches/` directory to the receiving machine. In a repository at
the matching base commit with a clean worktree:

```sh
python3 skills/git-patch/scripts/patch_guard.py verify patches/0001-feat-one.patch patches/0002-feat-two.patch
git am patches/0001-feat-one.patch patches/0002-feat-two.patch
git log --oneline -3
```

Pass the files in patch order. If you exported with `--cover-letter`, apply
only the numbered commit patches, not `0000-cover-letter.patch`. When a
series is already applied, `verify` reports the reverse check and you should
drop those patches from the input rather than applying them twice.

To export a whole branch up to a base, use `base..topic`; to include the root
commit, use `--root`. Merge commits are skipped by default, so for history
with merges use `git-bundle` or a rebase-based flow instead.

## Apply a raw diff

When you only want file changes and will make your own commit:

```sh
git diff base..tip --output=change.diff
python3 skills/git-patch/scripts/patch_guard.py verify change.diff
git apply --check change.diff
git apply change.diff
git add -- changed-file.txt
git commit -F <draft>
```

`git apply --check` is read-only. `git apply` changes the worktree but creates
no commit and does not stage anything, so review `git status` and stage only
the paths you intend. Add `--index` or `--cached` only when you deliberately
want the index updated as well. `git commit -F <draft>` records the commit; if
the repository uses the [`git-checkpoints`](../../git-checkpoints/SKILL.md)
skill, commit through its helper so the project's lint and secret scan run too.

## Resolve an `am` conflict

A mailbox patch that does not apply cleanly stops the series and leaves state
in `.git/rebase-apply`. Inspect the failed patch and resolve it like any other
conflict:

```sh
python3 skills/git-patch/scripts/patch_guard.py check
git am --show-current-patch=diff
```

Edit the conflicted files, remove the marker lines, then stage the resolved
paths:

```sh
git add -- parser.txt
python3 skills/git-patch/scripts/patch_guard.py check
GIT_EDITOR=true git am --continue
```

`check` fails while unmerged paths or staged markers remain, and prints the
continue command only once the staged state is clean. It never edits files or
runs `git am --continue` itself. Use `git am --abort` to restore the original
branch and stop the series, or `git am --skip` to drop only the current patch.
With `git am -3` Git falls back to a three-way merge when the base blobs are
available locally, which resolves more context drift than plain `git am`.

If `git am` stops because the patch is empty (for example an exported empty
commit), resolve it with `git am --continue` only after staging real changes,
or use `git am --allow-empty` to record the empty commit, `git am --skip` to
drop it, or the `--empty=drop|keep|stop` mode when starting the series.

## Compare or revise a series

`git range-diff` compares two versions of a series without applying either.
It is useful when patches were edited or rebased and you want to see what
changed:

```sh
git range-diff base..old-topic base..new-topic
```

Use `git format-patch --range-diff=base..old` to include the comparison in a
new version of the series when you need to explain the revision. The helper's
`plan` does not run `range-diff`; run it directly on two committed ranges.

## Troubleshooting

- **Nothing exported:** `git format-patch` with no revision argument writes
  nothing. Pass a since commit, a range or `--root`.
- **Context mismatch:** check the base commit and changed paths. `git am -3`
  can help when blobs are present; otherwise adjust the patch or rebase the
  source branch in the repository where it was written.
- **Already applied:** `verify` reports that the reverse check passes. Drop
  the patch, or confirm with `git apply --reverse --check` before deciding.
- **Malformed or non-patch input:** `verify` reports that `git apply --check`
  found no valid patch, or a path outside the worktree. Do not use
  `--unsafe-paths`; fix the patch instead.
- **Unwanted state:** `git am --show-current-patch=diff` shows the current
  patch, and `git status` shows conflicted stages. `git am --abort` returns to
  the state before the series.
