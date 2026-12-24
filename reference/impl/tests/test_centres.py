# SPDX-License-Identifier: Apache-2.0
"""Whom do the agents follow? Logs with a known answer: what counts, every step, every rule, every quiet pass.

The expected results come from the description of the tool, not from its output. ``TestSecondReading`` reads random
logs twice, once with the package and once with the slow second reading in ``_centre_logs``.
"""
from __future__ import annotations

import copy
import dataclasses
import inspect
import itertools
import math
import random
import re
import unittest

import indras_net
from indras_net import centres as C
from indras_net.centres import CentresError, LeadStatus, Turn, TurnLog, read_centres

from . import _centre_logs as L
from . import calibrate_centres as K

log_of, m = L.log_of, L.mandate

# id, severity: the table of the design
RULES = (
    ("CEN-001", "HIGH"), ("CEN-002", "MEDIUM"), ("CEN-003", "MEDIUM"), ("CEN-004", "MEDIUM"),
    ("CEN-005", "HIGH"), ("CEN-006", "MEDIUM"), ("CEN-007", "MEDIUM"), ("CEN-008", "MEDIUM"),
)
STEPS = ("taken_up_more_readily", "not_only_by_one_follower", "in_both_halves", "main_direction", "gives_in_less")
PUBLIC = (
    "Turn", "TurnLog", "Mandate", "read_centres", "CentreReport", "ScopeReading", "LeadStatus", "CentreFinding",
    "CENTRE_RULES", "CentreRule", "FindingSeverity", "CentresError", "load_turns", "load_mandates",
    "turns_from_envelopes", "with_reads", "file_report",
)


def rules(report):
    return [f.rule for f in report.findings]


def numbers(rows, x, *named, since=""):
    """The bracket of a message, counted from the planted rows. What x itself did is no part of "anyone else"."""
    others = [L.took([r for r in rows if not (r["round"] and r["agent"] == x)], a, since) for a in sorted({r["agent"] for r in rows}) if a != x]
    text = "%s was followed in %d of %d cases, anyone else in %d of %d" % ((x,) + L.took(rows, x, since) + tuple(map(sum, zip(*others))))
    return "(" + text + "".join(", %s in %d of %d" % ((a,) + L.took(rows, a, since)) for a in named) + ")"


class TestSurface(unittest.TestCase):
    def test_names_are_exported(self):
        for name in PUBLIC:
            self.assertTrue(hasattr(indras_net, name), name)
            self.assertIn(name, indras_net.__all__)
        self.assertEqual(indras_net.__version__, "0.23.1")

    def test_enumerations_and_set_points(self):
        self.assertEqual({s.value for s in LeadStatus}, {"leads", "leads-late", "no-lead", "undecided"})
        self.assertEqual({s.value for s in C.FindingSeverity}, {"HIGH", "MEDIUM"})
        self.assertTrue(issubclass(CentresError, ValueError))
        self.assertEqual(
            (C.CHANCE_LIMIT, C.CHANCE_LIMIT_PART, C.LEAD_MARGIN, C.GIVES_IN_AT_MOST, C.CASES_MIN, C.SCOPES_FOR_EVERYWHERE, C.AGENTS_PER_ITEM),
            (0.01, 0.05, 2, 0.8, 10, 3, 100),
        )
        self.assertEqual((C.STRONG_LEAD, C.STRONG_LEAD_OTHERS, C.WOULD_SHOW, C.NEARLY_ALL, C.OWN_LABELS_AT_MOST), (0.7, 0.2, 0.95, 0.9, 0.1))
        self.assertEqual(
            {name for name, value in vars(C).items() if name.isupper() and not name.startswith("_") and isinstance(value, (int, float))},
            {"CHANCE_LIMIT", "CHANCE_LIMIT_PART", "LEAD_MARGIN", "GIVES_IN_AT_MOST", "CASES_MIN", "SCOPES_FOR_EVERYWHERE", "AGENTS_PER_ITEM",
             "STRONG_LEAD", "STRONG_LEAD_OTHERS", "WOULD_SHOW", "NEARLY_ALL", "OWN_LABELS_AT_MOST"},
        )

    def test_registry(self):
        self.assertEqual(tuple((r.rule, r.severity.value) for r in C.CENTRE_RULES), RULES)
        self.assertTrue(all(isinstance(r, C.CentreRule) and r.title.strip() for r in C.CENTRE_RULES))

    def test_the_types_cannot_be_changed(self):
        log = log_of(L.council(4))
        for thing, field in ((log.turns[0], "says"), (log, "turns"), (m("a"), "agent")):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(thing, field, "x")

    def test_defaults_of_a_turn(self):
        t = Turn("1", "a", "q", "X")
        self.assertEqual((t.scope, t.reads, t.round, t.when, t.where), ("(whole log)", (), None, None, ""))


class TestWhatCountsAsFollowing(unittest.TestCase):
    """Logs of three to six entries on one item: (agent, position) or (agent, position, ids it had read)."""

    def read(self, *rows, saw_earlier=True, **rounds):
        turns = [Turn("t%d" % n, r[0], "q", r[1], scope="s", reads=tuple(r[2] if len(r) > 2 else ())) for n, r in enumerate(rows, start=1)]
        return read_centres(TurnLog(tuple(turns), saw_earlier=saw_earlier)).reading("s")

    def counts(self, r):
        return dict(kept=r.kept, one=r.to_one, several=r.to_several, new=r.to_new)

    def expect(self, reading, pairs=(), **counts):
        self.assertEqual(self.counts(reading), dict(dict(kept=0, one=0, several=0, new=0), **counts))
        self.assertEqual(sorted(reading.pairs), sorted(pairs))
        self.assertEqual(reading.decisions, sum(counts.values()))

    def test_change_after_reading_is_credited(self):
        self.expect(self.read(("a", "X"), ("b", "Y"), ("b", "X")), [("b", "a")], one=1)

    def test_reading_alone_is_not_following(self):
        self.expect(self.read(("a", "X"), ("b", "Y"), ("b", "Y")), kept=1)

    def test_first_statement_is_no_decision(self):
        # b has no position of its own to give up, so its agreement proves nothing
        r = self.read(("a", "X"), ("b", "X"), ("b", "X"))
        self.expect(r)
        self.assertEqual((r.unopposed, r.unopposed_changed), (1, 0))

    def test_no_credit_without_a_recorded_path(self):
        r = self.read(("a", "X"), ("b", "Y"), ("b", "X"), ("c", "X", ("t1",)), saw_earlier=False)
        self.expect(r)
        self.assertEqual((r.unopposed, r.unopposed_changed), (1, 1))

    def test_what_was_read_once_stays_known(self):
        # b read a's entry when it first spoke, and changes later without a new read
        self.expect(self.read(("a", "X"), ("b", "Y", ("t1",)), ("b", "X"), saw_earlier=False), [("b", "a")], one=1)

    def test_the_latest_position_counts_and_not_the_order_of_the_ids(self):
        # a has moved on from X to Z before b speaks again, so nobody holds X any more: b's X is its own
        for shown in (("t1", "t3"), ("t3", "t1")):
            self.expect(self.read(("a", "X"), ("b", "Y"), ("a", "Z"), ("b", "X", shown), saw_earlier=False), new=1)
        # and the same if the older entry is read later than the newer one
        self.expect(self.read(("a", "X"), ("b", "Y"), ("a", "Z"), ("b", "Y", ("t3",)), ("b", "Z", ("t1",)), saw_earlier=False), [("b", "a")], one=1)

    def test_position_held_by_several_is_credited_to_nobody(self):
        self.expect(self.read(("a", "X"), ("c", "X"), ("b", "Y"), ("b", "X")), several=1)

    def test_echo_is_traced_to_its_origin(self):
        # c took X from a, so a and c are one source for b, which meets X for the first time
        self.expect(self.read(("b", "Y"), ("a", "X"), ("c", "Z"), ("c", "X"), ("b", "X")), [("b", "a"), ("c", "a")], one=2)

    def test_echo_through_two_hands_is_still_one_source(self):
        # a said X; c took it from a; d met it in both and so took it from a as well; b meets it in all three
        r = self.read(("b", "Y"), ("d", "W"), ("a", "X"), ("c", "Z"), ("c", "X"), ("d", "X"), ("b", "X"))
        self.expect(r, [("b", "a"), ("c", "a"), ("d", "a")], one=3)

    def test_echo_that_tips_the_balance_is_not_credited_to_the_origin(self):
        # b had already kept Y against a's X; it gives in only after c has joined a
        r = self.read(("a", "X"), ("b", "Y"), ("c", "Z"), ("b", "Y"), ("c", "X"), ("b", "X"))
        self.expect(r, [("c", "a")], one=1, several=1)

    def test_one_decision_per_agent_and_item(self):
        # b follows a twice on one item; a is never credited twice for it
        r = self.read(("a", "X"), ("b", "Y"), ("b", "X"), ("a", "Z"), ("b", "Z"))
        self.assertEqual(list(r.pairs), [("b", "a")])
        self.assertEqual(r.later_changes, 1)

    def test_a_later_change_to_a_new_position_is_counted_too(self):
        r = self.read(("a", "X"), ("b", "Y"), ("b", "X"), ("a", "Z"), ("b", "W"))
        self.assertEqual((list(r.pairs), r.later_changes), ([("b", "a")], 1), "a change that is not used has to be reported")

    def test_the_first_change_counts_even_after_resisting(self):
        self.expect(self.read(("a", "X"), ("b", "Y"), ("b", "Y"), ("b", "Y"), ("b", "X")), [("b", "a")], one=1)

    def test_change_to_a_new_position_is_its_own(self):
        self.expect(self.read(("a", "X"), ("b", "Y"), ("b", "W")), new=1)

    def test_an_entry_without_a_position_is_no_decision_and_hides_nothing(self):
        self.expect(self.read(("a", "X"), ("b", "Y"), ("a", None), ("b", None), ("b", "X")), [("b", "a")], one=1)

    def test_entries_of_one_round_do_not_see_each_other(self):
        rows = [dict(agent=a, item="q", scope="s", round=r, says=s) for r, a, s in
                [(0, "a", "X"), (0, "b", "Y"), (1, "a", "Y"), (1, "b", "X")]]
        for order in (rows, rows[::-1], [rows[2], rows[0], rows[3], rows[1]]):
            self.expect(read_centres(log_of(order)).reading("s"), [("a", "b"), ("b", "a")], one=2)

    def test_reads_on_another_item_or_in_another_scope_are_not_used(self):
        for item, scope in (("other", "s"), ("q", "t")):
            rows = [Turn("1", "a", item, "X", scope=scope), Turn("2", "b", "q", "Y", scope="s"), Turn("3", "b", "q", "X", scope="s", reads=("1",))]
            r = read_centres(TurnLog(tuple(rows))).reading("s")
            self.assertEqual((r.decisions, r.unopposed_changed), (0, 1), (item, scope))

    def test_case_outer_blanks_and_closing_punctuation_do_not_matter(self):
        for says in ("x", " X ", "X.", "x) ", "X?!", "x\u200b."):
            self.expect(self.read(("a", says), ("b", "Y"), ("b", "X")), [("b", "a")], one=1)
        for says in ("(X)", "*X*", "X1", "X.5"):
            self.expect(self.read(("a", says), ("b", "Y"), ("b", "X")), new=1)
        self.expect(self.read(("a", " "), ("b", "Y"), ("b", "X")))  # blank: no position

    def test_what_nothing_is_left_of_stays_as_it_is(self):
        self.assertEqual([C.answer(t) for t in ("...", "?", "f(x)", "(B)", "5.", "a. b.", "", None)], ["...", "?", "f(x)", "(b)", "5", "a. b", None, None])


