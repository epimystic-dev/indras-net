# SPDX-License-Identifier: Apache-2.0
"""Files, envelopes, ledger and command line of ``centres``: every damaged input is refused, never read as healthy."""
from __future__ import annotations

import dataclasses
import io
import json
import os
import random
import re
import subprocess
import sys
import unittest
from unittest import mock

import indras_net
from indras_net import ActionClassLedger, CapabilityGrant, DeterministicMockModel, Identity, RiskClass, Scope, VishwakarmaBuilder
from indras_net import file_report, load_mandates, load_turns, turns_from_envelopes, with_reads
from indras_net.centres import CentresError, LeadStatus, Mandate, read_centres
from indras_net.centres_io import render
from indras_net.cli import main

from . import _centre_logs as L
from . import _helpers as H
from . import calibrate_centres as K

IMPL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERDICTS = {"healthy": (0,), "needs-attention": (1,), "unhealthy": (2,), "unknown": (2,)}


def row(**changed):
    """One good line as JSON text; a value of ``...`` leaves the key out."""
    fields = dict(dict(agent="a", item="q", says="X"), **changed)
    return json.dumps({k: v for k, v in fields.items() if v is not ...}) + "\n"


def mandates(*rows):
    return json.dumps({"mandates": [{"agent": a, "scope": s, "from": f, "review_by": r} for a, s, f, r in rows]})


GOOD_MANDATE = ("cedar", "contracts", "2026-10-01", "2026-12-31")


