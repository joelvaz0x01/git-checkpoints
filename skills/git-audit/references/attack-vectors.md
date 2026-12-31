# Local-Git attack vectors

A repository's `.git` directory and local config are data a clone can bring
with it. Ordinary Git commands can turn that data into program execution,
redirect the worktree or metadata, or read objects outside the repository. The
filesystem-only preflight checks these vectors before any Git command and
before any secret scan. Vector ids and names are shared with the `VECTORS`
table in `scripts/audit_preflight.py`; keep both in sync whenever a vector is
added, split or renamed.

| Id | Name | What is checked | Result on match |
|---|---|---|---|
| V1 | `config-command-execution` | Local config keys that name commands: `core.fsmonitor`, `core.sshCommand`, `core.editor`, `core.askPass`, `core.gitProxy`, `core.alternateRefsCommand`, `core.pager`, `sequence.editor`, `gpg.program`, `gpg.ssh.program`, `sendEmail.sendmailCmd`, `pager.*`, `browser.*.cmd`, `man.*.cmd`, `credential.*.helper`, shell aliases (`alias.* = !...`), `protocol.ext.allow`, and `submodule.*.update = !...`. | `FAIL` |
| V2 | `hooks` | Executable files in `<common>/hooks`, `<gitdir>/hooks` or a redirected `core.hooksPath`; symlinked hook directories or hook files; `core.hooksPath` pointing anywhere except `os.devnull`. | `warn` for an executable hook that needs review; `FAIL` for redirects or symlinks |
| V3 | `filter-drivers` | Any `filter.<name>.clean`, `.smudge` or `.process` value in local config, and active `filter=` assignments in attributes files. | `FAIL` |
| V4 | `diff-merge-drivers` | `diff.external`, `diff.<driver>.textconv`, `diff.<driver>.command`, `merge.<driver>.driver`, `mergetool.*.cmd`, `difftool.*.cmd`, and active `diff=` assignments in attributes files. | `FAIL` |
| V5 | `tool-command-config` | `uploadpack.packObjectsHook`, `gc.recentObjectsHook`, `imap.tunnel`, `tar.<format>.command`, `remote.*.uploadpack`, `remote.*.receivepack`. | `FAIL` |
| V6 | `git-metadata-escape` | `.git` symlink, malformed or external gitfile/commondir, config or attributes symlinks, `core.worktree` redirection, symlinked or external `objects/info/alternates`, `objects/info/http-alternates`, replacement refs and grafts. | `FAIL` (replacement refs and grafts warn; external gitfile warns) |
| V7 | `attributes-filters` | `info/attributes`, worktree `.gitattributes`, symlinked attributes files and `core.attributesFile` (outside the repository or active mappings); active `filter`/`diff` mappings. | `FAIL` |
| V8 | `config-includes` | `include.path` and `includeIf.*.path` local config includes: outside the repository, symlinked, cyclic or deeper than the depth limit; in-repository includes are parsed and audited and reported as a warning. | `FAIL` outside/symlink/depth; `warn` for every included file |
| V9 | `cve-2025-48384-48385` | Git versions older than the fixed releases 2.43.7, 2.44.4, 2.45.4, 2.46.4, 2.47.3, 2.48.2, 2.49.1 and 2.50.1 for CVE-2025-48384 / CVE-2025-48385. | `FAIL` when `--git-version` is older |
| V10 | `cve-2026-111760` | Git versions older than the fixed releases 2.50.2, 2.51.3, 2.52.1, 2.53.1, 2.54.1, 2.55.1 and 2.56.1 for CVE-2026-111760 / GHSA-vp2w-7xxj-jvxr (crafted tree paths can overwrite `.git`, including through a non-recursive clone and a `.git` gitfile redirect). | `FAIL` when `--git-version` is older |

## How the checks stay non-executing

`preflight` is pure Python: it walks directories, reads regular files up to a
bounded size, parses config and attributes text itself, and never spawns `git`
or any other program. Symlinks are reported instead of followed outside the
repository. Config includes are resolved relative to the including file and
must stay inside the repository. A config parse error, unreadable config file
or malformed header is a `FAIL`, never a reason to shell out to `git config`.

## Adding a new vector

Local-Git attack research is continuous. When a new vector, CVE or bypass is
identified:

1. Add the vector id/name to `VECTORS` in `scripts/audit_preflight.py`.
2. Implement a filesystem-only check that emits `FAIL` (or an explicit `warn`
   with a reason when the item legitimately needs human review).
3. Add a row to this table with the same id and name and describe the check
   and result.
4. Add a fixture under `tests/git-audit/` that proves the preflight fails
   without executing anything (for example a marker file that must not exist),
   and a clean-repository test so the check does not over-fire.
5. Verify every catalog row, its vector id and name, and the fixed-version
   tables in this file are identical to `VECTORS`, `_FIXED_2025` and
   `_FIXED_2026` in `scripts/audit_preflight.py`, and run the skill tests.

## Version gates

`--git-version X.Y.Z` is optional; without it the preflight prints an `info`
line noting that the CVE gates were not evaluated. Pass the output of
`git --version` yourself, or use `audit.py run --git-version X.Y.Z -- ...`.
A vulnerable version is always a `FAIL` and blocks `run` and `secrets`.

Fixed releases for V9: 2.43.7, 2.44.4, 2.45.4, 2.46.4, 2.47.3, 2.48.2,
2.49.1, 2.50.1.

Fixed releases for V10: 2.50.2, 2.51.3, 2.52.1, 2.53.1, 2.54.1, 2.55.1,
2.56.1.

## Secret scanning is not a preflight

Secret scanning (`audit.py secrets --scanner betterleaks|gitleaks`, or a
local `.git/git-audit/config.json` default) is a separate, optional step that
always runs the preflight first. It never auto-detects a scanner, never falls
back from one scanner to the other, and never runs in a repository whose
preflight has a `FAIL`. See the secret scan section of `SKILL.md` for
scanner-specific flags and config precedence.
