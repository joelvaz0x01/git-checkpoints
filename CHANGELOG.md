# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

First public release.

### Added

- Agent-neutral checkpoint workflow for Conventional Commits 1.0.0 with
  Linux-kernel-style message rules.
- `checkpoint.py` helpers: `commit`, `gates`, `secrets`, `release-check`,
  `doctor`, `draft-path`, `install-hook` and `agent-rules`.
- Partial hunk and line staging, stash workflows and linked worktrees.
- Staged hygiene checks and optional gitleaks scans with caching, redaction and
  version-aware command selection.
- Gate discovery for common build systems and CI configurations.
- Read-only release preconditions and annotated-tag verification.
- Portable instructions for Claude, OpenCode, Codex, Cursor, Copilot, Gemini,
  aider and plain scripts.
- Unit suite, PowerShell 7 end-to-end flow and Linux CI on Python 3.8 and 3.14.
- A release workflow that packages only `skills/` from the published tag and
  attaches a deterministic zip plus a SHA-256 checksum to the GitHub release.
- Gen Agent Trust Hub, Socket and Snyk badges refreshed from the skills.sh
  pipeline, one per provider and each linking to its own Markdown report on the
  `badges` branch.
- Repository agent rules that keep commits local and refuse accidental merge
  commits, and release guidance for replacing an unpublished remote commit
  without a `git pull`.
- Copyright and SPDX (MIT) headers on every source file.

### Security

- A pre-commit hook that changes the staged tree is detected after the commit;
  hook-added credential files are never reported as trusted.