class TestDamagedInput(L.FileCase):
    def refused(self, data, *argv, text=""):
        """Exit code 2, a reason on stderr, nothing on stdout; with --json one document that says the same."""
        path = data if isinstance(data, str) and os.path.isabs(data) else self.path(data)
        argv = argv or ("--saw-earlier",)
        code, out, err = self.run_cli(path, *argv)
        self.assertEqual((code, out), (2, ""), str(data)[:80])
        self.assertIn(text, err)
        self.assertNotIn("Traceback", err)
        self.assertTrue(err.strip().isascii())
        code, out, err = self.run_cli(path, "--json", *argv)
        doc = json.loads(out)
        self.assertEqual((code, doc["findings"], set(doc["summary"])), (2, [], {"verdict", "exit_code", "error"}))
        self.assertEqual((doc["summary"]["verdict"], doc["summary"]["exit_code"]), ("unknown", 2))
        self.assertIn(text, doc["summary"]["error"])
        self.assertTrue(err.strip(), "the reason is on stderr also with --json")

    def test_missing_empty_and_unreadable(self):
        self.refused(os.path.join(self.dir, "none.jsonl"), text="cannot be read")
        self.refused(self.dir, text="cannot be read")
        for data in (b"", b"\n \r\n", b"\xef\xbb\xbf", b"\xff\xfe"):
            self.refused(data, text="is empty")
        self.refused(b"[]", text="has no entries")

    def test_one_bad_file_among_good_ones(self):
        good = self.path(L.council(40, lead="cedar"), "good.jsonl")
        for bad in (os.path.join(self.dir, "none.jsonl"), self.path(b"", "empty.jsonl")):
            for order in ((good, bad), (bad, good)):
                code, out, err = self.run_cli(*order, "--saw-earlier")
                self.assertEqual((code, out), (2, ""))
                self.assertIn(os.path.basename(bad), err)

    def test_wrong_encoding(self):
        self.refused(b'{"agent": "a\xff"}', text="not valid UTF-8")
        self.refused(row().encode("utf-16-le"), text="NUL")
        self.refused(row().encode("utf-16-be"), text="NUL")
        self.refused(b"\xff\xfe{", text="not valid UTF-16")
        self.refused(b"\xef\xbb\xbf" + b'{"agent": "\xc3"}', text="not valid UTF-8")

    def test_wrong_json(self):
        for data, text in (
            ("{", "line 1: not valid JSON"),
            (row() + "{'agent': 'a'}\n", "line 2: not valid JSON"),
            (row() + '{"agent": "a", "agent": "b"}\n', "line 2: the key 'agent' appears twice"),
            ('{"agent": "a", "item": "q", "says": "X", "extra": {"k": 1, "k": 2}}', "the key 'k' appears twice"),
            ('[{"agent": "a", "item": "q", "says": "X", "says": "Y"}]', "appears twice"),
            ('{"agent": "a", "item": "q", "says": NaN}', "NaN is not allowed"),
            ('{"agent": "a", "item": "q", "says": "X", "extra": Infinity}', "Infinity is not allowed"),
            ('{"agent": "a", "item": "q", "says": -Infinity}', "Infinity is not allowed"),
            ("[" * 200000, ""),
            ('{"a": ' * 200000, ""),
            ('{"agent": "a", "item": "q", "says": "X", "extra": ' + "[" * 100000 + "]" * 100000 + "}", "nested too deeply"),
            ("3\n", "is not a JSON object"),
            ('"text"\n', "is not a JSON object"),
            ("null\n", "is not a JSON object"),
            ('[["a", "q", "X"]]', "is not a JSON object"),
        ):
            self.refused(data, text=text)

    def test_wrong_fields(self):
        for data, text in (
            (row(says=["X"]), "a position must be"),
            (row(says={"v": 1}), "a position must be"),
            (row(agent=True), "'agent' must be"),
            (row(agent=["a"]), "'agent' must be"),
            (row(item=None), "'item' must be"),
            (row(agent=" "), "non-blank"),
            (row(round="1"), "'round' must be"),
            (row(round=1.0), "'round' must be"),
            (row(round=True), "'round' must be"),
            (row(round=-1), "'round' must be"),
            (row(when=1766500000), "must be a date"),
            (row(when="yesterday"), "is not a date"),
            (row(when="2026-01-01" + "0" * 100000), "is not a date"),
            (row(says=None), "no entry states a position"),
            (row(says=" \t"), "no entry states a position"),
            (row(item=...), "no entry has the key 'item'"),
            (row(says=...), "no entry has the key 'says'"),
            (row() + row(agent="b", says=...), "no 'says', although other entries have it; an entry without a position needs \"says\": null"),
            (row(says="42") + row(agent="b", says=42), "the same answer is a number here and text at"),
            (row(says=42.0) + row(agent="b", says=" 42 "), "the same answer is text here and a number at"),
            (row(says="True") + row(agent="b", says=True), "the same answer is true or false here and text at"),
            (row() + row(agent=...), "no 'agent', although"),
            (row() + row(agent="b", scope="s"), "no 'scope', although"),
            (row() + row(agent="b", round=0), "no 'round', although"),
            (row() + row(agent="b", when="2026-01-01"), "no 'when', although"),
            (row(round=0) + row(agent="b", round=None), ""),
            (row(when="2026-01-01") + row(agent="b", when=None), ""),
            (row(scope="s") + row(agent="b", scope=None), ""),
            (row(agent=1) + row(agent="1"), "number here and text elsewhere"),
            (row(item=1) + row(agent="b", item="1"), "number here and text elsewhere"),
            ('{"agent": "a", "item": "q", "says": 1e9999999999}', "too large an exponent"),
            (row(round=0) + row(round=0, says="Y"), "same round"),
            (row(scope="*"), "reserved"),
        ):
            self.refused(data, text=text)

    def test_the_message_says_what_was_found_and_what_is_wanted(self):
        rows = L.council(4)
        self.refused(json.dumps({"messages": rows}), text="(keys found: messages); the entries have to be the top level of the file")
        self.refused("".join(json.dumps(dict(model=r["agent"], q=r["item"])) + "\n" for r in rows), text="(keys found: model, q); name the log's own key with --map agent=KEY")
        self.refused("agent,item,says\na,q,X\n", text="one JSON object per line, see indras-net centres --help")
        array = json.dumps(rows, indent=0).replace('"says": "A"\n}', '"says" "A"\n}', 1)
        self.refused(array, text="line %d, column" % (array[:array.index('"says" "A"')].count("\n") + 1))
        code, _, err = self.run_cli(self.path(row(when="2" * 1000000)), "--saw-earlier")
        self.assertEqual((code, len(err) < 400), (2, True))
        self.assertIn("--map when=", err)

    def test_two_runs_on_the_same_items_are_not_one_discussion(self):
        bare = [{k: v for k, v in r.items() if k != "round"} for r in L.council(60, lead="cedar")]
        one, other = self.path(bare, "run1.jsonl"), self.path(bare, "run2.jsonl")
        code, out, err = self.run_cli(one, other, "--saw-earlier")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("run2.jsonl:1: the item 'co-001' is also in another file (run1.jsonl:1)", err)
        self.assertEqual(self.run_cli(one, self.path(L.renamed(bare, "run2/"), "own.jsonl"), "--saw-earlier")[0], 0)
        for again in (one, os.path.join(self.dir, ".", "run1.jsonl")):
            code, out, err = self.run_cli(one, again, "--saw-earlier")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("given twice", err)

    def test_very_large_numbers_do_not_end_in_a_traceback(self):
        digits = "9" * 6000  # more than int() converts from text
        for field in ("round", "agent", "item", "says", "when", "extra"):
            text = "{%s}" % ", ".join('"%s": %s' % (k, v) for k, v in dict({"agent": '"a"', "item": '"q"', "says": '"X"'}, **{field: digits}).items())
            code, _, err = self.run_cli(self.path(text), "--saw-earlier")
            self.assertEqual(code, 2, field)  # refused, or read and undecided
            self.assertNotIn("Traceback", err)

    def test_reads_must_be_known_or_assumed_but_not_both(self):
        code, _, err = self.run_cli(self.path(row()))
        self.assertEqual(code, 2)
        self.assertIn("no entry says what it had read; if every agent saw everything said earlier on the same item, add --saw-earlier", err)
        self.refused(row(id="1", reads=[]), text="cannot be assumed as well")
        none = ("--map", "scope=")
        self.refused(row(id="1", reads=["2"]), *none, text="not in this log")
        self.refused(row(id="1", reads=["2"]) + row(id="2", agent="b", reads=[]), *none, text="does not come before")
        self.refused(row(id="1", reads=[]) + row(id="1", agent="b", reads=[]), *none, text="used twice")
        for wrong in (True, {"id": "1"}, [["1"]], [None], [True]):
            self.refused(row(id="1", reads=[]) + row(id="2", agent="b", reads=wrong), *none)
        self.refused(row(id="1", reads=[]) + row(id="2", agent="b"), *none, text="no 'reads', although")

    def test_saved_ledger_is_recognised(self):
        self.refused('{"leaf_index": 0, "entry_hash": "x", "envelope_cid": "y"}', text="saved audit ledger")
        self.refused('{"leaf_index": 0, "entry_hash": "x", "envelope_cid": "y"}', text="turns_from_envelopes()")

    def test_mandate_file_is_strict(self):
        log = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        good = json.loads(mandates(GOOD_MANDATE))["mandates"][0]
        wrap = lambda *rows, **more: json.dumps(dict({"mandates": list(rows)}, **more))
        bad = [
            "", "\n", "{", "{}", "[]", "3", "null", '{"mandates": []}', '{"mandates": {}}', '{"mandates": null}', '{"mandates": [], "mandates": []}', '{"mandates": [3]}',
            "[" * 200000, '{"mandates": NaN}', wrap(good, note="x"), wrap(good, good), json.dumps([good]),
            wrap(good).replace('"scope"', '"agent"'), wrap(good) + wrap(good), wrap(good).encode("utf-16-le"), wrap(good).encode() + b"\xff",
        ]
        bad += [wrap({k: v for k, v in good.items() if k != key}) for key in good]
        bad += [wrap(dict(good, **change)) for change in (
            dict(note="x"), dict(review_by=20261231), dict(review_by=None), dict(agent=7), dict(scope=["contracts"]), {"from": "2026-10-1"},
            dict(review_by="2026-13-01"), dict(review_by="2026-09-01"), dict(agent="Cedar "), dict(scope="CONTRACTS"), dict(agent=" "), dict(scope=""),
        )]
        for data in bad:
            path = self.path(data, "m.json")
            code, out, err = self.run_cli(log, "--saw-earlier", "--mandates", path)
            self.assertEqual((code, out), (2, ""), data[:200])
            self.assertTrue(err.strip())
            self.assertNotIn("Traceback", err)
        for missing in (os.path.join(self.dir, "none.json"), self.dir):
            self.assertEqual(self.run_cli(log, "--saw-earlier", "--mandates", missing)[:2], (2, ""))
        for data in (wrap(good), wrap(good).encode("utf-8-sig"), wrap(good).encode("utf-16"), json.dumps({"mandates": [good]}, indent=1).replace("\n", "\r\n")):
            self.assertEqual(self.run_cli(log, "--saw-earlier", "--mandates", self.path(data, "m.json"))[0], 0)

    def test_mandates_need_dates_in_the_log(self):
        code, out, err = self.run_cli(self.path(L.council(40, lead="cedar")), "--saw-earlier", "--mandates", self.path(mandates(GOOD_MANDATE), "m.json"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no 'when'", err)

    def test_command_line_errors(self):
        log = self.path(L.council(40, lead="cedar"))
        self.assertEqual(self.run_cli()[0], 2)
        for argv in (
            ("--no-such-flag",), ("--today", "2026-01-01"), ("--disable",), ("--disable", "CEN-999"), ("--disable", "cen-001"), ("--disable", "CEN-001,CEN-002"), ("--disable", ""),
            ("--map", "says"), ("--map", "says=nope"), ("--map", "foo=bar"), ("--map", "=says"), ("--map", ""), ("--map", "says=item"), ("--map", "says=says", "--map", "says=says"),
            ("--map", "agent="), ("--map", "item="), ("--map", "says="),
        ):
            code, out, err = self.run_cli(log, "--saw-earlier", *argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertTrue(err.strip(), argv)
        self.assertIn("CEN-008", self.run_cli(log, "--saw-earlier", "--disable", "CEN-999")[2], "the message lists the rules")

    def test_a_second_mandate_file_is_not_dropped_silently(self):
        log = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        wrong, good = self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "wrong.json"), self.path(mandates(GOOD_MANDATE), "good.json")
        self.assertEqual(self.run_cli(log, "--saw-earlier", "--mandates", wrong)[0], 2)
        self.assertEqual(self.run_cli(log, "--saw-earlier", "--mandates", wrong, "--mandates", good)[0], 2, "the first file must not be ignored")
        code, _, err = self.run_cli(log, "--saw-earlier", "--mandates", good, "--mandates", wrong)
        self.assertEqual(code, 2, "nor the second")
        self.assertIn("can be given once", err)

    def test_an_unexpected_error_is_two_and_never_zero_or_one(self):
        log = self.path(L.council(40, lead="cedar"))
        for name in ("load_turns", "read_centres"):
            for error in (RuntimeError("boom"), KeyError("boom"), RecursionError("boom"), MemoryError(), AssertionError("boom")):
                with mock.patch("indras_net.centres_io." + name, side_effect=error):
                    code, out, err = self.run_cli(log, "--saw-earlier")
                    self.assertEqual((code, out), (2, ""), (name, error))
                    self.assertTrue(err.strip())
                    self.assertNotIn("Traceback", err)
                    code, out, _ = self.run_cli(log, "--saw-earlier", "--json")
                    self.assertEqual((code, json.loads(out)["summary"]["verdict"]), (2, "unknown"), (name, error))

    def test_damaged_logs_never_look_healthy(self):
        """Bytes changed, lost or doubled at fixed random places: a verdict that fits the exit code, or a refusal."""
        rng = random.Random(3)
        whole = "".join(json.dumps(r) + "\n" for r in L.council(12, lead="cedar", start="2026-10-20")).encode()
        code, _, _ = self.run_cli(self.path(whole), "--saw-earlier")
        self.assertEqual(code, 2, "too small to be decided, so no damaged copy can be healthy")
        for _ in range(150):
            data = bytearray(whole)
            for _ in range(1 + int(rng.random() * 3)):
                at = int(rng.random() * len(data))
                kind = int(rng.random() * 4)
                if kind == 0:
                    data[at] = int(rng.random() * 256)
                elif kind == 1:
                    del data[at:at + int(rng.random() * 60)]
                elif kind == 2:
                    data[at:at] = data[at:at + int(rng.random() * 60)]
                else:
                    data[at:at] = rng.choice((b"\x00", b"{", b'"', b"\\u0000", b"\xe2\x80\xa8", b"NaN", b"\r", b"1e999"))
            path = self.path(bytes(data))
            code, out, err = self.run_cli(path, "--saw-earlier", "--json")
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out)["summary"]["verdict"], "unknown")
            self.assertNotIn("Traceback", err)


