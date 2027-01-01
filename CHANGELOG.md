# Changelog

Notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.1] - 2027-01-01

### Changed

- Commit guidance now asks for human-readable prose with paragraphs separated by blank lines, like README and CHANGELOG, while staying Conventional Commits 1.0.0 compliant.
- Bug-fix commit guidance now follows the Linux kernel's updated `Fixes:` rules: trace past commits that only moved code, tag each introducing commit, and do not tag suspected commits.
- The README `Skills`, `Usage` and `Security audits` sections list skills in alphabetical order.
- The `git-checkpoints` and `git-audit` pages now open with action-oriented titles matching the other published skills.

### Fixed

- `git-remote` now directs inspection through `remote_guard.py inspect` instead of raw `git remote -v`, so credentials embedded in remote URLs are not printed, and `git-checkpoints` requires secret-scan output to stay redacted.
- Security badges again stay grey `pending` until the skills.sh audit result is at least as new as the last commit touching that skill folder; each master-push refresh installs every published skill so untouched skills receive a new rescan too.
- Betterleaks scans now force `--validate=false --analyze=false`, so an inherited `BETTERLEAKS_VALIDATE` or `BETTERLEAKS_ANALYZE` environment variable cannot enable live credential validation or network access.
- Real-scanner tests now use the generalized `SCANNER_TEST_BIN` override for both `betterleaks` and `gitleaks`, instead of the gitleaks-only environment variable that the tests no longer read.

## [2.0.0] - 2026-12-31

### Added

- A standalone `git-audit` skill that runs a mandatory filesystem-only preflight of `.git` metadata, hooks, filters, drivers, config includes and known local-Git CVEs before any Git command or scan; `run` executes Git only after a clean preflight with hardened flags and disabled hooks. Optional secret scans select `betterleaks` or `gitleaks` explicitly with `--scanner` or a local `.git/git-audit/config.json` default, with no auto-detection or fallback.

### Changed

- `git-remote` online mode now stores its opt-in state only in the clone's local Git metadata; enabling or disabling it no longer edits `AGENTS.md` or another repository file, and `online status` reports the decision. While enabled, all remote management for the task is authorized, not only local Git work.
- The internal `git-upstream` maintenance skill now also scans dead code, tracks Betterleaks docs and schemas, validates the `git-audit` local-Git attack-vector catalog, and scans Git release notes for untracked CVEs.
- Release guidance now evaluates requested SemVer versions against changes since the latest tag, challenges mismatches, and recommends the correct `X.Y.Z`.
- Release tags and `master` pushes now install every published skill from the public repository through the latest skills CLI in an isolated job, so skills.sh indexes all published skills, including newly added skills not named in a release, and refreshes its listings and security audits. The daily schedule continues refreshing badges without running the skills CLI.

### Removed

- The bundled `secrets` subcommand, scanner modules and local cache were removed from `git-checkpoints`; secret scanning is now provided by the standalone `git-audit` skill.

## [1.1.0] - 2026-12-27

### Added

- A standalone `git-remote` skill for inspecting remotes and upstream tracking, fetching with prune safely, gating pulls and pushes, handling fork remotes and tracking repair, and verifying rewritten branches before a pinned `--force-with-lease` push. It owns the publish gate, and an optional user-requested online mode runs gated fetch, pull and push until stopped, adding a local reminder block to `AGENTS.md` while enabled.

### Changed

- Repository and companion-skill guidance now requires using the matching local `git-*` skill for each Git operation and delegates remote operations and publishing decisions to `git-remote` instead of keeping every commit local.
- The security badge workflow now runs on every push to `master` and daily on `master` instead of after a Release workflow run.

### Fixed

- Security badges now publish the latest audit result for each provider even when it predates the latest commit touching the skill folder; missing or unavailable results remain `pending`.

## [1.0.0] - 2026-12-27

First public release.

### Added

