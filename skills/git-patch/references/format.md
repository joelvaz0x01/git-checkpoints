# Patch formats and headers

Git exchanges changes as text files in two shapes. They look similar at the
diff level but mean different things to Git and preserve different metadata.

## Mailbox patches from format-patch

`git format-patch` writes one mail message per commit. A file looks like this:

```text
From 3f2c1d9e8b7a6f5e4d3c2b1a0987654321fedcba Mon Sep 17 00:00:00 2001
From: Ada Lovelace <ada@example.com>
Date: Fri, 18 Dec 2026 09:55:15 +0000
Subject: [PATCH 1/2] feat(parser): handle empty input

The parser now returns an empty result for blank input.

---
 parser.txt | 2 +-
 1 file changed, 1 insertion(+), 1 deletion(-)

diff --git a/parser.txt b/parser.txt
index 1111111..2222222 100644
--- a/parser.txt
+++ b/parser.txt
@@ -1 +1 @@
-old
+new
--
2.56.1
```

The lines before the first blank line are headers. `From <sha>` records the
source commit, `From:` is the author, `Date:` is the author date and `Subject:`
holds `[PATCH n/total]` plus the commit subject. Everything after the blank
line and before the `---` separator is the commit message body. The diffstat
between `---` and `diff --git` is informational; the commit message does not
include it. Everything after the `-- ` line is the Git version signature.

`git am` parses these headers into a real commit: author, author date,
subject and message body survive, while the committer and commit date are new.
The source commit id is not preserved. If the body or subject was folded over
several lines, `git am` unfolds it. A mailbox file without the `From <sha>`
line is still accepted by `git am` when it has `From:` and `Subject:` headers.

A patch file may contain several such messages concatenated, and `git am`
applies them in order. `git format-patch --stdout` writes that stream to
standard output instead of separate files. Numbered files default to names
like `0001-feat-parser-handle-empty-input.patch`.

## Raw diffs

`git diff` writes only the diff, with no commit headers:

```text
diff --git a/parser.txt b/parser.txt
index 1111111..2222222 100644
--- a/parser.txt
+++ b/parser.txt
@@ -1 +1 @@
-old
+new
```

`git apply` reads this form. It changes files in the working tree, or the
index with `--cached` or both with `--index`, but creates no commit. The
author, date and message are whatever you supply to your own commit command.
A mailbox patch also contains a diff that `git apply` can apply, but then the
headers and commit message are ignored; prefer `git am` when you want the
commit metadata and `git apply` only for raw diffs or when you are composing a
commit yourself.

## Cover letters and empty patches

`git format-patch --cover-letter` adds `0000-cover-letter.patch` with a
`[PATCH 0/N]` subject, a blurb and a shortlog. It has no diff and is not a
commit patch: `git am` stops on it as an empty patch. Omit it when applying a
series; `patch_guard.py verify` warns when a cover letter is mixed into the
inputs.

A commit with no tree change is exported as a header-only patch with no
`diff --git` section. `git am` stops with "Patch is empty" unless you pass
`--empty=drop` to skip it, `--empty=keep` to create an empty commit,
`--empty=stop` to stop, or later `--allow-empty` to record it. `git apply`
ignores a message with no diff.

## Binary patches and modes

Binary changes are written as a literal or delta `GIT binary patch` block. Git
applies them, and `patch_guard.py verify` can only report that they exist and
warn that their contents are opaque. Symbolic links appear as `new file mode
120000` and submodules as `mode 160000`; both are flagged because they affect
what Git writes outside ordinary file content.

## Merges and export scope

`git format-patch` exports commits reachable from the requested tip, walking
history like `git log`. By default merge commits are skipped, and their
combined result is not represented as a linear patch unless the branch was
built without merges. `--root` includes the root commit; with no revision
argument Git writes nothing. A single revision `A` means `A..HEAD`, a range
`A..B` exports what reaches `B` and not `A`, and `A^!` exports only `A`.

A shallow repository has truncated history, so a series exported there can
only describe the commits present locally.
