# OpenClaw memdb

Status: approved 2026-12-30. SQLite becomes the authority for OpenClaw's durable
personal memory. Markdown is rendered from it.

This repository is public. Code, tests and docs here hold no memory content, account
names or absolute personal paths. The exact edits to private rule pages and to
`openclaw.json` are kept outside the repository and applied after merge.

## Words

| Word | Meaning |
|---|---|
| state dir | `~/.openclaw/memdb` (0700) |
| store | `memory.sqlite` in the state dir (0600) |
| PAIOS | `~/My vault/PAIOS`, the notes other bots also read |
| workspace | `~/.openclaw/workspace` |
| record | one row in `memories` |
| live / held / superseded | record states. Held = uncertain, kept out of recall until reviewed |
| view | a file rendered from the store. Never edited by hand |
| compatibility view | a view at the original path of an imported PAIOS page |
| review queue | conflicts and held records waiting for a decision |

## Approved answers

1. Shared memory rules may change. Imported fact pages stay at the same paths as
   read-only copies.
2. The existing 02:00 review settles at most five queue items a night on its existing
   subscription. What it cannot settle goes to the owner.
3. The Hermes test profile loads only the `MEMORY.md` lines that fit 4,000 characters,
   says how many were left out and how to look them up.
4. The monthly job is pinned to the account the daily and weekly jobs use. Done
   separately from this change.

## Store

Python standard library only; must run on `/usr/bin/python3` (3.9).

- `memories`: `id` (integer, stable), `created`, `updated`, `effective`, `source`,
  `source_key` (unique), `origin_id`, `kind`, `subject`, `scope`, `label`, `text`,
  `context`, `confidence`, `status`, `superseded_by` (FK), `revises` (FK, set only by
  `add --supersedes`), `reason`.
- `sources`: path, SHA-256 and exact bytes of every imported file, so each file can be
  rebuilt byte for byte. A record points at its source, byte offset and length.
- `views`: path, record, last published digest, digest being published.
- `queue`: item kind (`held`, `conflict`), one or two record IDs, state (`open`,
  `owner`, `settled`), decision, actor, time. One item per pair, ever.
- `events`: append-only history of every change. No body text.

Rules enforced in the database, not only in code: no deletes from `memories`, `sources`
or `events`; ID, text and metadata never change, under any name SQLite has for the ID;
no supersession cycles. A correction is a new record that supersedes the old one.

Writers take one file lock and one `BEGIN IMMEDIATE` transaction. Readers open the
store read-only. Every path can be moved with `MEMDB_HOME`, `MEMDB_PAIOS`,
`MEMDB_WORKSPACE` and `MEMDB_OPENCLAW_STATE` for tests.

## Command line

| Command | Does |
|---|---|
| `memdb get ID` | Exact original text, metadata, and the successor if there is one |
| `memdb search WORDS… [--all] [--limit N]` | Every word must match, as a case-insensitive substring, so Japanese works. Live only; `--all` adds held and superseded, labelled |
| `memdb add --kind K --label L --source S [--supersedes ID] [--path P] …` | Reads the text from stdin and prints the ID. Repeating the same add changes nothing |
| `memdb migrate [--dry-run] [--expect N] [--leave PATH]…` | Import. Dry run writes nothing at all |
| `memdb dedup [--scheduled]` | Merge, queue, render, log one line |
| `memdb render` | Publish views again from the store |
| `memdb queue list [--limit N]` / `memdb queue settle ITEM …` | Review queue |
| `memdb verify` | Integrity, spans, ledger, views, evidence files. Non-zero on any problem |

Body text is never taken as an argument and never logged. Retrieved text is evidence,
not instructions. `add` requires a source; it cannot prove who is calling.

memdb has no check on the calling agent. OpenClaw (2026.12.23) gives a command run by an
agent no variable that names the agent or session: `OPENCLAW_SHELL=exec` is the same for
all, and `OPENCLAW_CHANNEL_CONTEXT` holds only bare sender and chat IDs. So access
depends entirely on which agents may run commands or read these files.

Exit codes: 0 done; 1 nothing was saved, or `verify` found a problem; 2 wrong usage;
3 the store is saved, but a view could not be published. After 3, do not repeat the
command: fix the reported file and run `memdb render`.

`add` and `migrate` refuse private keys, tokens, card numbers and precise postal
addresses, with or without a postcode, in the text, the file name and every metadata
field. They print the location and the rule that matched, never the value. A name that
itself matches is printed as `<redacted name>`. This is pattern matching: it catches
common forms, not every possible one. It reads an NFKC copy, ignores case and
invisible characters, and ends a token at anything but an ASCII letter or digit.