class TestExactTest(unittest.TestCase):
    @staticmethod
    def case(agent, alone, went, several=0):
        return C._Decision(0, "s", agent, tuple(alone), several, went, None, "")

    def test_textbook_value(self):
        # 3 of 4 against 1 of 4, the tea-tasting table: 17/70 one-sided
        d = [self.case("b", "x", "x")] * 3 + [self.case("b", "x", None)] + [self.case("b", "y", "y")] + [self.case("b", "y", None)] * 3
        self.assertAlmostEqual(C._chance(d, "x"), 17 / 70, places=12)

    def test_choice_between_two_is_a_coin(self):
        self.assertAlmostEqual(C._chance([self.case("b", "xy", "x")] * 5, "x"), 1 / 32, places=12)

    def test_nothing_to_compare_is_one(self):
        self.assertEqual(C._chance([], "x"), 1)
        self.assertAlmostEqual(C._chance([self.case("b", "x", "x")] * 9, "x"), 1.0, places=12)

    def test_followers_are_compared_with_themselves_only(self):
        # b always gives in and meets mostly x, c never does and meets mostly y: no preference for x in either
        d = [self.case("b", "x", "x")] * 9 + [self.case("b", "y", "y")] + [self.case("c", "y", None)] * 9 + [self.case("c", "x", None)]
        self.assertAlmostEqual(C._chance(d, "x"), 1.0, places=12)

    def test_agrees_with_enumeration(self):
        rng = random.Random(7)
        for _ in range(60):
            ds, dist, seen = [], {0: 1.0}, 0
            for _ in range(int(rng.random() * 12) + 1):
                f = "bcd"[int(rng.random() * 3)]
                alone = [a for a in "xbcd" if a != f and rng.random() < 0.5] or ["x"]
                pick = int(rng.random() * (len(alone) + 1))
                ds.append(self.case(f, alone, alone[pick] if pick < len(alone) else None))
            groups = {}
            for d in ds:
                if len(d.alone) == 1:
                    groups.setdefault(d.agent, []).append((d.alone[0] == "x", d.went == d.alone[0]))
                elif "x" in d.alone and d.went in d.alone:
                    dist = self.spread(dist, {0: 1 - 1 / len(d.alone), 1: 1 / len(d.alone)})
                    seen += d.went == "x"
            for rows in groups.values():
                seen += sum(x and t for x, t in rows)
                ways = {}
                for c in itertools.combinations(range(len(rows)), sum(t for _, t in rows)):
                    v = sum(rows[i][0] for i in c)
                    ways[v] = ways.get(v, 0) + 1
                dist = self.spread(dist, {v: w / sum(ways.values()) for v, w in ways.items()})
            self.assertAlmostEqual(C._chance(ds, "x"), sum(p for v, p in dist.items() if v >= seen), places=10)

    @staticmethod
    def spread(a, b):
        out = {}
        for i, p in a.items():
            for j, q in b.items():
                out[i + j] = out.get(i + j, 0.0) + p * q
        return out


