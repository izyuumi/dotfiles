#!/usr/bin/env python3
"""End-to-end tests for bin/memdb, run through its command line in a temporary HOME.

All fixtures are invented. Secret-shaped ones are assembled at run time so that secret
scanners do not flag this file.
"""

import contextlib
import fcntl
import time
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
BIN = Path(__file__).resolve().parent.parent / "bin"
MEMDB = BIN / "memdb"
NOON = "2027-03-10T12:00:00+09:00"

PAGE = """---
id: preference-tea
type: preference
status: current
title: Green tea
subject_id: user
scope: drinks
confidence: 0.9
valid_from: 2027-01-05
created: 2027-01-06
updated: 2027-01-07
---

# Green tea

- 朝は緑茶を飲む。 No sugar.
"""

HEADER = "| Date | Subject | Before | After |\n|---|---|---|---|\n"
CORRECTIONS = (
    "# Corrections\n\n" + HEADER
    + "| 2027-02-03 | Lamp colour | blue | green |\n"
    # A stray separator directly under a dated row must not turn that row into a header.
    + "| 2027-02-02 (recovered) | Bus stop | north | south |\n"
    + "|---|---|---|---|\n"
    + "| 2027-02-01 12:30 JST | Chair | three | four |\n"
    + "\n"
    + "| 2027-02-03 | Lamp colour | blue | green |\n"
    + "\n## 2027-02-04 — a section\n\nSection body.\n\n- point\n\n## Scope notes\n\nLast words without newline"
)
NOTE = "---\nkind: fact\ncreated: 2027-01-09T01:02:03Z\n---\n\nThe spare key is teal.\n\nImported from Elsewhere, unverified.\n"


def page(status="current", body="Body.", **fields):
    fields = {"type": "preference", "status": status, "subject_id": "user", "scope": "test", **fields}
    front = "".join("%s: %s\n" % item for item in fields.items() if item[1] is not None)
    return "---\n%s---\n\n%s\n" % (front, body)


# Every separator, control and format character there is, rather than the ones somebody thought of.
BLANKS = [c for c in map(chr, range(sys.maxunicode + 1)) if unicodedata.category(c) in ("Zs", "Zl", "Zp", "Cc", "Cf")]
BREAKS = [c for c in BLANKS if len(("a%sb" % c).splitlines()) > 1]


def wide(text):
    """The fullwidth form of ASCII text."""
    return "".join("\u3000" if c == " " else chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


class Case(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="memdb-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        self.paios = self.home / "My vault" / "PAIOS"
        self.workspace = self.home / ".openclaw" / "workspace"
        self.state = self.home / ".openclaw" / "memdb"
        self.jobs = self.home / ".openclaw" / "state" / "openclaw.sqlite"
        self.paios.mkdir(parents=True)
        self.workspace.mkdir(parents=True)

    # -- helpers
    def env(self, now=NOON, **extra):
        return {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "MEMDB_NOW": now, **extra}

    def command(self, *args):
        return [sys.executable, "-I", "-B", str(MEMDB), *map(str, args)]

    def run_(self, *args, stdin=b"", code=0, now=NOON, **env):
        if isinstance(stdin, str):
            stdin = stdin.encode()
        done = subprocess.run(self.command(*args), input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=self.env(now, **env))
        self.assertEqual(done.returncode, code, (done.stdout + done.stderr).decode())
        self.assertNotIn(b"Traceback", done.stderr)
        self.out, self.err = done.stdout.decode(), done.stderr.decode()
        return self.out

    @contextlib.contextmanager
    def loaded(self):
        """bin/memdb as a module, for tests that must act in the middle of a command."""
        with mock.patch.dict(os.environ, self.env(), clear=True):
            loader = importlib.machinery.SourceFileLoader("memdb_cli", str(MEMDB))
            module = importlib.util.module_from_spec(importlib.util.spec_from_loader("memdb_cli", loader))
            loader.exec_module(module)

            def main(*args, stdin="", code=0):
                out, err = io.StringIO(), io.StringIO()
                source = SimpleNamespace(buffer=io.BytesIO(stdin.encode()))
                with mock.patch.object(sys, "argv", ["memdb", *map(str, args)]), mock.patch.object(sys, "stdin", source), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    result = module.main()
                self.out, self.err = out.getvalue(), err.getvalue()
                self.assertEqual(result, code, self.out + self.err)
                return self.out
            module.run = main
            yield module

    def write(self, rel, text, root=None):
        path = (root or self.paios) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def add(self, text, label="A label", kind="fact", *args, **kw):
        out = self.run_("add", "--kind", kind, "--label", label, "--source", "test chat", *args, stdin=text, **kw)
        return int(out)

    def db(self):
        db = sqlite3.connect(str(self.state / "memory.sqlite"), isolation_level=None)
        db.execute("PRAGMA foreign_keys = ON")
        self.addCleanup(db.close)
        return db

    def sql(self, query, *args):
        return self.db().execute(query, args).fetchall()

    def body(self, ident):
        """Exact stored bytes, as `get` prints them after its header."""
        done = subprocess.run(self.command("get", ident), stdout=subprocess.PIPE, env=self.env(), check=True)
        return done.stdout.split(b"\n\n", 1)[1]

    def dump(self):
        return "\n".join(self.db().iterdump())

    def tree(self):
        return {
            str(p.relative_to(self.home)): (p.lstat().st_mtime_ns, p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(self.home.rglob("*"))
        }

    def id_of(self, label):
        return self.sql("SELECT id FROM memories WHERE label = ? ORDER BY id", label)[0][0]

    def standard(self):
        self.write("Knowledge/Preferences/Green tea.md", PAGE)
        self.write("Learning/Corrections.md", CORRECTIONS)
        self.write("memory/sub/note.md", NOTE, self.workspace)
        self.write("memory/top.md", "# Top note\n\nPlain and checked.\n", self.workspace)


class Import(Case):
    def test_page_round_trip(self):
        self.write("Knowledge/Preferences/Green tea.md", PAGE)
        self.run_("migrate")
        self.assertEqual(self.body(1), PAGE.encode())
        head = self.run_("get", 1).split("\n\n")[0]
        for part in ("status: live", "kind: preference", "origin_id: preference-tea", "scope: drinks",
                     "effective: 2027-01-05", "created: 2027-01-06", "confidence: 0.9", "label: Green tea"):
            self.assertIn(part, head.splitlines())
        self.run_("get", 99, code=1)

    def test_reviewed_page_can_be_left_in_place(self):
        self.standard()
        shop = self.write("Knowledge/Entities/Shop.md", page(body=SECRETS["address"][0]))
        before = shop.read_bytes(), shop.stat().st_mode
        self.run_("migrate", code=1)
        self.run_("migrate", "--leave", "Knowledge/Entities/Typo.md", code=1)
        self.run_("migrate", "--leave", "Learning/Corrections.md", code=1)
        self.assertFalse(self.state.exists())
        self.run_("migrate", "--leave", "Knowledge/Entities/Shop.md")
        self.assertIn("left in place, not imported: Knowledge/Entities/Shop.md", self.out)
        self.assertEqual((shop.read_bytes(), shop.stat().st_mode), before)
        self.assertEqual(self.sql("SELECT count(*) FROM sources WHERE path LIKE '%Shop%'"), [(0,)])
        self.run_("verify")

    def test_exact_bytes_survive(self):
        crlf = PAGE.replace("\n", "\r\n") + "最後\u2028行\r\n\r\n"
        bare = "\ufeff---\nid: x\n---\nno newline at end 終"
        self.write("Knowledge/Entities/a.md", crlf)
        self.write("Knowledge/Entities/b.md", bare)
        self.run_("migrate")
        self.assertEqual(self.body(1), crlf.encode())
        self.assertEqual(self.body(2), bare.encode())
        self.assertIn("scope: drinks\n", self.run_("get", 1))

    def test_private_permissions(self):
        self.add("x")
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / "memory.sqlite").stat().st_mode), 0o600)

    def test_every_source_and_both_ledgers(self):
        self.standard()
        out = self.run_("migrate", "--expect", 9)
        self.assertIn("files read: 4", out)
        self.assertIn("sources read 9 (pages 1, corrections 6, notes 2) = records created 9 + already stored 0", out)
        self.assertIn("records 9 = live 8 + superseded 0 + held 1", out)
        self.assertEqual(self.sql("SELECT label, status FROM memories WHERE status != 'live'"),
                         [("note", "held")])
        self.assertEqual(self.sql("SELECT kind, state FROM queue"), [("held", "open")])
        self.run_("verify")

    def test_corrections_spans(self):
        self.standard()
        self.run_("migrate")
        rows = self.sql("SELECT text, context, effective FROM memories WHERE label = 'Lamp colour'")
        self.assertEqual(rows, [("| 2027-02-03 | Lamp colour | blue | green |", HEADER.strip(), "2027-02-03")] * 2)
        self.assertEqual(len(self.sql("SELECT 1 FROM memories WHERE label IN ('Bus stop', 'Chair')")), 2)
        sections = self.sql("SELECT text FROM memories WHERE label IN ('2027-02-04 — a section', 'Scope notes')")
        self.assertEqual(sections[0][0], "## 2027-02-04 — a section\n\nSection body.\n\n- point")
        self.assertEqual(sections[1][0], "## Scope notes\n\nLast words without newline")

    def test_row_identity_ignores_position(self):
        self.write("Learning/Corrections.md", CORRECTIONS)
        self.run_("migrate")
        first = set(self.sql("SELECT source_key FROM memories"))
        shutil.rmtree(self.state)
        (self.workspace / "MEMORY.md").unlink()
        shutil.rmtree(self.paios / "Runtime")
        self.write("Learning/Corrections.md",
                   CORRECTIONS.replace(HEADER, HEADER + "| 2027-02-09 | New | a | b |\n", 1))
        self.run_("migrate")
        self.assertEqual(len(set(self.sql("SELECT source_key FROM memories")) - first), 1)

    def test_sources_rebuild_from_snapshot(self):
        self.standard()
        self.write("MEMORY.md", "old pointer\n", self.workspace)
        self.run_("migrate")
        for rel, expected in (("paios:Knowledge/Preferences/Green tea.md", PAGE),
                              ("paios:Learning/Corrections.md", CORRECTIONS),
                              ("workspace:memory/sub/note.md", NOTE),
                              ("workspace:MEMORY.md", "old pointer\n")):
            (data, digest), = self.sql("SELECT bytes, sha256 FROM sources WHERE path = ?", rel)
            self.assertEqual(data, expected.encode())
            self.assertEqual(digest, hashlib.sha256(expected.encode()).hexdigest())
        for text, data, start, length in self.sql(
                "SELECT m.text, s.bytes, m.offset, m.length FROM memories m JOIN sources s ON s.id = m.source_id"):
            self.assertEqual(data[start:start + length], text.encode())

    def test_ledger_and_notes_are_not_modified(self):
        self.standard()
        paths = [self.paios / "Learning/Corrections.md", self.workspace / "memory/sub/note.md"]
        before = [(p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in paths]
        self.run_("migrate")
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in paths])

    def test_exclusions(self):
        kept = ["Knowledge/%s/keep.md" % d for d in
                ("Preferences", "Entities", "Decisions", "Inferences", "Relationships", "Current State")]
        kept.append("World/keep.md")
        for rel in kept:
            self.write(rel, page())
        for rel in ("Knowledge/README.md", "Knowledge/Preferences/README.md", "Knowledge/Current State/README.md",
                    "Knowledge/Current State/Daily Snapshot 2027-01-01.md",
                    "Knowledge/Current State/Bootstrap Snapshot 2027-01-01.md",
                    "Knowledge/Timelines/x.md", "Knowledge/Sources/x.md", "Knowledge/Syntheses/x.md",
                    "Knowledge/Concepts/x.md", "Knowledge/Goals/x.md", "Knowledge/Preferences/x.txt",
                    "World/README.md", "World/Private Address Book.md", "Projects/x.md", "Execution/Logs/x.md",
                    "Sessions/x.md", "Reports/x.md", "Archive/x.md", "Learning/README.md"):
            self.write(rel, page())
        self.write("memory/README.md", "readme", self.workspace)
        self.run_("migrate")
        self.assertEqual({p for p, in self.sql("SELECT path FROM sources")}, {"paios:" + rel for rel in kept})

    def test_starting_states(self):
        starts = {
            "live": (None, "current", "active", "Accepted", "confirmed", '"current" # checked', "", "null"),
            "superseded": ("superseded", "'superseded' # merged"),
            "held": ("disputed", "historical", "unverified", "closed", "recorded", '"disputed" # reason', "'disputed'# x",
                     "[disputed]", ">\n  disputed", "\n  - disputed", "current\nstatus: disputed", "current\nStatus: disputed")}
        for state, values in starts.items():
            for number, status in enumerate(values):
                self.write("Knowledge/Entities/%s %d.md" % (state, number), page(status))
        self.write("Knowledge/Entities/live prose.md", page("current", "The word unverified in prose."))
        self.write("Knowledge/Entities/held key.md", page(None, **{'"status"': "disputed"}))
        self.write("Knowledge/Entities/held evidence.md", page(epistemic_status="Disputed"))
        self.write("Knowledge/Entities/held open.md", "---\nstatus: disputed\n\nThe front matter never ends.\n")
        self.run_("migrate")
        for label, state in self.sql("SELECT label, status FROM memories"):
            with self.subTest(label=label):
                self.assertEqual(state, label.split(" ")[0])
        self.assertEqual(self.sql("SELECT count(*) FROM queue"), [(len(starts["held"]) + 3,)])
        self.run_("verify")

    def test_metadata_is_understood_or_held(self):
        front = lambda *lines: "---\n%s\n---\n\nBody.\n" % "\n".join(lines)
        pages = {
            "held indented": front("  title: held indented", "  status: disputed"),
            "held tab": front("\ttitle: held tab", "\tstatus: disputed"),
            "held quoted": front('"epistemic_status": disputed'),
            "held single": front("'epistemic_status': 'Unverified' # x"),
            "held dash": front("epistemic-status: disputed"),
            "held space": front("epistemic status: disputed"),
            "held list": front("epistemic_status: [disputed]"),
            "held block": front("epistemic_status:", "  - disputed"),
            "held words": front("epistemic_status: reported_disputed"),
            "held twice": front("epistemic_status: explicit", '"epistemic_status": disputed'),
            "held repeated title": front("title: held repeated title", "title: held repeated title"),
            "held unclear": front("epistemic_status: unclear"),
            "held gap": front("epistemic_status: |", "", "  disputed"),
            "held uneven": front("  type: entity", "status: disputed"),
            "held nested": front("review:", "  status: disputed"),
            "held flat list": front("reviews:", "- status: disputed", "  by: peer"),
            "held flat list later": front("reviews:", "- by: peer", "-  epistemic_status: disputed"),
            "held flow": front("review: {status: disputed}"),
            "held whole flow": front("{status: disputed}"),
            "held merge": front("<<: *other"),
            "held escape": front('"st\\u0061tus": disputed'),
            "held no space": front("status:disputed"),
            "held return": front("type: entity\rstatus: disputed"),
            "held late": "\n" + front("status: disputed"),
            "held shifted": " ---\n status: disputed\n ---\n\nBody.\n",
            "live indented": front("  title: live indented", "  status: current", "  tags:", "    - x"),
            "live quoted": front('"status": "current"', '"epistemic_status": explicit_and_repeated'),
            "live lists": front("status: current", "tags:", "- x", "", "# a comment", "Related pages: none"),
        }
        for name, text in pages.items():
            self.write("Knowledge/Entities/%s.md" % name, text)
        for name, text in (("held note", "Imported summary, disputed."), ("held note 2", "Unverified!"),
                           ("live note", "The undisputed winner.")):
            self.write("memory/%s.md" % name, text, self.workspace)
        self.run_("migrate")
        for label, state in self.sql("SELECT label, status FROM memories"):
            with self.subTest(label=label):
                self.assertEqual(state, label.split(" ")[0])
        for name, text in pages.items():
            self.assertEqual((self.paios / "Knowledge/Entities" / (name + ".md")).read_bytes(), text.encode())
        # Once confirmed, no page with a readable front matter says otherwise.
        for item, ident in self.sql("SELECT id, a FROM queue"):
            self.run_("queue", "settle", item, "--confirm", "--reason", "checked")
        for name in pages:
            if name not in ("held late", "held shifted", "held return"):
                shown = (self.paios / "Knowledge/Entities" / (name + ".md")).read_text()
                with self.subTest(name=name):
                    self.assertNotRegex(shown.lower(), "disputed|unverified")
        self.run_("verify")

    def test_confirming_reconciles_the_deciding_marker(self):
        text = page(epistemic_status="unverified", id="x")
        source = self.write("Knowledge/Entities/a.md", text)
        self.run_("migrate")
        self.run_("queue", "settle", 1, "--confirm", "--reason", "checked")
        self.assertEqual(source.read_text(), text.replace("unverified", "confirmed"))
        self.assertEqual(self.body(1), text.encode())
        # A page that is indented as a whole stays so.
        text = "---\n  id: y\n  status: disputed\n---\n\nBody.\n"
        for path in (self.state, self.paios, self.workspace):
            shutil.rmtree(path)
            path.mkdir()
        source = self.write("Knowledge/Entities/a.md", text)
        self.run_("migrate")
        self.run_("queue", "settle", 1, "--confirm", "--reason", "checked")
        self.assertEqual(source.read_text(), text.replace("disputed", "current"))

    def test_verify_checks_the_evidence_files(self):
        self.standard()
        self.run_("migrate")
        ledger, note = self.paios / "Learning/Corrections.md", self.workspace / "memory/top.md"
        ledger.write_text(CORRECTIONS + "\n\n## 2027-03-01 more\n\ntext\n")
        self.run_("verify")
        for path in (ledger, note):
            data = path.read_bytes()
            path.unlink()
            self.run_("verify", code=1)
            self.assertIn(path.name + ": missing since import", self.err)
            path.write_bytes(data)
        note.write_text("changed")
        self.run_("verify", code=1)
        self.assertIn("memory/top.md: changed since import", self.err)

    def test_dry_run_writes_nothing(self):
        self.standard()
        before = self.tree()
        dry = self.run_("migrate", "--dry-run")
        self.assertEqual(self.tree(), before)
        self.assertIn("records 9 = live 8", dry)
        self.run_("migrate")
        before = self.tree()
        self.assertIn("records created 0 + already stored 9", self.run_("migrate", "--dry-run"))
        self.assertEqual(self.tree(), before)

    def test_expect_mismatch_writes_nothing(self):
        self.standard()
        before = self.tree()
        self.run_("migrate", "--expect", 8, code=1)
        self.assertEqual(self.tree(), before)

    def test_rerun_is_a_no_op(self):
        self.standard()
        self.run_("migrate")
        dump, tree = self.dump(), self.tree()
        self.assertIn("records created 0 + already stored 9", self.run_("migrate"))
        self.assertEqual(self.dump(), dump)
        self.assertEqual(self.tree(), tree)

    def test_rerun_after_a_correction_and_an_added_page(self):
        self.standard()
        self.run_("migrate")
        self.add("Now black tea.", "Black tea", "preference", "--supersedes", 1)
        self.add("New page.", "New", "preference", "--path", "Knowledge/Preferences/New.md")
        self.assertIn("records created 0 + already stored 9", self.run_("migrate"))

    def test_changed_source_is_an_error(self):
        self.standard()
        self.run_("migrate")
        before = self.dump()
        self.write("memory/top.md", "changed\n", self.workspace)
        self.write("Learning/Corrections.md", CORRECTIONS + " more")
        self.run_("migrate", code=1)
        self.assertIn("memory/top.md", self.err)
        self.assertIn("Learning/Corrections.md", self.err)
        self.assertEqual(self.dump(), before)

    def test_missing_source_is_an_error(self):
        self.standard()
        self.run_("migrate")
        before = self.dump()
        (self.workspace / "memory/top.md").unlink()
        self.run_("migrate", code=1)
        self.assertIn("memory/top.md: missing", self.err)
        self.assertEqual(self.dump(), before)

    def test_empty_page(self):
        empty = self.write("World/Empty.md", "")
        before = empty.stat().st_ino
        self.run_("migrate")
        self.run_("verify")
        self.run_("render")
        self.run_("migrate")
        self.assertEqual((empty.read_bytes(), empty.stat().st_ino), (b"", before))

    def test_dated_row_inside_a_section_aborts(self):
        self.write("Learning/Corrections.md", CORRECTIONS + "\n\n| 2027-02-08 | Door | red | grey |\n")
        self.run_("migrate", code=1)
        self.assertIn("Corrections.md:%d: " % (CORRECTIONS.count("\n") + 3), self.err)
        self.assertNotIn("Door", self.err)
        self.assertFalse(self.state.exists())

    def test_verify_counts_rows_without_the_parser(self):
        self.write("Learning/Corrections.md", CORRECTIONS)
        with self.loaded() as memdb:
            parse = memdb.correction_units
            memdb.correction_units = lambda data: (parse(data)[0][1:], [])
            memdb.run("migrate")
            memdb.run("verify", code=1)
            self.assertIn("Corrections.md", self.err)

    def test_corrections_are_dated_evidence(self):
        self.standard()
        self.run_("migrate")
        index = (self.workspace / "MEMORY.md").read_text()
        self.assertIn("2 — Correction 2027-02-03: Lamp colour\n", index)
        self.assertIn("— Correction: Scope notes\n", index)
        self.assertIn("Correction 2027-02-03: Lamp colour", self.run_("search", "lamp"))
        note = "records what was corrected on 2027-02-03. The matching page or a newer record is the current fact."
        self.assertIn(note, (self.state / "current/2.md").read_text())
        self.assertIn(note, self.run_("get", 2).split("\n\n")[0])
        self.assertNotIn("current fact", self.run_("get", 1))
        self.assertEqual(self.body(2), b"| 2027-02-03 | Lamp colour | blue | green |")

    def test_unaccounted_line_aborts(self):
        for line in ("stray words", "| not dated | x |", "### small heading", "| 2027-1-1 | x |"):
            with self.subTest(line=line):
                self.write("Learning/Corrections.md", "# Corrections\n\n" + line + "\n\n" + HEADER)
                before = self.tree()
                self.run_("migrate", code=1)
                self.assertIn("Corrections.md:3", self.err)
                self.assertNotIn(line, self.err)
                self.assertEqual(self.tree(), before)

    def test_symlinked_source_is_refused(self):
        outside = self.write("outside.md", page(), self.home)
        (self.workspace / "memory").mkdir()
        (self.workspace / "memory/link.md").symlink_to(outside)
        self.run_("migrate", code=1)
        (self.workspace / "memory/link.md").unlink()
        real = self.home / "elsewhere"
        real.mkdir()
        (self.workspace / "memory/dir").symlink_to(real)
        self.run_("migrate", code=1)
        (self.workspace / "memory/dir").unlink()
        self.paios.joinpath("Knowledge").symlink_to(real)
        self.run_("migrate", code=1)
        self.assertFalse(self.state.exists())

    def test_environment_overrides(self):
        other = self.home / "other"
        self.write("p/World/x.md", page(), other)
        self.write("w/memory/x.md", "note", other)
        self.run_("migrate", MEMDB_HOME=str(other / "s"), MEMDB_PAIOS=str(other / "p"), MEMDB_WORKSPACE=str(other / "w"))
        self.assertIn("records 2 =", self.out)
        self.assertTrue((other / "s/memory.sqlite").exists())
        self.assertFalse(self.state.exists())


