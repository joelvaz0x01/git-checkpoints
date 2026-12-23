# Queries: ranges, paths, pickaxe and revisions

History queries are read-only. `git log`, `git rev-list`, `git show`,
`git diff` and `git grep` read objects from `.git`; they do not touch the
worktree or the index unless you ask them to.

## Ranges

A revision range uses the same syntax as `git log`:

- `base..tip` selects commits reachable from `tip` but not from `base`.
- `base...tip` is the symmetric difference: commits reachable from either side
  but not both.
- `^base tip` is another spelling of `base..tip` for `git log`.
- `tip` alone means everything reachable from `tip`; `HEAD` is the usual tip.

Check ancestry before treating `base..tip` as a linear branch:

```sh
git merge-base --is-ancestor base tip
```

The exit status is 0 when `base` is an ancestor of `tip`, 1 when it is not,
and 128 for an error such as an unknown revision. A non-zero status is not a
reason to rewrite history; inspect both sides or ask `git log --left-right
base...tip`.

Useful list shapes:

```sh
git log --oneline base..tip
git log --oneline --first-parent base..tip
git log --oneline --reverse base..tip
git log --oneline --left-right base...tip
git rev-list --count base..tip
git rev-list --min-parents=2 base..tip
```

`--first-parent` follows the first parent through merges, which is useful on
an integration branch but hides commits merged from side branches. `--reverse`
prints oldest first. `--left-right` prefixes commits with `<` or `>` for the
two sides of a symmetric difference. `git rev-list --count` counts without
printing subjects; `--min-parents=2` lists only merge commits.

## Paths and renames

Limit a query to one or more paths after `--`:

```sh
git log --oneline -- src/client.py
git log --oneline -- src/client.py tests/test_client.py
git log --oneline --follow -- src/new_name.py
git log --oneline --first-parent -- src/client.py
```

`--follow` asks Git to follow one path across renames. It works with a single
path and is most reliable when combined with a pickaxe or a small history. It
can be surprising across merges and copies, so confirm a rename with `git log
--summary --find-renames` or by comparing the parent and child trees with `git
diff`. On Git 2.98+, `git log --follow=merges -- path` (or config
`log.follow=merges`) follows the path separately for each parent of a merge;
that catches renames on non-linear history but is more expensive than plain
`--follow`.

Pathspecs are not literal by default. A path containing `*`, `?` or a leading
`:` can be interpreted as a pattern or pathspec magic. Use `:(literal)path`
when a filename contains pathspec characters:

```sh
git log --oneline -- ':(literal)weird[1].txt'
```

## Pickaxe: which commit changed the text

The two pickaxe forms answer different questions:

- `-S'text'` finds commits where the number of occurrences of `text` changed.
  It is good for a literal string, a constant or an error message.
- `-G'regex'` finds commits where a diff line matches the regex. It is good
  for a pattern, a call shape or a variable name that changed spelling.

```sh
git log --oneline -S'retry limit' -- src/client.py
git log --oneline -G'retry_.*limit' -- src/client.py
git log --oneline -S'retry limit' --follow -- src/client.py
```

`-S` can miss a commit that replaces one occurrence with another, because the
count is unchanged. Use `-G`, `git log -p -- path` or `git log --oneline --all`
with a path filter when that happens. Both pickaxe forms read patches, so they
are slower on a large repository; limit the range, path and date first.

Combine pickaxe with metadata filters:

```sh
git log --oneline -S'retry limit' --author=alice --since=2026-01-01 --until=2026-06-01
git log --oneline --grep='deprecate' --all
git log --oneline --grep='fix:' --invert-grep -- src/client.py
```

`--grep` searches commit messages, not diffs. `--author` matches the recorded
author name or email, `--committer` matches the committer, and `--since` and
`--until` filter commit dates. These fields are metadata and can be forged;
treat them as clues, not identity proof.

## Reading a commit or a file

```sh
git show <sha>
git show --stat <sha>
git show --name-status <sha>
git show <sha>:src/client.py
git show <sha>^:src/client.py
git diff <sha>^ <sha> -- src/client.py
git diff base tip -- src/client.py
```

`git show <sha>` prints the commit metadata and patch. `--stat` and
`--name-status` summarize paths without the full diff. `git show <rev>:path`
prints a blob from a revision; it does not check the file out. `git diff
<sha>^ <sha>` compares a commit with its first parent, while `git diff base
tip` compares two arbitrary tips.

To search a file or tree at a revision without touching the worktree:

```sh
git grep -n 'retry limit' HEAD -- src/client.py
git grep -n 'retry limit' v1.0.0 -- src/
git grep -l 'retry limit' HEAD
```

Add `-i` for case-insensitive matching, `-w` for whole words, `-F` for a fixed
string and `-e` when the pattern starts with a dash. `git grep` skips binary
files by default; `-a` treats them as text.

## Ancestry and naming

```sh
git merge-base base tip
git merge-base --is-ancestor base tip
git merge-base --all base tip
git describe --tags --always <rev>
git describe --tags --match 'v*' <rev>
```

`git merge-base base tip` prints the best common ancestor. `--all` prints every
merge base when history has criss-cross merges. `git describe` names the
nearest reachable tag and appends the commit count and abbreviated sha when the
commit is past the tag; `--always` falls back to the abbreviated sha when no tag
is reachable. It uses local tags only and never fetches.

## What the helper covers

`history_guard.py find` wraps the pickaxe search plus path, author, date,
`--follow`, `--follow-merges` (Git 2.98+) and range filters.
`history_guard.py range` wraps ancestry, the commit list, merge and author
counts, the date span, diffstat and `describe`. For queries outside those
shapes, run the raw `git` commands above and keep them read-only.