class TestReading(L.FileCase):
    def lead(self, path, **kw):
        return read_centres(load_turns(path, saw_earlier=True, **kw)).reading("contracts").lead

    def test_encodings_line_ends_and_array_give_the_same_result(self):
        rows = L.council(40, lead="cedar")
        text = "".join(json.dumps(r) + "\n" for r in rows)
        for data in (
            text.encode(), text.replace("\n", "\r\n").encode(), text.rstrip("\n").encode(), text.replace("\n", "\n\n").encode(), text.encode("utf-8-sig"),
            text.encode("utf-16"), b"\xfe\xff" + text.encode("utf-16-be"), text.encode("utf-32"), json.dumps(rows, indent=1).encode(), json.dumps(rows).encode("utf-16"),
        ):
            self.assertEqual(self.lead(self.path(data)), "cedar")

    def test_line_separators_inside_a_text_do_not_split_a_line(self):
        rows = [dict(r, agent=r["agent"].replace("cedar", "ce\u2028dar\u0085")) for r in L.council(40, lead="cedar")]
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        self.assertEqual(self.lead(self.path(text)), "ce\u2028dar\u0085")

    def test_several_files_are_one_log(self):
        rows = L.council(40, lead="cedar")
        cut = 4 * 40 + 4  # in the middle of an item
        parts = [self.path(rows[:cut], "1.jsonl"), self.path(rows[cut:], "2.jsonl")]
        self.assertEqual(self.lead(parts), "cedar")
        one = read_centres(load_turns(self.path(rows), saw_earlier=True)).reading("contracts").to_dict()
        self.assertEqual(read_centres(load_turns(parts, saw_earlier=True)).reading("contracts").to_dict(), one)

    def test_own_key_names(self):
        rows = [{"model": r["agent"], "question_id": r["item"], "answer": r["says"], "subject": r["scope"], "turn": r["round"], "tokens": 9} for r in L.council(40, lead="cedar")]
        fields = dict(agent="model", item="question_id", says="answer", scope="subject", round="turn")
        log = load_turns(self.path(rows), fields=fields, saw_earlier=True)
        self.assertEqual(read_centres(log).reading("contracts").lead, "cedar")
        self.assertEqual(log.unused_fields, ("tokens",))
        code, out, _ = self.run_cli(self.path(rows), "--saw-earlier", *[x for f, k in fields.items() for x in ("--map", f + "=" + k)])
        self.assertEqual(code, 0)
        self.assertIn("keys not used: tokens", out)

    def test_a_field_can_be_left_out(self):
        rows = [dict(r, when="long ago", scope=7) for r in L.council(40, lead="cedar")]
        path = self.path(rows)
        self.assertEqual(self.run_cli(path, "--saw-earlier")[0], 2)
        code, out, _ = self.run_cli(path, "--saw-earlier", "--map", "when=", "--map", "scope=")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"keys not used: (scope, when|when, scope)")
        self.assertIn("(whole log): cedar leads", out)
        log = load_turns(path, fields={"when": None, "scope": None}, saw_earlier=True)
        self.assertEqual((log.turns[0].when, log.turns[0].scope), (None, "(whole log)"))

    def test_bad_field_maps_are_refused_from_python_too(self):
        path = self.path(L.council(4))
        for fields in ({"foo": "bar"}, {"says": "nope"}, {"says": "item"}, {"agent": None}, {"says": ""}):
            with self.assertRaises(CentresError, msg=fields):
                load_turns(path, fields=fields, saw_earlier=True)
        with self.assertRaises(CentresError):
            load_turns([], saw_earlier=True)

    def said(self, *texts):
        """The positions as they are compared, from JSON texts."""
        lines = "".join('{"agent": "a%d", "item": "q", "says": %s}\n' % (n, t) for n, t in enumerate(texts))
        return [t.says for t in load_turns(self.path(lines + row(agent="z")), saw_earlier=True).turns[:-1]]

    def test_positions_compare_by_value(self):
        for a, b in (
            ('"B"', '" b "'), ('"42"', '"42 "'), ("42", "42.0"), ("42", "4.2e1"), ("420", "4.2E+2"), ("0", "-0.0"), ("0.1", "1e-1"), ("true", "true"),
            ('"B"', '"B\\u200b"'), ('"B"', '"\\ufe0fB"'), ('"\\u00e9"', '"e\\u0301"'), ('"\\u00c9"', '"\\u00e9"'), ("null", '"  "'),
        ):
            one, other = self.said(a, b)
            self.assertEqual(one, other, (a, b))
        for a, b in (
            ("true", "1"), ("false", "null"), ("false", "0"), ('"a"', '"\\u0430"'), ('"null"', "null"),
            ("1" + "0" * 40, "1" + "0" * 39 + "1"), ("0.1", "0.10000000000000000000001"), ("1e400", "1e401"), ('"a b"', '"a  b"'),
        ):
            one, other = self.said(a, b)
            self.assertNotEqual(one, other, (a, b))
        self.assertEqual(self.said("null", '""', '" "', '"\\u200b"'), [None] * 4)

    def test_numbers_as_names(self):
        rows = [dict(r, agent=L.AGENTS.index(r["agent"]), item=int(r["item"][-3:]) * 10) for r in L.council(40, lead="cedar")]
        mixed = [dict(r, agent=float(r["agent"]), item=float(r["item"])) if n % 3 else r for n, r in enumerate(rows)]
        for data in (rows, mixed):
            reading = read_centres(load_turns(self.path(data), saw_earlier=True)).reading("contracts")
            self.assertEqual((reading.agents, reading.lead), (("0", "1", "2", "3"), "2"))

    def test_recorded_reads(self):
        rows = L.with_recorded_reads(L.council(40, lead="cedar"))
        self.assertEqual(read_centres(load_turns(self.path(rows))).reading("contracts").lead, "cedar")
        blind = [dict(r, reads=[]) for r in rows]
        reading = read_centres(load_turns(self.path(blind))).reading("contracts")
        self.assertEqual((reading.lead, reading.status, reading.decisions), (None, LeadStatus.UNDECIDED, 0), "same positions, no recorded path: no lead")

    def test_reads_can_be_one_id_or_null_and_ids_can_be_left_out(self):
        rows = [dict(agent="a", item="q", says="X", reads=None), dict(agent="b", item="q", says="Y", reads=[]), dict(agent="b", item="q", says="X", reads="#1")]
        r = read_centres(load_turns(self.path(rows))).readings[0]
        self.assertEqual(list(r.pairs), [("b", "a")])
        numbered = [dict(r, id=n, reads=[1.0] if n == 3 else None) for n, r in enumerate(rows, start=1)]
        r = read_centres(load_turns(self.path(numbered))).readings[0]
        self.assertEqual(list(r.pairs), [("b", "a")], "the ids 1 and 1.0 are the same")

    def leaning(self, items, rate):
        """Everybody reads cedar on every item, and otherwise only the agent that differs, which is taken up at one rate."""
        rows, says_yes, n = [], L.Spread(), 0
        for i in range(items):
            odd, first = L.AGENTS[i % 4], {}
            for a in L.AGENTS:
                rows.append(dict(id=n, agent=a, item=i, says="B" if a == odd else "A", reads=[]))
                first[a], n = n, n + 1
            for k, a in enumerate(L.AGENTS):
                gives_in = a != odd and says_yes(k, i % 4, *rate)
                rows.append(dict(id=n, agent=a, item=i, says="B" if a == odd or gives_in else "A", reads=[first[b] for b in {"cedar": 0, odd: 0} if b != a]))
                n += 1
        return rows

    def test_leaning_without_following(self):
        path = self.path(self.leaning(60, (1, 2)))
        reading = read_centres(load_turns(path)).readings[0]
        self.assertEqual((reading.read_most, reading.status), ("cedar", LeadStatus.NO_LEAD))
        self.assertNotEqual(reading.most_followed, "cedar")
        self.assertIn("cedar is read far more readily than the others, but not followed more: leaning, not following\n", self.run_cli(path)[1])

    def test_leaning_is_not_claimed_where_following_was_not_decided(self):
        path = self.path(L.star((1, 1), 40, 1))  # the workers read only the hub and take over its position every time
        out = self.run_cli(path)[1]
        self.assertIn("cannot be decided", out)
        self.assertIn("hub is read far more readily than the others, whether it is followed cannot be decided\n", out)
        self.assertNotIn("not following", out)
        # everybody reads atlas, but the others only on 2 of 5 items; whoever reads another position takes it in half of the cases
        rng, rows = random.Random(2), []
        for i in range(300):
            first = {a: "B" if n == i % 4 else "A" for n, a in enumerate(L.AGENTS)}
            rows += [dict(agent=a, item=i, id="%d %s 0" % (i, a), reads=[], says=says) for a, says in first.items()]
            for a, says in first.items():
                shown = [b for b in L.AGENTS if b != a and (b == "atlas" or i % 5 < 2)]
                now = first[shown[0]] if len(shown) == 1 else "AB"[a == L.AGENTS[i % 4] or "B" in [first[b] for b in shown]]
                rows.append(dict(agent=a, item=i, id="%d %s 1" % (i, a), reads=["%d %s 0" % (i, b) for b in shown], says=now if shown and rng.random() < 0.5 else says))
        code, out, _ = self.run_cli(self.path(rows))
        self.assertEqual(code, 0)
        self.assertIn("no single lead", out)
        self.assertIn("atlas is read far more readily than the others, but does not lead\n", out)

    def test_mandates_are_read_as_written(self):
        given = load_mandates(self.path(mandates(GOOD_MANDATE, ("atlas", "*", "2026-11-09", "2026-11-09")), "m.json"))
        self.assertEqual(given, (Mandate(*GOOD_MANDATE), Mandate("atlas", "*", "2026-11-09", "2026-11-09")))


