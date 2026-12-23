# Blame: who last touched each line

`git blame` attributes each line of a file at a revision to the last commit
that changed it. It is a line-attribution tool, not an authorship proof and not
a history of the whole design. The attribute is the commit that last modified
the line, which may be a refactor, rename or whitespace change.

```sh
git blame -L 10,20 HEAD -- src/client.py
git blame -w -L 10,20 HEAD -- src/client.py
git blame -M -C -L 10,20 HEAD -- src/client.py
git blame -L 10,20 v1.0.0 -- src/client.py
```

Use `-L START,END` to bound the output, `-w` to ignore whitespace-only
changes, `-M` to detect lines moved within a file and `-C` to detect lines
copied from other files. Repeating `-C` searches more of the commit's tree;
`-C -C -C` can be expensive. Blame a revision other than `HEAD` to see the file
as it was then; without checkout, use `git show <rev>:path` to read the same
text.

## Porcelain output

Scripts should read porcelain, not the human columns:

```sh
git blame --line-porcelain -L 10,20 HEAD -- src/client.py
```

Each line has a header with the commit sha, original line number and final line
number, followed by `author`, `author-mail`, `author-time`, `summary`,
`filename` and the line content prefixed by a tab. A sha beginning with `^`
marks a boundary commit: history stops at a shallow boundary, a graft or the
root, so the attribution is not the true introduction. `-n` shows original
line numbers, `-f` shows the original filename, `-e` shows email instead of
name, `-t` shows a raw timestamp, `-l` shows a full sha and `-s` suppresses
author and timestamp.

`history_guard.py blame` reads porcelain, prints the unique commits and each
line with a short sha, and limits the range to at most 200 lines. It refuses a
missing path, a directory and a line range starting after the end of the file.

## Ignoring revisions

Git 2.23+ can ignore chosen revisions while blaming:

```sh
git blame --ignore-rev <format-sha> -- src/client.py
git blame --ignore-revs-file .git-blame-ignore-revs -- src/client.py
```

The ignore list is usually a formatting, mass-rename or generated-code commit.
The ignored commit is hidden from the blame result, so the reported commit is
the last non-ignored change to the line. That is useful but it is not a rewrite
of history and not evidence that the ignored commit did not touch the line.
Record which file or revision was used.

Git 2.98+ automatically uses `.git-blame-ignore-revs` at the root of the
working tree (or `HEAD:.git-blame-ignore-revs` in a bare repository) as the
initial ignore list if it exists. Before Git 2.98, only
`--ignore-revs-file` or config `blame.ignoreRevsFile` opts in. Config
`blame.ignoreRevsFile` can add more files, an empty config value clears files
listed before it, and `--no-ignore-revs-file` clears the list including the
default file on Git 2.23+. Check `history_guard.py doctor` for the default
file; `history_guard.py blame` prints any ignore source it used, and raw `git
blame --no-ignore-revs-file` shows unignored attribution.

## Going beyond blame

Blame answers the last change. To see every change to a line range over time:

```sh
git log -L 10,20:src/client.py
git log -p -L 10,20:src/client.py
```

`git log -L` follows the line range through history as the file changes; it is
slower than blame but shows the sequence. To find when a string appeared or
disappeared, use `git log -S'text' -- src/client.py` or `git log -G'regex' --
src/client.py`. Combine blame with `git show <sha>` to read the full commit and
its message.

## Renames and copies

Blame normally follows a file's history through renames recorded in the commit.
`-M` and `-C` help detect moved and copied lines, but detection is heuristic
and depends on the similarity threshold (`-M20%`, for example). A large rename
or a copy from another repository can stop attribution at the boundary. Check
with `git log --follow -- src/new_name.py` and inspect the rename commit.

## Limits

- Binary files, submodules and symbolic links have no meaningful line blame.
  `git show <rev>:path` and `git ls-tree <rev> -- path` show what the entry is.
- A merge commit is not blamed line by line; blame reports the side commit that
  introduced each line. Use `git log --merge` or inspect both parents with `git
  diff <merge>^1 <merge>` and `git diff <merge>^2 <merge>` when a merge is the
  suspect.
- Author and date in blame are recorded metadata and can be forged. A shallow
  clone or a graft produces boundary commits with `^`; the output is incomplete
  history, not a false line.
- Keep line ranges small on large files and repositories. Blame is read-only
  and writes no file.
