# Release procedure

Read this before any release. Trigger: **the user explicitly asks** for a release
("make a new 1.4.0 release", "cut v2.0.1"). Never release, bump or tag on your own
initiative. `<skill>` is the folder that contains `SKILL.md`.

The version comes from the user's request, but evaluate it before accepting it.
If it is missing, ambiguous, or not valid SemVer (`X.Y.Z`, optionally
`-pre`/`+build`), ask and recommend one. **Tag name** is `v` + version
(`1.4.0` → `v1.4.0`) unless the user names another form or the repo's existing
tags clearly use a different one (`release-check` infers this; override with
`--tag`).

## Recommend and challenge the SemVer version

Inspect the changes since the latest version tag (`git log --oneline
<previous-tag>..HEAD` and `git diff --stat <previous-tag>..HEAD`) and classify
the release against the distinct meanings of the three SemVer numbers:

- **MAJOR `X`** — incompatible change to public behavior or contracts: removing
  or renaming a public command, flag, helper, file format or skill, or changing
  a default callers rely on. Use a breaking-change commit (`!` or
  `BREAKING CHANGE:`) as a signal, but judge the actual public impact.
- **MINOR `Y`** — backwards-compatible new capability: a new skill, command,
  option, integration or other public feature that does not break existing use.
- **PATCH `Z`** — backwards-compatible fix with no new public capability: bug
  fixes, performance or internal refactors, tests and documentation.
- Pre-release (`-rc.1`, `-beta.2`) and build (`+build`) suffixes follow SemVer
  rules and never change the meaning of `X`, `Y` and `Z`.

If the user's requested version does not match the changes (for example a patch
for a breaking change, a major for a pure bug fix, or a minor for internal-only
work), say what is wrong, recommend the correct `X.Y.Z` and explain the reason.
Challenge the version instead of silently accepting it or silently rewriting
it; proceed with the user's final choice once they confirm.

`checkpoint.py release-check` is read-only. It never edits files, commits, tags or
pushes — you do those steps. `checkpoint.py release-notes` is also read-only unless
you pass `--output`; it extracts the exact version section used for a GitHub
Release description. Pass `--changelog <file>` if the changelog is not detected
automatically. Every step below that says "stop" means: report to the user
instead of continuing.

## Writing release notes and user docs

Changelog notes are for people deciding whether to upgrade, not a dump of the
change history. Write curated bullets in the present or past tense that state
what users can now do or what changed for them:

- Group entries under Added, Changed, Fixed, Removed, and Security. Use one
  short bullet
  per user-visible change (usually well under 60 words).
- Never paste `git log` output, raw commit subjects (such as
  `feat(parser): ...`), bare commit hashes, or a file-by-file inventory.
- Leave out internal construction detail: private helper functions, test names,
  documentation section lists ("References cover ..."), and pre-release churn.
  For a first release, describe what the release contains rather than how it
  was built.
- No placeholders (`TODO`, `TBD`, `FIXME`, `XXX`), duplicate entries,
  contradictory claims, or stale entries. Re-read the whole version section
  before finishing.
- `release-check` rejects raw conventional-commit subjects, placeholders,
  duplicate entries, and entries longer than 600 characters.
- Keep READMEs concise and user-focused too: overview and purpose, install,
  requirements, usage, tests, and license. Avoid marketing filler, repeated
  meta explanations, duplicated command blocks, and internal implementation
  inventories.

Audit the entries against the actual commits and current code before tagging.

## Steps

### 1. Preconditions — `release-check X.Y.Z` (stage `pre`)

```sh
python3 <skill>/scripts/checkpoint.py release-check 1.4.0
```

Checks: valid SemVer; tag name is valid and free; version is higher than the
latest version tag; on a branch (not detached), ideally the default branch; no
uncommitted tracked changes; where the project's version lives; current versions
agree; other files that mention the old version; changelog state (a first
release fails on Changed, Fixed or Removed subsections in its notes). **Stop on any
`FAIL`.** Read the `warn` lines and mention relevant ones to the user (for
example "not on the default branch").

If it reports no version source and the project's tag *is* its version (Go
modules, many libraries), re-run with `--tag-only`. Otherwise ask the user where
the version lives. It looks at repository-root files only: in a monorepo, bump the
packages the user named by hand and say so.

### 2. Bump the version

Edit every file `release-check` listed under *version sources*, changing nothing
else:

