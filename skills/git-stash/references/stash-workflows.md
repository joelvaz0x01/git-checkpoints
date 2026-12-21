# Stash workflows

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

A stash entry is shaped like a small merge history:

- `stash@{0}` is a commit whose tree is the tracked worktree state at save time;
- its first parent is the base commit (`HEAD` when the stash was created);
- its second parent is a commit for the index state (staged changes);
- with `--include-untracked` or `--all`, a third parent holds the untracked
  (and for `--all`, ignored) files.

The stash stack is the reflog of `refs/stash`. `stash@{N}` is an index into
that reflog, so every drop or new push shifts the numbers of older entries.
Always re-run `list` before using an index, and quote the ref in a shell.

## Creating entries

```sh
git stash push -m "wip: parser rewrite"                  # tracked changes
git stash push --include-untracked -m "wip: parser"      # plus untracked files
git stash push --all -m "wip: parser"                    # plus ignored files
git stash push --keep-index --include-untracked -m "wip" # leave staged content
git stash push --staged -m "wip: index only"             # Git 2.35+ only
git stash push -m "wip: parser" -- src/parser.py          # one pathspec
```

`--include-untracked` adds untracked files to the stash and removes them from
the worktree; `--all` also captures ignored files. Both are easy to forget,
and an untracked file left behind is not in the entry, so `verify` cannot
report it as restored.

`--keep-index` is useful when you want to test exactly what is staged: it
stashes the whole worktree but leaves the staged content in place. The stash
entry still contains the full tracked state, so applying it later brings back
the worktree state that was saved, not just the unstaged part.

`--staged` is the opposite, added in Git 2.35: only the index is stashed and
the worktree keeps its unstaged edits. On older Git use a pathspec, or stage
everything first and use `--keep-index` the other way round.

The older `git stash save` has no pathspec support and is deprecated in
practice; prefer `push`.

## Applying

```sh
git stash apply 'stash@{0}'            # restore worktree content, keep the entry
git stash apply --index 'stash@{0}'    # also restore which paths were staged
git stash apply 'stash@{0}' -- src/parser.py   # only one path from the entry
```

`apply` never removes the entry. `pop` is `apply` followed by `drop` when the
apply succeeds; on a conflict it keeps the entry. Prefer `apply` so the entry
survives until `verify` passes and `check --drop` agrees.

`--index` restores the saved index state. Without it, every restored change is
unstaged, which is fine for continuing work but loses the "these were staged"
distinction. `--index` can conflict with worktree changes that were not part
of the stash; if it fails, apply without it and stage the paths yourself.

Do not combine `--index` with a pathspec apply unless you know the index state
for the untouched paths is irrelevant; the combination is restricted.

## Conflicts and partial applies

When `apply` reports a conflict:

- The stash entry is still present. Do not drop it and do not clear the stack.
- Resolve the conflicted paths, `git add` the resolution, and run the tests.
- `stash_guard.py verify 'stash@{0}'` compares the touched paths against the
  worktree. A path that is still in conflict or missing fails the check.
- Only after the content is right, run `check --drop` and then `git stash drop`.

`git stash apply` has no `--abort`; aborting means restoring the paths from
`HEAD` (`git restore --staged --worktree -- <paths>`), which is itself a
discard, so snapshot or commit anything you want to keep first.

## Stash to a branch

```sh
git stash branch fix/parser 'stash@{0}'
```

This creates a branch at the stash's base commit, checks it out, applies the
entry there, and drops the entry only if the apply succeeds. It is the cleanest
way to work on an entry whose base is far behind `HEAD`, because the apply
happens against the exact base the stash was created from.

## Inspecting

```sh
git stash list
git stash show --stat 'stash@{0}'
git stash show -p --include-untracked 'stash@{0}'   # Git 2.32+
git stash show -p 'stash@{0}^3'                      # the untracked commit itself
```

`show --include-untracked` and `--only-untracked` need Git 2.32+. On older
Git the untracked part is still at `stash@{0}^3`; `git show` it directly.

`stash_guard.py show` reports the base commit, parent count, whether the base
is an ancestor of `HEAD`, whether the entry is already in `HEAD` or currently
applied, and the file stat. `doctor` reports which of these features the
installed Git has.

## Dropping and clearing

```sh
python3 skills/git-stash/scripts/stash_guard.py check --drop 'stash@{0}'
git stash drop 'stash@{0}'

python3 skills/git-stash/scripts/stash_guard.py check --clear
git stash clear
```

`check --drop` passes when the entry's touched paths match `HEAD` or match the
worktree, including the untracked commit when there is one. It deliberately
does not compare the index; a verified worktree is enough to say the changes
exist, and dropping does not depend on staging.

A dropped or cleared entry becomes unreachable through `refs/stash`, but the
commit objects usually stay in the object database until garbage collection.
Recovery is covered in
[`../git-recover/SKILL.md`](../git-recover/SKILL.md); stop and read it before
running another stash command that might overwrite the stack.
