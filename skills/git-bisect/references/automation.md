# Automating a bisect: run, exit codes, skip, log and replay

`git bisect run <command> [<arg>...]` drives the whole search after the range
is started. It checks out each candidate and runs the command directly, with
no shell in between. Keep the command non-interactive, deterministic and free
of writes to tracked files; any change to the worktree between candidates
invalidates the classification.

## Exit codes

`git bisect run` maps the test's exit status as follows:

| Exit status | Meaning |
|---|---|
| `0` | Old (good): the commit does not have the bug |
| `1` to `127`, except `125` | New (bad): the commit has the bug |
| `125` | Skip: the commit cannot be tested; continue with the rest of the range |
| `126` or `127` | Bogus exit code; Git warns and still treats it as bad |
| `< 0` or `>= 128` | Abort the run: `git bisect run` fails and leaves the bisect in progress |

Codes `126` and `127` usually mean "command found but not executable" and
"command not found", yet Git only warns and marks the candidate bad. Make the
first line of the script check its own prerequisites and exit `125` (skip) or
a status `>= 128` (abort) instead of letting a broken invocation poison the
result. A test that crashes with a signal maps to a status `>= 128` on POSIX
and aborts rather than marking a false bad commit.

If every candidate is skipped, Git stops with "We cannot bisect more!" and
leaves an only-skipped result with possible commits in `BISECT_LOG`. That is
not a first bad commit: inspect the possibilities by hand.

## Custom terms and run

`git bisect run` uses the active terms. With `--term-old=fast --term-new=slow`
exit `0` means old/fast and the non-zero new codes mean slow. Git still passes
the same exit statuses; only the displayed and recorded words change.

## Running the test correctly

- Put the test logic in a script that is present in every candidate (tracked
  in the repository) or in an absolute path outside it. An untracked script
  disappears or changes if a checkout cleans it or an earlier run modifies it.
- Pass arguments as separate arguments:

  ```sh
  git bisect run ./scripts/check.sh --fast
  git bisect run python3 -m unittest tests.test_regression
  ```

- Use a shell explicitly only when shell syntax is required:

  ```sh
  git bisect run sh -c 'test -f built && ./run-test'
  ```

- Build outputs and caches are untracked files. They persist across checkouts,
  so use a clean build directory or rebuild from scratch when the test reads
  artifacts; otherwise a stale build can make an old commit look good or bad.
- Return `125` for candidates that genuinely cannot be built or tested on this
  machine (missing dependency, platform-only path). Do not return `125` just
  because the test is slow.
- `git bisect run` is already inside a bisect; do not call `git bisect start`
  again while it runs, and do not commit or switch branches from the test.

## Save, inspect and replay

`git bisect log` prints the decisions as replayable commands with comments,
for example the starting range, each `good`/`bad`/`skip` decision, and
`# first 'bad' commit: [<sha>] <subject>`. Save it before resetting:

```sh
git bisect log > bisect.log
git bisect reset
```

`git bisect replay <logfile>` resets the current session and replays the
logged decisions against the same commits, printing each step. It then leaves
the bisect at the same point, so you can continue, verify or inspect it. The
log is interpreted by Git as bisect commands, not executed as a shell script;
still treat a logfile as data, do not edit the recorded commits, and do not
source it in your shell. Replay requires the commits and terms to still exist;
after a rebase or garbage collection the old shas may be gone.

## A safe automation loop

1. Plan and start the range with `bisect_guard.py plan` and
   `git bisect start <bad> <good>`.
2. Run `git bisect run <argv...>` from the repository root.
3. Check the exit status of `git bisect run` itself, not only the printed
   "first bad commit" line.
4. Run `bisect_guard.py verify [expected]` before resetting.
5. Save the sha and `git bisect log`, then `git bisect reset`.

`bisect_guard.py` deliberately has no `run` subcommand: it never executes a
test command. Use `git bisect run` directly, and use the helper to plan, gate
manual steps and verify the result.