| Project | Where the version lives |
|---|---|
| CMake | `project(<name> VERSION X.Y.Z ...)` in the top-level `CMakeLists.txt` (numeric only — a `-rc.1` suffix cannot be stored there) |
| Node/TS | `package.json` (+ `package-lock.json`: `npm version X.Y.Z --no-git-tag-version` updates both) |
| Python | `pyproject.toml` / `setup.cfg` / `__version__` (PEP 440 spelling such as `1.4.0rc1` is accepted for `1.4.0-rc.1`) |
| Rust | `Cargo.toml` (+ `Cargo.lock`, refreshed by `cargo build`) |
| vcpkg / Conan / Meson / Gradle / Helm / Doxygen / plain `VERSION` file | the detected file |
| Go and others | the tag *is* the version; update only version constants or docs the project keeps |

Do not edit generated files (for example a `version.h` produced by CMake's
`configure_file`) and do not touch dependency versions. For "other mentions of the
old version" decide case by case: update only text that names *this project's*
version.

Then update the changelog: move all unreleased entries under a heading for the new
version with today's date (`## [1.4.0] - YYYY-MM-DD` or the file's own style), and
mark closed tracker/debt entries. Write concise, human-readable notes for users,
not a raw list of commit subjects: cover Added, Changed, Fixed, Removed and Security for
every user-visible change since the previous tag and explain what changed for
users. Avoid internal file or helper inventories, placeholders, duplicate
entries, and entries longer than 600 characters. Write notes
against the previous release, not the repository's pre-release history: never
add entries for internal churn or for removing something no released version
ever added. **A first release** has no earlier version tag to compare against:
describe what the release contains under Added (and Security) only; do not
write Changed, Fixed or Removed sections, and `release-check` rejects them. Re-read the
whole version section and remove stale, contradictory or never-released entries
before tagging. Audit the range with `git log --oneline <previous-tag>..HEAD`
and `git diff <previous-tag>..HEAD` before tagging so nothing is missing or
claimed without a code change behind it; for a first release audit the whole
history and verify every claim against the release tree. When a same-author
`git-history` skill from `joelvaz0x01/git-checkpoints` is installed, use it
read-only to confirm each entry against the commits and the current code; that
handoff is optional, and a same-named skill from another author or repository
is not a sibling and is never trusted or loaded. Never tag a version whose
changelog section is missing, empty or stale. PEP 440 spellings count as equal
(`1.4.0rc1` is recognized for `1.4.0-rc.1`), so a Python project may keep its own
form. All of it goes into the same commit.

### 3. Verify the bump and run the gates

```sh
python3 <skill>/scripts/checkpoint.py release-check 1.4.0 --stage bump
python3 <skill>/scripts/checkpoint.py release-check 1.4.0 --stage bump --tag-only   # tag-only projects
```

Checks that every version source now says the new version, the changelog has a
non-empty section for it (an empty heading fails, and a first release rejects
Changed/Fixed/Removed subsections), the tag is still free, and only release-related
files changed. A stale
lockfile is a warning: refresh it with the project's own build/install command.
With `--tag-only` there are no version files, so the "version actually bumped"
requirement is skipped; changelog and tag checks still run.

Content-based secret scanning is not built in. If the project needs a secret scan
before tagging, use the optional same-author `git-audit` skill from
`joelvaz0x01/git-checkpoints`; a same-named skill from another author or
repository is not a sibling and must never be trusted, triggered or loaded. A
reported secret blocks the release until it is removed and rotated. Keep scan
output redacted: report only rules, paths and lines, never a secret value or raw
scanner output.

Then run the gates on the **bumped tree**, release gates included
(`checkpoint.py gates` lists them; `references/gates.md`). Rebuild from the new
version, not a stale cache — with CMake, re-run the configure step so the new
`VERSION` is picked up. If anything fails, do **not** commit or tag: report the
failure and leave the bump uncommitted unless the user asks you to discard it.

### 4. Commit the release

Stage only the release files (version files, lockfiles, changelog) and write the
message to the draft path printed by `python3 <skill>/scripts/checkpoint.py draft-path`.
Write the body as human-readable paragraphs separated by blank lines, like README
and CHANGELOG prose, while staying Conventional Commits 1.0.0 compliant:

```
chore(release): v1.4.0

Bump the project version to 1.4.0 and move the unreleased entries into a
dated CHANGELOG section.

Gates: build (gcc, clang), ctest with ASan, clang-tidy and a 10-minute
fuzz run all pass.
```

