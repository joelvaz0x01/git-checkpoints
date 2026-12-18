# Bundle format and prerequisites

A bundle file is a small header followed by a Git packfile. `git bundle
verify` and `git bundle list-heads` read the header; the packfile holds the
objects. You never need to parse the header by hand, but knowing its lines
explains why a bundle names refs and why it can require commits.

## Header lines

A bundle starts with a version line: either `# v2 git bundle` or
`# v3 git bundle`. The current `git bundle create` writes v2 by default. Then
come:

- **Prerequisite lines**: `-<sha> <comment>`, one for each commit the receiver
  must already have. These are the boundary of an incremental range.
- **Ref lines**: `<sha> <refname>`, one for each exported tip. A branch is
  stored as `refs/heads/<name>`, a tag as `refs/tags/<name>`, and a detached
  `HEAD` as `HEAD`.
- A blank line, then the packfile (`PACK...`).

`git bundle list-heads` prints the ref lines. `git bundle verify` prints the
refs, the prerequisites, whether the history is complete, and the hash
algorithm.

## Refs, not commits

`git bundle create` exports the tips named by its arguments. Naming a branch
exports `refs/heads/<branch>`; naming a tag exports `refs/tags/<tag>`; naming
`HEAD` exports `HEAD`. A raw commit sha or a revision such as `main~1` names no
ref, so on its own it produces nothing and Git refuses an empty bundle. To
bundle work that is not at a branch tip, create a branch or tag for it first.

Other refs at older commits that happen to be reachable are not exported just
because their objects are in the pack. `--all` is the exception: it exports
every ref under `refs/` plus `HEAD`, including remote-tracking refs,
`refs/stash` and `refs/notes/*`.

## Complete and incremental bundles

A bundle with no prerequisite lines records a complete history and can be
cloned into an empty repository. A range such as `old..new` creates an
incremental bundle: `old` becomes a prerequisite, the pack carries only the
objects needed for `new`, and the receiver must already have `old`.

`git bundle verify` checks prerequisites against the repository it runs in. A
missing prerequisite is reported as `Repository lacks these prerequisite
commits:` with the sha; the fetch or clone fails until the receiver has the
commit or the sender creates a complete bundle.

## Hash algorithms

The last line of `git bundle verify` names the object format, for example
`sha1`, or `sha256` for a SHA-256 repository. A bundle can only be imported
into a repository that uses the same object format.