SECRETS = {
    "private-key": ["-----BEGIN " + "OPENSSH PRIVATE KEY-----"],
    "token": ["gh" + "p_" + "a1B2" * 9, "sk-" + "ant-api03-" + "Ab1_" * 8, "AK" + "IA" + "ABCD2345" * 2,
              "xox" + "b-1234567890-abcdefghij", "ey" + "JhbGciOi.ey" + "JzdWIiOi.c2lnbmF0dXJl",
              "Bearer " + "abcdefghijKLMNOPqrstuv", "password" + ": hunter2hunter2", "https://bob:" + "s3cretpw@example.test/",
              "api_key" + "=" + "abcdEFGH" * 4, "token" + ": " + "qrstuvwx" * 4, "SERVICE_TOKEN" + "='" + "abcdEFGH" * 4 + "'",
              "token" + ": " + "qrstuvwx" * 4 + "\u3092\u4f7f\u3046", "api_key" + "=" + "abcdEFGH" * 4 + "\u3067\u3059"],
    "card": ["4111 1111 " + "1111 1111", "4111-1111-" + "1111-1111", "411111" + "1111111111", "3782 822463 " + "10005",
             "４１１１ １１１１ " + "１１１１ １１１１"],
    "address": ["〒100-0000 東京都架空区見本町1-2-3", "架空市例町12番地4 (999-0000)", "〒100-0000\n架空区見本1丁目2番3号",
                "1-2-3 Sample, Kaku-ku 100-0000", "〒１００−００００ 架空区見本町１−２−３",
                "見本町1-2-3 without the code", "東京都架空区見本1丁目2番3号", "架空市例町12番地4", "架空区みなと２−３",
                "架空市例台三丁目", "架空区見本 4-5-6 例ビル", "架空市大字例1234番地", "架空区例町3番5号",
                "123 Sample Street, Exampleton, CA 90000", "Ship to:\n12 N. Old Mill Rd.\nApt 4\nExampleton, New York 10000-1234",
                "123 sample Street, Exampleton, CA 90000", "ship to 123 sample street, exampleton, ca 90000",
                "123 SAMPLE STREET\nEXAMPLETON CA 90000", "12 old mill rd\nexampleton, new york 10000",
                "9 sample lane, exampleton, in 46000", "9 Sample Drive\nExampleton ID 83700",
                "9 sample lane\nexampleton in 46000", "9 \u00c9xample Pe\u00f1a Street\u3001Exampleton CA 90000",
                "\u4f4f\u6240123 Sample Street, Exampleton, CA 90000\u3067\u3059"],
}
LOOKALIKES = [
    "event-5b8f32c758ddf4dfc3cec803ad544228", "message 1786021255167 and 1786021368350 and 1786021700294",
    "2fdcf580-acb8-45f4-9747-a07010f435da", "00000000-1111-2222-3333-4111111111111111",
    "sha256 " + "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "4111 1111 1111 1112", "0.4111111111111111", "Kyoto, 東京都港区 and 福岡市", "postal area 100-0000",
    "phone 03-1234-5678", "risk-assessment-of-something-quite-long-2027",
    "the token: see the vault", "password: kept in 1Password", "Pay with card ending 1111",
    "京都市 2027-01-02", "架空市で2027-1-2に開催", "架空市 1-3月", "市場規模 3-5%", "架空区 2-3人", "町内会 2-3回",
    "架空市バス5番", "架空市営地下鉄3号線", "架空市 国道16号", "架空市は台風10号の影響", "架空市役所 2番窓口",
    "架空市外局番 03-1234-5678", "架空市 NH-106-2", "架空市 注文番号 123-456-78", "架空市 v1.2.3-4", "架空町 10:30-11:30",
    "架空区の会議は1-2時間", "架空市 第3号議案", "架空市 12-25", "架空区の1番目", "架空町3-4日",
    "token: internationalisation", "secret: some-very-long-hyphenated-name", "5 Star Way of life, see page 12345",
    "2027 Spring Drive\nCampaign ID 12345", "2027 spring drive, campaign id 12345", "3 events take place in 12345 homes",
    "token: internationalisation\u306e\u8a71", "asiapacificregionalmeeting", "Asia-Pacific",
    "call 090-1234-5678", "\u67b6\u7a7a\u5e02 1-2-3-4-5",
    "bearer of good news", "the bearer tokens expire",
    "2027-01-02T03:04:05.123456+09:00", "snowflake 1234567890123456789", "version 1.2.3-4567",
]


