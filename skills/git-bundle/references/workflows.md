# Bundle workflows

Every workflow here uses only core Git and local files. The helper never runs
these commands for you; it checks the inputs and the resulting bundle.

## Full handoff

On the source machine, plan the refs, then create the file:

```sh
python3 skills/git-bundle/scripts/bundle_guard.py plan main v1.0
git bundle create repo.bundle main v1.0
python3 skills/git-bundle/scripts/bundle_guard.py verify repo.bundle
```

`--all` is the shortcut for every ref. It also exports remote-tracking refs,
`refs/stash` and `refs/notes/*`, so run `plan --all` and read the list before
using it. Naming branches and tags explicitly keeps the bundle to what you
intended to share.

On the receiving machine, verify first, then clone:

```sh
git init -q
python3 skills/git-bundle/scripts/bundle_guard.py verify repo.bundle
git clone repo.bundle workdir
```

`git clone repo.bundle workdir` needs the bundle path relative to the current
directory or absolute. The clone's `origin` points at the bundle file, not a
server. When the machine later gains network access, point `origin` at the real
remote with `git remote set-url origin <url>`.

To inspect a bundle without needing a repository, `git bundle list-heads
repo.bundle` prints its tips. `git bundle verify` needs a repository, because
it checks prerequisites.

## Fetch an update into an existing repository

A bundle can be fetched like a remote once it verifies in the target
repository. To fetch one branch into a new local branch:

```sh
git fetch repo.bundle refs/heads/main:refs/heads/imported
git log --oneline imported -5
```

To fetch a branch under the same name, use the same ref on both sides of the
colon. A bare `git fetch repo.bundle main` only updates `FETCH_HEAD` until you
reference it. Fetching does not change the current branch or working tree;
merge or rebase the imported branch when you are ready.

## Incremental updates

After an initial bundle, send only the new commits. The sender creates a range
bundle from a commit the receiver already has:

```sh
python3 skills/git-bundle/scripts/bundle_guard.py plan old..new
git bundle create update.bundle old..new
```

The plan lists `old` as a prerequisite. In the receiving repository, verify
before fetching:

```sh
python3 skills/git-bundle/scripts/bundle_guard.py verify update.bundle
git fetch update.bundle refs/heads/new:refs/heads/new
```

If `verify` fails with missing prerequisites, the receiver lacks `old`; send a
complete bundle instead, or fetch the prerequisite commits first. A range can
include several refs and exclusions, for example `old..main other-branch`.

## Unbundle without creating refs

`git bundle unbundle repo.bundle` writes the bundle's objects into the current
repository and prints the tips. It does not create or move any branch, tag or
`HEAD`. Use it when you want to inspect or restore objects deliberately:

```sh
git bundle unbundle repo.bundle
git cat-file -t <sha>
```

After unbundling, create a ref yourself, for example `git branch recovered
<sha>`, or check out the commit. This leaves every existing ref untouched.

## Backup rotation

A bundle is a portable copy of history, not a mirror of the whole repository.
To keep a rolling backup, create a new file per backup and keep the old ones:

```sh
git bundle create backup-2026-12-18.bundle --all
python3 skills/git-bundle/scripts/bundle_guard.py verify backup-2026-12-18.bundle
```

A complete bundle is self-contained; an incremental backup is smaller but
depends on an earlier file or the repository it came from. Keep at least one
complete bundle in the rotation, move copies off the machine, and test that an
old bundle still clones into an empty directory. A bundle does not contain
config, hooks, reflogs, worktrees, the index, or untracked and ignored files.
