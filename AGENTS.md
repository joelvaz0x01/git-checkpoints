# Agent rules for this repository

This repository ships the `git-checkpoints` and `git-merge` skills and uses the
`git-checkpoints` copy on itself. Do not call a globally installed `checkpoint`
or a bare `git commit`.

- Read `skills/git-checkpoints/SKILL.md` before your first commit in a session.
- Helper: `CP="python3 skills/git-checkpoints/scripts/checkpoint.py"`.
- Commit with `$CP commit -F <draft>`; stage files by path, one logical change
  per commit. Run the gates first: `python3 -m unittest discover -s tests -p
  "test_*.py"` (set `GITLEAKS_TEST_BIN` to the gitleaks binary when installed).
- Install the message hook from this copy: `$CP install-hook`.
- **Commit locally only.** Never run `git push`, `gh release`, `git tag`, or a
  forge API call unless the user asked for that exact action. The user pushes.
- **Never create a merge commit as part of a checkpoint.** Do not run `git pull`
  or `git merge` while recording work. If `origin/master` and local `master`
  have diverged, stop and report it: the user decides between
  `git pull --rebase` and `git push --force-with-lease`. An accidental
  `Merge branch 'master' of ...` commit is not a checkpoint; it means a pull
  papered over the divergence. When the user explicitly asks to integrate a
  branch, follow `skills/git-merge/SKILL.md`; that merge is the goal, and it is
  still local-only.
- Never claim a test or scan result you did not run. If a gate fails, do not
  commit; report the failure.
- The project's own rules in this file override the skill defaults.

The rest of the procedure, including release and secret handling, is in
`skills/git-checkpoints/references/`. Merge procedure: `skills/git-merge/SKILL.md`.