class Refusals(Case):
    def test_prohibited_text_is_refused_without_echo(self):
        for rule, values in SECRETS.items():
            for value in values:
                with self.subTest(rule=rule, value=value):
                    self.run_("add", "--kind", "fact", "--label", "L", "--source", "s",
                              stdin="fine\n" + value, code=1)
                    self.assertRegex(self.err, r"line [23]: %s" % rule)
                    for piece in filter(None, value.split("\n")):
                        self.assertNotIn(piece, self.out + self.err)
        self.assertFalse(self.state.exists())

    def test_prohibited_metadata_is_refused(self):
        self.run_("add", "--kind", "fact", "--label", SECRETS["token"][0], "--source", "s", stdin="x", code=1)
        self.assertNotIn(SECRETS["token"][0], self.err)

    def test_lookalikes_pass(self):
        for value in LOOKALIKES:
            with self.subTest(value=value):
                self.add(value)

    def test_hidden_boundaries_keep_context(self):
        mark = "\u200b"
        with self.loaded() as memdb:
            for size in (8, 9, 10):
                token = "1" * size + ":" + "a" * 35
                self.assertTrue(memdb.prohibited("x" + mark + token[:4] + mark + token[4:] + mark + "x"))
            self.assertIn((2, "token"), memdb.prohibited("note\nx" + mark + "pass" + mark + "word:\n" + "ab12" * 3))
            self.assertTrue(memdb.prohibited("1丁目 x" + mark + "100-" + mark + "0000" + mark + "x"))

    def test_split_address_between_joined_words(self):
        with self.loaded() as memdb:
            for address in ("123 Sample Street, Exampleton, CA 90000", "123 4-H Road, Exampleton, CA 90000"):
                for before in ("word", "line2", "caf\u00e92027"):
                    for after in ("word", "2 words"):
                        for cut in range(1, len(address)):
                            text = "fine\n%s|%s|%s|%s" % (before, address[:cut], address[cut:], after)
                            with self.subTest(text=text):
                                self.assertIn((2, "address"), memdb.prohibited(text.replace("|", "\u200b")))
            for mark in ("\u2060", "\ufeff"):
                text = "word|123 Sample Str|eet, Exampleton, CA 9|00|00|word".replace("|", mark)
                self.assertEqual(memdb.prohibited(text), [(1, "address")])
            self.assertEqual(memdb.prohibited("see\u200b2027 plan\u200b12-25 for v\u200b3"), [])

    def test_non_ascii_joiners_are_fast(self):
        with self.loaded() as memdb:
            start = time.process_time()
            self.assertFalse(memdb.prohibited("می\u200cروم " * 4000))
            self.assertLess(time.process_time() - start, 0.5)

    def test_format_boundaries_are_local(self):
        with self.loaded() as memdb:
            for mark in ("\ufeff", "👩\u200d👧"):
                self.assertFalse(memdb.prohibited(mark + " see task-2027-01-02-weekly-plan-review"))
            for value in ("password=" + "ab12" * 3, "4111" + "1111" * 3, "ak" + "ia" + "abcd" * 4):
                with self.subTest(length=len(value)):
                    self.assertTrue(memdb.prohibited("word\u200b" + value[:4] + "\u2060" + value[4:] + "\u200bword"))
            for mark in "İı":
                self.assertTrue(memdb.prohibited(mark + "123 Sample Street, Exampleton, CA 90000" + mark))

    def test_repeated_labels_and_jwt(self):
        with self.loaded() as memdb:
            self.assertTrue(memdb.prohibited("token:abc-token: " + "a1" * 5))
            for prefix in ("eyJ-", "token:"):
                with self.subTest(prefix=prefix):
                    start = time.process_time()
                    self.assertFalse(memdb.prohibited(prefix * 9000))
                    self.assertLess(time.process_time() - start, 0.5)

    def test_followup_boundaries(self):
        token = SECRETS["token"][0]
        with self.loaded() as memdb:
            for mark in "İı":
                with self.subTest(mark=mark):
                    self.assertTrue(memdb.prohibited(mark + token))
            for mark in "+-.":
                with self.subTest(mark=mark):
                    self.assertTrue(memdb.prohibited("demo" + mark + "://" + "user:pass" + "@example.test"))
            with self.subTest(case="format"):
                self.assertTrue(memdb.prohibited("word\u200b" + token[:3] + "\u2060" + token[3:]))
            with self.subTest(case="letters"):
                self.assertTrue(memdb.prohibited("ak" + "ia" + "abcd" * 4))

    def test_followup_repeated_prefix(self):
        with self.loaded() as memdb:
            line = "sk-" * 12000
            start = time.process_time()
            self.assertFalse(memdb.prohibited(line))
            self.assertLess(time.process_time() - start, 0.5)
            self.assertTrue(memdb.prohibited(line + "1"))

    def test_no_character_around_a_secret_hides_it(self):
        letters, mixed = "abcdEFGH" * 4, "a1B2" * 9
        values = {"token: %s" % letters: "token", "API_KEY=%s" % letters: "token", "Password: hunter2%s" % letters: "token",
                  "gh" + "p_" + mixed: "token", "GH" + "P_" + mixed: "token", "AK" + "IA" + "ABCD2345" * 2: "token",
                  "bearer " + letters: "token", "4111 1111 " + "1111 1111": "card", "411111" + "1111111111": "card",
                  "123 Sample Street, Exampleton, CA 90000": "address", "架空区見本町1-2-3": "address"}
        marks = [chr(n) for n in range(33, 127) if not chr(n).isalnum()]
        others = ["\u3092", "\u3042", "\u6f22", "\u00e9", "\u2014", "\u300d"]
        with self.loaded() as memdb:
            for value, rule in values.items():
                for text in (value.upper(), value.lower(), wide(value.upper()), wide(value.lower())):
                    for around in (text, text + "\uff3f\u30e1\u30e2", text + "\uff0dnote", "\u3092" + text):
                        self.assertIn(rule, [name for _, name in memdb.prohibited(around)], text[:9])
                for text in (value, wide(value)):
                    for mark in BLANKS + others + marks + [wide(m) for m in marks]:
                        for around in (text + mark, text + mark + "\u30e1\u30e2", text + mark + "note", mark + text):
                            found = [name for _, name in memdb.prohibited(around)]
                            self.assertIn(rule, found, (rule, text[:9], hex(ord(mark)), around.index(mark)))
            for mark in BLANKS:
                for text in ("token:%s%s" % (mark, letters), "token%s=%s" % (mark, letters), "bearer %s%s" % (mark, letters),
                             "123%sSample%sStreet, Exampleton,%sCA%s90000" % ((mark,) * 4)):
                    if mark not in BREAKS or "123" not in text:
                        self.assertTrue(memdb.prohibited(text), (text[:6], hex(ord(mark))))

    def test_lookalikes_pass_in_fullwidth_too(self):
        with self.loaded() as memdb:
            for value in LOOKALIKES:
                self.assertEqual(memdb.prohibited(value), [], value)
                self.assertEqual(memdb.prohibited(wide(value)), [], value)

    def test_long_lines_are_checked_quickly(self):
        with self.loaded() as memdb:
            for text in ("_" * 16000, "a_" * 8000, "_-" * 8000, "a" * 16000, "1 a " * 4000, "\u200b" * 16000):
                start = time.process_time()
                self.assertEqual(memdb.prohibited(text), [])
                self.assertLess(time.process_time() - start, 0.5)

    def test_migrate_lists_every_hit_and_writes_nothing(self):
        self.standard()
        self.write("Knowledge/Entities/a.md", page(body="ok\n" + SECRETS["card"][0]))
        self.write("Learning/Corrections.md", CORRECTIONS + "\n" + SECRETS["token"][0])
        self.write("memory/b.md", SECRETS["address"][0], self.workspace)
        before = self.tree()
        self.run_("migrate", code=1)
        self.assertIn("Knowledge/Entities/a.md:9: card", self.err)
        self.assertRegex(self.err, r"Learning/Corrections.md:\d+: token")
        self.assertIn("memory/b.md:1: address", self.err)
        self.assertNotIn("1111", self.err)
        self.assertEqual(self.tree(), before)

    def test_prohibited_names_are_refused_and_redacted(self):
        secret = SECRETS["token"][0]
        self.write("World/%s.md" % secret, "harmless")
        self.write("memory/%s/x.md" % secret, SECRETS["card"][0], self.workspace)
        self.run_("migrate", code=1)
        self.assertNotIn(secret, self.out + self.err)
        self.assertIn("<redacted name>: name: token", self.err)
        self.assertIn("<redacted name>:1: card", self.err)
        shutil.rmtree(self.workspace / "memory")
        self.run_("migrate", "--leave", "World/%s.md" % secret)
        self.assertNotIn(secret, self.out + self.err)
        self.assertNotIn(secret, self.dump())
        self.write("current/%s.md" % secret, "x", self.state)
        self.run_("verify", code=1)
        self.assertNotIn(secret, self.err)

    def test_derived_metadata_is_scanned(self):
        # The words only form a card number once the front matter is parsed.
        first, last = SECRETS["card"][0].rsplit(" ", 1)
        self.write("Learning/Corrections.md", "# C\n\n" + HEADER + "| 2027-02-03 | %s\t%s | a | b |\n" % (first, last))
        self.run_("migrate", code=1)
        self.assertIn("label: card", self.err)
        self.assertNotIn(last, self.err)

    def test_path_in_a_system_error_is_redacted(self):
        secret = SECRETS["token"][0]
        self.write("home", "a file", self.home)
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", stdin="x", code=1,
                  MEMDB_HOME=str(self.home / "home" / secret))
        self.assertNotIn(secret, self.err)

    def test_body_as_argument_is_not_echoed(self):
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", "my private words", code=2)
        self.assertNotIn("private words", self.err)


class Guards(Case):
    def refuse(self, query):
        with self.assertRaises(sqlite3.DatabaseError, msg=query):
            self.db().execute(query)

    def test_database_guards(self):
        self.standard()
        self.run_("migrate")
        self.add("later", "Later", "fact", "--supersedes", 1)
        before = self.dump()
        for query in (
                "DELETE FROM memories", "DELETE FROM sources", "DELETE FROM events",
                "UPDATE memories SET text = 'x' WHERE id = 1",
                "UPDATE events SET action = 'x'", "UPDATE sources SET bytes = x'00'",
                "UPDATE memories SET status = 'superseded', superseded_by = 2 WHERE id = 2",
                "UPDATE memories SET status = 'superseded', superseded_by = 1 WHERE id = 10",
                "UPDATE memories SET status = 'superseded', superseded_by = 999 WHERE id = 2",
                "UPDATE memories SET superseded_by = 3 WHERE id = 2",
                "UPDATE memories SET status = 'maybe' WHERE id = 2",
                "INSERT OR REPLACE INTO memories SELECT * FROM memories WHERE id = 2",
                "INSERT OR REPLACE INTO sources SELECT * FROM sources WHERE id = 1",
                "INSERT OR REPLACE INTO events SELECT * FROM events WHERE id = 1",
                *("UPDATE %s %s SET %s = 3 WHERE id = 2" % (how, table, name) for how in ("", "OR REPLACE")
                  for table in ("memories", "sources", "events") for name in ("id", "rowid", "oid", "_rowid_")),
                "UPDATE OR REPLACE memories SET source_key = (SELECT source_key FROM memories WHERE id = 3) WHERE id = 2",
                "UPDATE memories SET revises = 3 WHERE id = 2",
                *("INSERT OR REPLACE INTO %s (%s) VALUES (2, '2027', '', '', '', 'new', '', '', '', '', '', '', 'live', '')"
                  % ("memories", ", ".join([name, "created", "updated", "effective", "source", "source_key", "kind", "subject",
                                              "scope", "label", "text", "context", "status", "reason"]))
                  for name in ("id", "rowid", "oid", "_rowid_")),
                *("INSERT OR REPLACE INTO sources (%s, path, sha256, bytes) VALUES (1, 'x', '', '')" % name
                  for name in ("rowid", "oid", "_rowid_")),
                *("INSERT OR REPLACE INTO events (%s, at, action, actor) VALUES (1, '', '', '')" % name
                  for name in ("rowid", "oid", "_rowid_"))):
            with self.subTest(query=query):
                self.refuse(query)
        self.assertEqual(self.dump(), before)

    def test_events_hold_no_body_text(self):
        self.standard()
        self.run_("migrate")
        self.add("unmistakable words")
        self.assertNotIn("unmistakable", json.dumps(self.sql("SELECT * FROM events")))


class AddAndSearch(Case):
    def test_add_is_idempotent(self):
        one = self.add("緑茶\r\nが好き")
        dump, tree = self.dump(), self.tree()
        self.assertEqual(self.add("緑茶\r\nが好き"), one)
        self.assertEqual((self.dump(), self.tree()), (dump, tree))
        self.assertEqual(self.body(one), "緑茶\r\nが好き".encode())
        self.assertNotEqual(self.add("緑茶が好き"), one)

    def test_add_needs_source_and_text(self):
        self.run_("add", "--kind", "fact", "--label", "L", stdin="x", code=2)
        self.run_("add", "--kind", "fact", "--label", "L", "--source", " ", stdin="x", code=1)
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", stdin=" \n", code=1)
        self.run_("add", "--kind", "fact", "--label", "two\nlines", "--source", "s", stdin="x", code=1)
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", stdin=b"\xff\xfe", code=1)
        self.assertFalse(self.state.exists())

    def test_supersede_chain(self):
        a = self.add("one")
        b = self.add("two", "B", "fact", "--supersedes", a)
        c = self.add("three", "C", "fact", "--supersedes", b)
        self.assertIn("superseded_by: %d (current: %d)" % (b, c), self.run_("get", a))
        self.assertEqual(self.body(a), b"one")
        # Repeating an old correction still changes nothing.
        self.assertEqual(self.add("two", "B", "fact", "--supersedes", a), b)
        self.run_("add", "--kind", "fact", "--label", "D", "--source", "s", "--supersedes", a, stdin="rival", code=1)
        self.run_("add", "--kind", "fact", "--label", "D", "--source", "s", "--supersedes", 99, stdin="rival", code=1)
        self.assertEqual(self.sql("SELECT count(*) FROM memories"), [(3,)])

    def test_search(self):
        a = self.add("朝はほうじ茶を飲む", "Morning drink")
        b = self.add("Loud CAFÉ near the station", "Cafe")
        c = self.add("朝は水を飲む", "Water", "fact", "--supersedes", a)
        self.assertEqual(self.run_("search", "飲む").split(" ")[0], str(c))
        self.assertEqual(self.run_("search", "café", "STATION").split(" ")[0], str(b))
        self.assertEqual(self.run_("search", "café", "ほうじ茶"), "")
        self.assertEqual(self.run_("search", "ほうじ茶"), "")
        self.assertIn("superseded", self.run_("search", "ほうじ茶", "--all"))
        self.assertEqual(self.run_("search", "100%"), "")
        self.assertEqual(len(self.run_("search", "a", "--all", "--limit", 1).splitlines()), 1)
        self.assertIn("more", self.err)

    def test_read_before_there_is_a_store(self):
        self.run_("search", "x", code=1)
        self.run_("get", 1, code=1)
        self.assertFalse(self.state.exists())

    def test_two_concurrent_adds(self):
        for round_ in range(3):
            jobs = [subprocess.Popen(self.command("add", "--kind", "fact", "--label", "L%d" % n, "--source", "s"),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env())
                    for n in range(2)]
            for n, job in enumerate(jobs):
                job.stdin.write(b"text %d %d" % (round_, n))
                job.stdin.close()
            ids = set()
            for job in jobs:
                ids.add(int(job.stdout.read()))
                self.assertEqual(job.wait(), 0, job.stderr.read())
                job.stdout.close()
                job.stderr.close()
            self.assertEqual(len(ids), 2)
        self.assertEqual(self.sql("SELECT count(*) FROM memories"), [(6,)])
        self.run_("verify")

    def test_a_text_that_says_it_is_not_current_is_refused(self):
        for text in (page("disputed"), page("historical"), page("superseded"), page(epistemic_status="unverified")):
            self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", stdin=text, code=1)
        self.assertFalse(self.state.exists())
        self.add(page("active"))

    def test_path_in_another_spelling_is_refused(self):
        self.write("Knowledge/Preferences/Peach.md", page())
        self.run_("migrate")
        self.add("Yes", "Caf\u00e9", "preference", "--path", "World/Caf\u00e9.md")
        for path in ("Knowledge/preferences/Tea.md", "Knowledge/Preferences/peach.md", "World/Cafe\u0301.md"):
            self.run_("add", "--kind", "preference", "--label", "L", "--source", "s", "--path", path, stdin="No", code=1)
            self.assertIn("existing spelling", self.err)
        self.assertEqual(self.sql("SELECT count(*) FROM memories"), [(2,)])
        self.run_("migrate")
        self.run_("verify")


