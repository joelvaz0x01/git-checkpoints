# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

First public release.

### Added

- The `git-merge` skill: deliberate integration of branches with core Git only
  (no forge, no API, no network). `merge_guard.py` provides `doctor`,
  `preflight`, `conflicts`, `check`, `continue`, `abort` and `verify`.
- A read-only conflict preview built on `git merge-tree --write-tree`, so a
  merge can be inspected before the worktree or index are touched, plus
  conflict-kind classification from the index stages.
- The `git-rebase` skill: which shape to use, a read-only plan of the commits
  that will be replayed, a conflict gate around `continue` and `skip`, and a
  `verify` that checks containment, count, duplicate patches and leftover
  state. `doctor` reports the rebase config and the features this Git lacks.
- `git-checkpoints` cites the kernel's `Documentation/process/handling-regressions.rst`
  for its revert-to-green rule.
- The `git-cherry-pick` skill: carry a commit forward (`git cherry-pick`,
  including `-x` backport provenance and ranges) or undo a published commit
  (`git revert`, including merge commits with `-m`). `pick_guard.py` provides
  `doctor`, `plan`, `check` and `verify`: a read-only plan that flags merge
  commits, empty patches, patches already in `HEAD` and local overlap; a
  conflict marker gate before `--continue`; and patch-id verification of the
  forward or reversed patch. References cover sequencer state, conflicts and
  reverting merges.
- The `git-worktree` skill: create, inspect, lock, repair and remove linked
  worktrees with core Git only. `worktree_guard.py` provides `doctor`, `plan`,
  `verify`, `remove` and `prune`: a read-only plan for `git worktree add` that
  flags path, branch, detached and orphan risks; registry checks for locks,
  prunable entries and unreachable detached commits; removal gated on locks,
  dirty trees, in-progress operations and detached reachability; and a dry-run
  prune preview. References cover shared and per-worktree state, creation and
  repair, and safe removal and pruning.
- The `git-bisect` skill: find the first bad commit in a good..bad range with
  core Git `git bisect` (binary search, `--first-parent`, custom terms,
  `git bisect run` exit codes, `skip`, `log` and `replay`). `bisect_guard.py`
  provides `doctor`, `plan`, `check` and `verify`: a read-only range plan that
  flags bad/good ancestry mismatches, merge commits, dirty trees and active
  state; a gate around each candidate that checks `BISECT_EXPECTED_REV`,
  tracked/unmerged paths and per-worktree state; and a result check before
  `git bisect reset`. The helper never starts or resets a bisect and never runs
  a test command. References cover per-worktree `BISECT_*` files and
  `refs/bisect`, automation exit codes and replay, and dirty-tree, merge,
  detached-HEAD and untrusted-history safety.
- The `git-bundle` skill: move history offline in a single verifiable file
  with core Git (`git bundle create`, `verify`, `list-heads`, `unbundle`,
  cloning and fetching from a file, and incremental `old..new` updates).
  `bundle_guard.py` provides `doctor`, `plan` and `verify`: a read-only plan
  that lists every exported ref, counts commits, objects and prerequisites,
  and warns about `--all` hidden refs, bare commits and shallow repositories;
  and a verification step that lists tips, checks prerequisites in the current
  repository and rejects symlinked or non-regular paths. The helper never
  creates, clones, fetches or unbundles a bundle. References cover the bundle
  header and prerequisites, offline workflows and untrusted-bundle safety.
- The `git-patch` skill: export, inspect and apply local patch series with
  core Git (`git format-patch`, `git am`, `git apply`, raw diffs and
  `range-diff`). `patch_guard.py` provides `doctor`, `plan`, `verify` and
  `check`: a read-only plan of the commits a format-patch run would export,
  with merge, empty-commit, dirty-worktree and shallow warnings; a verifier
  that distinguishes mailbox patches from raw diffs, reports cover letters,
  binary files, symlinks and diffstat, checks a whole series in order with
  `git apply --check`, and detects already-applied patches with the reverse
  check; and a conflict gate for `git am --continue`. The helper never runs
  `format-patch`, `am` or `apply` and never reaches the network. References
  cover patch formats, local workflows, and untrusted-patch safety.
- The `git-recover` skill: lost commits, deleted branches, staged blobs and
  deleted files, found through the reflog and `fsck`. `recover.py` provides
  `doctor`, `lost`, `blobs`, `find`, `show`, `rescue`, `file`, `blob` and
  `verify`, and none of them moves `HEAD` or overwrites a file.
- The `git-undo` skill: choose between `restore`, `reset --soft/--mixed/--hard`,
  `revert`, `clean` and branch-pointer moves based on which copy holds the
  mistake. `undo_guard.py` provides `doctor`, `snapshot`, `snapshots`, `check`
  and `verify`: a read-only state report; a safety ref under `refs/undo/` built
  with `git stash create` without touching the worktree or index; gates that
  refuse a discard while uncommitted work exists and a rewrite when a commit is
  contained in a remote-tracking ref or tag; and post-undo checks for `HEAD`,
  a clean tree and retained commits. References cover every scenario and the
  boundaries of `clean`, snapshots and published commits.
- The `git-stash` skill: plan what a stash captures, inspect the stack, and
  verify or gate an apply before dropping. `stash_guard.py` provides `doctor`,
  `plan`, `list`, `show`, `check` and `verify`: staged/unstaged/untracked and
  ignored path plans; entry details including base, index and untracked
  parents; a worktree comparison over the paths an entry touched; and
  `check --drop`/`--clear` gates that refuse an entry not already in `HEAD` or
  currently applied. The helper never creates, applies, pops, drops or clears
  a stash. References cover workflows and safety.
