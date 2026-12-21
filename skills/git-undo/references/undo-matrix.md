# The undo matrix

Every row is one situation, the command that fixes it, what the command keeps,
what it loses, and how to prove the result. Run the command from the repository
root; `--` ends option parsing so a path beginning with `-` is still a path.

## Working tree and index

| Situation | Command | Keeps | Loses | Verify |
|---|---|---|---|---|
| Discard an unstaged edit | `git restore -- path` | index, commits | the worktree edit | `git diff -- path` is empty |
| Unstage a path | `git restore --staged -- path` | worktree edit | nothing | `git diff --cached -- path` is empty |
| Unstage and discard one path | `git restore --staged --worktree -- path` | commits | staged and worktree edits | `git status --short -- path` is empty |
| Restore a deleted file | `git restore -- path` | index | nothing | `git status --short -- path` is empty |
| Take a file from an older commit | `git restore --source <rev> -- path` | everything else | the current file content | `git diff <rev> -- path` is empty |
| Restore a whole tree from a commit | `git restore --source <rev> --worktree -- .` | index, commits | every worktree edit | `git diff <rev> --` is empty |
| Unstage everything | `git restore --staged -- .` | worktree edits | the index state | `git diff --cached` is empty |
| Copy one file out without touching the worktree | `git show <rev>:path > newpath` | worktree | nothing | compare with `git diff --no-index` |

`git restore` needs Git 2.23+. On older Git the equivalents are
`git checkout -- path` (discard), `git reset -- path` (unstage), and
`git checkout <rev> -- path` (take from a commit). The old forms still work on
current Git; prefer the new ones so `checkout` is not asked to do two jobs.

A restore writes the file through any clean/smudge filter named in
`.gitattributes`, so it can run a command configured by the repository. Treat a
repository you do not trust the way you treat untrusted code, and inspect
`.gitattributes` before restoring large binary or generated content.

## Local commits

| Situation | Command | Branch | Index | Worktree |
|---|---|---|---|---|
| Uncommit, keep everything staged | `git reset --soft HEAD~1` | moves | kept | kept |
| Uncommit, unstage the changes | `git reset --mixed HEAD~1` | moves | reset | kept |
| Uncommit and throw the changes away | `git reset --hard HEAD~1` | moves | reset | reset |
| Fix the last commit message or content | `git commit --amend` | same | kept | kept |
| Move a branch that is not checked out | `git branch -f <branch> <rev>` | moves | untouched | untouched |
| Drop the last commit but keep a copy | `git branch keep HEAD` then reset | moves | per mode | per mode |

Before any of these, run:

```sh
python3 skills/git-undo/scripts/undo_guard.py check --rewrite HEAD~1
python3 skills/git-undo/scripts/undo_guard.py snapshot --name before-reset
```

`--hard` is the only mode that deletes worktree content. The old tip remains in
`ORIG_HEAD` and the reflog until garbage collection, but do not rely on that as
the plan: snapshot or branch first.

`git reset --soft` after a merge that was already committed is not an undo of
the merge; it moves the branch and leaves the merged tree staged. To undo a
merge commit, revert it with the mainline parent (`git revert -m 1 <sha>`).

## Published commits

| Situation | Command | Why |
|---|---|---|
| Undo a normal commit | `git revert <sha>` | adds an inverse commit; every clone can pull it |
| Undo a merge commit | `git revert -m 1 <sha>` | `1` is the mainline parent whose side is kept |
| Undo a revert | `git revert <revert-sha>` | restores the original change |
| Undo several commits | `git revert --no-commit <old>..<new>` then one commit | one reviewable inverse |
| Backport a fix instead | `git cherry-pick -x <sha>` | carries the change to another branch |

A revert can conflict. Resolve it like any other conflict, then
`git revert --continue`; `git revert --abort` returns to the pre-revert state.
A commit is "published" when a remote-tracking ref or tag contains it. That is
local evidence: a commit pushed from another clone may be published without
being visible here, so ask before rewriting when the answer is not certain.

## Untracked and ignored files

| Situation | Command | Removes |
|---|---|---|
| Preview untracked removal | `git clean -n` | nothing |
| Remove untracked files | `git clean -f -- path` | untracked files, not ignored ones |
| Remove untracked files and directories | `git clean -fd -- path` | untracked files and directories |
| Preview ignored removal | `git clean -nX` | nothing |
| Remove only ignored files | `git clean -fX -- path` | ignored files |
| Remove untracked and ignored | `git clean -fdx -- path` | both |

`git clean` has no reflog and no object database behind it: a removed untracked
file is gone unless the filesystem or an editor still has it. Always dry-run,
and scope the command with a path instead of cleaning the whole tree. `-x`
also removes ignored build output, local databases and credential files that a
project expects to regenerate or that you cannot regenerate at all.

## Branch pointers and detached HEAD

| Situation | Command | Note |
|---|---|---|
| A local branch points at the wrong commit | `git branch -f <branch> <rev>` | refuses while the branch is checked out |
| The checked-out branch points at the wrong commit | `git reset --soft <rev>` or `--mixed` | `--hard` also rewrites the worktree |
| `HEAD` is detached after a checkout | `git switch <branch>` | keeps the detached commit reachable only if it is also on a branch |
| A detached commit must be kept | `git branch keep <sha>` | do this before switching away |

A detached commit that no branch reaches is still recoverable from the reflog
for a while, but naming it with a branch now is cheaper and clearer.

## After the undo

```sh
python3 skills/git-undo/scripts/undo_guard.py verify --clean
python3 skills/git-undo/scripts/undo_guard.py verify --head <expected-sha>
python3 skills/git-undo/scripts/undo_guard.py verify --contains <sha>
```

Run the project's tests before saying the undo is complete. A clean status
proves the tree matches `HEAD`; it does not prove the code still works.