class Views(Case):
    tea = "Knowledge/Preferences/Green tea.md"

    def replace(self, path, text):
        """What an editor does: write a new file over the read-only one."""
        path.unlink()
        path.write_text(text, encoding="utf-8")

    def test_first_render(self):
        self.standard()
        self.write("MEMORY.md", "old pointer\n", self.workspace)
        source = self.paios / self.tea
        mtime = source.stat().st_mtime_ns
        self.run_("migrate")
        self.assertEqual(source.read_bytes(), PAGE.encode())
        self.assertEqual(source.stat().st_mtime_ns, mtime)
        lines = (self.workspace / "MEMORY.md").read_text().splitlines()
        self.assertEqual(len(lines), 2 + 8)
        self.assertEqual(lines[2], "1 — Green tea")
        self.assertNotIn("9 — note", lines)
        current = self.state / "current"
        self.assertEqual({p.name for p in current.iterdir()}, {"%d.md" % n for n in range(1, 9)})
        self.assertIn("朝は緑茶を飲む", (current / "1.md").read_text())
        self.assertIn("| Date | Subject |", (current / "2.md").read_text())
        review = self.paios / "Runtime/Memory Review.md"
        self.assertIn("Waiting for the nightly review: 1", review.read_text())
        for path in (source, review, self.workspace / "MEMORY.md", current / "1.md"):
            self.assertEqual(mode(path), 0o400)
            self.assertFalse(path.is_symlink())
        self.run_("verify")

    def test_successor_takes_over_the_path(self):
        self.standard()
        self.run_("migrate")
        self.add("Now 紅茶 only.", "Black tea", "preference", "--supersedes", 1)
        text = (self.paios / self.tea).read_text()
        front, body = text[4:].split("\n---\n", 1)
        self.assertEqual(front.splitlines(), ["id: preference-tea", "type: preference", "status: current",
                                              "updated: 2027-03-10T12:00:00+09:00", "memdb_id: 10"])
        self.assertEqual(body, "\nNow 紅茶 only.")
        self.assertFalse((self.state / "current/1.md").exists())
        self.assertIn("10 — Black tea", (self.workspace / "MEMORY.md").read_text())
        successor = page(body="With its own front matter.")
        self.add(successor, "Third", "preference", "--supersedes", 10)
        self.assertEqual((self.paios / self.tea).read_text(), successor.replace("\n---\n", "\nid: preference-tea\n---\n"))
        self.assertEqual(self.body(11), successor.encode())
        self.run_("verify")

    def test_view_shows_the_stores_status_and_the_pages_id(self):
        text = page('"disputed" # reason', id="entity-a", title="A", tags="\n  - x").replace("\n", "\r\n")
        source = self.write("Knowledge/Entities/a.md", text)
        self.run_("migrate")
        self.assertEqual(source.read_bytes(), text.encode())
        self.run_("queue", "settle", 1, "--confirm", "--reason", "checked")
        self.assertEqual(source.read_bytes(), text.replace('"disputed" # reason', "current").encode())
        self.assertEqual(self.body(1), text.encode())
        self.add(page("active", "New.", id="other-id"), "B", "entity", "--supersedes", 1)
        shown = source.read_text()
        self.assertIn("\nid: entity-a\n", shown)
        self.assertIn("\nstatus: active\n", shown)
        self.assertNotIn("other-id", shown)
        self.run_("verify")

    def test_only_a_revision_takes_over_a_page(self):
        source = self.write("World/Shop.md", page("disputed", "Open on Monday.", type="note", id="shop"))
        self.write("memory/diary.md", "Unrelated private words.\n", self.workspace)
        self.write("memory/other.md", "---\nkind: secretive\n---\nOther.\n", self.workspace)
        self.run_("migrate")
        before = source.read_bytes()
        self.run_("queue", "settle", 1, "--supersede", 1, "--by", 3, "--reason", "r", code=1)
        self.assertEqual(source.read_bytes(), before)
        self.run_("queue", "settle", 1, "--supersede", 1, "--by", 2, "--reason", "r")
        shown = source.read_text()
        for part in ("id: shop", "status: superseded", "memdb ID 2"):
            self.assertIn(part, shown)
        self.assertNotIn("private words", shown)
        self.assertNotIn("[[", shown)
        # A revision of the winner does not inherit the page either.
        self.add("Newer private words.", "Diary", "note", "--supersedes", 2)
        self.assertIn("memdb ID 4", source.read_text())
        self.assertNotIn("private words", source.read_text())
        self.run_("verify")

    def test_redirect_follows_the_chain(self):
        self.write("Knowledge/Entities/a.md", page(id="entity-a", type="entity", title="A", body="first"))
        self.write("Knowledge/Entities/b.md", page(id="entity-b", type="entity", title="B", body="second thing"))
        self.run_("migrate")
        self.add("merged", "M", "entity", "--supersedes", 1, "--path", "Knowledge/Entities/M.md")
        self.add("merged again", "N", "entity", "--supersedes", 3)
        text = (self.paios / "Knowledge/Entities/a.md").read_text()
        for part in ("id: entity-a", "type: entity", "status: superseded", "[[Knowledge/Entities/M]]", "memdb ID 4"):
            self.assertIn(part, text)
        self.assertIn("merged again", (self.paios / "Knowledge/Entities/M.md").read_text())
        self.assertEqual((self.paios / "Knowledge/Entities/b.md").read_text().count("second thing"), 1)

    def test_page_already_superseded_keeps_its_bytes(self):
        source = self.write("Knowledge/Entities/a.md", page("superseded"))
        before = source.read_bytes()
        self.run_("migrate")
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual((self.workspace / "MEMORY.md").read_text().count("\n"), 2)

    def test_hand_edit_is_left_alone_and_reported(self):
        self.standard()
        self.run_("migrate")
        self.replace(self.paios / self.tea, "my edit")
        self.add("Now black tea.", "Black tea", "preference", "--supersedes", 1, code=3)
        self.assertIn("saved", self.err)
        self.assertEqual((self.paios / self.tea).read_text(), "my edit")
        self.assertIn("Green tea.md", self.err)
        self.assertNotIn("my edit", self.err)
        self.assertTrue((self.state / "current/10.md").exists())
        self.assertIn("10 — Black tea", (self.workspace / "MEMORY.md").read_text())
        self.assertIn("Green tea.md", (self.paios / "Runtime/Memory Review.md").read_text())
        self.run_("verify", code=1)
        self.run_("dedup", code=3)
        self.assertIn("errors=1", self.out)
        (self.paios / self.tea).unlink()
        self.run_("render")
        self.assertIn("Now black tea.", (self.paios / self.tea).read_text())
        self.assertNotIn("Green tea.md", (self.paios / "Runtime/Memory Review.md").read_text())
        self.run_("verify")

    def test_hand_edited_index_and_current_file(self):
        self.standard()
        self.run_("migrate")
        for path in (self.workspace / "MEMORY.md", self.state / "current/1.md", self.paios / "Runtime/Memory Review.md"):
            with self.subTest(path=path.name):
                self.replace(path, "my edit")
                self.run_("render", code=3)
                self.assertEqual(path.read_text(), "my edit")
                self.run_("verify", code=1)
                path.unlink()
                self.run_("render")
        self.run_("verify")

    def test_missing_views_are_recreated(self):
        self.standard()
        self.run_("migrate")
        files = lambda: {k: v[1] for k, v in self.tree().items() if not k.endswith(".sqlite")}
        before, dump = files(), self.dump()
        shutil.rmtree(self.state / "current")
        (self.paios / self.tea).unlink()
        (self.workspace / "MEMORY.md").unlink()
        self.run_("verify", code=1)
        self.run_("render")
        self.assertEqual((files(), self.dump()), (before, dump))

    def test_unregistered_file_is_never_overwritten(self):
        mine = self.write("Knowledge/Entities/Mine.md", "mine")
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", "--path", "Knowledge/Entities/Mine.md",
                  stdin="x", code=1)
        self.assertEqual(mine.read_text(), "mine")
        self.assertFalse((self.state / "memory.sqlite").exists() and self.sql("SELECT 1 FROM memories"))
        self.write("MEMORY.md", "never imported", self.workspace)
        self.add("x", code=3)
        self.assertEqual((self.workspace / "MEMORY.md").read_text(), "never imported")

    def test_path_owned_by_another_record(self):
        first = self.add("one", "One", "fact", "--path", "Knowledge/Entities/One.md")
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", "--path", "Knowledge/Entities/One.md",
                  stdin="two", code=1)
        self.add("two", "Two", "fact", "--path", "Knowledge/Entities/One.md", "--supersedes", first)
        self.assertIn("two", (self.paios / "Knowledge/Entities/One.md").read_text())

    def shown(self, rel):
        return (self.paios / rel).read_text()

    def test_page_id_survives_every_revision(self):
        text = page(id="stable", body="First.")
        self.add(text, "T", "preference", "--path", "World/A.md")
        self.assertEqual(self.shown("World/A.md"), text)
        self.assertIn("origin_id: stable\n", self.run_("get", 1))
        self.add(text.replace("First", "Second"), "T", "preference", "--supersedes", 1)
        self.assertEqual(self.shown("World/A.md"), text.replace("First", "Second"))
        self.add(page(id="other", body="Third."), "T", "preference", "--supersedes", 2, "--path", "World/B.md")
        self.assertIn("\nid: stable\n", self.shown("World/B.md"))
        self.add("Fourth.", "T", "preference", "--supersedes", 3)
        self.assertIn("\nid: stable\n", self.shown("World/B.md"))
        self.assertEqual(self.sql("SELECT DISTINCT origin_id FROM memories"), [("stable",)])
        self.run_("verify")

    def test_generated_page_can_be_revised_as_a_whole(self):
        self.add("First.", "T", "fact", "--path", "World/A.md")
        for ident in (1, 2):
            whole = self.shown("World/A.md")
            self.assertIn("\nmemdb_id: %d\n" % ident, whole)
            self.add(whole + "More.\n", "T", "fact", "--supersedes", ident)
            self.assertIn("\nid: memdb-1\n", self.shown("World/A.md"))
            self.assertIn("\nmemdb_id: %d\n" % (ident + 1), self.shown("World/A.md"))
        self.add(self.shown("World/A.md") + "Moved.\n", "T", "fact", "--supersedes", 3, "--path", "World/B.md")
        self.assertIn("\nid: memdb-1\n", self.shown("World/B.md"))
        self.assertIn("\nmemdb_id: 4\n", self.shown("World/B.md"))
        self.run_("verify")

    def test_secret_shaped_page_id_is_refused(self):
        first, last = SECRETS["token"][0][:10], SECRETS["token"][0][10:]
        self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", code=1,
                  stdin=page(**{"id": first + last}))
        self.assertNotIn(last, self.err)

    def test_page_returns_to_a_former_path(self):
        self.add("one", "T", "fact", "--path", "World/A.md")
        self.add("two", "T", "fact", "--supersedes", 1, "--path", "World/B.md")
        self.assertIn("[[World/B]]", self.shown("World/A.md"))
        self.add("three", "T", "fact", "--supersedes", 2, "--path", "World/A.md")
        self.assertIn("three", self.shown("World/A.md"))
        self.assertIn("[[World/A]]", self.shown("World/B.md"))
        self.add("four", "T", "fact", "--supersedes", 3, "--path", "World/B.md")
        self.assertIn("four", self.shown("World/B.md"))
        self.assertIn("[[World/B]]", self.shown("World/A.md"))
        self.add("five", "T", "fact", "--supersedes", 4)
        self.assertIn("five", self.shown("World/B.md"))
        self.run_("verify")

    def test_former_path_that_was_edited_is_refused_before_saving(self):
        self.add("one", "T", "fact", "--path", "World/A.md")
        self.add("two", "T", "fact", "--supersedes", 1, "--path", "World/B.md")
        self.replace(self.paios / "World/A.md", "my edit")
        dump = self.dump()
        self.run_("add", "--kind", "fact", "--label", "T", "--source", "s", "--supersedes", 2, "--path", "World/A.md",
                  stdin="three", code=1)
        self.assertEqual((self.dump(), self.shown("World/A.md")), (dump, "my edit"))

    def test_no_redirect_to_a_page_that_was_not_published(self):
        self.add("one", "T", "fact", "--path", "World/A.md")
        before = self.shown("World/A.md")
        with self.loaded() as memdb:
            exchange = memdb.exchange

            def full(staged, key, *args):
                if key.endswith("World/B.md"):
                    raise OSError(28, "No space left on device")
                return exchange(staged, key, *args)
            memdb.exchange = full
            memdb.run("add", "--kind", "fact", "--label", "T", "--source", "s", "--supersedes", 1,
                      "--path", "World/B.md", stdin="two", code=3)
        self.assertEqual(self.shown("World/A.md"), before)
        self.run_("render")
        self.assertIn("[[World/B]]", self.shown("World/A.md"))
        self.assertIn("two", self.shown("World/B.md"))
        self.run_("verify")

    def test_new_files_come_before_redirects_and_removals(self):
        self.add("one", "T", "fact", "--path", "World/A.md")
        with self.loaded() as memdb:
            exchange, order = memdb.exchange, []
            memdb.exchange = lambda staged, key, *args: (order.append(key), exchange(staged, key, *args))
            memdb.run("add", "--kind", "fact", "--label", "T", "--source", "s", "--supersedes", 1,
                      "--path", "World/B.md", stdin="two")
        self.assertLess(order.index("paios:World/B.md"), order.index("paios:World/A.md"))
        self.assertLess(order.index("state:current/2.md"), order.index("state:current/1.md"))

    def test_edit_equal_to_another_page_survives_a_crash(self):
        for name in "AB":
            self.add("text " + name, name, "fact", "--path", "World/%s.md" % name)
        a, b = self.paios / "World/A.md", self.paios / "World/B.md"

        class Crash(BaseException):
            pass

        def crash(*args):
            raise Crash
        with self.loaded() as memdb:
            db = memdb.connect(write=True)
            self.moves(memdb, lambda: self.replace(a, b.read_text()))
            memdb.displaced = crash
            with self.assertRaises(Crash):
                memdb.publish(db, {"paios:World/A.md": (1, b"new")})
            db.close()
        self.run_("render", code=3)
        kept, = (self.state / "rescued").iterdir()
        self.assertEqual(kept.read_text(), b.read_text())

    def test_crash_just_before_or_after_the_swap_leaves_nothing(self):
        self.add("text", "A", "fact", "--path", "World/A.md")
        for name in ("move", "displaced"):
            with self.subTest(before=name), self.loaded() as memdb:
                db = memdb.connect(write=True)
                setattr(memdb, name, mock.Mock(side_effect=KeyboardInterrupt))
                with self.assertRaises(KeyboardInterrupt):
                    memdb.publish(db, {"paios:World/A.md": (1, b"new")})
                db.close()
            self.assertEqual(len(list((self.state / "staging").iterdir())), 1)
            (self.state / "generation").write_text("0")
            self.run_("render")
            self.assertEqual(list((self.state / "staging").iterdir()), [])
            self.assertIn("text", self.shown("World/A.md"))
            self.run_("verify")

    def test_unsafe_paths_are_refused(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.paios / "Knowledge").mkdir()
        (self.paios / "Knowledge/Link").symlink_to(outside)
        (self.paios / "Knowledge/File.md").symlink_to(outside / "nothing.md")
        for path in ("../x.md", "Knowledge/../../x.md", "/etc/x.md", str(self.paios / "Knowledge/x.md"), "Runtime/x.md",
                     "Knowledge/./x.md", "Knowledge//x.md", "Knowledge", "Knowledge/x", "World\n/x.md",
                     "Knowledge/Link/x.md", "Knowledge/File.md"):
            with self.subTest(path=path):
                self.run_("add", "--kind", "fact", "--label", "L", "--source", "s", "--path", path, stdin="x", code=1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_parent_replaced_by_symlink_after_import(self):
        self.standard()
        self.run_("migrate")
        outside = self.home / "outside"
        (self.paios / "Knowledge/Preferences").rename(outside)
        (self.paios / "Knowledge/Preferences").symlink_to(outside)
        self.add("Now black tea.", "Black tea", "preference", "--supersedes", 1, code=3)
        self.assertEqual((outside / "Green tea.md").read_bytes(), PAGE.encode())

    def crash_state(self, path, target):
        """Store `target` as being published, as a run does just before it writes the file."""
        self.sql("UPDATE views SET pending = ? WHERE path = ?", hashlib.sha256(target).hexdigest(), path)
        (self.state / "generation").write_text("0")

    def test_crash_between_file_write_and_digest_commit(self):
        self.standard()
        self.run_("migrate")
        view = self.paios / self.tea
        half = b"written by the interrupted run"
        self.crash_state("paios:" + self.tea, half)
        # Crash before the file was written: old bytes are still there.
        self.run_("verify", code=1)
        self.run_("render")
        self.assertEqual(view.read_bytes(), PAGE.encode())
        self.run_("verify")
        # Crash after the file was written, before the digest was committed.
        self.crash_state("paios:" + self.tea, half)
        view.unlink()
        view.write_bytes(half)
        self.run_("render")
        self.assertEqual(view.read_bytes(), PAGE.encode())
        self.run_("verify")
        # The same bytes without a stored intention are a hand edit.
        view.unlink()
        view.write_bytes(half)
        self.run_("render", code=3)
        self.assertEqual(view.read_bytes(), half)

    def test_kill_during_publish_recovers(self):
        self.standard()
        self.run_("migrate")
        # A directory that cannot be written stops this view after its digest was stored.
        folder = self.paios / "Knowledge/Preferences"
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        self.add("Now black tea.", "Black tea", "preference", "--supersedes", 1, code=3)
        self.assertEqual((self.paios / self.tea).read_bytes(), PAGE.encode())
        folder.chmod(0o700)
        self.run_("render")
        self.assertIn("Now black tea.", (self.paios / self.tea).read_text())
        self.run_("verify")

    def during_write(self, action):
        """Run `action` once, while the first new file is being written."""
        left = [action]
        return mock.patch("os.fsync", side_effect=lambda fd: left.pop()() if left else None)

    correct = ("add", "--kind", "preference", "--label", "Black tea", "--source", "s", "--supersedes", 1)

    def test_edit_during_publication_survives(self):
        self.standard()
        self.run_("migrate")
        view = self.paios / self.tea
        with self.loaded() as memdb, self.during_write(lambda: self.replace(view, "my edit")):
            memdb.run(*self.correct, stdin="Now black tea.", code=3)
        self.assertIn("Green tea.md", self.err)
        self.assertEqual(view.read_text(), "my edit")
        self.assertEqual(list((self.state / "staging").iterdir()), [])
        self.run_("verify", code=1)

    def test_file_created_during_publication_survives(self):
        view = self.paios / "World/new.md"
        with self.loaded() as memdb, self.during_write(lambda: self.write("World/new.md", "mine")):
            memdb.run("add", "--kind", "fact", "--label", "L", "--source", "s", "--path", "World/new.md", stdin="x", code=3)
        self.assertEqual(view.read_text(), "mine")

    def test_parent_swapped_for_a_symlink_during_publication(self):
        outside = self.home / "outside"
        outside.mkdir()

        def swap():
            (self.paios / "World").rmdir()
            (self.paios / "World").symlink_to(outside)
        (self.paios / "World").mkdir()
        with self.loaded() as memdb, self.during_write(swap):
            memdb.run("add", "--kind", "fact", "--label", "L", "--source", "s", "--path", "World/new.md", stdin="x", code=3)
        self.assertEqual(list(outside.iterdir()), [])

    def test_unrelated_file_beside_a_new_page_survives(self):
        mine = self.write("World/.test.md.memdb-tmp", "mine")
        self.add("x", "L", "fact", "--path", "World/test.md")
        self.assertEqual(mine.read_text(), "mine")
        self.assertEqual({p.name for p in (self.paios / "World").iterdir()}, {".test.md.memdb-tmp", "test.md"})

    def moves(self, memdb, *steps):
        """Call one of `steps` before each file move; the moves after the last step are left alone."""
        steps, move = list(steps), memdb.move

        def moved(*args):
            if steps:
                steps.pop(0)()
            return move(*args)
        memdb.move = moved

    def test_edit_of_an_obsolete_view_survives(self):
        for name in "ab":
            self.add("text " + name, name)
        gone = self.state / "current/1.md"
        with self.loaded() as memdb:
            db = memdb.connect(write=True)
            self.moves(memdb, lambda: self.replace(gone, "my edit"))
            problems = memdb.publish(db, {"state:current/1.md": (None, None)})
            db.close()
        self.assertEqual(len(problems), 1)
        self.assertEqual(gone.read_text(), "my edit")

    def test_edit_that_cannot_be_put_back_is_rescued(self):
        self.standard()
        self.run_("migrate")
        view = self.paios / self.tea

        def refuse():
            raise OSError(13, "Permission denied")
        with self.loaded() as memdb:
            db = memdb.connect(write=True)
            self.moves(memdb, lambda: self.replace(view, "my edit"), refuse, refuse)
            (key, why), = memdb.publish(db, {"paios:" + self.tea: (1, b"new")})
            db.close()
        kept, = (self.state / "rescued").iterdir()
        self.assertEqual(kept.read_text(), "my edit")
        self.assertIn("rescued/" + kept.name, why)
        self.run_("verify", code=1)
        self.assertIn("rescued/" + kept.name, self.err)

    def test_staging_left_by_an_interrupted_run(self):
        self.standard()
        self.run_("migrate")
        staging = self.state / "staging"
        self.write("part-1", "half a fi", staging)
        self.write("swap-%s-%s-1" % (hashlib.sha256(PAGE.encode()).hexdigest(), "0" * 64), PAGE, staging)
        self.write("swap-%s-%s-2" % ("0" * 64, "1" * 64), "an edit displaced just before the crash", staging)
        self.run_("render", code=3)
        self.assertEqual(list(staging.iterdir()), [])
        kept, = (self.state / "rescued").iterdir()
        self.assertEqual(kept.read_text(), "an edit displaced just before the crash")
        self.assertIn("rescued/" + kept.name, self.err)

    def test_page_that_cannot_be_created_is_refused_before_saving(self):
        self.standard()
        self.run_("migrate")
        self.write("World/file", "ordinary")
        locked = self.paios / "World/locked"
        locked.mkdir()
        locked.chmod(0o500)
        dump, tree = self.dump(), self.tree()
        for path in ("World/file/bad.md", "World/file/deeper/bad.md", "World/locked/bad.md", "World/locked/new/bad.md",
                     "World/%s.md" % ("x" * 300)):
            with self.subTest(path=path[:30]):
                self.run_(*self.correct, "--path", path, stdin="Now black tea.", code=1)
                self.assertEqual(self.dump(), dump)
                self.assertEqual(self.tree(), tree)

    def test_failure_after_saving_is_exit_3(self):
        with self.loaded() as memdb:
            memdb.targets = mock.Mock(side_effect=OSError(5, "Input/output error"))
            memdb.run("add", "--kind", "fact", "--label", "L", "--source", "s", stdin="x", code=3)
        self.assertIn("saved", self.err)
        self.assertEqual(self.sql("SELECT count(*) FROM memories"), [(1,)])

    def test_empty_store_file_left_by_a_crash(self):
        self.standard()
        self.write("memory.sqlite", "", self.state)
        self.run_("migrate", "--dry-run")
        self.assertEqual((self.state / "memory.sqlite").stat().st_size, 0)
        self.run_("migrate")

    def test_generation(self):
        self.add("x")
        generation = self.state / "generation"
        good = generation.read_text()
        generation.write_text("0")
        self.run_("verify", code=1)
        self.run_("render")
        self.assertEqual(generation.read_text(), good)

    def test_verify_finds_a_stray_current_file(self):
        self.add("x")
        self.write("current/77.md", "planted", self.state)
        self.run_("verify", code=1)
        self.assertIn("77.md", self.err)


class Dedup(Case):
    def pair(self, one, two, **second):
        """Import two pages as the only records; return how many stay live and how many are queued."""
        for path in (self.state, self.paios, self.workspace):
            shutil.rmtree(path, ignore_errors=True)
            path.mkdir(parents=True)
        self.state.rmdir()
        same = {"title": "T", "valid_from": "2027-01-01", "tags": "\n  - x"}
        self.write("Knowledge/Preferences/a.md", page(body=one, id="a", created="2027-01-01", **same))
        self.write("Knowledge/Preferences/b.md", page(body=two, **{"id": "b", "updated": "2027-01-02", **same, **second}))
        self.run_("migrate")
        self.run_("dedup")
        live, = self.sql("SELECT count(*) FROM memories WHERE status = 'live'")[0]
        queued, = self.sql("SELECT count(*) FROM queue WHERE kind = 'conflict'")[0]
        return live, queued

    def test_formatting_only_differences_merge(self):
        for one, two in (
                ("Drink tea in the morning.", "Drink tea in the morning."),
                ("Drink  tea in the morning. ", "Drink tea in the morning.\n"),
                ("* Drink tea\n* Eat rice", "- Drink tea\n- Eat rice"),
                ("Drink tea\n\n\n\nEat rice", "\nDrink tea\n \nEat rice\n\n"),
                ("- Drink\n  * tea  now ", "- Drink\n  - tea now"),
                ("Drink **tea** now, **朝**に", "Drink tea now, 朝に"),
                ("\u304c\u3059", "\u304b\u3099\u3059")):
            with self.subTest(one=one):
                self.assertEqual(self.pair(one, two), (1, 0))
                self.assertEqual(self.sql("SELECT status, superseded_by FROM memories WHERE id = 2"), [("superseded", 1)])
                self.assertIn("[[Knowledge/Preferences/a]]", (self.paios / "Knowledge/Preferences/b.md").read_text())

    def test_meaning_differences_do_not_merge(self):
        for one, two in (
                ("Do drink tea in the morning.", "Do not drink tea in the morning."),
                ("毎朝かならず緑茶を飲む。", "毎朝かならず緑茶を飲まない。"),
                ("Limit is 100 dollars a day.", "Limit is 1000 dollars a day."),
                ("Keep the room at 5 C all day.", "Keep the room at -5 C all day."),
                ("Keep the area at 10 m2 total.", "Keep the area at 10 m\u00b2 total."),
                ("Weight limit is 20 kg here.", "Weight limit is 20 lb here."),
                ("The visit is on 2027-01-02.", "The visit is on 2027-01-03."),
                ("- tax on every order", "+ tax on every order"),
                ("- 5 degrees at the window side", "+ 5 degrees at the window side"),
                ("Result is 2**3**4 for the test", "Result is 234 for the test"),
                ("The name is __init__ in the file", "The name is init in the file"),
                ("Change notable things quickly", "Change no table things quickly"),
                ("Say Yes to the offer at once", "Say yes to the offer at once"),
                ("- Weekdays\n- No calls\n- Weekends", "- Weekdays\n  - No calls\n- Weekends"),
                ("- Weekdays\n\t- No calls\n- Weekends", "- Weekdays\n  - No calls\n- Weekends"),
                ("-   Weekdays\n  - No calls at all", "- Weekdays\n  - No calls at all"),
                ("Weekdays only\n\nNo calls at all", "Weekdays only\nNo calls at all"),
                ("Type this\n\n    a  b\n\nand go", "Type this\n\n    a b\n\nand go"),
                ("Type `**a**` in the search field", "Type `a` in the search field"),
                ("Run this\n```\na  b\n```\nand go", "Run this\n```\na b\n```\nand go")):
            with self.subTest(one=one):
                self.assertEqual(self.pair(one, two), (2, 1))

    def test_unrelated_text_is_not_queued(self):
        self.assertEqual(self.pair("Drinks green tea in the morning.", "Bicycle needs a new front tyre.", title="U"),
                         (2, 0))

    def test_any_other_difference_is_queued(self):
        text = "Always confirm before sending."
        for change in ({"scope": "other"}, {"subject_id": "someone"}, {"valid_from": "2027-02-01"}, {"title": "U"},
                       {"valid_to": "2027-02-01"}, {"type": "decision"}, {"exception": "Sunday"}, {"tags": "\n  - y"},
                       {"confidence": 0.5}, {"status": "active"}):
            with self.subTest(change=change):
                self.assertEqual(self.pair(text, text, **change), (2, 1))

    def test_same_answer_about_two_people_is_queued(self):
        self.add("No", "Does Ann eat fish")
        self.add("No", "Does Bob eat fish")
        self.run_("dedup")
        self.assertIn("merged=0 superseded=0 queued=1", self.out)

    def test_undated_records_merge_only_within_one_source(self):
        text = "Replaced the front tyre."
        for source, effective in (("ticket 1", ""), ("ticket 2", ""), ("ticket 2", "")):
            self.run_("add", "--kind", "event", "--label", "Tyre", "--source", source, "--effective", effective, "--subject", "bike",
                      stdin=text + "\n" * len(self.sql("SELECT 1 FROM memories") if self.state.exists() else ()))
        self.run_("dedup")
        self.assertIn("merged=1 superseded=1 queued=1", self.out)
        self.assertEqual(self.sql("SELECT a, b FROM queue"), [(1, 2)])

    def test_a_date_that_is_not_one_is_no_period(self):
        for name in "ab":
            self.write("Knowledge/Entities/%s.md" % name, page(title="T", valid_from="unknown", id=None))
        self.run_("migrate")
        self.run_("dedup")
        self.assertIn("superseded=0 queued=1", self.out)

    def test_different_answers_to_one_question_are_queued(self):
        def ask(text, *args, kind="preference", label="Fish?"):
            return self.add(text, label, kind, "--effective", "2027-01-01", *args)
        ask("Yes", "--subject", "user")
        ask("No", "--subject", "user")
        ask("Maybe", "--subject", "guest")
        ask("Never", "--subject", "user", label="Meat?")
        ask("Sometimes", "--subject", "user", "--scope", "travel")
        ask("Blue lamp", kind="fact")
        ask("Red door", kind="fact")
        ask("Went north", "--subject", "bus", kind="correction")
        ask("Goes south", "--subject", "bus", kind="correction")
        index = (self.workspace / "MEMORY.md").read_text()
        self.run_("dedup")
        self.assertEqual(self.sql("SELECT a, b FROM queue"), [(1, 2)])
        said = "unsettled conflict with ID %d"
        for ident in (1, 2):
            other = said % (3 - ident)
            self.assertIn(other, self.run_("get", ident).split("\n\n")[0])
            self.assertIn(other, (self.state / ("current/%d.md" % ident)).read_text())
            self.assertIn(other, self.run_("search", "fish").splitlines()[ident - 1])
        self.assertNotIn("unsettled", self.run_("get", 3))
        self.assertEqual((self.workspace / "MEMORY.md").read_text(), index)
        self.run_("queue", "settle", 1, "--owner", "--reason", "r")
        self.assertIn(said % 2, self.run_("get", 1))
        self.run_("verify")
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r")
        self.assertNotIn("unsettled", self.run_("get", 1) + self.run_("search", "fish"))
        self.assertNotIn("unsettled", (self.state / "current/1.md").read_text())
        self.run_("verify")

    def test_winner_order(self):
        text = "Always confirm before sending."
        for name in "ab":
            self.write("Knowledge/Preferences/%s.md" % name, page("disputed", text, title="T", valid_from="2027-01-01"))
        self.run_("migrate")
        self.run_("queue", "settle", 2, "--confirm", "--reason", "checked")
        for confidence in (0.5, 0.8):
            self.add(text + "\n" * int(confidence * 10), "T", "fact", "--subject", "s", "--confidence", confidence)
        self.add(text, "T", "fact", "--subject", "s", "--confidence", 0.8)
        self.run_("dedup")
        self.assertIn("scanned=5 merged=2 superseded=3 queued=1 errors=0", self.out)
        self.assertEqual(self.sql("SELECT id, status, superseded_by FROM memories"),
                         [(1, "superseded", 2), (2, "live", None), (3, "superseded", 4), (4, "live", None),
                          (5, "superseded", 4)])
        # The merged-away held record no longer waits for a decision.
        self.assertEqual(self.sql("SELECT state FROM queue WHERE kind = 'held'"), [("settled",), ("settled",)])

    def test_second_run_changes_nothing(self):
        self.standard()
        self.write("Knowledge/Preferences/tea 2.md", PAGE.replace("No sugar", "Some sugar"))
        self.run_("migrate")
        self.run_("dedup")
        self.assertRegex(self.out, r"^2027-03-10 scanned=10 merged=1 superseded=1 queued=1 errors=0\n$")
        dump, tree = self.dump(), self.tree()
        self.run_("dedup", now="2027-03-11T12:00:00+09:00")
        self.assertIn("merged=0 superseded=0 queued=0 errors=0", self.out)
        self.assertEqual(self.dump(), dump)
        self.assertEqual(self.tree(), tree)
        self.run_("verify")

    def test_unknown_subjects_never_merge(self):
        for name in ("Ann", "Bob"):
            self.run_("add", "--kind", "fact", "--label", "Fish allergy?", "--source", "intake " + name, "--effective",
                      "2027-01-01", "--path", "World/%s.md" % name, stdin="No")
        self.run_("dedup")
        self.assertIn("merged=0 superseded=0 queued=1", self.out)
        self.assertNotIn("Superseded", (self.paios / "World/Bob.md").read_text())

    def test_blank_or_unclear_identities_never_merge(self):
        def both(add, front):
            for folder in (self.state, self.paios, self.workspace):
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True)
            self.state.rmdir()
            for name in ("Ann", "Bob"):
                text = "---\n%s---\nNo" % (front % name if "%s" in front else front) if front else "No"
                if add is None:
                    self.write("World/%s.md" % name, text.replace("---\n", "---\ntitle: Fish?\nvalid_from: 2027-01-01\n", 1))
                else:
                    self.run_("add", "--kind", "fact", "--label", "Fish?", "--source", "intake " + name, "--effective",
                              "2027-01-01", "--path", "World/%s.md" % name, *add, stdin=text)
            if add is None:
                self.run_("migrate")
            self.run_("dedup")
            self.assertIn("merged=0 superseded=0 queued=1", self.out)
            self.assertNotIn("Superseded", (self.paios / "World/Bob.md").read_text())
            self.run_("verify")
        for add, front in (
                (("--subject", "  "), ""), (("--subject", "\u3000"), ""), (("--subject", "-"), ""),
                ((), 'id: "  "\n'), ((), "id: |+\n  %s\n"), ((), "id: >2-\n  %s\n"), ((), "id:\n  %s\n"),
                ((), "id: |+ # note\n  %s\n"),
                (None, 'id: %s\nsubject_id: "  "\n'), (None, "id: %s\nsubject_id: |+\n\n"),
                (None, "subject_id: |+\n  %s\n")):
            with self.subTest(add=add, front=front):
                both(add, front)

    def test_identity_ignores_form_and_blanks(self):
        with self.loaded() as memdb:
            for value in ("user-A", "\u5c71\u7530", "a b"):
                self.assertEqual(memdb.identity(value), value)
                self.assertEqual(memdb.identity(wide(value)), value)
                for blank in BLANKS:
                    for text in (blank + value, value + blank, blank * 2 + value + blank, blank + wide(value) + " " + blank):
                        self.assertEqual(memdb.identity(text), value, hex(ord(blank)))
            for blank in BLANKS:
                for text in (blank, blank * 3, " " + blank, blank + "-" + blank, "_" + blank):
                    self.assertEqual(memdb.identity(text), "", hex(ord(blank)))
                self.assertEqual(memdb.identity("a%sb" % blank), "" if blank in BREAKS else "a b", hex(ord(blank)))
                self.assertEqual(memdb.identity("a%s %sb" % (blank, blank)), "" if blank in BREAKS else "a b")
            self.assertEqual(memdb.identity(None), "")

    def test_records_without_an_identity_never_merge(self):
        """One store, one pair per character: as a subject on `add`, and as a page ID on import."""
        blanks = [c for c in BLANKS if c not in "\n\r"]
        for n, blank in enumerate(blanks):
            for side in "ab":
                for part, value in (("only", blank * 2), ("inside", "x%sy" % blank)):
                    if part == "only" or blank in BREAKS:
                        self.write("World/%d %s %s.md" % (n, part, side), "---\ntitle: T%d %s\nvalid_from: 2027-01-01\nid: \"%s\"\n---\n"
                                   "Same %d %s\n" % (n, part, value, n, part))
        self.run_("migrate")
        for end in ("", "\n"):
            self.add("Text" + end, "L", "fact", "--effective", "2027-01-01", "--subject", "S")
        with self.loaded() as memdb:
            db = memdb.connect(write=True)
            with memdb.transaction(db):
                for n, blank in enumerate(blanks):  # the command line refuses most of these, an older store may not have
                    for side in "ab":
                        memdb.insert(db, "memories", created="c", updated="u", effective="2027-01-01", source=side,
                                     source_key="k%d%s" % (n, side), kind="k", subject=blank, scope="", label="K%d" % n,
                                     text="Row %d" % n, context="", status="live", reason="", origin_id=blank)
            db.close()
        self.run_("render")
        self.run_("dedup")
        self.assertIn(" merged=1 superseded=1 ", self.out)  # only the pair whose subject really is the same
        self.run_("dedup")
        self.assertIn(" merged=0 superseded=0 queued=0 ", self.out)
        self.run_("verify")

    def test_subject_comments_distinguish_pages(self):
        for name in ("Smith", "Jones"):
            self.write("World/%s.md" % name, '---\nsubject_id: bob # %s\ntitle: T\nvalid_from: 2027-01-01\n---\nSame\n' % name)
        self.run_("migrate")
        self.run_("dedup")
        self.assertIn("merged=0 superseded=0 queued=1", self.out)

    def test_quoted_marker_ids_merge(self):
        for n, name in enumerate(("!bob", " !bob ")):
            self.write("World/%d.md" % n, '---\nid: "%s"\ntitle: T\nvalid_from: 2027-01-01\n---\nSame\n' % name)
        self.run_("migrate")
        self.run_("dedup")
        self.assertIn("merged=1 superseded=1", self.out)

    def test_followup_subject_form(self):
        for n, subject in enumerate((" user-A ", "user-A", wide("user-A"))):
            self.write("World/%d.md" % n, '---\nsubject_id: "%s"\ntitle: T\nvalid_from: 2027-01-01\n---\nSame\n' % subject)
        self.run_("migrate")
        self.run_("dedup")
        self.assertIn("merged=1 superseded=2", self.out)

    def test_followup_quoted_marker_and_tab(self):
        ids = ("!bob", "a\tb")
        for n, ident in enumerate(ids):
            self.write("World/%d.md" % n, '---\nid: "%s"\n---\nSame\n' % ident)
        self.run_("migrate")
        for n, ident in enumerate(ids):
            with self.subTest(n=n):
                self.add("Newer", "T", "entity", "--supersedes", n + 1)
                self.assertIn('id: "%s"' % ident, (self.paios / ("World/%d.md" % n)).read_text())
        self.run_("verify")

    def test_quoted_ids_keep_their_bytes_and_compare_normalised(self):
        pages = {}
        for name, ident in (("a", " user-A "), ("b", "user-A"), ("c", "\uff55\uff53\uff45\uff52-A\u00a0"), ("d", " user-B ")):
            text = '---\nid: "%s"\ntitle: T\nvalid_from: 2027-01-01\n---\nSame\n' % ident
            pages[name] = (self.write("World/%s.md" % name, text), text)
        self.run_("migrate")
        for path, text in pages.values():
            self.assertEqual(path.read_text(), text)
        self.run_("verify")
        self.run_("dedup")
        self.assertIn("merged=1 superseded=2 queued=1", self.out)
        for name in "ad":
            self.assertEqual(pages[name][0].read_text(), pages[name][1])
        self.add("Newer", "T", "entity", "--supersedes", 4)
        self.assertIn('id: " user-B "', pages["d"][0].read_text())
        self.run_("verify")

    def test_get_names_the_state_at_the_end_of_the_chain(self):
        for name in "ab":
            self.write("World/%s.md" % name, page("disputed", title="T", valid_from="2027-01-01"))
        self.run_("migrate")
        self.run_("dedup")
        self.assertIn("superseded_by: 1 (held: 1)", self.run_("get", 2))
        self.run_("queue", "settle", 1, "--retire", "--reason", "r")
        self.assertIn("superseded_by: 1 (retired: 1)", self.run_("get", 2))

    def test_front_matter_that_differs_is_not_merged(self):
        for name, days in (("a", "allow:\n  - Mon\n\n  - Tue\ndeny:\n  - Fri"), ("b", "allow:\n  - Mon\ndeny:\n  - Fri\n\n  - Tue")):
            self.write("World/%s.md" % name, "---\ntitle: Calls\nsubject_id: u\nvalid_from: 2027-01-01\n%s\n---\nRules.\n" % days)
        self.run_("migrate")
        self.add("---\nid: ann\n---\nNo", "Opt-in", "fact", "--path", "World/Ann.md")
        self.add("---\nid: bob\n---\nNo", "Opt-in", "fact", "--path", "World/Bob.md")
        self.run_("dedup")
        self.assertIn("merged=0 superseded=0 queued=2", self.out)