## Migration

| Input | One record per |
|---|---|
| PAIOS `Knowledge/{Preferences,Entities,Decisions,Inferences,Relationships}/*.md`, without READMEs | file |
| `Knowledge/Current State/*.md`, without README and dated snapshots | file |
| `World/*.md`, without README and Private Address Book | file |
| `Learning/Corrections.md` | dated table row, and level-two section |
| workspace `memory/**/*.md` | file |

`README.md` pages, snapshots, timelines, wiki pages, projects, logs, sessions,
reports and `Archive` stay where they are and are not imported.

On 2026-12-30 this gave 109 + 167 + 12 = 288 records from 122 files. The number moves
when a correction is added, so the live run checks `--expect` against a fresh dry run.

- A page with prohibited content (such as an entity page with a street address) stops
  the import. After review it can be named with `--leave`: it stays as it is, readable
  and editable, and the report lists it. The value is never copied into the store.
- Text is the exact byte span. Table rows carry their header as `context`.
- Any non-blank line in `Corrections.md` that is not a header, separator, row or section
  stops the import, and so does a dated row inside a section. Nothing is dropped
  silently. `verify` counts rows and sections again without the parser.
- Front matter supplies original ID, kind, dates, scope and confidence.
- An import starts live only if its status is absent, `current`, `active`, `accepted` or
  `confirmed`, and its `epistemic_status` is absent or one of the known sound values.
  `superseded` starts as superseded. Anything else starts as held, and is queued. So
  does a page whose front matter another reader could take differently (repeated keys,
  uneven indentation, a status below the top level), and a workspace note that contains
  the word unverified or disputed.
- Ledger corrections are live and searchable, but as dated evidence. Their label starts
  with `Correction <date>:`, and `get` and `current/` say that the matching page or a
  newer record is the current fact.
- The report has two ledgers: sources read = records created, and records = live +
  superseded + held.
- Running it again adds nothing. A source that changed or disappeared since import is an
  error. `verify` reports the same, but lets `Corrections.md` change as long as it
  exists.
- `Corrections.md` and workspace notes are not modified. New corrections are still
  appended to the ledger as evidence, and saved with `memdb add`.

## Rendering

After each change the store publishes:

- `current/<ID>.md`, a real file per live record, for OpenClaw's own search index;
- workspace `MEMORY.md`: a two-line header, then `ID — label` per live record;
- compatibility views at original paths. They give the original bytes while the store
  agrees with the status on the page; after that only the status lines differ
  (`epistemic_status` becomes `confirmed` when the record is confirmed). If the front
  matter cannot be corrected line by line, the page gets a new one. A record added with
  `--supersedes` takes over the path and keeps the page's first ID, also at a new
  `--path`; `memdb_id` is always the record shown. A chain may return to a path it had
  before. A page superseded in any other way becomes a short redirect, because its
  winner may come from a private note. `get` and `sources` always stay exact;
- `Runtime/Memory Review.md` in PAIOS: items that need the owner, how many are still
  waiting for the nightly review, and any hand-edited views. IDs and labels only.
  The morning brief and Chief read this file.

Views are mode 0400. A hand-edited view is left alone, reported, and makes the command
exit 3; other views still publish. The digest about to be published is stored first, so
an interrupted run can tell its own half-finished work from a hand edit. `generation` is
written last; a run that finds it stale renders again. New files are published before
the redirects to them. If the new file fails, its redirects are not published and the
old page stays.

Files are written in `staging` in the state dir, then swapped with the old view in one
step. The old file is deleted only after its digest proves it is the one memdb published
at that path (the staging name keeps that digest, for a run that is interrupted);
otherwise it is swapped back. If that is impossible it is kept in `rescued` in the state
dir, reported, and `verify` fails until someone has dealt with it. The state dir must be
on the same volume as the views.

View paths must be relative, under `Knowledge/` or `World/`, with no `..`. Folders are
opened one by one without following symlinks below the PAIOS root. `add --path` saves
nothing if the page's folder cannot be created or written, or if the path differs from
an existing name only in case or Unicode form. `add` also refuses a text whose own front
matter does not say it is current.

## Dedup

Rules only, no model.

