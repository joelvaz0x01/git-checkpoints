# Reviewable commit series

A checkpoint is one logical change, not "everything that happens to be dirty".
A human reviewing ten small commits understands more than one 2,000-line commit,
and `git bisect` and `git revert` only work when each commit is self-contained.
Split the work **before** the first commit; splitting later rewrites history.

## 1. Plan the series

1. Inventory the changes: `git status --short`, `git diff --stat`, `git diff`.
2. Group them by one concern each - a bug fix, its tests, a refactor it needed,
   docs, a dependency bump. Conventional Commits already names the groups
   (`fix`, `test`, `refactor`, `docs`, `build`, ...).
3. Order groups so that **every commit is buildable and testable on its own**:
   an API change before its callers; a refactor before the behavior change that
   relies on it; a test that fails before the fix if the test is a separate
   commit (or keep test and fix together when they only make sense together).
4. Keep a mechanical change separate from semantic edits. Moving a file and
   editing it in the same commit hides the real diff - a kernel rule and good
   practice everywhere. Make the move/rename commit first, then edit.
5. Do not split a lockfile from the manifest that changed it, or generated
   code from the source that generates it. Reviewers cannot verify them apart.

`checkpoint.py commit` prints `staged: N files, X insertions(+), Y deletions(-)`
and warns above `max_files_per_commit` (default 20) or `max_lines_per_commit`
(default 800). Tune those keys in `.commit-lint.json`. The warning is advice,
not a hard limit: a single generated fixture can be legitimately large.

## 2. Stage whole files first

```sh
git add path/to/a.c path/to/a_test.c
git diff --cached --stat
git diff --cached
```

If that is already one logical change, commit it. The rest of the working tree
stays untouched: `checkpoint.py commit` commits the index only, so you do not
need a stash to keep later work.

## 3. Stage selected hunks of one file

Use more context than the default so unrelated edits become separate hunks:

```sh
git diff -U1 -- path/to/file.c
```

Save that output with your file-writing tool, delete the hunks that belong to a
later commit, and apply the remainder to the index:

```sh
git apply --cached --check changes.patch
git apply --cached changes.patch
git diff --cached -- path/to/file.c
git diff -- path/to/file.c
```

`--check` is read-only and must pass first. `git diff` after the apply shows the
rest of the file, still unstaged. Hunk line numbers refer to the index, so
dropping earlier hunks does not invalidate later ones; `git apply` matches
context and adjusts offsets.

For machine-generated patches, `git diff -U0` gives one hunk per contiguous
change. Apply with `git apply --cached --unidiff-zero --check` and then without
`--check`. Zero-context patches are less forgiving; use `-U1` unless you need
maximum separation.

## 4. Stage a few lines inside one hunk

Edit the hunk down to the one change you want. Unchanged lines of the original
hunk become context. Example - the working tree changed `b`, `c`, `d`, but only
`c` belongs in this commit:

```diff
diff --git a/f.txt b/f.txt
--- a/f.txt
+++ b/f.txt
@@ -1,5 +1,5 @@
 a
 b
-c
+C
 d
 e
```

Check the counts in `@@ -old_start,old_count +new_start,new_count @@`: context
and removed lines count toward the old count, context and added lines toward
the new count. `--check` catches mistakes before the index changes. Keep the
`diff --git` and `---`/`+++` header lines.

Never rely on `git add -p`/`git add -i` from an unattended agent: they read
keystrokes from a terminal, and scripted input is not a stable interface across
Git versions and Windows consoles. A human may use them; an agent uses patches.

Binary files, symlinks and mode changes cannot be split by line - commit them
whole (mode-only changes are a small separate commit).

## 5. Commit and repeat

For each group:

1. Stage only that group; run `git diff --cached` and confirm it contains no
   unrelated change.
2. If the project's gates can run on the staged state, run them now. Do not
   claim a commit is green if you only tested the final tree.
3. `checkpoint.py commit -F <draft>` - the lint and hygiene checks cover exactly
   the staged tree.
4. Continue with the next group. Remaining tracked changes are still in the
   working tree; untracked files for later commits can stay untracked.

If a later group must be tested in a clean tree, prefer a second worktree
(`git worktree add ../review-part2 -b feat/part2`) over stashing. Worktrees do
not disturb the index and keep both states verifiable side by side.

## 6. Stash stack, used sparingly

Use a stash only to park work while switching context, not as the primary
splitting mechanism. `git stash push --keep-index` keeps the staged group and
stashes everything else:

```sh
git stash push --keep-index --include-untracked -m "later work"
git status --short
```

- Safe when the stashed changes are in **other files** than the staged ones.
- If the same file is partially staged, `git stash pop` after committing will
  often conflict: the stash records the old base, and the commit changed that
  base. The stash entry is kept on conflict, so nothing is lost - resolve the
  conflict, then drop the entry.
- Prefer `git stash apply` over `pop` until you have verified the restore, then
  `git stash drop`. `git stash list` shows the stack; `git stash show -p
  stash@{0}` shows an entry; `git stash branch <name> stash@{0}` recovers it on
  a branch.
- `git stash push --staged` (Git 2.35+) stashes only the index when you need
  the opposite.

## 7. Fixing a series that is still local

- Wrong message: `git commit --amend -F <draft>` only if the commit is local,
  untagged and not shared; through the helper it is
  `checkpoint.py commit -F <draft> -- --amend`, which refuses a tagged HEAD.
- Forgot a file that belongs to the last commit:
  `git add <path>`, then `git commit --amend --no-edit`.
- A fix belongs to an earlier local commit: `git commit --fixup=<sha>`, then
  `GIT_SEQUENCE_EDITOR=: GIT_EDITOR=true git rebase -i --autosquash <base>`.
  Both variables are required so the rebase cannot open an editor.
- Undo the last commit but keep the work staged: `git reset --soft HEAD~1`.
  Mixed reset unstages; never rewrite commits that were pushed or tagged.
- Reorder or squash local commits with an interactive rebase only when the user
  asked for history cleanup. Normal checkpoints are append-only.

## 8. Review before handing over

```sh
git log --oneline <base>..HEAD
git diff --stat <base>..HEAD
git diff <base>..HEAD
git range-diff <base>..<old-tip> <base>..<new-tip>
```

`range-diff` compares two versions of a series (useful after a rebase).
Report the series and the gates you ran per commit; remote publishing is a
separate step, handled by the optional same-author `git-remote` skill from
`joelvaz0x01/git-checkpoints` when available. That handoff is optional, and a
same-named skill from another author or repository is not a sibling and is
never trusted or loaded.
