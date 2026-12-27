# Merge rules for an agent

Paste these into `AGENTS.md`, `CLAUDE.md` or the equivalent when the agent
cannot load skills. They assume the full procedure in `SKILL.md`; when the skill
is vendored in the repository, that path is `skills/git-merge/SKILL.md`.

- Run `merge_guard.py preflight <ref>` before any merge, and read the report
  instead of skimming it.
- Never run `git pull` to make a divergence warning go away. Report the
  divergence and let the user choose rebase or force-with-lease.
- Never pass `-X ours` or `-X theirs` to silence a conflict. Resolve each path
  deliberately, keeping the intent of both sides.
- Read the three index stages (`:1:`, `:2:`, `:3:`) when the right resolution is
  not obvious from the markers alone.
- `merge_guard.py check` must pass before committing: no conflict stages, no
  `<<<<<<<`, `>>>>>>>` or `|||||||` lines.
- Run the project's gates on the resolved tree. A merge is the one commit whose
  diff no human wrote.
- Commit the merge with its prepared message; do not amend or rebase it after
  the fact, and do not fold unrelated changes into it.
- Finish with `merge_guard.py verify <ref>` and report what was merged, how each
  conflict was resolved, which gates ran, and that the merge stayed local.
- Stop at the local merge. For a requested push, use the project's remote
  workflow if one exists; otherwise give the user the exact command.