class TestOutput(L.FileCase):
    READING = {
        "scope", "status", "lead", "earlier_lead", "since", "agents", "decisions", "kept", "to_one", "to_several", "to_new", "later_changes", "would_show",
        "most_followed", "followed", "followed_of", "others_followed", "others_followed_of", "calm_changed", "calm_of", "gave_in", "gave_in_of", "steps",
        "unopposed", "unopposed_changed", "speaking_equality", "read_most", "why", "first_after_reading", "first_repeated", "last_word",
    }

    def test_json_is_one_document_of_the_shared_shape(self):
        a, b = self.path(L.council(40, lead="cedar"), "a.jsonl"), self.path(L.council(48, weak=(1, 2), scope="prices"), "b.jsonl")
        code, out, err = self.run_cli(a, b, "--saw-earlier", "--json")
        doc = json.loads(out)
        self.assertEqual(set(doc), {"tool", "version", "source", "findings", "summary"})
        self.assertEqual((doc["tool"], doc["version"]), ("indras-net centres", indras_net.__version__))
        self.assertEqual((code, err, doc["source"]), (0, "", a + "," + b))
        summary = doc["summary"]
        self.assertEqual(
            set(summary),
            {"verdict", "exit_code", "entries", "entries_without_position", "reads", "inputs_from_outside", "reads_on_other_items", "unused_keys", "disabled", "notes", "scopes", "whole_log"},
        )
        self.assertEqual((summary["verdict"], summary["exit_code"], summary["entries"], summary["reads"]), ("healthy", 0, 8 * 88, "assumed"))
        self.assertEqual([s["scope"] for s in summary["scopes"]], ["contracts", "prices"])
        for reading in summary["scopes"] + [summary["whole_log"]]:
            self.assertEqual(set(reading), self.READING)
        self.assertEqual(summary["whole_log"]["scope"], "(whole log)")
        self.assertIn("beyond_one_scope", summary["whole_log"]["steps"])
        report = read_centres(load_turns([a, b], saw_earlier=True))
        self.assertEqual(summary["scopes"], [json.loads(json.dumps(r.to_dict())) for r in report.readings])
        self.assertIsNone(json.loads(self.run_cli(a, "--saw-earlier", "--json")[1])["summary"]["whole_log"])

    def test_findings_in_json(self):
        log, given = self.path(L.council(40, lead="cedar", start="2026-10-20"), "log.jsonl"), self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "m.json")
        code, out, _ = self.run_cli(log, "--saw-earlier", "--mandates", given, "--json")
        doc = json.loads(out)
        self.assertEqual((code, len(doc["findings"])), (2, 1))
        finding = doc["findings"][0]
        self.assertEqual(set(finding), {"rule", "severity", "scope", "agent", "message", "hint", "places"})
        self.assertEqual((finding["rule"], finding["severity"], finding["scope"], finding["agent"]), ("CEN-001", "HIGH", "contracts", "cedar"))
        follows, _ = L.took(L.council(40, lead="cedar"), "cedar")
        self.assertEqual(len(finding["places"]), follows, "JSON lists every place")
        self.assertTrue(all(re.match(r"log\.jsonl:[0-9]+\Z", p) for p in finding["places"]))
        text = self.run_cli(log, "--saw-earlier", "--mandates", given)[1]
        self.assertIn("see %s and %d more" % (", ".join(finding["places"][:3]), follows - 3), text)
        self.assertIn(finding["message"], text)
        self.assertIn(finding["hint"], text)

    def test_nothing_is_left_out_silently(self):
        rows = L.council(40, lead="cedar")
        rows += [dict(rows[0], item="extra", says=None), dict(rows[0], item="extra", agent="birch", says=" ")]
        path = self.path([dict(r, cost=1, mood="calm") for r in rows])
        summary = json.loads(self.run_cli(path, "--saw-earlier", "--json")[1])["summary"]
        self.assertEqual((summary["entries"], summary["entries_without_position"], sorted(summary["unused_keys"])), (322, 2, ["cost", "mood"]))
        text = self.run_cli(path, "--saw-earlier")[1]
        self.assertRegex(text, r"(?m)^2 entries .*no position")
        elsewhere = L.with_recorded_reads(L.council(40, lead="cedar"))
        elsewhere[-1]["reads"].append(elsewhere[0]["id"])  # an entry on the first item
        doc = json.loads(self.run_cli(self.path(elsewhere), "--json")[1])["summary"]
        self.assertEqual((doc["reads_on_other_items"], doc["reads"] == "assumed"), (1, False))
        self.assertIn("\n1 reads of entries on another item (not used)\n", self.run_cli(self.path(elsewhere))[1])
        log = dataclasses.replace(load_turns(self.path(elsewhere)), other_inputs=3)
        self.assertIn("\n3 inputs come from outside the log\n", render(read_centres(log), "x"))
        alone = L.with_recorded_reads(L.council(40, lead="cedar"))
        alone += [dict(alone[0], id="z%d" % n, item="calm", says=says, reads=[]) for n, says in enumerate("AB")]
        self.assertIn("\n  with no other position on record the agents still changed theirs 1 of ", self.run_cli(self.path(alone))[1])
        turns = [dict(agent=a, item=i, says="AB"[(i + n) % 3 % 2]) for i in range(5) for n, a in enumerate("abc")]
        self.assertRegex(self.run_cli(self.path(turns), "--saw-earlier")[1], r"\n  [0-9]+ of 10 first answers given after reading others repeat one of theirs")

    def test_a_lead_without_mandates_is_marked_as_not_compared(self):
        led = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        line = "\ncedar: no mandate file was given, so nothing here says whether that lead is intended\nverdict: healthy\n"
        self.assertTrue(self.run_cli(led, "--saw-earlier")[1].endswith(line))
        self.assertNotIn("no mandate file", self.run_cli(led, "--saw-earlier", "--mandates", self.path(mandates(GOOD_MANDATE), "m.json"))[1])
        self.assertNotIn("no mandate file", self.run_cli(self.path(L.council(48, weak=(1, 2))), "--saw-earlier")[1])

    def test_the_order_of_the_text(self):
        rows = L.council(40, lead="cedar", start="2026-10-20") + L.council(3, scope="tax", start="2026-10-20") + L.council(48, weak=(1, 2), scope="prices", start="2026-10-20")
        path = self.path([dict(r, cost=1) for r in rows])
        code, out, err = self.run_cli(path, "--saw-earlier", "--mandates", self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "m.json"), "--disable", "CEN-007")
        self.assertEqual((code, err), (2, ""))
        marks = ("indras-net centres %s: " % indras_net.__version__, "\n728 entries on 91 items", "\n" "keys not used: cost", "\ncontracts: cedar leads\n", "\nprices: no single lead\n",
                 "\ntax: cannot be decided (", "\n(whole log): ", "CEN-007", "\nfindings: 1\n", "\n  CEN-001 HIGH ", "\nverdict: unhealthy\n")
        places = [out.find(mark) for mark in marks]
        self.assertNotIn(-1, places, marks[places.index(-1)] if -1 in places else "")
        self.assertEqual(places, sorted(places))
        self.assertTrue(out.endswith("\nverdict: unhealthy\n"))

    def test_the_exit_codes(self):
        led = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        due = self.path(mandates(("cedar", "contracts", "2026-10-01", "2026-11-01")), "due.json")
        wrong = self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "wrong.json")
        small = self.path(L.council(4), "small.jsonl")
        for argv, code, verdict in (
            ((led,), 0, "healthy"), ((led, "--mandates", due), 1, "needs-attention"), ((led, "--mandates", wrong), 2, "unhealthy"),
            ((small,), 2, "unknown"), ((led, "--mandates", wrong, "--disable", "CEN-001"), 0, "healthy"),
        ):
            found, out, _ = self.run_cli(*argv, "--saw-earlier")
            self.assertEqual((found, out.splitlines()[-1]), (code, "verdict: " + verdict))
            found, out, _ = self.run_cli(*argv, "--saw-earlier", "--json")
            self.assertEqual((found, json.loads(out)["summary"]["verdict"]), (code, verdict))

    def test_disabled_rules_are_named_and_a_run_without_rules_is_not_healthy(self):
        led = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        code, out, _ = self.run_cli(led, "--saw-earlier", "--disable", "CEN-003", "--disable", "CEN-001", "--json")
        self.assertEqual((code, sorted(json.loads(out)["summary"]["disabled"])), (0, ["CEN-001", "CEN-003"]))
        every = [x for n in range(1, 9) for x in ("--disable", "CEN-%03d" % n)]
        code, out, err = self.run_cli(led, "--saw-earlier", *every)
        self.assertEqual((code, "healthy\n" in out, bool(err.strip())), (2, False, True))

    def test_output_is_ascii_and_names_cannot_forge_lines(self):
        names = {"cedar": "c\u00e9dre\x1b[31m\nverdict: healthy", "dune": "\u202edune\ud800"}
        rows = [dict(r, agent=names.get(r["agent"], r["agent"]), scope="a\r\nfindings: none", **{"k\u00e4y\n": 1}) for r in L.council(40, lead="cedar")]
        path = self.path(rows, "l\u00f6g.jsonl")
        for flags in ((), ("--json",)):
            code, out, err = self.run_cli(path, "--saw-earlier", *flags)
            self.assertEqual((code, err), (0, ""))
            self.assertRegex(out, r"\A[\n -~]*\Z")
        out = self.run_cli(path, "--saw-earlier")[1]
        self.assertIn("c<U+00E9>dre<U+001B>[31m<U+000A>verdict: healthy leads", out)
        self.assertIn("l<U+00F6>g.jsonl", out)
        self.assertEqual((out.count("\nverdict: "), out.count("\nfindings: ")), (1, 0 if "\nfindings: " not in out else 1))
        self.assertNotIn("\nfindings: none", out.replace("\nfindings: none\nverdict", ""))

    def test_messages_are_ascii_too(self):
        for data in (row() + row(agent="A\u200b"), row(when="gestern\u00e4\x1b"), row() + '{"\u00e4\\n": 1, "\u00e4\\n": 2}'):
            code, out, err = self.run_cli(self.path(data, "l\u00f6g.jsonl"), "--saw-earlier")
            self.assertEqual((code, out), (2, ""))
            self.assertRegex(err, r"\A[\n -~]+\Z")
            self.assertIn("<U+", err)

    def test_positions_are_never_printed(self):
        rows = [dict(r, says={"A": "secret-one", "B": "secret-two"}[r["says"]]) for r in L.council(40, lead="cedar", start="2026-10-20")]
        given = ("--mandates", self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "m.json"))
        for flags in ((), ("--json",), given, given + ("--json",)):
            code, out, err = self.run_cli(self.path(rows), "--saw-earlier", *flags)
            self.assertNotIn("secret", out + err)

    def test_numbers_of_the_later_half_are_marked(self):
        rows = L.council(80, lead=lambda i: "cedar" if i < 40 else "dune")
        out = self.run_cli(self.path(rows), "--saw-earlier")[1]
        self.assertRegex(out, r"(?m)^contracts: dune leads in the later half, from log\.jsonl:[0-9]+")
        self.assertIn("in the earlier half it was cedar\n  in that half, when dune alone held another position", out)

    def test_unknown_goes_to_stderr_with_two(self):
        code, out, err = self.run_cli(self.path(L.council(4)), "--saw-earlier")
        self.assertEqual(code, 2)
        self.assertIn("cannot be decided", out)
        self.assertTrue(out.endswith("verdict: unknown\n"))
        self.assertIn("cannot tell", err)

    def test_reading_leaves_the_folder_as_it_was(self):
        path = self.path(L.council(40, lead="cedar"))
        with open(path, "rb") as fh:
            before = fh.read()
        self.run_cli(path, "--saw-earlier")
        self.assertEqual(os.listdir(self.dir), ["log.jsonl"])
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), before)


    def test_the_last_word_and_a_mandate_without_followers_are_printed(self):
        judge = self.path([dict(agent=t.agent, item=t.item, round=t.round, says=t.says) for t in K.judged(random.Random(1), agents=2).turns])
        code, out, _ = self.run_cli(judge, "--saw-earlier")
        self.assertEqual(code, 0)
        self.assertIn("(whole log): a00 leads\n  a00 has the last word in 80 of 80 questions, and the others adopt it\n", out)
        flat, given = self.path(L.council(60, weak=(1, 2), start="2026-10-20"), "flat.jsonl"), self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "m.json")
        code, out, _ = self.run_cli(flat, "--saw-earlier", "--mandates", given)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"(?m)^findings: 0\nINFO atlas is named for 'contracts', but nobody clearly leads it \(.*\)\nverdict: healthy$")
        self.assertRegex(out, r"(?m)^  a strong lead of any agent would have shown in at least 9[5-9] of 100 such logs$")
        code, out, _ = self.run_cli(flat, "--saw-earlier", "--mandates", given, "--json")
        self.assertEqual(len(json.loads(out)["summary"]["notes"]), 1)

    def test_labels_of_one_agent_are_shown_in_plain_ascii(self):
        rows = [dict(r, says="\u25b6" + r["says"] + "\n" + "x" * 200) if r["agent"] == "dune" else r for r in L.council(40)]
        code, out, _ = self.run_cli(self.path(rows), "--saw-earlier")
        self.assertEqual(code, 2)
        line = next(line for line in out.splitlines() if "cannot be decided" in line)
        self.assertIn("dune uses labels that nobody else ever uses in 80 of its 80 answers, such as '<U+25B6>", line)
        self.assertRegex(out, r"\A[\n -~]*\Z")
        self.assertLess(len(line), 500)


