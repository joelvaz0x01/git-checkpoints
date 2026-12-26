# Merge shapes and options

A merge has two separate questions: **what history should record** (fast-forward,
merge commit, squash) and **how the tree should be combined** (strategy and
options). Confusing them is how well-meaning merges end up rewriting history or
silently dropping a side.

## What history records

### Fast-forward

```sh
git merge --ff-only <ref>
```

Possible only when `HEAD` is an ancestor of `<ref>`; the branch pointer moves
and no commit is created. The integration is invisible in `git log` as a merge,
which is exactly right when no divergence exists. `--ff-only` turns "I expected
a fast-forward" into a refusal instead of an accidental merge commit.

### Merge commit

```sh
git merge --no-ff <ref>
```

Always records a merge commit, even when a fast-forward is possible. This is the
right choice when the topic branch is a reviewable unit and its boundary must
survive in history. The merge commit is the evidence that someone integrated the
branch and verified the result.

### Project default

```sh
git merge <ref>
```

Fast-forwards when it can, creates a merge commit otherwise. That is the default
because both answers are reasonable; it is not a policy. `merge.ff` can pin it:

```sh
git config set merge.ff only        # same as always passing --ff-only
git config set merge.ff false       # same as always passing --no-ff
git config unset merge.ff
```

### Squash

```sh
git merge --squash <ref>
git commit
```

Stages the combined change and writes `SQUASH_MSG`. Nothing links the new commit
to `<ref>`'s history, so the branch can never be merged normally afterwards
without duplicating its commits. Use it for scratch work that should become one
authored commit, not for a reviewed branch.

### No commit yet

```sh
git merge --no-commit <ref>
```

Stops before recording, leaving `MERGE_HEAD` and the resolved index in place.
Useful to inspect, run gates, or extend the tree with a fix that belongs to the
merge. `merge_guard.py continue` finishes it exactly like a conflicted merge.

## How the tree is combined

Git's default strategy is `ort`. It handles renames, criss-cross merges and
multiple merge bases; there is rarely a reason to name another strategy.

| Option | Effect | When it is defensible |
|---|---|---|
| `-s ours` | Records the merge, keeps our tree entirely | Marking a branch as merged without taking its content |
| `-X ours` | On conflict, prefers our hunk | Generated files, vendored copies |
| `-X theirs` | On conflict, prefers their hunk | The same, in the other direction |
| `-X patience` | Different diff alignment | Large rearranged files where the default alignment conflicts badly |
| `-X ignore-space-change` | Ignores whitespace-only changes | Formatting-only churn, never for indentation-sensitive languages |
| `-X renormalize` | Applies `.gitattributes` on the fly | Repositories fixing line endings once |
| `-X find-renames=<n>` | Tighter or looser rename detection | A rename that Git missed, or a false rename |

`-X ours` and `-X theirs` are the dangerous pair: they apply **per conflicting
hunk**, silently, and the resulting tree can contain a coherent-looking mixture
that satisfies neither side. If one side's intent should win, take it
deliberately during resolution where the decision is visible in the diff, and
say so in the merge message.

`-s ours` is different: it records a merge commit whose tree is ours unchanged.
It is legitimate for "this branch is superseded, but its commits must stay
reachable", and wrong for anything else.

`--allow-unrelated-histories` merges histories with no common ancestor. It is
needed when importing a second root (a vendored project, a repository split);
if you did not intend that, the flag is hiding a mistake.

`merge.autoStash` stashes local changes, merges, and re-applies them. It makes
`git merge` succeed on a dirty tree and makes a failed re-apply easy to miss;
prefer committing or stashing explicitly.

## Octopus merges

```sh
git merge topic-a topic-b topic-c
```

Merges more than two heads into one commit. Git refuses if any pair conflicts.
Octopus merges are for integrating several independent branches at once (release
trains, topic branch collections); for normal work, one branch at a time gives a
merge commit that can be read and reverted.

## Choosing when the project is silent

1. Look at the last twenty commits: merge commits present means the project
   keeps them; a straight line means it does not.
2. Look for policy files (`CONTRIBUTING`, release notes) before inventing one.
3. Ask when the answer changes what history will look like, and when a merge
   commit would be published.
4. When in doubt, `--ff-only`: it either does the simple thing or tells you that
   a decision is needed.

## What not to merge

- A branch that has been rewritten since it was reviewed. Integrate the new tip
  only after re-reading the diff; the conflict-free merge may be conflict-free
  because it is merging something else.
- A release tag into a feature branch. Tags are immutable references to a
  release, not integration points.
- Vendored or generated trees by hand. Regenerate them after the merge, and
  record the command in the merge message.
- Your own branch into itself (`git merge HEAD` is a no-op that can still
  produce a commit with `--no-ff`).

## Merges and checkpoints

A checkpoint is an atomic, verified commit; a merge is an integration. They are
different operations with different evidence:

- A merge commit is its own commit. Do not fold unrelated work into it.
- Do not run `git pull` to resolve a diverged checkpoint branch. It creates a
  merge commit nobody asked for and hides that the branch and its upstream
  disagree. Report the divergence instead.
- Never amend, rebase or squash a merge commit that has been pushed or tagged.

The exception is deliberate, local integration: when the user asks to bring a
branch in, that is this skill's job, and the merge commit is the record.