class Queue(Case):
    def conflicts(self, count):
        """`count` independent similar pairs: records (1, 2), (3, 4), ..."""
        for n in range(count):
            for value in ("up", "down"):
                self.add("Item %s stays %s." % (chr(65 + n) * 12, value), "%s%d" % (value, n), "kind-%c" % (97 + n))
        self.run_("dedup")

    def item(self, number=1):
        return self.sql("SELECT state, decision, actor FROM queue WHERE id = ?", number)[0]

    def test_list(self):
        self.conflicts(7)
        out = self.run_("queue", "list").splitlines()
        self.assertEqual(len(out), 5)
        self.assertEqual(out[0], "item 1 (conflict): memory 1 \u2014 up0 / memory 2 \u2014 down0")
        self.assertNotIn("stays", self.out)
        self.assertIn("5 of 7", self.err)
        self.assertEqual(len(self.run_("queue", "list", "--limit", 2).splitlines()), 2)

    def test_keep_both_is_final(self):
        self.conflicts(1)
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "different days")
        self.assertEqual(self.item(), ("settled", "keep-both", "owner"))
        self.assertEqual(self.sql("SELECT status FROM memories"), [("live",), ("live",)])
        self.run_("dedup")
        self.assertIn("queued=0", self.out)
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "again", code=1)

    def test_supersede(self):
        self.conflicts(1)
        self.run_("queue", "settle", 1, "--supersede", 1, "--by", 2, "--reason", "newer", "--actor", "nightly")
        self.assertEqual(self.sql("SELECT status, superseded_by, reason FROM memories WHERE id = 1"),
                         [("superseded", 2, "newer")])
        self.assertFalse((self.state / "current/1.md").exists())

    def test_wrong_decisions(self):
        self.conflicts(1)
        self.add("else", "Else", "other")
        for decision in (["--supersede", 1, "--by", 3], ["--supersede", 1, "--by", 1], ["--confirm"], ["--retire"]):
            self.run_("queue", "settle", 1, *decision, "--reason", "r", code=1)
        for arguments in (["--keep-both"], ["--reason", "r"], ["--supersede", 1, "--reason", "r"],
                          ["--keep-both", "--owner", "--reason", "r"], ["--keep-both", "--by", 2, "--reason", "r"]):
            self.run_("queue", "settle", 1, *arguments, code=2)
        self.run_("queue", "settle", 1, "--keep-both", "--reason", " ", code=1)
        self.run_("queue", "settle", 9, "--keep-both", "--reason", "r", code=1)
        self.assertEqual(self.item()[0], "open")

    def test_memory_id_is_not_an_item(self):
        self.conflicts(1)
        self.write("Knowledge/Entities/h.md", page("disputed", title="Held"))
        self.run_("migrate")
        self.assertIn("item 2 (held): memory 3 \u2014 Held\n", self.run_("queue", "list"))
        dump = self.dump()
        self.run_("queue", "settle", 3, "--confirm", "--reason", "private words", "--actor", "nightly", code=1)
        self.assertEqual(self.err, "memdb: 3 is a memory ID, not a queue item. Open item for memory 3: item 2."
                                   " Run: memdb queue settle 2 --reason ... --confirm --actor nightly\n")
        self.run_("queue", "settle", 3, "--confirm", "--reason", "r", code=1)
        self.assertTrue(self.err.endswith("--reason ... --confirm\n"), self.err)
        self.run_("queue", "settle", 3, "--keep-both", "--reason", "r", code=1)
        self.assertTrue(self.err.endswith("--reason ... DECISION (--keep-both is for conflicts)\n"), self.err)
        self.assertEqual(self.dump(), dump)
        self.run_("queue", "settle", 2, "--owner", "--reason", "r")
        for how in (["--confirm", "--actor", "nightly"], ["--owner"]):
            self.run_("queue", "settle", 3, *how, "--reason", "r", code=1)
            self.assertIn("no open item 3", self.err)
        self.run_("queue", "settle", 3, "--confirm", "--reason", "r", "--actor", "Private note\nmore", code=1)
        self.assertTrue(self.err.endswith("--reason ... --confirm --actor ...\n"), self.err)
        self.assertNotIn("Private", self.err)
        self.run_("queue", "settle", 3, "--confirm", "--reason", "r", code=1)
        self.assertIn("item 2.", self.err)
        self.run_("queue", "settle", 2, "--confirm", "--reason", "r")
        self.run_("queue", "settle", 3, "--confirm", "--reason", "r", code=1)
        self.assertIn("no open item 3", self.err)

    def test_memory_id_equal_to_an_item_of_the_owner(self):
        self.add("Live text.")
        for name in "ab":
            self.write("Knowledge/Entities/%s.md" % name, page("disputed", "body " + name, title=name))
        self.run_("migrate")
        self.run_("queue", "settle", 2, "--owner", "--reason", "r")
        self.assertEqual(self.run_("queue", "list"), "item 1 (held): memory 2 \u2014 a\n")
        self.run_("queue", "settle", 2, "--confirm", "--reason", "r", "--actor", "nightly", code=1)
        self.assertEqual(self.err, "memdb: item 2 is waiting for the owner. 2 is also a memory ID. Open item for memory 2:"
                                   " item 1. Run: memdb queue settle 1 --reason ... --confirm --actor nightly\n")

    def test_memory_id_in_several_items(self):
        for value in ("up", "down", "left"):
            self.add("Item %s stays %s." % ("A" * 12, value), value)
        self.run_("dedup")
        self.assertEqual(self.sql("SELECT id, a, b FROM queue"), [(1, 1, 2), (2, 1, 3), (3, 2, 3)])
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r")
        self.run_("queue", "settle", 1, "--supersede", 1, "--by", 987654, "--reason", "r", code=1)
        self.assertIn("Open item for memory 1: item 2."
                      " Run: memdb queue settle 2 --reason ... --supersede LOSER --by WINNER\n", self.err)
        self.run_("queue", "settle", 1, "--confirm", "--reason", "r", "--actor", "nightly", code=1)
        self.assertIn("settle 2 --reason ... DECISION --actor nightly (--confirm is for held records)\n", self.err)
        self.sql("UPDATE queue SET state = 'open', decided = '' WHERE id = 1")
        self.sql("UPDATE queue SET id = 9 WHERE id = 1")
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r", code=1)
        self.assertIn("Open items for memory 1: item 2, item 9. Run: memdb queue settle ITEM --reason ... --keep-both\n",
                      self.err)

    def test_missing_reason_shows_an_example(self):
        self.run_("queue", "settle", 86, "--confirm", "--actor", "nightly", code=2)
        self.assertIn('Example: memdb queue settle ITEM --confirm --reason "one line why" --actor nightly', self.err)
        self.run_("add", "--kind", "fact", code=2)
        self.assertNotIn("Example", self.err)

    def test_held_records(self):
        for name in "ab":
            self.write("Knowledge/Entities/%s.md" % name, page("disputed", "body " + name, id="entity-" + name, title=name))
        self.run_("migrate")
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r", code=1)
        self.run_("queue", "settle", 1, "--confirm", "--reason", "checked")
        self.run_("queue", "settle", 2, "--retire", "--reason", "wrong")
        self.assertEqual(self.sql("SELECT status, superseded_by FROM memories"), [("live", None), ("superseded", None)])
        self.assertTrue((self.state / "current/1.md").exists())
        retired = (self.paios / "Knowledge/Entities/b.md").read_text()
        self.assertIn("id: entity-b", retired)
        self.assertIn("status: superseded", retired)
        self.assertNotIn("body b", retired)
        self.run_("verify")

    def test_leaving_the_live_set_closes_every_other_item(self):
        text = "Always confirm before sending."
        for how in (["--retire"], ["--supersede", 1, "--by", 3]):
            for path in (self.state, self.paios, self.workspace):
                shutil.rmtree(path, ignore_errors=True)
                path.mkdir(parents=True)
            self.write("Knowledge/Entities/a.md", page("disputed", text, title="A"))
            for name in "bc":
                self.write("Knowledge/Entities/%s.md" % name, page(body=text, title=name))
            self.run_("migrate")
            self.run_("dedup")
            self.assertEqual(self.sql("SELECT a, b FROM queue"), [(1, None), (1, 2), (1, 3), (2, 3)])
            self.run_("queue", "settle", 3, "--owner", "--reason", "r")
            self.run_("queue", "settle", 1, *how, "--reason", "why", "--actor", "nightly")
            self.assertEqual([state for state, in self.sql("SELECT state FROM queue ORDER BY id")],
                             ["settled", "settled", "settled", "open"])
            record = self.sql("SELECT status, superseded_by, reason FROM memories WHERE id = 1")
            for item in (2, 3):
                self.run_("queue", "settle", item, "--supersede", 1, "--by", item, "--reason", "r", code=1)
            self.assertEqual(self.sql("SELECT status, superseded_by, reason FROM memories WHERE id = 1"), record)
            self.assertNotIn("unsettled conflict with ID 1", self.run_("get", 2))
            self.run_("verify")

    def test_superseded_record_is_not_decided_again(self):
        # Items reopened behind memdb's back, as an older version could leave them.
        self.conflicts(1)
        self.write("Knowledge/Entities/h.md", page("disputed"))
        self.run_("migrate")
        self.run_("queue", "settle", 1, "--supersede", 1, "--by", 2, "--reason", "first")
        self.run_("queue", "settle", 2, "--retire", "--reason", "first")
        self.sql("UPDATE queue SET state = 'open', decided = ''")
        dump = self.dump()
        for item, *how in ((1, "--supersede", 1, "--by", 2), (1, "--keep-both"), (1, "--owner"),
                           (2, "--confirm"), (2, "--retire"), (2, "--owner")):
            self.run_("queue", "settle", item, *how, "--reason", "second", code=1)
        self.assertEqual(self.dump(), dump)

    def test_owner_items_reach_the_review_page(self):
        self.conflicts(2)
        self.run_("queue", "settle", 1, "--owner", "--reason", "cannot tell", "--actor", "nightly")
        self.assertEqual(self.item(), ("owner", "owner", "nightly"))
        review = (self.paios / "Runtime/Memory Review.md").read_text()
        self.assertIn("up0", review)
        self.assertNotIn("up1", review)
        self.assertNotIn("stays", review)
        self.assertIn("Waiting for the nightly review: 1", review)
        self.assertEqual(len(self.run_("queue", "list").splitlines()), 1)
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r", "--actor", "nightly", code=1)
        self.run_("queue", "settle", 1, "--keep-both", "--reason", "r")
        self.assertNotIn("up0", (self.paios / "Runtime/Memory Review.md").read_text())

    def test_nightly_cap_across_the_jst_day_boundary(self):
        self.conflicts(12)
        late = "2027-03-10T23:59:59+09:00"
        # The same instant written in UTC: the limit follows the JST day.
        early_utc = "2027-03-09T15:00:00+00:00"
        settle = lambda n, now, code=0, how="--keep-both", actor="nightly": self.run_(
            "queue", "settle", n, how, "--reason", "r", "--actor", actor, now=now, code=code)
        settle(1, early_utc)
        settle(2, late, how="--owner")
        for n in (3, 4, 5):
            settle(n, late)
        settle(6, late, code=1)
        self.assertEqual(self.item(6)[0], "open")
        # The owner is not limited, and finishing a handed-over item gives nothing back.
        settle(2, late, actor="owner")
        settle(6, late, code=1)
        with self.assertRaises(sqlite3.DatabaseError):
            self.db().execute("UPDATE queue SET state = 'settled', actor = 'nightly', decision = 'keep-both',"
                              " decided = ? WHERE id = 6", (late,))
        for n in range(6, 11):
            settle(n, "2027-03-11T00:00:00+09:00")
        settle(11, "2027-03-10T15:30:00+00:00", code=1)