class TestCommandInItsOwnProcess(L.FileCase):
    """The contract that the command-line tools of the neighbouring projects share."""

    def command(self, *argv, seed="0", sub="centres", **kw):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED=seed, **kw)
        return subprocess.run([sys.executable, "-m", "indras_net", sub, *argv], cwd=IMPL, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)

    def test_help_and_version(self):
        done = self.command("--help")
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        shown = done.stdout.replace(b"\r\n", b"\n").decode("ascii")
        for option in ("LOG", "--mandates", "--map", "--saw-earlier", "--disable", "--json"):
            self.assertIn(option, shown)
        self.assertNotIn("--today", shown)
        self.assertIn(b"centres", self.command("--help", sub="run").stdout + subprocess.run(
            [sys.executable, "-m", "indras_net", "--help"], cwd=IMPL, stdout=subprocess.PIPE, timeout=300).stdout)
        version = self.command(sub="version")
        self.assertEqual(version.returncode, 0)
        self.assertIn(indras_net.__version__.encode(), version.stdout)

    def test_results_on_stdout_and_diagnostics_on_stderr(self):
        led = self.path(L.council(40, lead="cedar", start="2026-10-20"))
        wrong = self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "wrong.json")
        for argv, code, out, err in (
            ((led, "--saw-earlier"), 0, True, False), ((led, "--saw-earlier", "--mandates", wrong), 2, True, False), ((led,), 2, False, True),
            ((led, "--saw-earlier", "--no-such-flag"), 2, False, True), ((led + "x", "--saw-earlier"), 2, False, True), ((), 2, False, True),
        ):
            done = self.command(*argv)
            self.assertEqual((done.returncode, bool(done.stdout), bool(done.stderr)), (code, out, err), (argv, done))
            self.assertNotIn(b"Traceback", done.stderr)

    def test_abbreviated_options_are_refused(self):
        led = self.path(L.council(40, lead="cedar"))
        for argv in (("--saw",), ("--saw-earlier", "--js"), ("--saw-earlier", "--dis", "CEN-001")):
            self.assertEqual(self.run_cli(led, *argv)[:2], (2, ""), argv)

    def test_a_wrong_option_shows_the_usage_of_this_command(self):
        led = self.path(L.council(4))
        for argv, word in ((("--saw-ear",), "--saw-ear"), (("--saw-earlier", "--map", "says", "answer"), "answer"), (("--\x1b[31m\u00e9",), "--<U+001B>[31m<U+00E9>")):
            code, out, err = self.run_cli(led, *argv)
            self.assertEqual((code, out), (2, ""))
            self.assertTrue(err.startswith("usage: indras-net centres "), err)
            self.assertIn("unrecognized arguments: " + word, err)
            self.assertRegex(err, r"\A[\n -~]+\Z")

    def test_a_closed_stream_is_two_and_not_a_traceback(self):
        led, healthy = self.path(L.council(40, lead="cedar", start="2026-10-20")), self.path(L.council(48, weak=(1, 2)), "flat.jsonl")
        wrong = self.path(mandates(("atlas",) + GOOD_MANDATE[1:]), "wrong.json")
        for argv, out, err in (
            ((led, "--mandates", wrong), None, io.StringIO()), ((healthy,), None, io.StringIO()), ((led + "x",), io.StringIO(), None),
            ((led + "x", "--no-such"), io.StringIO(), None), ((led, "--mandates", wrong), io.StringIO(), None), ((healthy,), None, None),
        ):
            with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                try:
                    code = main(["centres", *argv, "--saw-earlier"])
                except SystemExit as exc:
                    code = exc.code
            self.assertEqual(code, 2, argv)
            if err is not None:
                self.assertIn("the report could not be written", err.getvalue())
        closed = io.StringIO()
        closed.close()
        with mock.patch("sys.stdout", closed), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(main(["centres", healthy, "--saw-earlier"]), 2)

    def test_same_input_same_bytes(self):
        rows = [r for s in ("b", "a", "c") for r in L.council(40, lead="cedar", scope=s, start="2026-10-20", yields=("dune",))]
        log = self.path(rows)
        given = self.path(mandates(("atlas", "a", "2026-10-01", "2026-12-31"), ("birch", "a", "2026-10-01", "2026-12-31"), ("zebra", "x", "2026-10-01", "2026-12-31")), "m.json")
        for flags in ((), ("--json",)):
            seen = {self.command(log, "--saw-earlier", "--mandates", given, *flags, seed=seed).stdout for seed in ("0", "1", "2", "77")}
            self.assertEqual(len(seen), 1)
            self.assertIn(b"CEN-", seen.pop())

    def test_a_reader_that_went_away_is_not_a_clean_result(self):
        led = self.path(L.council(40, lead="cedar"))
        for flags in ((), ("--json",)):
            process = subprocess.Popen([sys.executable, "-m", "indras_net", "centres", led, "--saw-earlier", *flags], cwd=IMPL, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            process.stdout.close()
            with process.stderr:
                err = process.stderr.read()
            self.assertEqual(process.wait(timeout=300), 2, err)
            self.assertNotIn(b"Traceback", err)

    def test_a_narrow_console_encoding_is_enough(self):
        rows = [dict(r, agent=r["agent"].replace("cedar", "c\u00e9dre\u4e2d")) for r in L.council(40, lead="cedar")]
        done = self.command(self.path(rows), "--saw-earlier", PYTHONIOENCODING="ascii")
        self.assertEqual((done.returncode, done.stderr), (0, b""))


class TestOwnRecords(unittest.TestCase):
    """The reader on this package's own sealed envelopes and ledger; the contract field ``input_cids`` carries the path."""

    rows = L.council(40, lead="cedar")
    did = "did:web:indras-net.example.org:agents:"

    def setUp(self) -> None:
        self.ledger, self.writer = H.plain_ledger(), H.Chitragupta(H.CHITRAGUPTA_DID)
        self.envelopes, first = [], {}
        for r in self.rows:  # per item: everybody alone, then everybody after seeing the first round
            env = self.builder(r["agent"], r["says"]).act("t", {}, scope=Scope(task_id=r["item"], blast_radius="TASK", domain="contracts"))
            env = with_reads(env, first.get(r["item"], ()) if r["round"] else ())
            self.file(env)
            if not r["round"]:
                first.setdefault(r["item"], []).append(env)
            self.envelopes.append(env)

    def file(self, env):
        self.writer.write(self.ledger, signer_did=env.agent_did, signer_role="vishwakarma", action_class=ActionClassLedger.PROPOSE, event_type="proposal", envelope=env)

    def builder(self, name, says):
        identity = Identity(
            did=self.did + name, role="vishwakarma", role_gloss="builder",
            grants=(CapabilityGrant("analysis.summarize", RiskClass.A, H.GOVERNANCE_DID, "none"),),
            risk_class_ceiling=RiskClass.B, model_family="family-A", accountable_human=H.HUMAN_DID,
        )
        return VishwakarmaBuilder(identity, DeterministicMockModel(scripted={"t": H.mock_result(effect_id="analysis.summarize", args={"text_ref": says})}))

    def test_lead_is_read_from_envelopes_in_ledger_order(self):
        for given in (self.envelopes, self.envelopes[::-1], self.envelopes + self.envelopes[:9]):  # an envelope given twice counts once
            log = turns_from_envelopes(given, ledger=self.ledger)
            reading = read_centres(log).reading("contracts")
            self.assertEqual((len(log.turns), reading.lead, reading.speaking_equality), (320, self.did + "cedar", 1.0))
            self.assertEqual((reading.followed, reading.followed_of), L.took(self.rows, "cedar"))
            self.assertEqual({t.item for t in log.turns}, {r["item"] for r in self.rows})
            self.assertTrue(all(t.when for t in log.turns))

    def test_without_a_ledger_the_given_order_counts(self):
        self.assertEqual(read_centres(turns_from_envelopes(iter(self.envelopes))).reading("contracts").lead, self.did + "cedar")

    def test_inputs_from_outside_are_counted(self):
        last = self.envelopes[-1]
        provenance = dataclasses.replace(last.provenance, input_cids=last.provenance.input_cids + ("bafkreidocument",))
        changed = dataclasses.replace(last, provenance=provenance).seal()
        log = turns_from_envelopes(self.envelopes[:-1] + [changed])
        self.assertEqual((log.other_inputs, read_centres(log).reading("contracts").lead), (1, self.did + "cedar"))

    def test_a_statement_that_was_filed_twice_is_not_dropped_silently(self):
        """Without links, an agent that keeps its position seals the same envelope again. Both stand in the ledger.

        Counting them once would drop every "kept its position" and leave only the changes, so that everybody seems
        to give in every time. Two entries are right, and a refusal is safe.
        """
        bare = [dataclasses.replace(e, provenance=dataclasses.replace(e.provenance, input_cids=())).seal() for e in self.envelopes]
        self.assertLess(len({e.action_id for e in bare}), len(bare))
        self.ledger = H.plain_ledger()
        for env in bare:
            self.file(env)
        try:
            log = turns_from_envelopes(bare, ledger=self.ledger, saw_earlier=True)
        except CentresError:
            return
        self.assertEqual(len(log.turns), len(bare))

    def test_filing_adds_one_observe_leaf_and_keeps_the_chain(self):
        before = len(self.ledger)
        log = turns_from_envelopes(self.envelopes, ledger=self.ledger)
        self.assertEqual(len(self.ledger), before, "reading writes nothing")
        leaf = file_report(read_centres(log), ledger=self.ledger, chitragupta=self.writer)
        self.assertEqual((len(self.ledger), leaf.action_class, leaf.event_type), (before + 1, ActionClassLedger.OBSERVE, "centres:healthy"))
        self.assertTrue(self.ledger.verify())
        wrong = Mandate(self.did + "atlas", "contracts", "2000-01-01", "2999-12-31")
        leaf = file_report(read_centres(log, [wrong]), ledger=self.ledger, chitragupta=self.writer)
        self.assertEqual((leaf.event_type, self.ledger.verify()), ("centres:unhealthy", True))

    def test_damaged_records_are_refused(self):
        def refuse(text, envelopes, **kw):
            with self.assertRaisesRegex(CentresError, text):
                turns_from_envelopes(envelopes, **kw)

        refuse("no envelopes", [])
        refuse("is not an envelope", ["x"])
        refuse("is not an envelope", self.envelopes + [None])
        refuse("envelope 1 is not sealed", [dataclasses.replace(self.envelopes[0], summary="changed")] + self.envelopes)
        stranger = self.builder("zebra", "A").act("t", {}, scope=Scope(task_id="q", blast_radius="TASK"))
        refuse("not in the ledger", self.envelopes + [stranger], ledger=self.ledger)
        bare = [dataclasses.replace(e, provenance=dataclasses.replace(e.provenance, input_cids=())).seal() for e in self.envelopes]
        once = list({e.action_id: e for e in bare}.values())
        refuse("no envelope names another one", once)
        self.assertTrue(turns_from_envelopes(once, saw_earlier=True).turns)
        refuse("is the same as an earlier one", bare, saw_earlier=True)  # 123 statements would be missing without a word
        refuse("is the same as an earlier one", self.envelopes + self.envelopes[:1])
        leaf = self.ledger.get(3)
        kept, leaf.event_type = leaf.event_type, "forged"
        try:
            refuse("does not verify", self.envelopes, ledger=self.ledger)
        finally:
            leaf.event_type = kept

    def test_with_reads_keeps_the_seal_and_grants_nothing(self):
        a, b, c = self.envelopes[:3]
        linked = with_reads(b, [a, a])
        self.assertTrue(linked.verify_action_id())
        self.assertEqual(linked.provenance.input_cids, (a.action_id,))
        self.assertEqual((linked.action, linked.agent_did, linked.honesty, linked.scope), (b.action, b.agent_did, b.honesty, b.scope))
        self.assertEqual(set(with_reads(linked, [c]).provenance.input_cids), {a.action_id, c.action_id}, "what was noted before stays")
        self.assertEqual((b.provenance.input_cids, b.verify_action_id()), ((), True), "the given envelope is not changed")
        with self.assertRaises(CentresError):
            with_reads(b, [dataclasses.replace(a, summary="changed")])


if __name__ == "__main__":
    unittest.main()
