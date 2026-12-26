# Conflicts

A merge conflict means Git found two changes to the same region that it will not
combine on its own. It is not an error and not a failure of the merge: it is the
point where a human has to state an intent. The index holds three versions of
each conflicted path:

| Stage | Name | Meaning |
|---|---|---|
| 1 | base | the common ancestor's version |
| 2 | ours | `HEAD`, the branch you are on |
| 3 | theirs | the branch being merged in |

`git ls-files -u` lists them. `git show :1:path`, `:2:path` and `:3:path` print
them without touching the working tree. `merge_guard.py conflicts` names the
kind of conflict for every path.

## What the markers mean

With the default `merge` style, Git writes both sides into the file (the
examples here carry one leading space so this page never looks like a conflicted
file to `merge_guard.py check`):

```text
 <<<<<<< HEAD
ours
=======
theirs
 >>>>>>> topic
```

With `merge.conflictStyle=diff3` it adds the base:

```text
 <<<<<<< HEAD
ours
 ||||||| merged common ancestors
base
=======
theirs
 >>>>>>> topic
```

`zdiff3` (Git 2.35+) trims the base to the part that actually differs, which is
why it is the best setting for hand resolution:

```sh
git config set merge.conflictStyle zdiff3
```

The base section is the most useful part of a conflict: it says what the two
sides started from, so "keep both intents" can be checked against it. Without
it people resolve conflicts by guessing which side is newer.

`merge_guard.py check` reports `<<<<<<<`, `>>>>>>>` and `|||||||` lines that are
staged for commit. It deliberately ignores a bare `=======` line, because that
is also a legitimate heading underline in some document formats; a file with a
stray `=======` and no other marker is a normal file.

## Kinds of conflict

| Index stages | What happened | Resolution |
|---|---|---|
| 1, 2, 3 | both sides modified or edited the same lines | Edit the file, keep the union of both intents, `git add` |
| 2, 3 | both sides added the same path | Decide on the content; `git add` once |
| 1, 2 | file exists in base and ours, gone in theirs | Keep it (`git add`) or accept the deletion (`git rm`) |
| 1, 3 | file exists in base and theirs, gone in ours | Same, from the other side |
| rename/rename | both sides renamed the same path differently | Pick one path, `git add` the kept content, `git rm` the other |
| rename/delete | one side renamed what the other deleted | Decide whether the content survives; `git add` or `git rm` |
| binary | no line-level merge is possible | `git checkout --ours -- <path>` or `--theirs`, then `git add` |
| submodule | both sides moved the submodule pointer | Choose a commit, check it out inside the submodule, `git add` |
| mode | execute bit or symlink type changed on both sides | `git add --chmod=+x` / `-x`, or `git rm` and recreate as the right type |

Deletion is a resolution, not a surrender. When one side deleted a file and the
other only changed whitespace in it, the honest answer is usually the deletion.
When the other side added a function the deleting side never saw, keep the file
and port the deletion's intent by hand.

### When the deletion is a move

A delete/modify conflict is often a move in disguise: one branch deleted the
path and added the same content under a new name. Two outcomes are possible,
and they need different handling.

**Git saw the rename.** When the moved content is similar enough, Git reports a
rename and merges it: the other side's edits are applied to the new path, the
merge does not stop, and the merge summary says `old => new`. Nothing needs
resolving; that clean preflight was correct. Report the rename, and do not
re-create the old path.

**Git could not see the rename.** If the moved content also changed enough to
fall below the similarity threshold, the same change arrives as delete/modify.
Then "keep the file" preserves a stale duplicate and "accept the deletion"
loses the other side's edits. Honour the move:

1. Confirm it with the deleting commit (`git show --stat --summary <commit>`,
   `git log --follow -- <new path>`), not from memory.
2. `git rm <old path>` and write the combined content to `<new path>`: the
   moved file plus the edits the other side made.
3. `git add <new path>` and say in the merge message that the conflict was a
   move, so the next reader does not look for the old path.

## Resolving without guessing

1. Read the three stages, not just the marked region.
2. Search for the identifier the conflict is about (`git grep -n <name>` on the
   base and on both branches) to see how the rest of the code expects it to
   behave.
3. Make the file coherent on its own: it should parse and its imports should
   still resolve, even before the rest of the tree is fixed.
4. `git add` the path; on Git 2.56+, `git add --resolved` stages all unmerged
   paths with no conflict markers left and refuses if any still has one. Re-running
   `git merge <ref>` after a partial `add` is a mistake: it restarts the merge
   for unresolved paths.
5. When the conflict is too large to trust by reading, `git checkout
   --conflict=zdiff3 -- <path>` re-materializes the markers with the base, and
   `git checkout --ours -- <path>` / `--theirs` restores one side for a fresh
   start. Both discard your edits to that file, which is the point.

Useful read-only commands during a conflict:

```sh
git log --merge -p -- <path>      # the commits from both sides that touched it
git diff                            # combined diff of what is still unresolved
git diff --cc                       # only the conflicting hunks, per path
git status --short                  # UU, AU, UD, DU, AA and their meaning
git merge-tree --write-tree HEAD <ref>   # what the merge would produce, no worktree
```

`merge_guard.py preflight <ref>` is the same `merge-tree` check run before the
merge starts, which is cheaper than discovering the conflict halfway through.

## rerere

`rerere` (reuse recorded resolution) remembers how you resolved a conflict and
applies the same resolution when the identical conflict appears again. For a
long-lived branch that keeps merging the same upstream, it turns an hour of
repetition into a few seconds:

```sh
git config set rerere.enabled true
git rerere status      # paths whose resolution is being recorded
git rerere remaining   # paths that still need a human
git rerere diff        # what changed since the conflict appeared
git rerere forget <path>   # drop a recorded resolution that is now wrong
```

`git merge --abort` and `git rebase --abort` clear the current rerere metadata
automatically. Recorded resolutions are kept — that is the point — so review
`git rerere diff` before trusting an automatic resolution, and `git rerere gc`
prunes old records if `.git/rr-cache` grows.

## Merge drivers

`.gitattributes` can change how a path merges:

```gitattributes
CHANGELOG.md      merge=union
*.lock            -merge
generated/*.go    merge=ours
```

- `merge=union` concatenates both sides. It is correct for append-only lists and
  wrong for anything where order or uniqueness matters.
- `-merge` marks a path as binary: both sides conflict, nothing is merged.
- `merge=ours` keeps our version silently. Use it only for artefacts that are
  regenerated after every merge, never for source.
- Custom drivers are defined in `merge.<name>.driver` and can run arbitrary
  commands; treat them as code review, not configuration.

Check what applies before resolving:

```sh
git check-attr merge -- <path>
```

A conflict that "should not have happened" is usually a driver: the file was
merged by a rule, and the rule is doing what it was told.

## Submodules and binaries

A submodule conflict is a pointer conflict: the content of the submodule can be
merged only inside the submodule, and the superproject records one commit.

```sh
git -C <sub> fetch && git -C <sub> checkout <commit>
git add <sub>
```

A binary conflict has no line-level answer. Choose a side explicitly
(`git checkout --ours -- <path>`), or take the regenerated artefact and record
why in the merge message. `merge_guard.py check` will pass either way; only the
diff review catches "took the wrong binary".

## Before you commit

- `merge_guard.py conflicts` reports no unmerged paths.
- `merge_guard.py check` reports no conflict stages and no markers.
- The project's gates pass on the resolved tree.
- The merge message names what was merged and, when a resolution was not
  obvious, why it was resolved that way.
