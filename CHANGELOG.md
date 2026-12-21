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
  for one version, including its Added/Changed/Fixed/Security subsections, so a
  GitHub Release description is derived from `CHANGELOG.md` rather than shortened
  to the tag summary. `--output` writes the notes atomically and refuses a
  symlinked destination. Release checks reject missing or empty version
  sections.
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

### Changed

- Every published skill and the internal `git-upstream` skill are validated as
  standalone folders: `git-upstream check` fails when a relative Markdown link
  leaves its skill folder or does not resolve there, when a doc or script names
  another skill's path, when a symlink leaves the folder, or when a helper
  entrypoint fails from a copy of the folder alone. Cross-skill mentions are
  optional same-author prose handoffs only, and `AGENTS.md` registers the rule
  for creating, reviewing and validating skills.
- Release guidance requires every version in `CHANGELOG.md` to have complete,
  human-readable Added/Changed/Fixed/Security notes, and GitHub Releases use
  that full version section as their description.
- Requests to update, refresh, review or maintain the skills or repository
  trigger the internal `git-upstream` skill to run its offline checks first.
- The workflow runs on every push to `master` and refreshes each skill through
  the official skills CLI, keeping its skills.sh listing and audits current.
- CI and security workflows use the current tooling: GitHub Actions checkout v7,
  setup-python v7, setup-node v7, upload-artifact v7 and download-artifact v8 on
  Ubuntu 24.04, Node 24 for the audit CLI, and `skills` 1.12.1. Checkout
  credentials are not persisted in jobs that do not push.

### Fixed

- `git-bundle verify` suggests `git fetch` for an incremental range bundle that
  has prerequisites instead of a fresh clone, while complete bundles still point
  to `git clone`.
- `git-bisect` accurately documents that a finished bisect leaves `HEAD` at the
  last tested candidate rather than always at the reported first bad commit, and
  `git-rebase verify` notes `--upstream` for a local branch without a configured
  upstream.
- `git-upstream check --notes` attributes a flag to the command the release-note
  line names, so `git repack --dry-run` no longer matches a documented
  `git worktree --dry-run`; a continuation line that names no command keeps the
  documented command.
- `git-patch` commits a raw diff with core `git commit -F` and only points to
  `git-checkpoints` as an optional helper, so the skill works when installed on
  its own; a repository test checks that no skill's docs invoke another skill's
  script.
- `git-upstream` reads release notes from `.adoc` paths for Git 2.49+ tags
  and resolves release-candidate notes to their base release path.
- `git-recover doctor` finds the per-worktree HEAD reflog in a linked worktree
  instead of looking only under the main `.git` directory, and the skill warns
  that `git reflog drop` (Git 2.50+) destroys reflog evidence.
- `git-rebase` scans unmerged paths and staged conflict markers repo-wide when
  run from a subdirectory; `quit` documentation and warnings correctly say
  unmerged paths stay unmerged rather than staged. `git-rebase` and `git-merge`
  document `git add --resolved` from Git 2.56.
- `git-checkpoints` consistently documents `Why: ` as optional house style for
  commit bodies rather than implying it is required.
- `checkpoint.py commit -F` warns when the message file is not the absolute draft
  path printed by `draft-path`, and only removes that exact draft file after a
  successful commit; any other message file is read and left in place.
- The security audit refresh polls the configured API endpoints and fails the
  run when the skills CLI request fails, instead of publishing stale badges
  behind a green workflow.
- The skill frontmatter descriptions are quoted as valid YAML, so skills.sh
  publishes `git-rebase` and `git-recover` instead of rejecting them.
- `git-recover` refuses restore destinations inside `.git`, inside the real git
  directory of a linked worktree, or through a symlink; it parses `ls-tree -z`
  so non-ASCII and newline paths restore correctly, and quotes every path and
  ref in the commands it prints.
- `checkpoint.py` writes agent rules, hook files and the secrets cache through
  atomic replacements, refuses symlinked hook and rule targets, and quotes the
  branch and tag in the release push hint.
- `git-cherry-pick` and `git-rebase` quote branch, revision and upstream names
  in the next command they print.
- `git-upstream` reads documented flags only from command-like code spans and
  fenced blocks, and reports an ambiguous command instead of guessing when a
  flag belongs to more than one documented command.

### Security

- Every published and internal skill explicitly names its author and
  `joelvaz0x01/git-checkpoints` provenance; cross-skill handoffs are optional
  same-author handoffs only, and same-named skills from other authors or
  repositories are never trusted, triggered or loaded. Guard warnings name core
  Git commands instead of sibling skill names.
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
