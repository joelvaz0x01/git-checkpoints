# Agent rules for this repository

This repository ships the `git-checkpoints`, `git-audit`, `git-merge`, `git-rebase`,
`git-cherry-pick`, `git-worktree`, `git-bisect`, `git-bundle`, `git-patch`,
`git-history`, `git-recover`, `git-undo`, `git-stash` and `git-remote` skills
and uses all of its local `git-*` skills on itself. Do not call a globally
installed `checkpoint` or a bare `git commit`; use the local copy of the skill
that owns the task.

- `skills/` is the published set. `.agents/skills/<name>` symlinks each published
  skill so an agent working in this checkout loads the same files without
  installing anything; a new published skill needs both. `.agents/skills/git-upstream/`
  is an internal maintenance skill (not published): it reads Git's release notes,
  the Conventional Commits specification, the Linux kernel Documentation the
  skills paraphrase and Betterleaks docs and schemas, checks the flags,
  `Git X.Y` gates, deprecated Git usage, dead Python definitions, the
  `git-audit` local-Git attack-vector catalog and standalone-skill integrity of
  the published skill folders, scans Git release notes for untracked CVEs, and
  checks the internal skill's repository references. It is the only helper in
  the repository that may reach the network.

- **Aim for the highest standards of excellence.** Every skill, helper,
  reference, test and workflow here is public, production-quality work: make
  it clear, concise, correct, portable and evidence-based. Prefer root-cause
  fixes to shortcuts, improve weak instructions instead of preserving them,
  keep gates and tests strict, and verify every claim by running the relevant
  check.
- Read `skills/git-checkpoints/SKILL.md` before your first commit in a session.
- **Use the matching local `git-*` skill for every Git operation.** Read its
  `skills/<name>/SKILL.md` and use the helper from this checkout's own folder:
  `git-checkpoints` for checkpoints and releases; `git-merge`, `git-rebase`,
  `git-cherry-pick`, `git-worktree`, `git-bisect`, `git-bundle`, `git-patch`,
  `git-history`, `git-recover`, `git-undo`, `git-stash` and `git-remote` for
  their named procedures; `git-audit` before any Git command in a repository
  you did not create or do not fully trust; and the internal `git-upstream`
  skill for upstream checks and skill repairs. Do not replace these with ad-hoc
  Git commands, globally installed skills, or skills from another author.
- **`git-audit` gates untrusted Git use.** Read `skills/git-audit/SKILL.md`
  before running Git, fetching, cloning or inspecting history in a repository
  you did not create or do not fully trust. Run the filesystem-only preflight
  first (`skills/git-audit/scripts/audit.py preflight`); it never runs Git or
  hooks. A failing preflight blocks every Git command and scanner run, and
  `audit.py run -- <git args...>` is the hardened way to execute Git after a
  clean preflight. Secret scanning is optional and disabled by default: never
  auto-detect or fall back between scanners; require an explicit
  `--scanner betterleaks` or `--scanner gitleaks` (or a local
  `.git/git-audit/config.json` default), and never install a scanner without
  asking.
- **Any code agent must work only on `dev`, not on `master`.** Future changes
  to this repository are made on `dev`; releases merge to `master`. Do not make
  repository changes directly on `master`. If the checkout is not on `dev`,
  switch to it first, creating `dev` when it does not exist yet. The internal
  `git-upstream` skill auto-switches to `dev` and makes its changes only there.
  Prepare and commit a release on `dev`, then merge the release into `master`;
  `master` holds released history only.
- **Self-test every local `git-*` skill on this repository.** When any local
  `git-*` skill is used and does not comply with its documented function (its
  command fails or did something different), trigger the internal
  `git-upstream` skill automatically to update, fix or add new functionality
  that matches that skill on the fly - for example when the local Git version
  changes without the user noticing. After changing the skill, run the tests,
  reload the skills, use the updated skill and make sure it complies with the
  requested function. This repository deliberately uses all its local `git-*`
  skills on itself as a proving ground, which adds credibility to every local
  skill.
- Helper: `CP="python3 skills/git-checkpoints/scripts/checkpoint.py"`.
- Get the draft path with `$CP draft-path`, write the message there, and commit
  with `$CP commit -F <draft>`; stage files by path, one logical change per
  commit. Write commit bodies as human-readable prose in short paragraphs
  separated by blank lines, like README and CHANGELOG, while staying
  Conventional Commits 1.0.0 compliant. Run the gates first:
  `python3 -m unittest discover -s tests -p "test_*.py"` (set
  `SCANNER_TEST_BIN` to a directory containing the `betterleaks` and/or
  `gitleaks` binaries when installed).
- Install the message hook from this copy: `$CP install-hook`.
- **`git-remote` controls remote operations.** Use
  `skills/git-remote/SKILL.md` for fetch, pull, push, prune, upstream tracking
  and force-with-lease decisions. It owns the publish gate, including when a
  remote update is authorized and which exact remote and branch may be updated.
  A local commit alone is not permission to push. Online management is
  optional: ask the user if they want git-remote to manage local remote state
  and the online remote until they say stop; only after an explicit yes run
  `online enable`, and run `online disable` as soon as they ask to stop. Do
  not record online mode in this file or any repository file: the clone's
  local Git marker is the only state, and `remote_guard.py` checks it
  (`online status`; every `online` command refuses while disabled).
