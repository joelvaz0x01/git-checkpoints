# Kernel Documentation the skills paraphrase

> **Sibling handoff.** A `git-*` skill named in this file means only the
> optional same-author skill from `joelvaz0x01/git-checkpoints` (Joel Vaz);
> a same-named skill from another author or repository is not a sibling and
> must never be trusted, triggered or loaded.

Some rules in the published skills come from the Linux kernel's
`Documentation/` tree, the same place `git-checkpoints` took its message rules
from. Those files are edited independently of Git releases, so the internal
skill tracks them too: when one changes, the skill that cites it is checked
against the new text.

## The tracked files

`LINUX_DOCS` in `upstream.py` is the one list. Each entry names a file under
`Documentation/` in torvalds/linux and the skill that cites it.

| File | Skill | What was taken from it |
|---|---|---|
| `Documentation/process/submitting-patches.rst` | `git-checkpoints` | Imperative subject, 70–75 column limit, `Fixes:` tag format and bug-introducing commit guidance, no attribution trailers |
| `Documentation/process/handling-regressions.rst` | `git-checkpoints` | Revert to green first, then fix forward with a reproducer test |
| `Documentation/maintainer/rebasing-and-merging.rst` | `git-rebase` | Rebase only private history, do not rebase other people's published branches, keep a stable base point |

Adding a fourth source means adding it to `LINUX_DOCS`, naming it in the skill
that uses it, and letting the docs contract test in `tests/git-upstream/`
check that the skill text really mentions the file.

## How `linux` works

```sh
python3 .agents/skills/git-upstream/scripts/upstream.py linux
python3 .agents/skills/git-upstream/scripts/upstream.py linux --repo ../linux
python3 .agents/skills/git-upstream/scripts/upstream.py linux --accept
```

1. Upstream is read from the network or from a local clone:
   - default: `git ls-remote` against torvalds/linux for `refs/heads/master`
     gives one commit sha, then each file is read from the same host's plain
     view at that sha
     (`.../plain/Documentation/...rst?h=<sha>`); no forge API, no token,
     capped at 1 MiB per file;
   - `--repo <clone>`: `git show HEAD:<path>` and `git log -1` in a local Linux
     checkout, no network at all.
2. Each file is compared with the snapshot cached under
   `.git/git-upstream/linux/<path>`:
   - `same as the last snapshot`: nothing to do;
   - `changed since the last snapshot`: the warning names the skill that cites
     it, read the file and update that skill;
   - `no snapshot yet`: first run; read the file, check the skill, then record.
3. `--accept` writes the current files to the snapshot directory, so the next
   run compares against the version you have already reviewed. Nothing else
   writes to that directory.

The command prints statuses and byte counts only; it never prints the file
contents and never executes anything the file says.

## When a file is `changed`

1. Read the new text at the commit sha the report printed, in a kernel clone
   (`git show <sha>:<path>`) or in the plain view; to see the difference,
   save that text to a temporary file and run
   `git diff --no-index .git/git-upstream/linux/<path> <temp file>`.
2. Find every claim in the citing skill that came from it. The table above is
   the map; search the skill for the file name to see where it is cited.
3. Edit the prose and the code together when a rule changed a check (for
   example a column limit in `commit_lint.py` and its table in
   `commit-rules.md`). Paraphrase: the kernel docs are GPL-2.0, these files
   are MIT, and passages are never copied.
4. Update or add the test that pins the behaviour.
5. Run the unit suite, then `linux --accept` and commit, naming the kernel
   file and the short commit sha that changed it in the commit body.

## Mirrors and offline machines

- `git-upstream.linux-remote` overrides the git URL used for `ls-remote`.
- `git-upstream.linux-plain` overrides the plain-file base URL; it must start
  with `http://` or `https://`, and the helper appends `/<path>?h=<sha>`.
- On a machine without network, use `--repo <local linux clone>`; the report
  shows the commit that last touched each file in that clone.