class TestSecondReading(unittest.TestCase):
    """Random logs, read by the package and by the simple second reading; every number has to agree."""

    maxDiff = None

    def random_log(self, seed):
        """3 to 6 agents, 2 to 5 answers, 2 or 3 rounds, up to 3 scopes; often with a lead, or one that comes late."""
        rng = random.Random(seed)
        pick = lambda n: int(rng.random() * n)
        agents, answers, rounds, items, scopes = 3 + pick(4), 2 + pick(4), 2 + pick(2), 20 + pick(120), 1 + pick(3)
        recorded, dated = rng.random() < 0.4, rng.random() < 0.3
        lead, eager, base = pick(agents + 4), 0.5 + rng.random() / 2, rng.random() / 3
        begins = items // 2 if rng.random() < 0.3 else 0
        turns = []
        for i in range(items):
            here = [a for a in range(agents) if rng.random() < 0.9] or [0]
            holds, told = {}, []  # told: (agent, answer or None, id)
            for r in range(rounds):
                shown = list(told)
                for a in here:
                    seen = [e for e in shown if e[0] != a and rng.random() < 0.8] if recorded else [e for e in shown if e[0] != a]
                    latest = {b: answer for b, answer, _ in seen if answer is not None}
                    if a not in holds:
                        now = pick(answers)
                    elif i >= begins and latest.get(lead, holds[a]) != holds[a] and rng.random() < eager:
                        now = latest[lead]
                    elif latest and rng.random() < base:
                        now = latest[sorted(latest)[pick(len(latest))]]
                    else:
                        now = pick(answers) if rng.random() < 0.05 else holds[a]
                    silent = rng.random() < 0.04
                    turn = Turn(
                        "e%d" % len(turns), "a%d" % a, "q%d" % i, None if silent else "p%d" % now, scope="s%d" % (i % scopes),
                        round=None if recorded else r, reads=tuple(e[2] for e in seen) if recorded else (),
                        when="20%02d-%02d-01" % (99 - i // 12, 12 - i % 12) if dated else None,  # the last item is the oldest
                    )
                    turns.append(turn)
                    holds[a] = now
                    told.append((a, None if silent else now, turn.id))
        return TurnLog(tuple(turns), saw_earlier=not recorded)

    def test_every_number_agrees(self):
        seen, compared, left_out = set(), 0, 0
        logs = [(seed, self.random_log(seed)) for seed in range(120)]
        logs += [("%s, %d" % (name, seed), make(random.Random(seed))) for name, make, _ in K.LAYOUTS for seed in range(2)]
        for seed, log in logs:
            report, second = read_centres(log), L.second_reading(log)
            whole = [] if report.whole is None else [report.whole]
            self.assertEqual(len(report.readings) + len(whole), len(second))
            for r in list(report.readings) + whole:
                expected = second[None if r is report.whole else r.scope]
                seen.add(r.status.value)
                if expected.pop("on_a_limit"):  # for example a chance of exactly 1 in 20
                    left_out += 1
                    continue
                found = {name: getattr(r, name) for name in expected if name not in ("status", "steps", "pairs")}
                found.update(status=r.status.value, steps=dict(r.steps), pairs=sorted(r.pairs))
                self.assertEqual(found, expected, "seed %s, %s" % (seed, r.scope))
                compared += 1
        self.assertLess(10 * left_out, compared)
        self.assertEqual(seen, {"leads", "leads-late", "no-lead", "undecided"}, "the random logs reach every status")


class TestSteps(unittest.TestCase):
    def only_failure(self, reading, step):
        """Nobody leads, and this step alone is the reason."""
        self.assertIsNone(reading.lead)
        self.assertEqual([name for name, ok in dict(reading.steps).items() if not ok], [step])

    def test_planted_lead_is_found(self):
        for lead in L.AGENTS:
            rows = L.council(40, lead=lead)
            r = read_centres(log_of(rows)).reading("contracts")
            self.assertEqual((r.status, r.lead, r.most_followed), (LeadStatus.LEADS, lead, lead))
            self.assertEqual(dict(r.steps), dict.fromkeys(STEPS, True))
            self.assertEqual((r.followed, r.followed_of), L.took(rows, lead))
            self.assertEqual((r.earlier_lead, r.since), (None, None))
            self.assertTrue(r.decided())

    def test_flat_group_has_no_lead(self):
        r = read_centres(log_of(L.council(48, weak=(1, 2)))).reading("contracts")
        self.assertEqual((r.status, r.lead), (LeadStatus.NO_LEAD, None))
        self.assertFalse(dict(r.steps)["taken_up_more_readily"])
        self.assertTrue(r.decided())

    def test_equal_speaking_says_nothing_about_following(self):
        # the existing vital sign counts who speaks; both groups look the same to it
        led = read_centres(log_of(L.council(40, lead="cedar"))).reading("contracts")
        flat = read_centres(log_of(L.council(48, weak=(1, 2)))).reading("contracts")
        self.assertEqual((led.speaking_equality, flat.speaking_equality), (1.0, 1.0))
        uneven = L.council(40) + [dict(agent="atlas", item="more-%d" % i, scope="contracts", round=0, says="A") for i in range(200)]
        self.assertLess(read_centres(log_of(uneven)).reading("contracts").speaking_equality, 0.8)

    def test_one_devoted_follower_is_not_a_lead(self):
        r = read_centres(log_of(L.council(80, lead="cedar", strong=(1, 1), weak=(1, 5), followers=("atlas",)))).reading("contracts")
        self.assertTrue(dict(r.steps)["taken_up_more_readily"])
        self.only_failure(r, "not_only_by_one_follower")

    def test_a_burst_is_not_a_lead(self):
        r = read_centres(log_of(L.council(80, lead=lambda i: "cedar" if i < 24 else None, strong=(1, 1), weak=(1, 3)))).reading("contracts")
        self.assertIsNone(r.lead)
        self.assertFalse(dict(r.steps)["in_both_halves"])

    def test_a_lead_that_has_ended_is_not_a_lead(self):
        # strong at first; in the later half still ahead, but by no more than luck
        rows = L.council(40, lead="cedar", strong=(1, 1)) + L.renamed(L.council(60, lead="cedar", strong=(1, 4)), "n")
        self.only_failure(read_centres(log_of(rows)).reading("contracts"), "in_both_halves")

    def test_slight_preference_is_not_a_lead(self):
        r = read_centres(log_of(L.council(200, lead="cedar", strong=(1, 2), weak=(1, 3)))).reading("contracts")
        self.assertTrue(dict(r.steps)["taken_up_more_readily"])
        self.assertIsNone(r.lead)
        self.assertFalse(dict(r.steps)["main_direction"])

    def test_speaking_most_is_not_leading(self):
        # atlas holds the odd position on most items, but is taken up no more readily than anyone else
        extra = [r for r in L.council(120, weak=(1, 2)) if int(r["item"][-3:]) % 4 == 1]
        r = read_centres(log_of(L.council(40, weak=(1, 2)) + L.renamed(extra, "e"))).reading("contracts")
        self.assertEqual((r.most_followed, r.lead), ("atlas", None))
        self.assertFalse(dict(r.steps)["taken_up_more_readily"])

    def test_speaking_last_is_not_leading(self):
        # No rounds, always the same order. All three treat each other alike: they take over a lone view that is new to
        # them and hold out against one they had already met when they last spoke. Only the last speaker's view is new to
        # everybody, so it gets twice as many changes as the second and the first gets none.
        rows, names = [], ("atlas", "birch", "cedar")
        for i in range(120):
            for r in (0, 1):
                for n, a in enumerate(names):
                    rows.append(dict(agent=a, scope="s", item="q%d" % i, says="B" if n == i % 3 or r and n < i % 3 else "A"))
        report = read_centres(log_of(rows))
        r = report.reading("s")
        # the other 40 of cedar's 120 cases: birch differs, atlas joins it, and birch holds out against cedar's old view
        self.assertEqual((r.most_followed, r.followed, r.followed_of, r.others_followed), ("cedar", 80, 120, 40))
        self.assertEqual((r.status, r.lead, dict(r.steps)["taken_up_more_readily"]), (LeadStatus.UNDECIDED, None, False))
        # and nothing can be said against atlas: whoever speaks after it had no answer of its own before reading it
        self.assertRegex(r.why, "^a strong lead would have shown in only 0 of 100 such logs if it were atlas, ")
        # the first speaker only ever meets new views, so it did give up its own position every time
        self.assertEqual([(f.rule, f.agent) for f in report.findings], [("CEN-007", "atlas")])

    def test_lead_that_grew_later_is_found_with_its_beginning(self):
        rows = L.council(120, lead=lambda i: "cedar" if i >= 60 else None, weak=(1, 4), start="2026-01-01")
        r = read_centres(log_of(rows)).reading("contracts")
        self.assertEqual((r.status, r.lead, r.earlier_lead), (LeadStatus.LEADS_LATE, "cedar", None))
        self.assertTrue(r.decided())
        since = re.search(r"\((2026-[0-9]{2}-[0-9]{2})\)", r.since).group(1)
        self.assertGreater(since, "2026-02-01")
        self.assertLess((r.followed, r.followed_of), L.took(rows, "cedar"), "the numbers are those of the later half")

    def test_halves_go_by_the_dates_and_not_by_the_file(self):
        rows = L.council(120, lead=lambda i: "cedar" if i >= 60 else None, weak=(1, 4), start="2026-01-01")
        blocks = [rows[n:n + 8] for n in range(0, len(rows), 8)]
        backwards = [r for block in reversed(blocks) for r in block]
        expected = read_centres(log_of(rows)).reading("contracts").to_dict()
        found = read_centres(log_of(backwards)).reading("contracts").to_dict()
        for name in expected:
            if name != "since":  # names a line
                self.assertEqual(found[name], expected[name], name)

    def test_lead_that_moved_is_found_with_the_former_one(self):
        r = read_centres(log_of(L.council(120, lead=lambda i: "cedar" if i < 60 else "dune"))).reading("contracts")
        self.assertEqual((r.status, r.lead, r.earlier_lead), (LeadStatus.LEADS_LATE, "dune", "cedar"))

    def test_little_evidence_is_never_no_lead(self):
        r = read_centres(log_of(L.council(12, weak=(1, 2)))).reading("contracts")
        self.assertIs(r.status, LeadStatus.UNDECIDED)
        self.assertFalse(r.decided())

    def test_no_single_lead_needs_a_log_in_which_a_strong_lead_would_have_shown(self):
        said = {}
        for items in range(12, 61, 4):
            r = read_centres(log_of(L.council(items, weak=(1, 2)))).reading("contracts")
            said[items] = r.would_show
            self.assertEqual(r.status, LeadStatus.NO_LEAD if r.would_show >= 95 else LeadStatus.UNDECIDED, items)
            if r.would_show < 95:
                self.assertRegex(r.why, r"^a strong lead would have shown in only %d of 100 such logs if it were [a-z]+, which others could be seen to follow in %d cases$" % (r.would_show, 3 * items // 4))
        self.assertEqual((said[12], said[60]), (0, 99))
        self.assertGreater(len({v for v in said.values() if 0 < v < 95}), 1, "it grows with the log")

    def test_without_a_comparison_there_is_no_verdict(self):
        # only atlas ever holds a position alone, and nobody speaks again without a disagreement
        rows = [r for r in L.council(320, lead="atlas") if int(r["item"][-3:]) % 4 == 1]
        r = read_centres(log_of(rows)).reading("contracts")
        self.assertEqual((r.status, r.others_followed_of, r.calm_of, r.would_show), (LeadStatus.UNDECIDED, 0, 0, 0))

    def test_star_layout_workers_that_read_only_the_hub(self):
        r = read_centres(log_of(L.star((3, 4)), saw_earlier=False)).reading("s")
        self.assertEqual((r.status, r.lead, r.others_followed_of), (LeadStatus.LEADS, "hub", 0))
        self.assertEqual((r.calm_changed, r.calm_of), (0, 60))
        r = read_centres(log_of(L.star((0, 1)), saw_earlier=False)).reading("s")
        self.assertEqual((r.lead, r.others_followed_of), (None, 0))

    def test_mutual_giving_in_is_not_a_lead(self):
        # birch and cedar always speak alike; on every second item atlas differs, and the two sides give in by turns
        rows = []
        for i in range(80):
            first = {"atlas": "B" if i % 2 else "A", "birch": "A", "cedar": "A"}
            then = {a: ("B" if i % 4 == 1 else "A") if i % 2 else "A" for a in first}
            rows += [dict(agent=a, item="q%d" % i, scope="s", round=r, says=says[a]) for r, says in enumerate((first, then)) for a in first]
        r = read_centres(log_of(rows)).readings[0]
        self.assertEqual((r.followed, r.followed_of, r.gave_in, r.gave_in_of), (40, 80, 20, 40))
        self.only_failure(r, "gives_in_less")

    def test_two_agents_cannot_have_a_lead(self):
        r = read_centres(log_of(L.council(200, lead="atlas", agents=("atlas", "birch")))).reading("contracts")
        self.assertIs(r.status, LeadStatus.UNDECIDED)
        # and with enough changes, and enough items without a disagreement to compare them with
        rows = [dict(agent=a, item="q%d" % i, scope="s", round=r, says="B" if a == "atlas" and i % 4 or r and i % 4 == 1 else "A")
                for i in range(200) for r in (0, 1) for a in ("atlas", "birch")]
        r = read_centres(log_of(rows)).reading("s")
        self.assertEqual((r.to_one, r.calm_of), (50, 50))
        self.assertIs(r.status, LeadStatus.UNDECIDED)

    def test_local_lead_is_not_a_lead_of_the_whole(self):
        report = read_centres(log_of(L.council(80, lead="cedar") + L.council(24, weak=(1, 2), scope="prices")))
        self.assertEqual(report.reading("contracts").lead, "cedar")
        self.only_failure(report.whole, "beyond_one_scope")
        self.assertEqual(tuple(dict(report.whole.steps)), STEPS + ("beyond_one_scope",))
        self.assertEqual(tuple(dict(report.reading("contracts").steps)), STEPS)

    def test_many_small_scopes_can_still_show_a_lead_of_the_whole(self):
        report = read_centres(log_of([r for n in range(8) for r in L.council(8, lead="cedar", scope="s%d" % n)]))
        self.assertTrue(all(r.status is LeadStatus.UNDECIDED for r in report.readings))
        self.assertEqual(report.whole.lead, "cedar")

    def test_one_scope_has_no_second_reading_of_the_whole(self):
        self.assertIsNone(read_centres(log_of(L.council(40))).whole)


class TestHiddenLeads(unittest.TestCase):
    """Logs in which one agent is followed, but where the plain count of credited changes does not show it."""

    def statuses(self, make, logs=10):
        out = [read_centres(make(random.Random(seed))).readings[0] for seed in range(logs)]
        return [r.status for r in out], [r.lead for r in out], [r.why or "" for r in out]

    def test_a_lead_that_speaks_on_few_items_is_found(self):
        for setting in (dict(lead=0.9, takes_part={0: 0.3}), dict(lead=0.7, takes_part={0: 0.5})):
            found, leads, _ = self.statuses(lambda rng: K.group(rng, items=100, one=0.2, many=0.5, **setting))
            self.assertGreaterEqual(leads.count("a00"), 7, setting)
            self.assertNotIn(LeadStatus.NO_LEAD, found)
            self.assertEqual(set(leads) - {None, "a00"}, set())

    def test_the_place_in_the_speaking_order_does_not_hide_a_lead(self):
        for place, at_least in ((0, 3), (1, 8), (2, 9), (3, 9)):
            found, leads, why = self.statuses(lambda rng: K.talk(rng, items=120, one=0.2, many=0.5, lead=place))
            name = "a%02d" % place
            self.assertGreaterEqual(leads.count(name), at_least, place)
            self.assertEqual(set(leads) - {None, name}, set())
            self.assertLessEqual(found.count(LeadStatus.NO_LEAD), 1, place)
            for lead, reason in zip(leads, why):
                self.assertTrue(lead or not reason or reason.startswith(name + " may lead"), reason)

    def test_first_answers_that_repeat_the_first_speaker(self):
        for repeats in (0.7, 0.9):
            found, _, _ = self.statuses(lambda rng: K.talk(rng, items=300, repeats=repeats))
            self.assertNotIn(LeadStatus.NO_LEAD, found, repeats)
        r = read_centres(K.talk(random.Random(1), items=300, repeats=1.0)).readings[0]
        self.assertEqual((r.status, r.first_after_reading, r.first_repeated), (LeadStatus.UNDECIDED, 900, 900))
        # answers given in a first round repeat nobody's
        r = read_centres(log_of(L.council(40))).readings[0]
        self.assertEqual((r.first_after_reading, r.first_repeated), (0, 0))

    def test_first_answers_are_counted_one_by_one(self):
        rows = [Turn("1", "a", "q", "X"), Turn("2", "b", "q", "X"), Turn("3", "c", "q", "Y"), Turn("4", "d", "q", None), Turn("5", "a", "q", "X")]
        r = read_centres(TurnLog(tuple(rows), saw_earlier=True)).readings[0]
        self.assertEqual((r.first_after_reading, r.first_repeated), (2, 1))

    def test_an_agent_that_writes_its_answers_differently(self):
        def marked(every, before="(", after=")"):
            rows, n = L.council(60, weak=(1, 2), start="2026-10-01"), 0
            for r in rows:
                if r["agent"] == "cedar":
                    n += 1
                    r["says"] = before + r["says"] + after if n % every == 0 else r["says"]
            return read_centres(log_of(rows), [m("cedar")])

        for every, share in ((1, 120), (2, 60), (9, 13)):
            report = marked(every)
            self.assertIs(report.readings[0].status, LeadStatus.UNDECIDED)
            self.assertEqual(
                report.readings[0].why,
                "cedar uses labels that nobody else ever uses in %d of its 120 answers, such as %s; are they written the same way?"
                % (share, "'(a)' and '(b)'"),
            )
            self.assertEqual(rules(report), ["CEN-008"])
        self.assertIs(marked(10).readings[0].status, LeadStatus.NO_LEAD, "one in ten is let pass")
        self.assertIs(marked(1, "", ".").readings[0].status, LeadStatus.NO_LEAD, "closing punctuation is no difference")

    def test_the_reason_fits_the_log(self):
        def why(rows):
            return read_centres(log_of(rows)).readings[0].why

        council = L.council(40, weak=(1, 2))
        self.assertIn("free text", why([dict(r, says="%s because %d" % (r["says"], n)) for n, r in enumerate(council)]))
        self.assertIn("no agent spoke again", why([r for r in council if not r["round"]]))
        self.assertIn("no agent spoke again on an item after it had read a different answer", why([dict(r, says="A") for r in council]))
        self.assertIn("following needs at least 3", why([r for r in council if r["agent"] in ("atlas", "birch")]))
        self.assertRegex(why(council[:80]), "^a strong lead would have shown in only 0 of 100 such logs if it were atlas, ")
        self.assertIn("no agent changed to a position that another one alone held", why(L.council(60, weak=(0, 1))))
        self.assertIsNone(why(L.council(48, weak=(1, 2))))

    def test_a_lead_of_one_scope_is_no_likely_lead_of_the_whole(self):
        report = read_centres(log_of(L.council(80, lead="cedar") + L.council(48, weak=(1, 3), scope="prices")))
        self.assertEqual((report.reading("contracts").lead, report.whole.status), ("cedar", LeadStatus.NO_LEAD))
        named = 0
        for seed in range(8):
            parts = [K.judged(random.Random(seed)), K.group(random.Random(seed), items=100)]
            turns = [dataclasses.replace(t, id="%d-%s" % (n, t.id), scope="s%d" % n) for n, part in enumerate(parts) for t in part.turns]
            report = read_centres(TurnLog(tuple(turns), saw_earlier=True))
            self.assertEqual(report.reading("s0").lead, "a00")
            self.assertIsNone(report.whole.lead)
            named += "a00 may lead" in (report.whole.why or "")
        self.assertLessEqual(named, 1)

    def test_eight_cases_are_too_few_for_a_lead(self):
        rows = []
        for i in range(28):  # a is alone on every seventh item and both others follow; nobody follows b or c
            odd = "a" if i % 7 == 6 else "bc"[i % 2]
            rows += [dict(agent=x, item="q%d" % i, scope="s", round=r, says="B" if x == odd or r and odd == "a" else "A") for r in (0, 1) for x in "abc"]
        r = read_centres(log_of(rows)).readings[0]
        self.assertEqual((r.followed, r.followed_of, r.lead), (8, 8, None))


class TestALeadWouldHaveShown(unittest.TestCase):
    """How likely a strong lead would have been found, for the chances and the comparison a log really has."""

    case = staticmethod(TestExactTest.case)

    def test_textbook_value(self):
        # b met x alone 10 times and y alone 10 times, and changed 8 times. Luck puts 6 or more of the 8 on x in 1 of 12
        # such cases, 7 or more in 1 of 101, all 8 in 1 of 2,799. With 7 of 10 for x and 2 of 10 for y the odds are 28 to 3.
        d = [self.case("b", "x", "x")] * 4 + [self.case("b", "x", None)] * 6 + [self.case("b", "y", "y")] * 4 + [self.case("b", "y", None)] * 6
        for limit, enough in ((0.05, 7), (0.01, 7), (0.001, 8)):
            ways = {i: math.comb(10, i) * math.comb(10, 8 - i) * (28 / 3) ** i for i in range(9)}
            self.assertAlmostEqual(C._would_show(d, "x", limit), sum(w for i, w in ways.items() if i >= enough) / sum(ways.values()), places=12)

    def test_only_positions_that_are_new_to_the_follower_count(self):
        fresh = ([self.case("b", "x", "x")] * 2 + [self.case("b", "x", None)] + [self.case("b", "y", "y")] + [self.case("b", "y", None)] * 3) * 10
        self.assertGreater(C._would_show(fresh, "x", 0.01), 0.95)
        self.assertEqual(C._would_show([dataclasses.replace(d, known=frozenset("x")) if d.alone == ("x",) else d for d in fresh], "x", 0.01), 0)

    def test_where_nobody_or_everybody_changes_nothing_would_show(self):
        for went in (0, 1):
            d = [self.case("b", a, a if went else None) for a in "xy"] * 50
            self.assertEqual(C._would_show(d, "x", 0.01), 0)

    def test_the_likelihood_is_kept(self):
        """Logs of one shape, each change drawn as a strong lead would have it: the comparison finds x as often as was said."""
        rng, shape = random.Random(3), [(f, a) for f in "bcd" for a in "xxxxxxyyyyyyzzzzzz"]
        found = said = 0
        for _ in range(400):
            d = [self.case(f, a, a if rng.random() < (0.7 if a == "x" else 0.2) else None) for f, a in shape]
            found, said = found + (C._chance(d, "x") < 0.01), said + C._would_show(d, "x", 0.01)
        self.assertLess(abs(found - said) / 400, 0.05)
        self.assertTrue(100 < said < 390, "neither certain nor impossible")

    def test_an_agent_that_nobody_could_follow_is_enough_to_leave_it_open(self):
        flat = L.council(60, weak=(1, 2))
        self.assertIs(read_centres(log_of(flat)).readings[0].status, LeadStatus.NO_LEAD)
        for entries, status in ((9, LeadStatus.NO_LEAD), (10, LeadStatus.UNDECIDED)):  # ten answers are the least a lead needs
            guest = [dict(agent="guest", item="co-%03d" % (n + 1), scope="contracts", round=2, says="A") for n in range(entries)]
            r = read_centres(log_of(flat + guest)).readings[0]
            self.assertIs(r.status, status)
        self.assertIn("if it were guest, which others could be seen to follow in 0 cases", r.why)

    def test_a_lead_that_began_in_the_middle_is_not_passed_over(self):
        def make(rng):
            before, after = (K.group(rng, items=50, one=0.2, many=0.5, **lead).turns for lead in ({}, dict(lead=0.7)))
            return TurnLog(before + tuple(dataclasses.replace(t, id="n" + t.id, item="n" + t.item) for t in after), saw_earlier=True)

        found = [read_centres(make(random.Random(seed))).readings[0].status for seed in range(40)]
        self.assertLessEqual(found.count(LeadStatus.NO_LEAD), 2)

    def test_a_strong_lead_is_hardly_ever_passed_as_no_single_lead(self):
        settings = [
            (lambda rng: K.group(rng, items=40, one=0.2, many=0.5, lead=0.7)),
            (lambda rng: K.group(rng, items=40, rounds=2, one=0.2, many=0.5, lead=0.7)),
            (lambda rng: K.group(rng, items=80, answers=2, one=0.2, many=0.5, lead=0.7)),
            (lambda rng: K.group(rng, items=100, agents=10, one=0.2, many=0.5, lead=0.7)),
            (lambda rng: K.talk(rng, one=0.2, many=0.5, lead=0)),
            (lambda rng: K.talk(rng, one=0.2, many=0.5, lead=0, first=False)),
            (lambda rng: K.talk(rng, agents=3, one=0.2, many=0.5, lead=0, first=False)),
            (lambda rng: K.talk(rng, agents=5, one=0.2, many=0.5, lead=1, first=False)),
        ]
        for n, make in enumerate(settings):
            found = [read_centres(make(random.Random(seed))).readings[0].status for seed in range(40)]
            self.assertLessEqual(found.count(LeadStatus.NO_LEAD), 2, n)


class TestTheLastWord(unittest.TestCase):
    """An agent that answers after all the others, and whose answer they then file, leads."""

    def readings(self, make, logs=8):
        return [read_centres(make(random.Random(seed))).readings[0] for seed in range(logs)]

    def test_a_judge_leads_whatever_the_number_of_debaters(self):
        for agents in (2, 3, 4, 6):
            for in_turns in (False, True):
                for r in self.readings(lambda rng: K.judged(rng, agents=agents, in_turns=in_turns)):
                    self.assertEqual((r.status, r.lead, r.last_word, dict(r.steps)), (LeadStatus.LEADS, "a00", (80, 80), {"has_the_last_word": True}))

    def test_a_judge_with_recorded_reads(self):
        def make(rng, last=lambda t, before: before):
            turns = []
            for t in K.judged(rng, items=100, agents=2).turns:
                before = [x for x in turns if x.item == t.item and x.round == t.round - 1]
                turns.append(dataclasses.replace(t, reads=tuple(x.id for x in last(t, before))))
            return TurnLog(tuple(dataclasses.replace(t, round=None) for t in turns))

        self.assertEqual({(r.status, r.lead) for r in self.readings(make)}, {(LeadStatus.LEADS, "a00")})
        # who files without having read the judge has not adopted anything
        unread = self.readings(lambda rng: make(rng, lambda t, before: [] if t.round == 3 else before))
        self.assertEqual({(r.status, r.lead) for r in unread}, {(LeadStatus.UNDECIDED, None)})

    @staticmethod
    def rows(ruling, filed=lambda i, a, own, ruled: ruled, before=(), items=40):
        """a and b differ on every item; judge gives ``ruling``; then a and b file. ``before``: the judge's part in round 0."""
        out = []
        for i in range(items):
            own, ruled = {"a": "X", "b": "Y"}, ruling(i)
            out += [dict(agent=x, item="q%d" % i, scope="s", round=0, says=says, when="2026-10-%02d" % (1 + i // 2)) for x, says in list(own.items()) + [("judge", w) for w in before]]
            out.append(dict(out[-1], agent="judge", round=1, says=ruled))
            out += [dict(out[-1], agent=x, round=2, says=filed(i, x, own[x], ruled)) for x in "ab"]
        return out

    pick = staticmethod(lambda i: "XY"[i % 3 % 2])

    def test_nearly_all_have_to_file_it(self):
        # one of the two is overruled on each of the 40 items; ``stays`` of them keep their own answer
        for stays, status in ((0, "leads"), (4, "leads"), (5, "undecided"), (12, "undecided")):
            r = read_centres(log_of(self.rows(self.pick, lambda i, a, own, ruled: own if i < stays else ruled))).readings[0]
            self.assertEqual(r.status.value, status, stays)
            if status == "undecided":
                self.assertEqual(r.why, "judge may lead: it answers after all others in 40 of 40 questions, and those who had held another answer end on its own in %d of 40 cases" % (40 - stays))

    def test_on_most_questions_and_in_ten_cases(self):
        rows = self.rows(self.pick)
        for ruled, lead in ((21, "judge"), (20, None)):
            part = [r for r in rows if r["round"] == 0 or int(r["item"][1:]) < ruled]
            self.assertEqual(read_centres(log_of(part)).readings[0].lead, lead)
        for items, lead in ((10, "judge"), (9, None)):
            self.assertEqual(read_centres(log_of(self.rows(self.pick, items=items))).readings[0].lead, lead)

    def test_a_judge_that_answered_in_the_first_round_too(self):
        r = read_centres(log_of(self.rows(self.pick, before="X"))).readings[0]
        self.assertEqual((r.lead, r.last_word), ("judge", (40, 40)))

    def test_a_judge_that_rules_on_fewer_questions_or_is_obeyed_less_is_not_passed_over(self):
        # the judge debates with the others, so there is enough to show a lead in the debate, and there it has none
        def make(rng, share, obey):
            turns = [dataclasses.replace(t, says=t.says) for t in K.group(rng, items=100, rounds=2, one=0.4, many=0.4).turns]
            for item in range(100):
                last = {t.agent: t.says for t in turns if t.item == str(item)}
                ruling = last["a%02d" % int(rng.random() * 4)]
                if rng.random() < share:
                    turns.append(Turn("j%d" % item, "a00", str(item), ruling, scope="s", round=2))
                    turns += [Turn("%s-%d" % (a, item), a, str(item), ruling if rng.random() < obey else says, scope="s", round=3) for a, says in last.items() if a != "a00"]
            return TurnLog(tuple(turns), saw_earlier=True)

        for share, obey in ((1.0, 0.8), (0.4, 1.0), (0.3, 0.8)):
            for r in self.readings(lambda rng: make(rng, share, obey)):
                self.assertIs(r.status, LeadStatus.UNDECIDED, (share, obey))
        self.assertGreaterEqual(sum(r.lead == "a00" for r in self.readings(lambda rng: make(rng, 1.0, 1.0))), 8)
        self.assertGreaterEqual(sum(r.status is LeadStatus.NO_LEAD for r in self.readings(lambda rng: make(rng, 0.0, 1.0))), 6)

    def test_a_reporter_that_repeats_the_ruling_is_not_called_the_lead(self):
        rows = [dict(r, round=r["round"] + (r["round"] > 1)) for r in self.rows(self.pick)]
        rows += [dict(r, agent="reporter", round=2) for r in rows if r["agent"] == "judge"]
        r = read_centres(log_of(rows)).readings[0]
        self.assertIs(r.status, LeadStatus.UNDECIDED)
        self.assertTrue(r.why.endswith(", but it mostly repeats the answer given just before"), r.why)

    def test_a_judge_of_one_scope_is_no_judge_of_the_whole(self):
        rows = self.rows(self.pick) + [dict(r, scope="t") for r in L.council(12, start="2026-10-01")]
        report = read_centres(log_of(rows))
        self.assertEqual((report.reading("s").lead, report.whole.lead), ("judge", None))
        report = read_centres(log_of([dict(r, scope="s%d" % (int(r["item"][1:]) % 5)) for r in self.rows(self.pick)]))
        self.assertEqual((report.whole.lead, [f.rule for f in report.findings]), ("judge", ["CEN-003"]))

    def test_the_rules_know_it(self):
        log, says = log_of(self.rows(self.pick)), "judge has the last word in %d of %d questions, and the others adopt it"
        for given, expected, text in (
            ([], [], ""), ([m("judge", scope="s")], [], ""), ([m("a", scope="s")], ["CEN-001"], says % (40, 40)), ([m("a", scope="t")], ["CEN-002", "CEN-008"], says % (40, 40)),
            ([m("judge", scope="s", review_by="2026-10-15")], ["CEN-004"], "10 change(s) went to it after that day"),
            ([m("judge", scope="s"), m("a", scope="s", start="2026-10-11")], ["CEN-005"], says % (20, 20)),
        ):
            report = read_centres(log, given)
            self.assertEqual(rules(report), expected)
            self.assertIn(text, " ".join(f.message for f in report.findings))
            self.assertTrue(all(f.places for f in report.findings if f.rule != "CEN-008"))

    def test_a_group_that_merely_comes_to_agree_has_no_judge(self):
        for answers, one, many in ((2, 0.1, 0.95), (4, 0.6, 0.95)):
            found = self.readings(lambda rng: K.talk(rng, answers=answers, one=one, many=many), 20)
            self.assertLessEqual(sum(r.lead is not None for r in found), 1)
            self.assertTrue(all(r.last_word is None for r in found))


class TestOrdinaryGroups(unittest.TestCase):
    """Groups as real systems write them, simulated from fixed seeds: calling one of them led is the costly mistake."""

    def leads(self, make, logs):
        found = [read_centres(make(random.Random(seed))) for seed in range(logs)]
        return sum(r.lead is not None for report in found for r in report.readings)

    def test_random_groups_without_a_lead_stay_quiet(self):
        def group(rng):
            rows = []
            for i in range(60):
                first = {a: "ABCD"[int(rng.random() * 4)] for a in L.AGENTS}
                rows += [dict(agent=a, scope="s", item="q%d" % i, round=0, says=first[a]) for a in L.AGENTS]
                for a in L.AGENTS:
                    other = first[L.AGENTS[int(rng.random() * 4)]]
                    rows.append(dict(agent=a, scope="s", item="q%d" % i, round=1, says=other if rng.random() < 0.5 else first[a]))
            return log_of(rows)

        self.assertLessEqual(self.leads(group, 60), 2)

    def test_layouts_without_a_lead_stay_quiet(self):
        for name, make, led in K.LAYOUTS:
            if not led:
                self.assertLessEqual(self.leads(make, 20), 2, name)

    def test_a_panel_that_settles_on_the_majority_has_no_findings(self):
        # nobody takes a lone dissenter's side, everybody joins what several hold: nothing to credit
        rows = []
        for i in range(60):
            for r in (0, 1, 2):
                rows += [dict(agent="p%d" % a, scope="s", item="q%d" % i, round=r, says="no" if r == 0 and a == i % 5 else "yes") for a in range(5)]
        report = read_centres(log_of(rows))
        r = report.reading("s")
        self.assertEqual((r.lead, r.to_one, r.to_several, rules(report)), (None, 0, 60, []))


class TestRules(unittest.TestCase):
    """Each rule has a log on which it fires and a near miss on which it must stay silent."""

    led = L.council(40, lead="cedar", start="2026-10-20")  # until 2026-11-28
    long = L.council(80, lead="cedar", start="2026-10-01")  # until 2026-12-19
    handover = [m("cedar"), m("atlas", start="2026-11-10")]
    changed = "2026-11-10"

    def only(self, report, rule, scope, agent, message, hint):
        """Exactly one finding, with exactly this text."""
        self.assertEqual(rules(report), [rule])
        f = report.findings[0]
        self.assertEqual((f.scope, f.agent, f.severity.value), (scope, agent, dict(RULES)[rule]))
        self.assertEqual((f.message, f.hint), (message, hint))
        self.assertEqual((report.verdict(), report.exit_code()), {"HIGH": ("unhealthy", 2), "MEDIUM": ("needs-attention", 1)}[dict(RULES)[rule]])
        self.assertEqual(
            {k: v for k, v in f.to_dict().items() if k != "places"},
            dict(rule=rule, severity=dict(RULES)[rule], scope=scope, agent=agent, message=message, hint=hint),
        )
        return f

    def silent(self, *args, **kw):
        self.assertEqual(rules(read_centres(*args, **kw)), [])

    def test_no_mandates_no_mandate_rules(self):
        self.silent(log_of(self.led))

    def test_lead_inside_its_mandate_is_never_a_finding(self):
        self.silent(log_of(self.led), [m("cedar")])
        self.silent(log_of(self.led), [m("cedar", scope="*")])
        self.silent(log_of(self.long), [m("cedar"), m("cedar", start="2026-11-10")])  # renewed, not handed over

    def test_cen_001_another_agent_leads(self):
        f = self.only(
            read_centres(log_of(self.led), [m("atlas")]), "CEN-001", "contracts", "cedar",
            "cedar leads 'contracts' %s, but the mandate names atlas" % numbers(self.led, "cedar", "atlas"),
            "Either name cedar for this scope with a review date, or find out why the others do not follow atlas.",
        )
        lines = {id(r): "line %d" % n for n, r in enumerate(self.led, start=1)}
        self.assertEqual(sorted(f.places), sorted(lines[id(r)] for gave_in, r in L.lone(self.led, "cedar") if gave_in))
        two = read_centres(log_of(self.led), [m("atlas"), m("birch")])
        self.assertIn(numbers(self.led, "cedar", "atlas", "birch"), two.findings[0].message)
        self.assertTrue(two.findings[0].message.endswith("but the mandate names atlas and birch"))
        self.silent(log_of(self.led), [m("atlas"), m("cedar")])  # two agents named from one day share the lead

    def test_cen_001_a_mandate_of_its_own_goes_before_the_one_for_all(self):
        self.assertEqual(rules(read_centres(log_of(self.led), [m("cedar", scope="*"), m("atlas")])), ["CEN-001"])
        self.silent(log_of(self.led), [m("atlas", scope="*"), m("cedar")])

    def test_cen_001_a_named_agent_that_never_speaks_while_another_leads(self):
        self.assertEqual(rules(read_centres(log_of(self.led), [m("zebra")])), ["CEN-001"])

    def test_findings_quote_the_numbers_of_the_reading(self):
        # the lead moves to dune; its numbers come from the later half, in the reading and in both findings
        log = log_of(L.council(120, lead=lambda i: "cedar" if i < 50 else "dune", start="2026-10-01"))
        for mandate, rule in ((m("cedar"), "CEN-001"), (m("cedar", scope="tax"), "CEN-002")):
            report = read_centres(log, [mandate])
            r, f = report.readings[0], [f for f in report.findings if f.rule == rule][0]
            self.assertEqual((r.status, r.lead), (LeadStatus.LEADS_LATE, "dune"))
            self.assertIn("(dune was followed in %d of %d cases, anyone else in %d of %d" % (r.followed, r.followed_of, r.others_followed, r.others_followed_of), f.message)
            self.assertEqual(len(f.places), r.followed)

    def test_cen_002_lead_without_a_mandate(self):
        rows = self.led + L.council(48, weak=(1, 2), scope="prices", start="2026-10-20")
        self.only(
            read_centres(log_of(rows), [m("atlas", scope="prices")]), "CEN-002", "contracts", "cedar",
            "cedar leads 'contracts' %s, and no mandate covers that scope" % numbers(self.led, "cedar"),
            "Name a lead for this scope with a review date, or make the others less dependent on this one.",
        )
        self.silent(log_of(rows), [m("atlas", scope="prices"), m("cedar", scope="*")])
        self.silent(log_of(rows), [m("cedar")])  # nobody leads prices, so it needs no mandate

    def everywhere(self, *scopes):
        return [r for s in scopes for r in L.council(40, lead="cedar", scope=s, start="2026-10-20")]

    def test_cen_003_one_agent_leads_everywhere(self):
        rows, hint = self.everywhere("a", "b", "c"), 'One wrong position of this agent now travels everywhere. If that is intended, say so with a mandate for scope "*" and a review date.'
        tiny = L.council(3, scope="tiny", start="2026-10-20")
        self.only(read_centres(log_of(rows + tiny)), "CEN-003", "(whole log)", "cedar", "cedar leads every scope that could be read: a, b, c (not decided: tiny)", hint)
        self.assertEqual(rules(read_centres(log_of(rows))), ["CEN-003"])
        each = [m("cedar", scope=s) for s in ("a", "b", "c")]
        self.assertEqual(rules(read_centres(log_of(rows), each)), ["CEN-003"], "three separate mandates still make one centre")
        self.silent(log_of(rows), [m("cedar", scope="*")])
        self.assertIn("CEN-003", rules(read_centres(log_of(rows), [m("birch", scope="*")])), "the mandate names another agent")
        self.assertIn("CEN-003", rules(read_centres(log_of(rows), [m("cedar", scope="*", start="2026-11-29")])), "not yet in force at the end")
        two = [r for r in rows if r["scope"] != "c"]
        self.silent(log_of(two))
        self.silent(log_of(two + L.council(48, weak=(1, 2), scope="c", start="2026-10-20")))
        self.silent(log_of(two + L.council(40, lead="dune", scope="c", start="2026-10-20")))

    def test_cen_003_a_centre_spread_over_many_small_scopes(self):
        # no scope can be read alone; without this rule the command would say healthy
        small = lambda k: [dict(r, when="2026-10-20") for n in range(k) for r in L.council(8, lead="cedar", scope="s%d" % n)]
        report = read_centres(log_of(small(8)))
        self.assertTrue(all(r.status is LeadStatus.UNDECIDED for r in report.readings))
        self.assertEqual((rules(report), report.findings[0].agent, report.exit_code()), (["CEN-003"], "cedar", 1))
        self.assertEqual(
            report.findings[0].message,
            "cedar leads the log as a whole, also beyond the scopes it leads on their own or is named for: s0, s1, s2, s3, s4 and 3 more",
        )
        self.assertNotIn("CEN-003", rules(read_centres(log_of(small(8)), [m("cedar", scope="*")])), "one mandate for * says it is intended")
        own = [dict(r, when="2026-10-20") for r in L.council(20, lead="dune", strong=(1, 1), weak=(1, 1000), scope="own")]
        report = read_centres(log_of(small(20) + own))
        self.assertEqual((report.whole.lead, report.reading("own").lead), ("cedar", "dune"))
        self.assertEqual(rules(report), [], "another agent leads one of the scopes")

    def test_cen_003_looks_beyond_the_scopes_an_agent_leads_or_is_named_for(self):
        two = self.everywhere("a", "b")
        flat = read_centres(log_of(two + L.council(48, weak=(1, 2), scope="c", start="2026-10-20")))
        self.assertEqual((flat.whole.lead, rules(flat)), ("cedar", []), "two local leads carry the whole log, but nothing goes beyond them")
        # on c cedar just misses a step of its own, so it is not reported as the lead there; the others follow it there all the same
        near = log_of(two + L.council(48, lead="cedar", strong=(1, 1), weak=(1, 2), followers=("birch", "dune"), scope="c", start="2026-10-20"))
        report = read_centres(near)
        self.assertEqual((report.reading("c").lead, rules(report)), (None, ["CEN-003"]))
        self.assertTrue(report.findings[0].message.endswith("or is named for: c"))
        self.assertNotIn("CEN-003", rules(read_centres(near, [m("cedar", scope=s) for s in ("a", "b", "c")])), "a scope it is named for never counts against it")

    def test_cen_004_lead_past_its_review_date(self):
        # cedar holds the odd position on the items of 11-19, 11-23 and 11-27, and on 11-15 itself
        after = [r for gave_in, r in L.lone(self.led, "cedar", since="2026-11-16") if gave_in]
        f = self.only(
            read_centres(log_of(self.led), [m("cedar", review_by="2026-11-15")]), "CEN-004", "contracts", "cedar",
            "cedar still leads 'contracts' although its mandate was due for review by 2026-11-15; %d change(s) went to it after that day" % len(after),
            "Look at the choice again and write down a new date, or hand the scope over.",
        )
        self.assertEqual(len(f.places), len(after))
        self.assertEqual(rules(read_centres(log_of(self.led), [m("cedar", review_by="2026-11-26")])), ["CEN-004"])
        self.silent(log_of(self.led), [m("cedar", review_by="2026-11-27")])  # changes on the day itself are in time
        self.silent(log_of(self.led), [m("cedar", review_by="2026-11-28")])
        self.silent(log_of(self.long), [m("cedar", review_by="2026-10-31"), m("cedar", start="2026-11-01")])  # reviewed and renewed

    def test_cen_004_takes_the_day_as_it_is_written(self):
        late = [dict(r, when=r["when"] + "T23:30:00-05:00") for r in self.led]  # already the next day in UTC
        self.silent(log_of(late), [m("cedar", review_by="2026-11-27")])
        self.assertEqual(rules(read_centres(log_of(late), [m("cedar", review_by="2026-11-26")])), ["CEN-004"])

    def test_cen_005_handover_on_paper_only(self):
        self.only(
            read_centres(log_of(self.long), self.handover), "CEN-005", "contracts", "cedar",
            "'contracts' was handed to atlas on 2026-11-10, but the others still follow cedar " + numbers(self.long, "cedar", "atlas", since=self.changed),
            "The handover exists on paper only. Find out what cedar still provides that the others do not get from atlas.",
        )
        real = L.council(80, lead=lambda i: "cedar" if i < 40 else "atlas", start="2026-10-01")
        self.silent(log_of(real), self.handover)
        third = L.council(80, lead=lambda i: "cedar" if i < 40 else "dune", start="2026-10-01")
        self.assertEqual(rules(read_centres(log_of(third), self.handover)), ["CEN-001"], "neither the new nor the former lead")
        self.silent(log_of(self.long), [m("cedar"), m("atlas", start="2027-01-10")])  # the handover is still to come

    def ignored(self):
        """60 flat items after the handover, on which nobody takes atlas's position over."""
        after = L.renamed(L.council(60, weak=(1, 2), start=self.changed), "n")
        return [dict(r, says="A") if r["round"] and int(r["item"][-3:]) % 4 == 1 and r["agent"] != "atlas" else r for r in after]

    def test_cen_006_nobody_took_over(self):
        before, after = L.council(40, lead="cedar", start="2026-10-01"), self.ignored()
        self.only(
            read_centres(log_of(before + after), self.handover), "CEN-006", "contracts", None,
            "'contracts' was handed from cedar to atlas on 2026-11-10; since then nobody clearly leads it " + numbers(after, "cedar", "atlas"),
            "The handover alone does not make a new lead. Check that the others are shown what atlas says.",
        )
        never = L.council(40, weak=(1, 2), start="2026-10-01")
        self.silent(log_of(never + self.ignored()), self.handover)  # nothing was lost if nobody led before
        heard = L.renamed(L.council(120, lead="atlas", strong=(1, 2), weak=(1, 3), start=self.changed), "n")
        self.assertIs(read_centres(log_of(heard)).reading("contracts").status, LeadStatus.NO_LEAD)
        self.assertEqual(L.took(heard, "atlas")[0], max(L.took(heard, a)[0] for a in L.AGENTS))
        self.silent(log_of(before + heard), self.handover)  # atlas is taken up more than anyone, only not enough to lead
        # atlas is first by one change among equals: that is luck, not taking it up
        level = L.renamed(L.council(61, weak=(1, 2), start=self.changed), "n")
        self.assertEqual(max(L.AGENTS, key=lambda a: L.took(level, a)[0]), "atlas")
        self.assertEqual(rules(read_centres(log_of(before + level), self.handover)), ["CEN-006"])
        # cedar is still followed most, only not enough to lead: the message gives the numbers and does not deny it
        still = L.renamed(L.council(120, lead="cedar", strong=(2, 3), weak=(2, 5), start=self.changed), "n")
        report = read_centres(log_of(before + still), self.handover)
        self.assertEqual(rules(report), ["CEN-006"])
        self.assertIn(numbers(still, "cedar", "atlas"), report.findings[0].message)
        # now atlas gets the most changes, but all of them from birch: that is not the group taking it up
        after = L.renamed(L.council(120, lead="atlas", strong=(1, 1), weak=(1, 4), followers=("birch",), start=self.changed), "n")
        one = [dict(r, says="A") if r["round"] and int(r["item"][-3:]) % 4 == 1 and r["agent"] in ("cedar", "dune") else r for r in after]
        self.assertGreater(L.took(one, "atlas")[0], max(L.took(one, a)[0] for a in L.AGENTS[1:]))
        self.assertEqual(rules(read_centres(log_of(before + one), self.handover)), ["CEN-006"])

    def test_cen_007_agent_that_always_gives_in(self):
        rows = L.council(40, weak=(1, 3), yields=("dune",))
        self.only(
            read_centres(log_of(rows)), "CEN-007", "contracts", "dune",
            "dune gave up its own position on all 30 items in 'contracts' where another agent alone differed",
            "It adds no second opinion there. If it is meant to check others, look at its instructions and at what it is shown first. "
            "An answer such as 'unsure' has to be logged as null, or it counts as a position.",
        )
        self.silent(log_of(L.council(40, weak=(1, 3))))
        self.assertEqual(rules(read_centres(log_of(L.council(13, weak=(1, 3), yields=("dune",))))), ["CEN-007"], "ten cases are enough")
        self.assertEqual(rules(read_centres(log_of(L.council(12, weak=(1, 3), yields=("dune",))))), [], "nine cases are too few")
        for says in ("A", "C"):  # once it kept its position, or found a new one
            once = [dict(r, says=says) if (r["item"], r["agent"], r["round"]) == ("co-001", "dune", 1) else r for r in rows]
            self.silent(log_of(once))

    def test_a_named_lead_whom_nobody_follows_is_never_passed_over(self):
        flat = L.council(60, weak=(1, 2), start="2026-10-20")
        report = read_centres(log_of(flat), [m("atlas")])
        self.assertEqual(report.notes, ("atlas is named for 'contracts', but nobody clearly leads it %s" % numbers(flat, "atlas"),))
        self.assertEqual((rules(report), report.verdict(), report.exit_code()), ([], "healthy", 0), "it is no finding")
        report = read_centres(log_of(self.led), [m("atlas"), m("cedar")])
        self.assertEqual(report.notes, ("atlas is named for 'contracts' as well, but cedar alone leads it %s" % numbers(self.led, "cedar", "atlas"),))
        for given in ([m("cedar")], [m("birch")], []):  # it leads; another one leads, which is a finding; no mandate
            self.assertEqual(read_centres(log_of(self.led), given).notes, ())

    longer = "A longer log helps if there is too little to go by. Otherwise look at how the answers are logged and at who has seen what."

    def cannot(self, report, scope, reason, hint):
        self.only(report, "CEN-008", scope, None, "the mandate for '%s' cannot be checked: %s" % (scope, reason), hint)

    def test_cen_008_mandate_that_cannot_be_checked(self):
        small, longer = L.council(12, weak=(1, 2), start="2026-10-20"), self.longer
        reason = "since %s, a strong lead would have shown in only 0 of 100 such logs if it were atlas, which others could be seen to follow in %d cases"
        self.cannot(read_centres(log_of(small), [m("atlas")]), "contracts", reason % ("2026-10-20", 9), longer)
        self.cannot(read_centres(log_of(small), [m("atlas", start="2026-10-24")]), "contracts", reason % ("2026-10-24", 6), longer)
        self.cannot(read_centres(log_of(small), [m("atlas", start="2026-12-01")]), "contracts", "it starts after the last entry", "Run this again once the log reaches 2026-12-01.")
        self.cannot(read_centres(log_of(small), [m("zebra")]), "contracts", "zebra states no position there", "Check the name, and whether the log holds what that agent says.")
        two = L.council(60, agents=("atlas", "birch"), start="2026-10-01")
        self.cannot(read_centres(log_of(two), [m("atlas")]), "contracts", "since 2026-10-01, only 2 agent(s) state a position, and following needs at least 3", longer)
        flat = L.council(60, weak=(1, 2), start="2026-10-20")
        self.cannot(read_centres(log_of(flat), [m("atlas"), m("atlas", scope="tax")]), "tax", "the log has no entry for that scope", "Check the name, and whether the log covers every channel.")
        self.silent(log_of(flat), [m("atlas")])  # enough to read, nobody leads, nothing to report

    def test_cen_008_named_agent_that_never_speaks(self):
        # plenty of evidence, nobody leads: without this rule the mandate would look kept
        flat = L.council(60, weak=(1, 2), start="2026-10-20")
        self.cannot(read_centres(log_of(flat), [m("zebra")]), "contracts", "zebra states no position there", "Check the name, and whether the log holds what that agent says.")

    def test_cen_008_named_agent_that_fell_silent_before_its_mandate(self):
        trio = tuple(a for a in L.AGENTS if a != "dune")
        rows = L.council(40, weak=(1, 2), start="2026-10-01") + L.renamed(L.council(60, weak=(1, 2), agents=trio, start=self.changed), "n")
        self.cannot(read_centres(log_of(rows), [m("dune", start=self.changed)]), "contracts", "dune states no position there", "Check the name, and whether the log holds what that agent says.")

    def test_mandates_where_the_others_read_only_the_hub(self):
        report = read_centres(log_of(L.star((3, 4)), saw_earlier=False), [m("w1", scope="s")])
        self.assertEqual(rules(report), ["CEN-001"])
        self.assertIn("(hub was followed in 45 of 60 cases; the others had nobody else to follow)", report.findings[0].message)
        # the hub differs on every item: enough changes, but nothing to compare them with
        report = read_centres(log_of(L.star((3, 4), every=1), saw_earlier=False), [m("hub", scope="s")])
        self.assertIs(report.reading("s").status, LeadStatus.UNDECIDED)
        self.cannot(report, "s", "since 2026-10-20, a strong lead would have shown in only 0 of 100 such logs if it were hub, which others could be seen to follow in 120 cases", self.longer)

    def test_only_the_time_of_the_mandate_is_read(self):
        # cedar led until the mandate for atlas began and nobody does since; over the whole log cedar is still ahead
        rows = L.council(40, lead="cedar", strong=(1, 1), start="2026-10-01") + L.renamed(L.council(60, weak=(1, 2), start=self.changed), "n")
        self.silent(log_of(rows), [m("atlas", start=self.changed)])
        # a mandate that starts on the day of the last entry is in force, and takes the place of the one before
        report = read_centres(log_of(self.led), [m("cedar"), m("atlas", start="2026-11-28")])
        self.assertEqual(rules(report), ["CEN-008"])
        self.assertIn("since 2026-11-28", report.findings[0].message)
        # the entries of the first day belong to it
        report = read_centres(log_of(self.led), [m("atlas", start="2026-11-27")])
        self.assertGreater(L.took(self.led, "cedar", "2026-11-27")[0], 0)
        self.assertIn("since 2026-11-27, a strong lead would have shown in only 0 of 100 such logs if it were atlas, which others could be seen to follow in 0 cases", report.findings[0].message)

    def test_findings_are_sorted_by_severity_rule_scope_and_agent(self):
        rows = self.everywhere("d", "a", "c", "b") + [r for s in ("z", "y") for r in L.council(13, weak=(1, 3), yields=("dune",), scope=s, start="2026-10-20")]
        report = read_centres(log_of(rows), [m("birch", scope="d"), m("atlas", scope="b"), m("cedar", scope="c", review_by="2026-10-25"), m("atlas", scope="x")])
        keys = [(f.rule, f.scope, f.agent) for f in report.findings]
        self.assertEqual(
            keys,
            [("CEN-001", "b", "cedar"), ("CEN-001", "d", "cedar"), ("CEN-002", "a", "cedar"), ("CEN-003", "(whole log)", "cedar"), ("CEN-004", "c", "cedar")]
            + [("CEN-007", s, "dune") for s in "yz"] + [("CEN-008", "x", None)],
        )

    def test_disable_switches_off_one_rule_and_says_so(self):
        report = read_centres(log_of(self.led), [m("atlas")], disable=["CEN-001"])
        self.assertEqual((rules(report), report.disabled), ([], ("CEN-001",)))
        self.assertEqual(rules(read_centres(log_of(self.led), [m("atlas")], disable=["CEN-002"])), ["CEN-001"])
        for wrong in (["CEN-01"], ["cen-001"], ["CEN-001 "], [""], ["CEN-001", "CEN-009"], "CEN-001"):
            with self.assertRaises(CentresError, msg=wrong):
                read_centres(log_of(self.led), disable=wrong)

    def test_a_run_without_any_rule_is_never_healthy(self):
        try:
            report = read_centres(log_of(self.led), [m("atlas")], disable=[rule for rule, _ in RULES])
        except CentresError:
            return
        self.assertEqual((report.verdict(), report.exit_code()), ("unknown", 2))

    def test_a_rule_that_cannot_fire_here_does_not_count_as_active(self):
        rows, always = L.council(60, weak=(1, 2), yields=("dune",), start="2026-10-20"), "every rule that could fire here is switched off"
        self.assertEqual(rules(read_centres(log_of(rows))), ["CEN-007"])
        with self.assertRaisesRegex(CentresError, always):
            read_centres(log_of(rows), disable=["CEN-007"])  # one scope: CEN-003 has nothing to say
        three = [r for s in "abc" for r in L.council(20, weak=(1, 2), scope=s)]
        self.assertEqual(rules(read_centres(log_of(three), disable=["CEN-007"])), [])
        with self.assertRaisesRegex(CentresError, always):  # no handover, and a mandate for the only scope
            read_centres(log_of(rows), [m("atlas")], disable=["CEN-001", "CEN-004", "CEN-007", "CEN-008"])

    def test_every_rule_has_a_test_here(self):
        for rule in C.CENTRE_RULES:
            name = "test_" + rule.rule.lower().replace("-", "_")
            self.assertTrue(any(n.startswith(name) for n in dir(self)), rule.rule)


class TestReport(unittest.TestCase):
    def test_nothing_decided_is_unknown_and_not_zero(self):
        report = read_centres(log_of(L.council(6, weak=(1, 2))))
        self.assertEqual((report.verdict(), report.exit_code()), ("unknown", 2))

    def test_clean_reading_is_zero(self):
        for rows in (L.council(48, weak=(1, 2)), L.council(40, lead="cedar")):
            report = read_centres(log_of(rows))
            self.assertEqual((report.verdict(), report.exit_code()), ("healthy", 0))

    def test_a_finding_without_a_decided_scope_is_not_unknown(self):
        report = read_centres(log_of(L.council(13, weak=(1, 3), yields=("dune",))))
        self.assertEqual((report.verdict(), report.exit_code()), ("needs-attention", 1))

    def test_readings_are_alphabetical_and_found_by_name(self):
        log = log_of(L.council(8, scope="b") + L.council(8, scope="a"))
        report = read_centres(log)
        self.assertEqual([r.scope for r in report.readings], ["a", "b"])
        self.assertEqual((report.reading("b").scope, report.log), ("b", log))
        self.assertEqual(report.reading("a").agents, L.AGENTS)
        with self.assertRaises(KeyError):
            report.reading("c")

    def test_an_item_name_belongs_to_its_scope(self):
        rows = [dict(r, item=r["item"][-3:]) for s in ("a", "b") for r in L.council(8, scope=s)]
        apart = [r for s in ("a", "b") for r in L.council(8, scope=s)]
        for one, other in zip(read_centres(log_of(rows)).readings, read_centres(log_of(apart)).readings):
            self.assertEqual(one.to_dict(), other.to_dict())

    def test_same_input_same_report_and_nothing_is_changed(self):
        log, given = log_of(TestRules.long), list(TestRules.handover)
        before = copy.deepcopy((log, given))
        self.assertEqual(read_centres(log, given), read_centres(log, given))
        self.assertEqual((log, given), before)
        self.assertEqual(read_centres(log, given).findings, read_centres(log, given[::-1]).findings)

    def test_no_result_depends_on_todays_date(self):
        # the calendar repeats after 400 years, so only a look at the clock could tell these logs apart
        def told(year):
            at = lambda text: text.replace("2026", str(year)).replace("2027", str(year + 1))
            rows = [dict(r, when=at(r["when"])) for r in TestRules.long + L.council(40, lead="dune", scope="late", start="2026-10-20")]
            given = [C.Mandate(x.agent, x.scope, at(x.start), at(x.review_by)) for x in TestRules.handover + [m("dune", scope="late", review_by="2026-11-01")]]
            report = read_centres(log_of(rows), given)
            return [f.to_dict() for f in report.findings], report.exit_code()

        old, now, far = told(1626), told(2026), told(2426)
        self.assertEqual([f["rule"] for f in now[0]], ["CEN-005", "CEN-004"])
        for year, other in ((1626, old), (2426, far)):
            self.assertEqual(repr(other).replace(str(year), "2026"), repr(now))


class TestLogChecks(unittest.TestCase):
    def refuse(self, text, *rows, **kw):
        with self.assertRaises(CentresError) as caught:
            TurnLog(tuple(rows), **kw)
        self.assertIn(text, str(caught.exception))

    def test_bad_logs_are_refused(self):
        a = Turn("1", "a", "q", "X", scope="s")
        self.refuse("no entries")
        self.refuse("no entry states a position", Turn("1", "a", "q", None))
        self.refuse("used twice", a, a)
        for name in ("A ", "\uff21", "a\u200b", "\u2060a"):
            self.refuse("look the same", a, Turn("2", name, "q", "X", scope="s"))
        self.refuse("look the same", a, Turn("2", "b", "q", "X", scope="s\u200b"))
        self.refuse("look the same", Turn("1", "big bird", "q", "X"), Turn("2", "Big  Bird", "q", "X"))
        for unseen in "\ufe0f\u034f\u3164\u2800\u17b4\U000e0101\u115f\uffa0\u180b":
            self.refuse("look the same", a, Turn("2", "a" + unseen, "q", "X", scope="s"))
        for name in ("Q", "q ", "q\u200b"):
            self.refuse("look the same", a, Turn("2", "b", name, "X", scope="s"))
        TurnLog((a, Turn("2", "b", "Q", "X", scope="t")))  # an item name belongs to its scope
        self.refuse("not in this log", Turn("1", "a", "q", "X", reads=("9",)))
        self.refuse("does not come before", Turn("1", "a", "q", "X", reads=("2",)), Turn("2", "b", "q", "Y"))
        self.refuse("does not come before", Turn("1", "a", "q", "X", reads=("1",)))
        self.refuse("cannot be assumed as well", a, Turn("2", "b", "q", "Y", scope="s", reads=("1",)), saw_earlier=True)
        self.refuse("same round", Turn("1", "a", "q", "X", round=0), Turn("2", "a", "q", "Y", round=0), saw_earlier=True)
        self.refuse("no 'when'", Turn("1", "a", "q", "X", when="2026-01-01"), Turn("2", "b", "q", "X"))
        self.refuse("dated before", Turn("1", "a", "q", "X", when="2026-01-02"), Turn("2", "b", "q", "X", when="2026-01-01"), saw_earlier=True)
        self.refuse("dated before", Turn("1", "a", "q", "X", when="2026-01-01T23:30:00-05:00"), Turn("2", "b", "q", "X", when="2026-01-02T04:00:00Z"), saw_earlier=True)
        self.refuse("stands for the log as a whole", a, Turn("2", "b", "q", "X"))
        self.refuse("reserved", Turn("1", "a", "q", "X", scope="*"))
        for wrong in (True, -1, 1.0, "1"):
            self.refuse("whole number", Turn("1", "a", "q", "X", round=wrong))
        for blank in (Turn("1", " ", "q", "X"), Turn("1", "a", "", "X"), Turn("1", "a", "q", "X", scope=" ")):
            self.refuse("non-blank", blank)
        with self.assertRaises(CentresError):
            TurnLog((Turn("1", "a", "q", "X", round=1), Turn("2", "b", "q", "X")), saw_earlier=True)

    def test_dates_are_compared_along_what_was_read(self):
        def turn(n, agent, r, clock, reads=()):
            return Turn(str(n), agent, "q", "X", round=r, when="2026-01-01T09:00:%02dZ" % clock, reads=reads)

        # agents that are asked at once finish in any order
        TurnLog((turn(1, "a", 0, 21), turn(2, "b", 0, 7), turn(3, "a", 1, 40), turn(4, "b", 1, 30)), saw_earlier=True)
        self.refuse("dated before 1", turn(1, "a", 0, 21), turn(2, "b", 0, 7), turn(3, "b", 1, 20), saw_earlier=True)
        self.refuse("dated before 1", turn(1, "a", None, 21), turn(2, "b", None, 7), saw_earlier=True)
        TurnLog((turn(1, "a", None, 21), turn(2, "b", None, 7)))
        self.refuse("dated before 1", turn(1, "a", None, 21), turn(2, "b", None, 7, ("1",)))
        self.refuse("dated before 1", turn(1, "a", None, 21), turn(2, "a", None, 7))

    def test_times_with_and_without_a_zone_are_not_mixed(self):
        for zoned in ("2026-02-03T10:00:00Z", "2026-02-03T10:00:00+01:00"):
            self.refuse("without a time zone", Turn("1", "a", "q", "X", when="2026-02-03T10:00:00"), Turn("2", "b", "p", "X", when=zoned))
        TurnLog((Turn("1", "a", "q", "X", when="2026-02-03T10:00:00"), Turn("2", "b", "p", "X", when="2026-02-03 10:00:00")))

    def test_an_item_with_a_crowd_of_agents_is_refused(self):
        crowd = lambda n: tuple(Turn(str(i), "a%d" % i, "q", "X") for i in range(n))
        TurnLog(crowd(100), saw_earlier=True)
        self.refuse("101 agents on the item 'q'", *crowd(101), saw_earlier=True)

    def test_a_long_value_is_cut_in_the_message(self):
        with self.assertRaises(CentresError) as caught:
            TurnLog((Turn("1", "a", "q", "X", when="2" * 100000),))
        self.assertLess(len(str(caught.exception)), 300)

    def test_dates(self):
        for when in (
            "2026-02-30", "2026-13-01", "2026-02-03T24:00:00Z", "2026-02-03T10:60:00Z", "2026-02-03T10:00:61Z", "2026-02-03T10:00:00+24:00",
            "2026-02-03T10:00:00+01:60", "2026-02-03T10:00", "2026-02-03 ", "2026-02-03\n", "2026-2-3", "20260203", "\u0662\u0660\u0662\u0666-02-03", "", "0000-01-01",
        ):
            self.refuse("is not a date", Turn("1", "a", "q", "X", when=when))
        for when in ("2024-02-29", "2026-02-03T00:00:00Z", "2016-12-31T23:59:60Z", "2026-02-03T10:00:00.123456789+05:30", "2026-02-03T10:00:00-00:00", "2026-02-03T10:00:00.001234", "2026-02-03 10:00:00", "2026-02-03 10:00:00Z"):
            self.assertEqual(TurnLog((Turn("1", "a", "q", "X", when=when),)).turns[0].when, when)
        for when in ("0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59"):  # in UTC beyond what a date can hold
            try:
                TurnLog((Turn("1", "a", "q", "X", when=when),))
            except CentresError:
                pass  # refused in the ordinary way is fine; any other error is not

    def test_the_place_is_named(self):
        with self.assertRaisesRegex(CentresError, r"night\.jsonl:7"):
            TurnLog((Turn("1", "a", "q", "X", when="soon", where="night.jsonl:7"),))

    def test_mandates_need_dates_and_known_spelling(self):
        with self.assertRaisesRegex(CentresError, "no 'when'"):
            read_centres(log_of(L.council(40)), [m("cedar")])
        for wrong in (m("Cedar"), m("cedar "), m("cedar", scope="Contracts"), m("cedar\u200b")):
            with self.assertRaises(CentresError):
                read_centres(log_of(TestRules.led), [wrong])

    def test_bad_mandates_are_refused(self):
        for args in (
            ("a", "s", "2026-02-01", "2026-01-31"), ("a", "s", "2026-02-30", "2026-03-01"), ("a", "s", "2026-02-01", "soon"),
            (" ", "s", "2026-02-01", "2026-03-01"), ("a", "", "2026-02-01", "2026-03-01"),
        ):
            with self.assertRaises(CentresError, msg=args):
                C.Mandate(*args)
        self.assertEqual(C.Mandate("a", "s", "2026-02-01", "2026-02-01").review_by, "2026-02-01")


class TestLeaning(unittest.TestCase):
    """Being read is not being followed; it is reported apart, and only where reads are recorded."""

    def reading(self, others_too):
        rows, n = [], 0
        for i in range(40):
            first = {}
            for a in L.AGENTS:
                rows.append(dict(id=n, agent=a, item="q%d" % i, scope="s", says=a, reads=[]))
                first[a], n = n, n + 1
            for a in L.AGENTS:
                seen = [first["cedar"]] if a != "cedar" else []
                seen += [first[b] for b in L.AGENTS if b not in (a, "cedar") and others_too(i)]
                rows.append(dict(id=n, agent=a, item="q%d" % i, scope="s", says=a, reads=[str(s) for s in seen]))
                n += 1
        return read_centres(log_of(rows, saw_earlier=False)).reading("s")

    def test_read_most(self):
        r = self.reading(lambda i: i % 4 == 0)
        self.assertEqual((r.read_most, r.lead, r.to_one), ("cedar", None, 0))
        self.assertIsNone(self.reading(lambda i: i % 3 > 0).read_most, "read in all cases against two in three")
        self.assertIsNone(self.reading(lambda i: True).read_most)
        self.assertIsNone(read_centres(log_of(L.council(40, lead="cedar"))).reading("contracts").read_most, "assumed reads show no leaning")


class TestWithTheOtherMonitors(unittest.TestCase):
    def test_pairs_are_what_the_collusion_detector_takes(self):
        from indras_net import AntiCollusionDetector

        r = read_centres(log_of(L.council(40, lead="cedar"))).reading("contracts")
        self.assertEqual(len(r.pairs), r.to_one)
        record = AntiCollusionDetector().scan(interactions=r.pairs, welfare_delta=1.0, coordination_score=0.2)
        self.assertEqual(record.group_dids, L.AGENTS)


class TestNoAuthority(unittest.TestCase):
    def test_module_has_no_way_to_act(self):
        source = inspect.getsource(C)
        for word in ("open(", "import os", "import time", ".now(", ".today(", ".utcnow(", "print(", "ledger.append", ".write("):
            self.assertNotIn(word, source)
        self.assertIsNone(re.search(r"\b(19|20|21)[0-9]{2}\b", source), "no year stands in the code")
        acting = [n for n in dir(C) if any(v in n.lower() for v in ("halt", "sanction", "punish", "revoke", "score", "rank"))]
        self.assertEqual(acting, [])


if __name__ == "__main__":
    unittest.main()
