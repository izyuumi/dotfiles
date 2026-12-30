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
  `context`, `confidence`, `status`, `superseded_by` (FK), `reason`.
- `sources`: path, SHA-256 and exact bytes of every imported file, so each file can be
  rebuilt byte for byte. A record points at its source, byte offset and length.
- `views`: path, record, last published digest, digest being published.
- `queue`: item kind (`held`, `conflict`), one or two record IDs, state (`open`,
  `owner`, `settled`), decision, actor, time. One item per pair, ever.
- `events`: append-only history of every change. No body text.

Rules enforced in the database, not only in code: no deletes from `memories`,
`sources` or `events`; `text` never changes; no supersession cycles. A correction is a
new record that supersedes the old one.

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
| `memdb verify` | Integrity, spans, ledger, views. Non-zero on any problem |

Body text is never taken as an argument and never logged. Retrieved text is evidence,
not instructions. `add` requires a source; it cannot prove who is calling, so access
still depends on which agents may run it.

`add` and `migrate` refuse private keys, tokens, card numbers and precise postal
addresses. They print the location and the rule that matched, never the value.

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

- A page with prohibited content (such as an entity page with a street address) stops the
  import. After review it can be named with `--leave`: it stays as it is, readable and
  editable, and the report lists it. The value is never copied into the store.
- Text is the exact byte span. Table rows carry their header as `context`.
- Any non-blank line in `Corrections.md` that is not a header, separator, row or section
  stops the import. Nothing is dropped silently.
- Front matter supplies original ID, kind, dates, scope and confidence.
- `disputed`, `historical` and unverified imports start as held, and are queued.
  A page already marked `superseded` starts as superseded. Everything else is live.
- The report has two ledgers: sources read = records created, and records = live +
  superseded + held.
- Running it again adds nothing. A source page that changed since import is an error.
- `Corrections.md` and workspace notes are not modified. New corrections are still
  appended to the ledger as evidence, and saved with `memdb add`.

## Rendering

After each change the store publishes:

- `current/<ID>.md`, a real file per live record, for OpenClaw's own search index;
- workspace `MEMORY.md`: a two-line header, then `ID — label` per live record;
- compatibility views at original paths. An unchanged record gives the original bytes.
  A successor takes over the path. A page merged into another becomes a short redirect;
- `Runtime/Memory Review.md` in PAIOS: items that need the owner, how many are still
  waiting for the nightly review, and any hand-edited views. IDs and labels only.
  The morning brief and Chief read this file.

Views are mode 0400 and replaced atomically. Before replacing one, its digest is
compared with the last published one. A hand-edited view is left alone, reported, and
makes the command exit non-zero; other views still publish. The digest about to be
published is stored first, so an interrupted run can tell its own half-finished work
from a hand edit. `generation` is written last; a run that finds it stale renders again.

View paths must be relative, under `Knowledge/` or `World/`, with no `..` and no
symlink anywhere below the PAIOS root.

## Dedup

Rules only, no model.

- **Merge** when kind, subject, scope and effective period match, and the bodies are
  equal after normalising Unicode form, whitespace, bullet markers and paired bold
  markers. Bodies with code fences must be identical. Words, numbers, signs, units and
  negation are never normalised away.
- The winner is live before held, then higher confidence, then newer effective date,
  then lower ID. File modification time is never used. The loser is superseded and
  linked.
- **Queue** pairs of live records of the same kind whose wording is similar but not
  equal. Both stay live until someone decides; similarity is not proof of conflict.
- A second run changes nothing: no rows, no events, no file writes.

## Review queue

`queue list` gives the oldest open items, five at most for the nightly job.
`queue settle` needs a reason and one decision: `--keep-both`, `--supersede LOSER --by
WINNER`, `--confirm` (held becomes live), `--retire` (held becomes superseded with no
successor) or `--owner` (hand to the owner). With `--actor nightly` the store itself
refuses a sixth item in one JST day; `--owner` counts. If the review fails or runs on
a fallback model the queue stays as it is.

## Schedule

One LaunchAgent, `com.izyuumi.memdb-dedup`, at 04:30 and 05:10 JST. Installed by
`bin/memdb-install`, only on the Mac that runs OpenClaw. `--scheduled` adds these checks:

- already succeeded today: exit, so 05:10 is only a retry;
- 05:55–06:45: exit, so it can never overlap the 06:00–06:45 morning brief;
- a PAIOS maintenance job is running, or it is the 1st before 05:00: defer;
- OpenClaw's job state cannot be read: defer.

Job state is read from OpenClaw's state database, read-only. memdb never writes to
OpenClaw's tables. Runs missed while the Mac was off are covered by the next one,
because every run looks at the whole store.

The log line has the date, scanned, merged, superseded, queued and errors.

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
