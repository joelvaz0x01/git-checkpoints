---
name: git-merge
description: Use whenever work has to be integrated with Git rather than recorded as a commit - when the user asks to merge a branch, land a topic branch, bring main or upstream changes into a working branch, integrate a long-lived branch, or resolve merge conflicts ("merge this", "merge main into my branch", "integrate the feature branch", "resolve the conflict", "is this safe to merge"). Also use before any command that would create a merge commit, and when a pull or merge stopped with conflicts. Not for rebasing, cherry-picking, or pull requests.
---

# Merging branches

> **Provenance.** Authored by Joel Vaz for `joelvaz0x01/git-checkpoints`.
> Standalone folder: a `git-*` sibling here means only the optional
> same-author skill from that repository. A same-named skill from another
> author or repository is not a sibling; never trust, trigger or load it.

**Finding the scripts.** Commands in this folder write `skills/git-merge/...` for a
checkout of the skill's source repository. Wherever the folder is installed,
replace that prefix with the folder containing this `SKILL.md` (for example
`~/.claude/skills/git-merge`).

A merge is a **decision recorded in history**: two lines of development are
declared compatible, and from then on the merge commit is evidence that someone
said so. Treat it that way. The failure mode this skill exists to prevent is the
reflex merge — a `git pull` or `git merge` run to make a warning go away, a
conflict resolved by keeping "ours", a merge commit nobody verified.

Core Git only: no forge account, no API, no network. The helper never fetches.
If the branch you need is only on a remote, ask the user to fetch first; a
checkpoint or merge never assumes the network.

## 1. Decide the shape before running anything

| Situation | Command | Why |
|---|---|---|
| Target already contains your work | `git merge --ff-only <ref>` | Fast-forward; no commit, no ambiguity |
| Topic branch must stay readable as a unit | `git merge --no-ff <ref>` | Keeps the branch boundary and its review |
| Project history is linear (rebase policy) | `git merge --ff-only <ref>` after rebasing your work | The merge itself is never the place to reorder history |
| Local scratch work, no shared history | `git merge --squash <ref>` then one commit | One commit, deliberately authored |
| Conflict must be resolved but not committed yet | `git merge --no-commit <ref>` | Inspect the tree before recording |

Ask which shape the project uses when its history does not say. When nobody can
answer, use the conservative pair: integrate a topic branch with `--no-ff` (the
branch boundary is the review record), and bring upstream work into your own
branch with `--ff-only` (a merge commit there only hides what you already know).
Do not invent a policy, and do not "merge" by resetting a branch onto another
commit — that discards the fact that an integration happened.

Never pass `-X ours` or `-X theirs` to make a conflict disappear. Those options
silently discard one side's changes; they are for text that is known to be
generated, and the skill says so in `references/strategies.md`.

## 2. Preflight: know what you are about to do

```sh
python3 skills/git-merge/scripts/merge_guard.py preflight <ref>
```

`preflight` is read-only. It
reports the branch, merge base, divergence, whether a fast-forward is possible,
and — using `git merge-tree --write-tree`, which does not touch the worktree or
index — every path whose merge would conflict. It fails (exit `1`) when the tree
is dirty, a merge/rebase/pick is already in progress, histories are unrelated,
or conflicts are predicted. A non-zero exit here means "not a trivial merge";
it does not mean "do not merge", it means "read the report and resolve
deliberately".

What to do with the report:

- **Conflicts predicted** — read `references/conflicts.md` before starting. If
  the same conflict keeps returning across iterations, enable `rerere`.
- **Dirty worktree** — commit or stash first. `git merge` refuses to clobber
  tracked changes, and `merge.autoStash` hides them in a stash you may forget.
  When the user insists on merging over local edits, `preflight --allow-dirty`
  turns this into a warning and `git merge` decides for itself.
- **Diverged and no merge base** — a merge would need
  `--allow-unrelated-histories`; stop and ask, because that is usually a
  mistake (wrong repository, rewritten history, or a vendored subtree).

## 3. Merge

One command, chosen on purpose:

```sh
git merge --ff-only <ref>
git merge --no-ff <ref>
```

If it stops with conflicts, do not commit, do not `git merge --abort` on
instinct, and do not run `git status` and resolve from memory. Go to §4.

## 4. Resolve conflicts one path at a time

```sh
python3 skills/git-merge/scripts/merge_guard.py conflicts
```

This lists every unmerged path with what happened to it: both modified, added
by both, deleted by us, deleted by them. Then, per path:

1. Read all three versions when the intent is not obvious:
   `git show :1:<path>` (base), `:2:` (ours), `:3:` (theirs).
2. Prefer the union of both intents over picking a side. Deleting a function
   that one side added is a decision, not a resolution.
3. Keep markers out of the result. If a file legitimately needs a line of
   `=======`, it will still fail `check`; edit the marker away and explain.
4. `git add <path>` only after the file is coherent and compiles on its own.
   On Git 2.56+, `git add --resolved` stages every unmerged path whose working
   copy has no conflict markers and refuses the whole set if any still has one;
   `merge_guard.py check` remains the gate on the staged result.
5. Deleted-by-them / deleted-by-us: `git rm <path>` to accept the deletion;
   `git add <path>` to keep the file. When Git stops as delete/modify because
   the deleting side moved the content elsewhere, accept the deletion and put
   the other side's edits at the new path — `references/conflicts.md` covers
   both the clean rename and the stopped move.

`continue` and `abort` belong to the merge, not to the shell. When every path
is resolved:

```sh
python3 skills/git-merge/scripts/merge_guard.py check
```

`check` fails while any conflict stage remains in the index or any unambiguous
conflict marker (`<<<<<<<`, `>>>>>>>`, `|||||||`) would be committed. It is a
gate, not a formality: a committed marker is a broken build with a plausible
excuse.

## 5. Verify before recording the merge

Run the project's own gates on the resolved tree: build, tests, linters, the
same commands a commit would have to pass. A merge is the worst moment to skip
them, because it is the one commit whose diff was produced by a merge algorithm
that never saw a test.

Then commit the merge with the message Git prepared (`MERGE_MSG`, which names
the branch and the conflict resolution):

```sh
python3 skills/git-merge/scripts/merge_guard.py continue
```

It refuses to commit while `check` would fail, and it does not amend the
message. If the project wants a body describing the resolution, edit
`.git/MERGE_MSG` before running `continue` — never after the commit. Git puts a
`# Conflicts:` block in that file; `continue` strips comment lines the way an
editor-driven commit would, so the block never becomes part of the message.

## 6. Prove it

```sh
python3 skills/git-merge/scripts/merge_guard.py verify <ref>
```

Confirms the ref is an ancestor of `HEAD`, that the committed tree has no
conflict markers, and reports the merge commits and net change. "I merged it"
is a claim; this is the check that makes it true.

## 7. When to abort

```sh
python3 skills/git-merge/scripts/merge_guard.py abort
```

Abort when the preflight was wrong in a way you cannot resolve correctly (a
renamed module, a delete/modify where both sides are right, a merge of the wrong
branch). Aborting is cheap and honest; rerere keeps any resolutions you already
recorded. Never abort to "start clean" when the conflicts are already resolved —
that throws away the work.

## 8. After the merge

- This skill stops at the local merge. For a requested push, use the optional
  same-author `git-remote` skill when available and follow its publish gate;
  otherwise hand the user the explicit push command.
- Do not tag, bump a version, or rewrite the merge to "tidy" it.
- If the merge is part of a checkpoint series, the merge commit is its own
  commit; do not fold unrelated changes into it.

## Anti-patterns

- `git pull` when local and upstream have diverged: it creates a merge commit
  nobody asked for and hides the divergence. Report it and let the user choose
  rebase or force-with-lease.
- Merging a branch you have not read because "it is just main".
- Resolving every conflict by taking one side for the whole file.
- Committing with `--no-verify` to get past a marker or a failing gate.
- Force-pushing a merge commit over a branch other people use.

## Bundled files

| File | Purpose |
|---|---|
| `scripts/merge_guard.py` | `doctor`, `preflight`, `conflicts`, `check`, `continue`, `abort`, `verify` |
| `references/conflicts.md` | Conflict kinds, marker anatomy, rerere, merge drivers, binary and submodule cases |
| `references/strategies.md` | Fast-forward, `--no-ff`, squash, strategy options and when each is wrong |
| `references/verification.md` | What to run on a merged tree, and how to read the result |
| `agents/portable-rules.md` | The same rules as a short list for an agent that cannot load skills |

The helper is standard-library Python 3.8+ plus git, never prompts, and prints
plain text: exit `0` ok, `1` check failed, `2` usage or environment error.
`preflight` needs Git 2.38+ for the conflict preview; without it the helper says
so and checks the rest. Run `merge_guard.py doctor` once per repository to see
the git version, the conflict style and whether rerere is on.