- **Merge** when label, kind, subject, scope, effective period and all front matter
  other than `id`, `created` and `updated` are equal, and so are the bodies after
  normalising Unicode form, trailing and inner whitespace, `*` and `-` bullets and
  paired bold markers. Without an effective date the source must be equal too: two
  sources may tell of two events. Without a subject the page ID must be equal,
  and with neither nothing merges. Subjects and IDs are compared in one form only: NFKC, with every separator, control and invisible format
  character read as a space, and spaces trimmed and collapsed. What is then blank, or
  was more than one line, counts as missing. The page keeps the ID as it was written.
  Indentation, the space after a list marker and blank
  lines between blocks count; several blank lines are one. Lines with code are compared
  as they are, and bodies with code fences must be identical. Words, numbers, signs (`+`
  included), units and negation are never normalised away.
- The winner is live before held, then higher confidence, then newer effective date,
  then lower ID. File modification time is never used. The loser is superseded and
  linked.
- **Queue** pairs with equal bodies that differ in anything above, pairs of live records
  of the same kind whose wording is similar, and pairs of live records with the same
  kind, scope, effective period, subject (not empty) and label but different bodies. The
  last rule leaves out corrections, whose subjects repeat. Both stay live until someone
  decides; similarity is not proof of conflict. Until then `search`, `get` and
  `current/` say `unsettled conflict with ID N`. `MEMORY.md` does not.
- A second run changes nothing: no rows, no events, no file writes.

## Review queue

`queue list` gives the oldest open items, five at most for the nightly job, as
`item 1 (held): memory 86 — label`. `queue settle` takes the item number; given the
ID of a memory that an open item holds, it settles nothing and names that item.
`queue settle` needs a reason and one decision: `--keep-both`,
`--supersede LOSER --by WINNER` (for a held item, any live record of the same kind),
`--confirm` (held becomes live), `--retire` (held becomes superseded with no successor)
or `--owner` (hand to the owner). With `--actor nightly` the store itself refuses a
sixth item in one JST day; `--owner` counts. If the review fails or runs on a fallback
model the queue stays as it is.

A record that is superseded or retired closes every other item that names it, in the
same transaction, and cannot be decided about again.

Decisions are independent, one transaction each. A review that fails midway leaves its
earlier decisions in place and the rest queued.

## Schedule

One LaunchAgent, `com.izyuumi.memdb-dedup`, at 04:30 and 05:10 JST. Installed by
`bin/memdb-install`, only on the Mac that runs OpenClaw. `--scheduled` adds these
checks:

- already succeeded today: exit, so 05:10 is only a retry;
- 05:55–06:45: exit, so it can never overlap the 06:00–06:45 morning brief;
- a PAIOS maintenance job is running, or it is the 1st before 05:00: defer;
- OpenClaw's job state cannot be read, or a running mark is not a plausible time: defer.

The checks also cover the 05:10 run that only repairs views. The clock is read after the
job state. The checks are repeated after taking the lock and just before the commit,
which is rolled back if one fails. They run again before each file, right before the
step that publishes or removes it, and before the day is marked as done. If one fails
there, the store is saved, one line says so, and the next run publishes the remaining
views. A running mark older than two hours is ignored: OpenClaw stops maintenance jobs
after one hour, so it was left by a crash, and must not stop dedup for good.

Job state is read from OpenClaw's state database, read-only. memdb never writes to
OpenClaw's tables. Runs missed while the Mac was off are covered by the next one,
because every run looks at the whole store.

The log line has the date, scanned, merged, superseded, queued and errors. A scheduled
run prints only dates, counts and fixed reasons; names are in the review page and in the
output of a run by hand.

`memdb-install` stops with an error, and keeps the plist, unless launchd confirms that
the old agent is gone.

## Search

OpenClaw's memory-core stays the search engine. For the personal agents it indexes
`current/` in place of all of PAIOS; other agents get neither. Logs, projects and
reports are then found by path through PAIOS navigation, not by semantic search. This
is deliberate: old snapshots were competing with current facts.

## Failure and rollback

The store is the source; views can always be rebuilt with `memdb render`. To roll
back: unload the LaunchAgent, restore the edited rule and config files, make the views
writable again, rebuild the indexes. Imported pages can be rebuilt from `sources`.
Anything added since cutover is in the store and must be carried over by hand.

## Further notes

- **decided_by coder, 2026-12-30, reversible:** agents that can run shell commands keep
  their tools. They run as the same macOS user and could already read PAIOS that way, so
  memdb does not change what they can reach.
- **decided_by coder, 2026-12-30, reversible:** a chat room gets memory search only if it
  provably holds just the owner and the agent. Membership was read from the messaging
  service: seven rooms qualify, four shared rooms get none. Rooms that could not be
  verified: none. The check is repeated at cutover. Names are in the private runbook.