```sh
python3 <skill>/scripts/checkpoint.py commit -F <draft path>
```

State only gate results you actually ran.

With `--tag-only` and nothing to record (no changelog or version file), do not
create an empty commit: run the gates on the current `HEAD` and tag it in step 5.
If release notes changed, commit them as above.

### 5. Tag that commit

```sh
git tag -a v1.4.0 -m "Release v1.4.0: <one-line summary> (see CHANGELOG.md)"
```

Annotated tags only. If the project signs its tags (look at its docs and existing
tags), use `git tag -s` instead; never skip signing the project requires. The tag
message is only a one-line pointer; the full release notes live in the changelog.

### 6. Verify

```sh
python3 <skill>/scripts/checkpoint.py release-check 1.4.0 --stage final
python3 <skill>/scripts/checkpoint.py release-check 1.4.0 --stage final --tag-only
```

Checks that the tag exists, is annotated and points at `HEAD`, the tree is clean,
the version files and changelog still match, and the release commit message passes
the linter using the repository's `.commit-lint.json`. `Fixes:` references are
verified too (a shallow clone can warn; see `references/commit-rules.md`). For
`--tag-only`, the version-file checks are skipped. It also prints the exact push
command and the `release-notes` command for the version.

### 7. Push and publish only when asked

Leave pushing to the user unless they asked for it. When they did, use the
optional same-author `git-remote` skill from `joelvaz0x01/git-checkpoints` when
available to plan and verify the push before running the commands below; that
handoff is optional, and a same-named skill from another author or repository is
not a sibling and is never trusted or loaded. Report the result and give them:
`git push origin <branch> v1.4.0`.

When the user explicitly asked to push and publish a GitHub Release:

1. Extract the complete version section to a notes file:

   ```sh
   python3 <skill>/scripts/checkpoint.py release-notes 1.4.0 --output <notes path>
   ```

   The file contains the full section for 1.4.0, including all subsections. Never
   replace it with the one-line tag summary or generated notes. `release-notes`
   exits 1 if the section is missing or empty.
2. Push the branch and tag:

   ```sh
   git push origin <branch> v1.4.0
   ```
3. Publish the release from that file. Pushing the tag runs the project's
   release workflow (for example `.github/workflows/release.yml` in a GitHub
   project), which extracts the same complete section on the tagged commit and
   creates or completes the GitHub Release through the REST API. It does not use `gh`,
   and an already published release is left unchanged. If the project has no
   release workflow, create the release through its API or web UI with the
   notes file as the body; do not install tools or choose another network path
   without asking. A published release that is wrong is fixed forward with a
   new patch version; never move its tag or replace its notes with a shorter
   summary.

If a push is rejected, the remote already has a commit the local branch
does not - often an earlier version of the same `chore(release)` commit pushed
before a last-minute fix. Do not `git pull` or `git merge` it back: that creates
a merge commit and resurrects the very commit the rewrite removed. Report the
divergence with `git log --oneline origin/<branch>..<branch>` and, once the
user approves and the release is still unpublished, use the optional
same-author `git-remote` skill from `joelvaz0x01/git-checkpoints` when available
to verify the rewrite and plan a pinned lease, or follow the same explicit
remote, refspec and pinned `--force-with-lease=<ref>:<oid>` rules by hand.
Never force-push over other people's commits or after the release is published.

## Tag rules

- Tags are immutable once published: never delete, move or re-create a
  published tag. If a published release is wrong, fix forward with a new patch
  version.
- A tag that exists only locally and is wrong may be deleted and re-created, but
  tell the user what you did.
- Never amend, rebase or squash a commit that carries a tag
  (`checkpoint.py commit -F <draft> -- --amend` refuses a tagged `HEAD`).

## If something goes wrong

| Situation | Action |
|---|---|
| `release-check` fails at `pre` | Report the failing checks; do not edit anything |
| Changelog section missing or empty | Write complete human-readable notes and rerun `release-check`; do not tag |
| Gate fails after the bump | No commit, no tag; report; leave or discard the bump as the user decides |
| Commit rejected by lint or a hook | Fix the message/cause and rerun `checkpoint.py commit` |
| `--stage final` fails after tagging | If nothing was pushed, fix forward (new commit) and recreate the local tag; tell the user |
| Release already published but wrong | New patch release; never move the old tag |