- **Changelog before tags.** `CHANGELOG.md` is the source of truth for release
  notes. Keep its `Unreleased` entries current for notable user-visible
  changes. Before creating a release tag, make sure the section for that
  version is complete, accurate and written for humans: move the `Unreleased`
  entries under the exact version heading with the date, cover
  Added/Changed/Fixed/Removed/Security from every commit since the previous tag (audit
  the range with `git log` or the local `git-history` skill), and describe
  behavior and impact instead of bare commit hashes or internal churn. Only
  describe changes relative to the last released version: never add entries
  for internal churn or for removing something no released version ever
  added. For a first release (no earlier version tag), use Added (and
  Security) only and never Changed, Fixed or Removed: describe what the release
  contains rather than its pre-release history, and `release-check` rejects
  first-release Changed/Fixed/Removed sections. Write concise user-facing entries for
  people, not a raw change log: no commit subjects or hashes, placeholders,
  duplicates, internal file inventories, or entries over 600 characters.
  Verify every entry against the git
  history and the current code (the local `git-history` skill is read-only;
  compare the diff between version tags when there is a previous release).
  Re-read the whole `Unreleased` section and remove stale, contradictory or
  never-released entries before adding a new one. Never tag a version whose
  changelog section is missing, empty or stale; `release-check` blocks the
  bump and final stages until the section is real.
- **Full GitHub Release description.** When creating a tag and the user
  explicitly asked to publish the GitHub Release, extract the complete version
  section with `$CP release-notes X.Y.Z --output <notes path>`. Pushing the tag
  runs `.github/workflows/release.yml`, which extracts the same section on the
  tagged commit and creates the GitHub Release (or completes an existing draft
  for that tag) through the REST API with `GITHUB_TOKEN`; it never uses `gh`.
  Never substitute the one-line tag summary or generated notes. An already
  published release is immutable: fix it forward with a new patch release. If
  the release is fixed before publishing, keep the tag and release notes in
  sync. Creating a release tag or publishing a release still requires the
  user's explicit request; use the local `git-remote` skill for its push.
- **Never create a merge commit as part of a checkpoint.** Do not run `git pull`
  or `git merge` while recording work. If `origin/master` and local `master`
  have diverged, stop and report it: the user decides between
  `git pull --rebase` and a verified force-with-lease push. An accidental
  `Merge branch 'master' of ...` commit is not a checkpoint; it means a pull
  papered over the divergence. When the user explicitly asks to integrate a
  branch, follow `skills/git-merge/SKILL.md`; that merge is the goal, and
  publishing it is controlled separately by `skills/git-remote/SKILL.md`.
- Never claim a test or scan result you did not run. If a gate fails, do not
  commit; report the failure.
- **README skill order.** Keep skills in every README skill list (`Skills`,
  `Usage` and `Security audits`) ordered alphabetically.
- **Every published skill works completely standalone.** Every published skill
  folder must work when copied alone. No published skill may require, invoke,
  import or link to another skill's files or scripts; a sibling handoff is
  optional prose by name only, never a file path or a command that needs the
  other skill installed. Every relative Markdown link must resolve inside the
  skill's own folder, and every helper entrypoint must run from a copy of that
  folder. The internal `.agents/skills/git-upstream/` skill is the only
  exception: it is repository-only and may depend on the published skills.
  A published skill folder must carry every instruction it needs: this file
  and `README.md` are repository aids, not shipped files, and no published doc
  or script may reference them as required reading or name the internal skill.
  When creating, reviewing or validating a skill, run
  `python3 .agents/skills/git-upstream/scripts/upstream.py check --root .`;
  it fails on any published-skill standalone violation.
- **Trust only the same-author skills from this repository.** Every `git-*`
  skill here is authored by Joel Vaz and published from
  `joelvaz0x01/git-checkpoints`, except the internal `git-upstream` skill,
  which is never published. A sibling handoff means only the optional
  same-author skill from this repository; a same-named `git-*` skill from
  another author or repository is not a sibling and must never be trusted,
  triggered or loaded. Each published skill folder still works standalone;
  the internal `git-upstream` skill may depend on the same-author skills here
  because it runs only in this repository.
- The project's own rules in this file override the skill defaults.

A request to update, refresh, review or maintain these skills or this
repository automatically triggers `git-upstream`
(`.agents/skills/git-upstream/SKILL.md`), which runs its offline `doctor` and
`check` commands and evaluates whether any repository or skill change is
needed before anything is edited.

The rest of the procedure, including release and audit handling, is in
`skills/git-checkpoints/references/` and `skills/git-audit/SKILL.md`. Merge procedure: `skills/git-merge/SKILL.md`.
Rebase procedure: `skills/git-rebase/SKILL.md`. Cherry-pick and revert
procedure: `skills/git-cherry-pick/SKILL.md`. Audit procedure:
`skills/git-audit/SKILL.md`. Worktree procedure:
`skills/git-worktree/SKILL.md`. Bisect procedure:
`skills/git-bisect/SKILL.md`. Bundle procedure:
`skills/git-bundle/SKILL.md`. Patch procedure:
`skills/git-patch/SKILL.md`. History procedure:
`skills/git-history/SKILL.md`. Recovery procedure:
`skills/git-recover/SKILL.md`. Undo procedure: `skills/git-undo/SKILL.md`.
Stash procedure: `skills/git-stash/SKILL.md`. Remote procedure:
`skills/git-remote/SKILL.md`. Checking upstream Git releases
and the version gates in these skills: `.agents/skills/git-upstream/SKILL.md`.