- The `git-history` skill: read history as evidence with core Git (`git log`
  ranges, `--follow`, `-S` and `-G` pickaxe searches, `git blame`, `git show`,
  `git diff`, `git grep` at a revision, `merge-base` and `git describe`).
  `history_guard.py` provides `doctor`, `find`, `blame` and `range`: a read-only
  config and feature report, a pickaxe search with path, author, date and
  rename-follow filters, a bounded line blame, and a range summary with
  ancestry, merge, author, date, diffstat and `describe` results. The helper
  never checks out, rewrites history or reaches the network. References cover
  queries, blame and untrusted-history safety.
- `checkpoint.py release-notes X.Y.Z` extracts the complete changelog section
  for one version, including all of its subsections, so a GitHub Release
  description is derived from `CHANGELOG.md` rather than shortened to the tag
  summary. `--output` writes the notes atomically and refuses a symlinked
  destination. Release checks reject missing or empty version sections.
- `release-check` rejects `Changed` and `Fixed` changelog sections for a first
  release (no earlier version tag), since there is no prior release to compare
  with: first-release notes describe what the release contains under `Added`
  (and `Security`).
- A gate that refuses to commit while conflict stages or `<<<<<<<`, `>>>>>>>`
  and `|||||||` lines remain, and a verification step that proves the merged
  branch is an ancestor of `HEAD`.
- `.agents/skills/<name>` symlinks for every published skill, so an agent
  working in a checkout loads the same files without installing anything.
- Distribution through skills.sh and plain skill folders, with annotated tags
  as releases.
- An internal `git-upstream` skill under `.agents/skills/git-upstream/` (not
  published by skills.sh): `upstream.py` lists Git's release tags, fetches and
  caches one release's notes from the tag, checks the documented flags and
  `Git X.Y` gates in the skills, tracks the latest stable Conventional Commits
  specification (`content/vX.Y.Z/index.md`, ignoring `next` and prerelease
  directories), and compares the Linux kernel `Documentation` files the skills
  paraphrase against cached snapshots. Release notes, the specification and
  kernel docs are treated as untrusted text and never executed; only `latest`,
  an uncached `notes`, `linux` and `conventional` without a local clone reach
  the network.
- Standalone published skill folders: `git-upstream check` fails when a
  relative Markdown link leaves a published skill folder or does not resolve
  there, when a doc or script names another skill's path or the repository-only
  internal skill, when a symlink escapes the folder, or when a helper entrypoint
  fails from a copy of the folder alone. Each folder carries every instruction
  it needs, including how to find its scripts after installation; the root
  `AGENTS.md` and `README.md` are not shipped. Cross-skill mentions in
  published skills are optional same-author prose handoffs only. The internal
  `git-upstream` skill is repository-only and may depend on the published
  skills.
- Merge references for conflicts, merge shapes and post-merge verification, and
  portable merge rules for agents that cannot load skills.
- The security workflow discovers every skill under `skills/` and audits each
  one in its own matrix job, publishing badges under
  `security/badges/<skill>/` on every push to `master`.
- `tools/list_skills.py` prints the skill folders as JSON for the audit
  matrix.
- Agent-neutral checkpoint workflow for Conventional Commits 1.0.0 with
  Linux-kernel-style message rules.
- `checkpoint.py` helpers: `commit`, `gates`, `secrets`, `release-check`,
  `release-notes`, `doctor`, `draft-path`, `install-hook` and `agent-rules`.
- Partial hunk and line staging, stash workflows and linked worktrees.
- Staged hygiene checks and optional gitleaks scans with caching, redaction and
  version-aware command selection.
- Gate discovery for common build systems and CI configurations.
- Read-only release preconditions and annotated-tag verification.
- Portable instructions for Claude, OpenCode, Codex, Cursor, Copilot, Gemini,
  aider and plain scripts.
- Unit suite and Linux CI on Python 3.8 and 3.14.
- Gen Agent Trust Hub, Socket and Snyk badges refreshed from the skills.sh
  pipeline, one per provider and each linking to its provider's skills.sh
  security page.
- Repository agent rules that keep commits local and refuse accidental merge
  commits, and release guidance for replacing an unpublished remote commit
  without a `git pull`.
- Copyright and SPDX (MIT) headers on every source file.
- A release workflow (`.github/workflows/release.yml`) that publishes the
  matching `CHANGELOG.md` version section as the GitHub Release description when
  a version tag is pushed. `.github/scripts/publish_release.py` uses the GitHub
  REST API with the standard library and `GITHUB_TOKEN` (no `gh` and no
  third-party action), creates a missing release, completes a draft, and leaves
  an already published release unchanged.

### Security

- Every published and internal skill explicitly names its author and
  `joelvaz0x01/git-checkpoints` provenance. Published skills use optional
  same-author prose handoffs only; the internal `git-upstream` skill may depend
  on this repository's same-author skills because it is never published, and
  same-named skills from other authors or repositories are never trusted,
  triggered or loaded. Guard warnings name core Git commands instead of
  sibling skill names.
- A pre-commit hook that changes the staged tree is detected after the commit;
  hook-added credential files are never reported as trusted.
- The security audit strips token, secret, password, auth and key variables from
  the third-party `npx` environment while keeping telemetry opt-outs; badge
  files are written atomically and symlinked badges are refused. The workflow
  passes matrix names through `env` and refuses to publish symlinked artifacts.
- `tools/list_skills.py` rejects skill folder names that are not safe path
  components, so the audit matrix cannot be poisoned by a crafted folder name.
- The gitleaks archive downloaded in CI is checked against its pinned SHA-256
  before extraction.
- The release script refuses API redirects and reports API errors without the
  token.