class Schedule(Case):
    def setUp(self):
        super().setUp()
        self.jobs.parent.mkdir(parents=True)
        self.set_jobs([("PAIOS Daily Maintenance", {})])
        self.add("x")

    def set_jobs(self, jobs):
        self.jobs.unlink() if self.jobs.exists() else None
        db = sqlite3.connect(str(self.jobs))
        db.execute("CREATE TABLE cron_jobs (name TEXT, job_json TEXT, state_json TEXT)")
        db.executemany("INSERT INTO cron_jobs VALUES (?, '{}', ?)",
                       [(name, state if isinstance(state, str) else json.dumps(state)) for name, state in jobs])
        db.commit()
        db.close()

    def outcome(self, now):
        (self.state / "last-dedup").unlink() if (self.state / "last-dedup").exists() else None
        self.run_("dedup", "--scheduled", now=now)
        self.assertEqual(self.out.count("\n"), 1)
        return "ran" if "scanned=" in self.out else re.search(r"skipped|deferred", self.out).group()

    def test_brief_window(self):
        for clock, expected in (("05:54:59", "ran"), ("05:55:00", "skipped"), ("06:00:00", "skipped"),
                                ("06:45:00", "skipped"), ("06:45:59", "skipped"), ("06:46:00", "ran")):
            with self.subTest(clock=clock):
                self.assertEqual(self.outcome("2027-03-10T%s+09:00" % clock), expected)
        self.assertEqual(self.outcome("2027-03-09T21:10:00+00:00"), "skipped")

    def test_first_of_the_month(self):
        for now, expected in (("2027-04-01T00:00:00+09:00", "deferred"), ("2027-04-01T04:59:59+09:00", "deferred"),
                              ("2027-04-01T05:00:00+09:00", "ran"), ("2027-04-02T04:30:00+09:00", "ran"),
                              ("2027-03-31T19:30:00+00:00", "deferred"), ("2027-03-31T23:59:59+09:00", "ran")):
            with self.subTest(now=now):
                self.assertEqual(self.outcome(now), expected)

    def test_once_a_day(self):
        self.run_("dedup", "--scheduled", now="2027-03-10T04:30:00+09:00")
        tree = self.tree()
        self.run_("dedup", "--scheduled", now="2027-03-10T05:10:00+09:00")
        self.assertIn("skipped", self.out)
        self.assertEqual(self.tree(), tree)
        self.run_("dedup", "--scheduled", now="2027-03-11T04:30:00+09:00")
        self.assertIn("scanned=", self.out)

    def test_failed_run_is_retried(self):
        index = self.workspace / "MEMORY.md"
        index.unlink()
        index.write_text("my edit")
        self.run_("dedup", "--scheduled", now="2027-03-10T04:30:00+09:00", code=3)
        index.unlink()
        self.run_("dedup", "--scheduled", now="2027-03-10T05:10:00+09:00")
        self.assertIn("scanned=", self.out)

    def test_already_done_but_stale_views_are_rendered(self):
        self.run_("dedup", "--scheduled", now="2027-03-10T04:30:00+09:00")
        (self.state / "generation").write_text("0")
        (self.state / "current/1.md").unlink()
        self.run_("dedup", "--scheduled", now="2027-03-10T05:10:00+09:00")
        self.assertTrue((self.state / "current/1.md").exists())

    def test_recovery_waits_for_maintenance_and_the_lock(self):
        self.run_("dedup", "--scheduled", now="2027-03-10T04:30:00+09:00")
        (self.state / "generation").write_text("0")
        view = self.state / "current/1.md"
        view.unlink()
        self.set_jobs([("PAIOS Daily Maintenance", {"runningAtMs": 1804622940000})])
        self.run_("dedup", "--scheduled", now="2027-03-10T05:10:00+09:00")
        self.assertIn("deferred", self.out)
        self.set_jobs([("PAIOS Daily Maintenance", {})])
        with open(self.state / "lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.run_("dedup", "--scheduled", now="2027-03-10T05:10:00+09:00")
        self.assertIn("deferred", self.out)
        self.assertFalse(view.exists())

    def at(self, memdb, clock):
        memdb.now = lambda: memdb.datetime.fromisoformat("2027-03-10T%s+09:00" % clock)

    def test_clock_reaching_the_brief(self):
        """The clock passes 05:55 during the n-th look at the job state, for every n."""
        self.add("x", "A label", "fact", "--confidence", 0.5)
        base = self.home / "base"
        folders = {"state": self.state, "paios": self.paios, "workspace": self.workspace}
        for name, folder in folders.items():
            shutil.copytree(folder, base / name)
        files = lambda: {path: digest for path, (_, digest) in self.tree().items()
                         if not path.startswith("base") and "memory.sqlite" not in path}
        for recovery in (False, True):  # True: the 05:10 run that only repairs views
            seen = set()
            for late_from in range(1, 30):
                for name, folder in folders.items():
                    shutil.rmtree(folder)
                    shutil.copytree(base / name, folder)
                (self.state / "current/2.md").unlink()
                (self.state / "generation").write_text("0")
                if recovery:
                    (self.state / "last-dedup").write_text("2027-03-10")
                dump, tree = self.dump(), files()
                with self.loaded() as memdb:
                    self.at(memdb, "05:54:59")
                    calls, read = [], memdb.maintenance_state

                    def slow():
                        calls.append(1)
                        why = read()
                        if len(calls) == late_from:
                            self.at(memdb, "06:01:00")
                        return why
                    memdb.maintenance_state = slow
                    memdb.run("dedup", "--scheduled")
                if "morning brief" not in self.out:
                    break
                self.assertEqual(self.out.count("\n"), 1)
                self.assertNotIn("memdb: ", self.err)
                self.assertEqual((self.state / "last-dedup").exists(), recovery)
                if "views wait" not in self.out:
                    self.assertEqual((self.dump(), files()), (dump, tree))
                    seen.add("rolled back")
                elif files() == tree:
                    self.assertIn("deferred", self.out)
                    seen.add("before the first file")
                else:
                    seen.add("between files")
                self.run_("dedup")
                self.run_("verify")
            self.assertEqual(seen, {"rolled back", "before the first file", "between files"})

    def test_clock_reaching_the_brief_while_writing(self):
        """The Mac sleeps during the n-th write to staging. That file must not be published."""
        for nth, target in ((1, "current/2.md"), (2, "generation"), (3, "last-dedup")):
            with self.subTest(target=target):
                for folder in (self.state, self.paios, self.workspace):
                    shutil.rmtree(folder, ignore_errors=True)
                self.paios.mkdir(parents=True)
                self.workspace.mkdir(parents=True)
                self.add("one", "A", "fact")
                self.add("two", "B", "fact")
                (self.state / "current/2.md").unlink()
                (self.state / "generation").write_text("0")
                with self.loaded() as memdb:
                    self.at(memdb, "05:54:59")
                    calls, write = [], memdb.stage

                    def slow(*args):
                        calls.append(1)
                        part = write(*args)
                        if len(calls) == nth:
                            self.at(memdb, "06:01:00")
                        return part
                    memdb.stage = slow
                    memdb.run("dedup", "--scheduled")
                self.assertIn("deferred", self.out)
                self.assertEqual((self.state / "current/2.md").exists(), nth > 1)
                self.assertEqual((self.state / "generation").read_text() != "0", nth > 2)
                self.assertFalse((self.state / "last-dedup").exists())
                self.run_("dedup")
                self.run_("verify")
                self.assertEqual(list((self.state / "staging").iterdir()), [])

    def test_clock_reaching_the_brief_at_the_last_step(self):
        """The Mac sleeps after everything but the publishing move itself. Nothing may be published or removed."""
        for removal in (False, True):
            with self.subTest(removal=removal):
                for folder in (self.state, self.paios, self.workspace):
                    shutil.rmtree(folder, ignore_errors=True)
                self.paios.mkdir(parents=True)
                self.workspace.mkdir(parents=True)
                self.add("one", "A", "fact")
                self.add("two", "B", "fact")
                view = self.state / "current/2.md"
                if removal:
                    kept = view.read_bytes()
                    self.run_("add", "--kind", "fact", "--label", "B", "--source", "s", "--supersedes", 2, stdin="three")
                    view.write_bytes(kept)
                    self.sql("INSERT INTO views (path, record, published) VALUES ('state:current/2.md', 2, ?)",
                             hashlib.sha256(kept).hexdigest())
                else:
                    view.unlink()
                (self.state / "generation").write_text("0")
                with self.loaded() as memdb:
                    self.at(memdb, "05:54:59")
                    rename, open_folder = os.rename, memdb.folder_of

                    def late_rename(*args, **kw):
                        rename(*args, **kw)
                        self.at(memdb, "06:01:00")

                    @contextlib.contextmanager
                    def late_folder(key, create=False):
                        with open_folder(key, create) as found:
                            if removal and key == "state:current/2.md" and sys._getframe(2).f_code.co_name == "exchange":
                                self.at(memdb, "06:01:00")
                            yield found
                    memdb.folder_of = late_folder
                    with mock.patch.object(memdb.os, "rename", late_rename):
                        memdb.run("dedup", "--scheduled")
                self.assertIn("deferred", self.out)
                self.assertEqual(view.exists(), removal)
                self.assertFalse((self.state / "last-dedup").exists())
                self.run_("dedup")
                self.assertEqual(view.exists(), not removal)
                self.run_("verify")
                self.assertEqual(list((self.state / "staging").iterdir()), [])

    def test_scheduled_log_names_nothing(self):
        early = "2027-03-10T04:30:00+09:00"
        self.add("words", "Quiet label", "fact", "--path", "World/Quiet Person.md")
        view = self.paios / "World/Quiet Person.md"
        view.unlink()
        view.write_text("my edit")
        self.run_("dedup", "--scheduled", now=early, code=3)
        self.assertRegex(self.out, r"^2027-03-10 scanned=2 merged=0 superseded=0 queued=0 errors=1\n$")
        self.assertIn("1 view(s)", self.err)
        self.assertNotRegex(self.err, "Quiet|World")
        self.assertIn("Quiet Person", (self.paios / "Runtime/Memory Review.md").read_text())
        self.run_("dedup", code=3)
        self.assertIn("Quiet Person", self.err)

    def test_scheduled_errors_name_nothing(self):
        with self.loaded() as memdb:
            self.at(memdb, "04:30:00")
            errors = (memdb.Fail("World/Quiet Person.md: x"), sqlite3.OperationalError("near Quiet"),
                      OSError(2, "Quiet", "/Quiet"), ValueError("Quiet"))
            for place in ("connect", "dedup", "targets", "write_mark"):
                for error in errors:
                    with self.subTest(place=place, error=error), mock.patch.object(memdb, place, side_effect=error):
                        memdb.saved = False
                        memdb.run("dedup", "--scheduled", code=1 if place in ("connect", "dedup") else 3)
                        self.assertNotIn("Quiet", self.out + self.err)
                        self.assertTrue(self.err)

    def test_running_maintenance_defers(self):
        now = 1804620600000  # 2027-03-10T04:30:00+09:00
        for name, state, expected in (
                ("PAIOS Weekly Maintenance", {"runningAtMs": now - 60000}, "deferred"),
                ("PAIOS Weekly Maintenance", {"queuedAtMs": now - 60000}, "deferred"),
                ("PAIOS Weekly Maintenance", {"runningAtMs": now - 7200000}, "deferred"),
                ("PAIOS Weekly Maintenance", {"runningAtMs": now - 7200001}, "ran"),
                ("PAIOS Weekly Maintenance", {"runningAtMs": now + 60000}, "deferred"),
                ("PAIOS Weekly Maintenance", {"runningAtMs": now + 60001}, "deferred"),
                *(("PAIOS Weekly Maintenance", {"queuedAtMs": mark}, "deferred")
                  for mark in (True, False, 0, -1, None, [], float("nan"), float("inf"))),
                ("PAIOS Weekly Maintenance", {"lastRunAtMs": now - 60000}, "ran"),
                ("Some other job", {"runningAtMs": now - 60000}, "ran")):
            with self.subTest(name=name, state=state):
                self.set_jobs([("PAIOS Daily Maintenance", {}), (name, state)])
                self.assertEqual(self.outcome("2027-03-10T04:30:00+09:00"), expected)

    def test_unreadable_job_state_defers(self):
        early = "2027-03-10T04:30:00+09:00"
        for jobs in ([("PAIOS Daily Maintenance", "not json")], [("PAIOS Daily Maintenance", "[]")],
                     [("PAIOS Daily Maintenance", {"runningAtMs": "soon"})], [("Renamed", {})], []):
            with self.subTest(jobs=jobs):
                self.set_jobs(jobs)
                self.assertEqual(self.outcome(early), "deferred")
        self.jobs.write_bytes(b"not a database at all" * 100)
        self.assertEqual(self.outcome(early), "deferred")
        self.jobs.unlink()
        self.assertEqual(self.outcome(early), "deferred")
        self.assertFalse(self.jobs.exists())

    def test_job_state_is_not_modified(self):
        before = self.jobs.read_bytes(), sorted(self.jobs.parent.iterdir())
        self.assertEqual(self.outcome("2027-03-10T04:30:00+09:00"), "ran")
        self.assertEqual((self.jobs.read_bytes(), sorted(self.jobs.parent.iterdir())), before)


class Install(Case):
    def install(self, *args, code=0, **env):
        # Stand-ins, so no real agent is touched. A file "loaded" holds how many more times `print` finds the agent
        # after bootout; "stuck" means for ever.
        tools = self.home / "tools"
        tools.mkdir(exist_ok=True)
        for name, script in (("sleep", ""), ("launchctl", """
echo "$@" >>"$HOME/launchctl.log"
state="$HOME/loaded"
case "$1" in
  bootstrap) echo 0 >"$state" ;;
  bootout) [ "$(cat "$state")" != stuck ] || exit 5; echo "out $(cat "$state")" >"$state" ;;
  print)
    [ ! -e "$HOME/broken" ] || { echo "Input/output error" >&2; exit 5; }
    [ -e "$state" ] || { echo "Could not find service" >&2; exit 113; }
    read -r word left <"$state"
    [ "$word" = out ] || exit 0
    [ "$left" -gt 0 ] || { rm "$state"; echo "Could not find service" >&2; exit 113; }
    echo "out $((left - 1))" >"$state" ;;
esac""")):
            fake = tools / name
            fake.write_text("#!/bin/bash\n" + script + "\n")
            fake.chmod(0o755)
        done = subprocess.run([str(BIN / "memdb-install"), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env={"HOME": str(self.home), "PATH": "%s:/usr/bin:/bin" % tools,
                                   "DOTFILES_DIR": str(BIN.parent), **env})
        self.err = done.stderr.decode()
        self.assertEqual(done.returncode, code, self.err)
        return done.stdout

    def test_print(self):
        import plistlib
        out = self.install("--print", DOTFILES_DIR="/x/a & b")
        self.assertEqual({p.name for p in self.home.iterdir()}, {"My vault", ".openclaw", "tools"})
        subprocess.run(["/usr/bin/plutil", "-lint", "-"], input=out, check=True, stdout=subprocess.DEVNULL)
        plist = plistlib.loads(out)
        self.assertEqual(plist["Label"], "com.izyuumi.memdb-dedup")
        self.assertEqual(plist["ProgramArguments"],
                         ["/usr/bin/python3", "-I", "-B", "/x/a & b/bin/memdb", "dedup", "--scheduled"])
        self.assertEqual(plist["StartCalendarInterval"], [{"Hour": 4, "Minute": 30}, {"Hour": 5, "Minute": 10}])
        self.assertNotIn("RunAtLoad", plist)
        for key in ("StandardOutPath", "StandardErrorPath"):
            self.assertEqual(plist[key], str(self.state / "dedup.log"))

    def test_install_and_uninstall(self):
        plist = self.home / "Library/LaunchAgents/com.izyuumi.memdb-dedup.plist"
        self.install(code=1)
        self.assertFalse(plist.exists())
        self.write("openclaw.sqlite", "", self.jobs.parent)
        self.install()
        self.assertTrue(plist.exists())
        self.assertEqual(mode(self.state), 0o700)
        self.assertIn("bootstrap gui/", (self.home / "launchctl.log").read_text())
        self.install()
        self.install("--uninstall")
        self.assertFalse(plist.exists())
        self.install("--uninstall")
        self.install("--bogus", code=2)

    def test_agent_that_stays_loaded(self):
        plist = self.home / "Library/LaunchAgents/com.izyuumi.memdb-dedup.plist"
        self.write("openclaw.sqlite", "", self.jobs.parent)
        self.install()
        # Unloading takes a moment.
        self.write("loaded", "3", self.home)
        self.assertIn(b"agent unloaded", self.install("--uninstall"))
        self.assertFalse(plist.exists())
        self.install()
        plist.write_text("the loaded one")
        for name, text in (("loaded", "stuck"), ("broken", "")):
            self.write(name, text, self.home)
            for args in (["--uninstall"], []):
                with self.subTest(name=name, args=args):
                    before = (self.home / "launchctl.log").read_text().count("bootstrap")
                    self.assertNotIn(b"unloaded", self.install(*args, code=1))
                    self.assertIn("plist is kept", self.err)
                    self.assertEqual(plist.read_text(), "the loaded one")
                    self.assertEqual((self.home / "launchctl.log").read_text().count("bootstrap"), before)


if __name__ == "__main__":
    unittest.main()