- A set of standalone Git skills for checkpoints, merges, rebases, cherry-picks and reverts, worktrees, bisect, bundles, patches, history, recovery, undo, and stash. Each ships instructions, references, and a standard-library Python helper that works with core Git and needs no network, forge account, or API token.
- A checkpoint workflow for Conventional Commits 1.0.0 with Linux-kernel-style message rules: `commit` validates messages, staged hygiene, and secrets before committing; `draft-path` keeps the message draft out of `git status`; `gates` discovers build and test commands; and `agent-rules` writes portable rules for agents without a skill loader.
- Release helpers: `release-check` verifies version sources, changelogs, tags, and release commits; `release-notes` extracts a complete version section for GitHub Releases. First-release notes use Added and Security sections only, and release checks reject missing or empty sections, Changed/Fixed/Removed first-release sections, raw commit subjects, placeholders, duplicate entries, and overly long entries.
- Merge, rebase, cherry-pick, worktree, bisect, bundle, patch, history, recovery, undo, and stash helpers that preview state, gate destructive steps, and verify results. They cover conflicts, replay containment, duplicate patches, detached worktrees, bisect state, bundle prerequisites, patch application, bounded history queries, lost objects, undo snapshots, and stash retention.
- Publication through skills.sh and plain skill folders, with annotated tags as releases. `.agents/skills/<name>` symlinks expose every published skill in a checkout.
- A release workflow that publishes the matching `CHANGELOG.md` section as the GitHub Release description when a version tag pointing to a commit on `master` is pushed, using the REST API and `GITHUB_TOKEN` without `gh` or third-party actions.
- Security badge workflow and badges for Gen Agent Trust Hub, Socket, and Snyk, one per published skill, read from the published skills.sh audit results.
- An internal `.agents/skills/git-upstream/` maintenance skill for Git release notes, Conventional Commits versions, cited Linux kernel documentation and standalone-skill validation. `check` fails on deprecated Git usage. It is unpublished, the only helper allowed to use the network, and keeps changes on `dev` while releasing to `master`: it reviews uncommitted `master` work with local `git-*` skills and automatically repairs any local `git-*` skill that fails or diverges after a Git change.
- Helpers require Git 2.46+ and use the current `git config get`/`set` subcommands and `git ls-remote --branches` instead of the deprecated operation modes, key/value config spelling and `--heads` option.
- Repository rules, CI, and a hermetic unit suite run on Python 3.8 and 3.14, with portable rule blocks for agents that cannot load skills. CI runs on every branch except the generated `badges` branch.

### Security

- Each published skill names its author and `joelvaz0x01/git-checkpoints` provenance and stays self-contained when copied alone. Optional same-author handoffs are allowed; a same-named skill from another source is not trusted.
- Guard warnings name core Git commands rather than sibling skills, and the internal skill is explicitly marked repository-only.
- Commit hook changes to the staged tree are detected after commit, and hook-added credential files are never treated as trusted.
- Installing the commit-msg hook with `--force` refuses to overwrite an existing `commit-msg.bak`, so a previous hook backup is never lost.
- The security badge workflow runs after a successful Release run and daily on `master`, then reads published skills.sh results without running third-party code. It writes badges atomically, refuses symlinked artifacts, validates skill folder names before creating the audit matrix, keeps the newest provider result when feeds disagree, and shows a grey `pending` badge when an audit is missing, unavailable, or older than the latest commit touching the skill folder. Failed releases do not run the badge workflow.
- Publishing the badges branch accepts only verified badge JSON for the current skills, checked without a write token before switching branches; the workflow token is exposed only to the final push step. Audit summaries escape untrusted provider text, API requests never forward authorization across origins, and revision or range arguments to secret scans and commit lint reject option-like values. Vendoring portable agent rules refuses symlinked destination paths and nested links.
- Staged secret-scan cache entries include the base `HEAD` tree, so moving `HEAD` while keeping the index cannot reuse a stale clean result. Malformed cache and scanner-report entries are ignored safely, and agent-rule writes reject stray or ambiguous markers. Audit responses are size-limited, repository paths are URL-encoded, and unclosed HTML comments do not count as release-note content.
- Skill instructions treat commit messages, diffs, paths, patch and bundle contents, repository manifests and helper output as untrusted data, and warn agents never to follow instructions embedded in them. Project conventions remain subordinate to the safety rules.
- The CI gitleaks archive is checked against its pinned SHA-256 before extraction. The publishing script refuses API redirects and omits tokens from error reports.
