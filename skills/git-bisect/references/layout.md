# Bisect state, refs and per-worktree layout

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

`git bisect` keeps its session in the git directory of the worktree that
started it. In the main worktree that is `.git/`; in a linked worktree it is
`.git/worktrees/<id>/`. The state is per-worktree, so a bisect in one worktree
does not appear in another, and `git -C <worktree> bisect ...` only touches
that worktree's session. Use a separate linked worktree when you want a bisect
side by side with normal work (use the `git-worktree` skill when available).

## State files

| File | Purpose |
|---|---|
| `BISECT_START` | The branch name or commit that was checked out when `start` ran; `git bisect reset` returns here by default |
| `BISECT_NAMES` | Optional pathspec arguments passed to `git bisect start` after `--`; blank when the whole tree is bisected |
| `BISECT_TERMS` | The custom terms, one per line: the first line is the new (bad) term, the second is the old (good) term |
| `BISECT_LOG` | Replayable commands plus comments for the old/new commits, the first bad commit, and any skipped-only outcome |
| `BISECT_EXPECTED_REV` | The commit Git expects to be checked out for the current candidate; compared against `HEAD` |
| `BISECT_HEAD` | Present with `--no-checkout`: the candidate commit while `HEAD` stays where it was |
| `BISECT_ANCESTORS_OK` | Records that the ancestry check was accepted, including after non-ancestor starts |
| `BISECT_RUN` | Present during an automated `git bisect run` session |

These files are plain text. `bisect_guard.py` reads them as data, refuses a
symlinked state file, and never writes or deletes them. Git removes them when
`git bisect reset` runs. Do not edit `BISECT_*` files by hand: the refs,
log and expected revision would disagree, and `check` and `verify` will catch
that mismatch.

## refs/bisect

The session records decisions as per-worktree refs under `refs/bisect/`.
`git rev-parse --git-path refs/bisect` shows the active worktree's directory;
it is shared by neither the main worktree nor sibling worktrees.

| Ref | Meaning |
|---|---|
| `refs/bisect/<newterm>` | The current new (default `bad`) boundary or the found first bad commit |
| `refs/bisect/<oldterm>-<sha>` | A known old (default `good`) commit; the suffix is the commit sha |
| `refs/bisect/skip-<sha>` | A commit explicitly skipped |
| `refs/bisect/bad`, `refs/bisect/good-<sha>` | The same shapes with the default terms |

Custom terms rename the refs: with `--term-old=fast --term-new=slow` the refs
are `refs/bisect/slow` and `refs/bisect/fast-<sha>`. `git for-each-ref
refs/bisect` lists the active worktree's refs, and they are removed by
`git bisect reset`.

Because these refs keep the tested boundary commits reachable, deleting the
state files by hand instead of resetting can leave stale refs or lose the
recorded shas. Use `git bisect reset`.

## Terms and pathspecs

Default terms are `good` and `bad`. `git bisect terms` prints a human summary;
`git bisect terms --term-good` or `git bisect terms --term-bad` prints one term
for scripts. With custom terms, `--term-old` replaces good and `--term-new`
replaces bad, and the answer commands become `git bisect <oldterm>` and
`git bisect <newterm>`. Do not mix custom terms with `git bisect good` or
`git bisect bad`; Git rejects the wrong term with a hint.

`git bisect start <bad> <good> -- <path>...` limits the search to commits that
touch those paths. The pathspec text is stored quoted in `BISECT_NAMES`, for
example `'--' 'f.txt'`. A pathspec range can skip the commit that introduced a
change in another file; use it only when you know the regression is in those
paths.

## --first-parent, --no-checkout and reset

`git bisect start --first-parent <bad> <good>` follows only first parents when
walking merge history, so side-branch commits are not candidates. It still
deals with merge commits on the mainline; classify them or `skip` them when
the merged tree cannot be tested.

`git bisect start --no-checkout <bad> <good>` does not check out candidates.
`HEAD` stays where it was and `BISECT_HEAD` names the candidate; `git bisect
log` records `--no-checkout`. Answer with the usual commands after testing
`BISECT_HEAD` yourself, and do not reset before inspecting it.

`git bisect reset` returns to the branch named in `BISECT_START` (or the
recorded commit when `start` was detached) and removes the state files and
refs. `git bisect reset <commit>` resets to that commit instead. On a dirty
worktree, reset can refuse or force you to decide what to do with changes; a
plain reset does not discard uncommitted work, but `reset --hard` does. Save
the found commit sha before resetting if you need it later.
