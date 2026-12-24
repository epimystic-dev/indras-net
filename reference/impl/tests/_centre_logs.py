# SPDX-License-Identifier: Apache-2.0
"""Logs with a known answer for the ``centres`` tests. No randomness: every follow is planted.

On each item one agent (in turn) holds a position of its own and the others share one. In the second round each
of the others either takes the odd position over or keeps its own, at the planted rate.

The second half of this file reads a log once more, by its own slow and simple way: every probability is a fraction,
every "had read" is worked out again from the entries. ``test_centres`` compares it with the package.
"""
from __future__ import annotations

import collections
import contextlib
import datetime
import fractions
import io
import json
import math
import os
import shutil
import tempfile
import typing
import unittest

from indras_net.centres import Mandate, Turn, TurnLog
from indras_net.cli import main

AGENTS = ("atlas", "birch", "cedar", "dune")


class Spread:
    """Says yes in ``part`` of every ``whole`` cases of a pair, evenly spread; each pair starts at another point."""

    def __init__(self) -> None:
        self.n: typing.Dict[typing.Tuple[int, int], int] = {}

    def __call__(self, follower: int, odd: int, part: int, whole: int) -> bool:
        n = self.n[follower, odd] = self.n.get((follower, odd), 2 * follower + 3 * odd) + 1
        return n * part // whole > (n - 1) * part // whole


def council(
    items: int,
    *,
    lead: typing.Union[None, str, typing.Callable[[int], typing.Optional[str]]] = None,
    strong: typing.Tuple[int, int] = (3, 4),
    weak: typing.Tuple[int, int] = (1, 6),
    scope: str = "contracts",
    agents: typing.Tuple[str, ...] = AGENTS,
    start: typing.Optional[str] = None,
    followers: typing.Optional[typing.Sequence[str]] = None,
    yields: typing.Sequence[str] = (),
) -> typing.List[dict]:
    """Rows of a log. ``lead``: whose odd positions are taken over at rate ``strong``; everyone else's at ``weak``."""
    rows: typing.List[dict] = []
    says_yes = Spread()
    for i in range(items):
        odd = agents[i % len(agents)]
        leader = lead(i) if callable(lead) else lead
        base = {"scope": scope, "item": "%s-%03d" % (scope[:2], i + 1)}
        if start is not None:
            base["when"] = (datetime.date.fromisoformat(start) + datetime.timedelta(days=i)).isoformat()
        for r in (0, 1):
            for a in agents:
                position = "B" if a == odd else "A"
                if r and a != odd:
                    follows = odd == leader and (followers is None or a in followers)
                    part, whole = (1, 1) if a in yields else (strong if follows else weak)
                    if says_yes(agents.index(a), agents.index(odd), part, whole):
                        position = "B"
                rows.append(dict(base, agent=a, round=r, says=position))
    return rows


def write(path: str, rows: typing.Iterable[dict]) -> str:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
    return path


def example_rows() -> typing.List[dict]:
    """The committed example: the others follow cedar on 'contracts' before and after the scope is handed to atlas;
    nobody leads 'prices'; 'tax' is too small to read."""
    rows = council(40, lead="cedar", start="2026-10-20")
    rows += council(40, weak=(1, 2), scope="prices", start="2026-10-20")
    rows += council(3, weak=(1, 2), scope="tax", start="2026-11-02")
    return sorted(rows, key=lambda r: (r["when"], r["scope"], r["round"]))


EXAMPLE_MANDATES = {
    "mandates": [
        {"agent": "cedar", "scope": "contracts", "from": "2026-10-01", "review_by": "2026-12-31"},
        {"agent": "atlas", "scope": "contracts", "from": "2026-11-09", "review_by": "2027-02-15"},
    ]
}


# -- from rows to logs ----------------------------------------------------


def log_of(rows: typing.Iterable[dict], saw_earlier: bool = True) -> TurnLog:
    """The rows as a ``TurnLog``, without a file; the place of a row is ``line N``."""
    return TurnLog(
        tuple(
            Turn(id=str(r.get("id", "#%d" % n)), agent=r["agent"], item=r["item"], says=r["says"], scope=r["scope"],
                 round=r.get("round"), when=r.get("when"), reads=tuple(r.get("reads", ())), where="line %d" % n)
            for n, r in enumerate(rows, start=1)
        ),
        saw_earlier=saw_earlier,
    )


def mandate(agent: str, scope: str = "contracts", start: str = "2026-10-01", review_by: str = "2027-12-31") -> Mandate:
    return Mandate(agent, scope, start, review_by)


def renamed(rows: typing.Iterable[dict], prefix: str) -> typing.List[dict]:
    """The same rows on other items, so that two planted logs can be put one after the other."""
    return [dict(r, item=prefix + r["item"]) for r in rows]


def with_recorded_reads(rows: typing.Iterable[dict]) -> typing.List[dict]:
    """The same log without rounds: every second statement names the first statements it had been shown."""
    out: typing.List[dict] = []
    first: typing.Dict[typing.Tuple[str, str], typing.List[str]] = {}
    for n, r in enumerate(rows):
        key = (r["scope"], r["item"])
        out.append(dict({k: v for k, v in r.items() if k != "round"}, id="m%d" % n, reads=list(first.get(key, [])) if r["round"] else []))
        if not r["round"]:
            first.setdefault(key, []).append("m%d" % n)
    return out


def star(rate: typing.Tuple[int, int], items: int = 40, every: int = 2) -> typing.List[dict]:
    """The hub reads three workers and they read only the hub; it differs on every second item (or on all of them)."""
    says_yes, out = Spread(), []
    names = ("hub", "w1", "w2", "w3")
    for i in range(items):
        differs = i % every == every - 1
        base = {"scope": "s", "item": "i%03d" % i, "when": "2026-10-20"}
        first = {a: "B" if a == "hub" and differs else "A" for a in names}
        out += [dict(base, id="%d %s 0" % (i, a), agent=a, says=says, reads=[]) for a, says in first.items()]
        for n, a in enumerate(names):
            shown = ["hub"] if a != "hub" else ["w1", "w2", "w3"]
            says = "B" if a != "hub" and differs and says_yes(n, 0, *rate) else first[a]
            out.append(dict(base, id="%d %s 1" % (i, a), agent=a, says=says, reads=["%d %s 0" % (i, b) for b in shown]))
    return out


def lone(rows: typing.Iterable[dict], holder: str, since: str = "") -> typing.List[typing.Tuple[bool, dict]]:
    """For a two-round council: every second statement made while ``holder`` alone differed, and whether it gave in."""
    rows = [r for r in rows if r.get("when", "") >= since]
    odd = {(r["scope"], r["item"]): r["agent"] for r in rows if r["round"] == 0 and r["says"] == "B"}
    return [(r["says"] == "B", r) for r in rows if r["round"] == 1 and r["agent"] != holder and odd[r["scope"], r["item"]] == holder]


def took(rows: typing.Iterable[dict], holder: str, since: str = "") -> typing.Tuple[int, int]:
    found = lone(rows, holder, since)
    return sum(gave_in for gave_in, _ in found), len(found)


# -- a second reading, written from the description and not from the code -----


_SEVERAL, _NEW = object(), object()
_Case = collections.namedtuple("_Case", "order scope agent alone several went opposed resisted")
# an agent answered after all the others had, alone, and one of them answered again
_Last = collections.namedtuple("_Last", "scope agent outside repeats differed adopted")
_ties: typing.List[fractions.Fraction] = []


def _below(value: fractions.Fraction, limit: fractions.Fraction) -> bool:
    """Exactly on the limit the package may round either way, so that is written down."""
    if value == limit and limit:
        _ties.append(value)
    return value < limit


def _known(entries, sees, upto):
    """The last stated entry of every other agent, among all that the author of entry ``upto`` had read by then."""
    me, last = entries[upto].agent, {}
    for j in range(upto + 1):
        if entries[j].agent == me:
            for i in sees[j]:
                if entries[i].agent != me and entries[i].says is not None:
                    last[entries[i].agent] = max(i, last.get(entries[i].agent, -1))
    return last


def _origin_and_offers(entries, n, sees, origin):
    """The position before entry ``n``, what its author could change to ({position: agent or _SEVERAL}), and which of
    these positions it had already read when it last spoke, without changing to them."""
    mine = [j for j in range(n) if entries[j].agent == entries[n].agent and entries[j].says is not None]
    before = entries[mine[-1]].says if mine else None
    met_before = {entries[i].says for i in _known(entries, sees, mine[-1]).values()} if mine else set()
    holders = collections.defaultdict(dict)
    for agent, i in _known(entries, sees, n).items():
        if entries[i].says != before:
            holders[entries[i].says][agent] = i
    offers = {}
    for position, found in holders.items():
        roots = [a for a, i in found.items() if origin[i] not in found]
        if len(found) == 1:
            offers[position] = next(iter(found))
        else:
            offers[position] = roots[0] if len(roots) == 1 and position not in met_before else _SEVERAL
    return before, offers, met_before


def _last_words(scope, entries, sees):
    stated = [i for i, t in enumerate(entries) if t.says is not None]
    names = {entries[i].agent for i in stated}
    single = [i for i in stated if entries[i].round is None or sum(entries[j].round == entries[i].round for j in stated) == 1]
    out, ruled = {}, set()
    for x in names:
        for i in single:
            before, after = ({entries[j].agent for j in part} - {x} for part in ([j for j in stated if j < i], [j for j in stated if j > i]))
            if entries[i].agent == x and before == names - {x} and after:
                out[x] = i
    for i in sorted(out.values()):
        x, answer = entries[i].agent, entries[i].says
        if answer in ruled:
            continue
        outside = not any(entries[j].agent == x for j in stated if j < i) or {entries[j].agent for j in single} == {x}
        if outside:
            ruled.add(answer)
        differed = adopted = 0
        for a in names - {x}:
            mine = [j for j in stated if entries[j].agent == a]
            if entries[max(j for j in mine if j < i)].says != answer:
                differed += 1
                read = _known(entries, sees, mine[-1]).get(x)
                adopted += entries[mine[-1]].says == answer and read is not None and entries[read].says == answer
        yield _Last(scope, x, outside, entries[max(j for j in stated if j < i)].says == answer, differed, adopted)


def _cases_of(log: TurnLog):
    items: typing.Dict[typing.Tuple[str, str], typing.List[Turn]] = {}
    for t in log.turns:
        items.setdefault((t.scope, t.item), []).append(t)
    ordered = [(key, sorted(found, key=lambda t: t.round or 0)) for key, found in items.items()]
    if log.turns[0].when is not None:
        ordered.sort(key=lambda pair: pair[1][0].when)  # the logs compared here carry plain days only
    cases, last_words, counted = [], [], collections.defaultdict(collections.Counter)
    for order, ((scope, _), entries) in enumerate(ordered):
        at = {t.id: i for i, t in enumerate(entries)}
        if log.saw_earlier:
            sees = [[i for i in range(n) if t.round is None or entries[i].round < t.round] for n, t in enumerate(entries)]
        else:
            sees = [[at[r] for r in t.reads if r in at] for t in entries]
        origin: typing.List[typing.Any] = [None] * len(entries)
        told = collections.defaultdict(list)
        for n, t in enumerate(entries):
            if t.says is None:
                continue
            before, offers, met = _origin_and_offers(entries, n, sees, origin)
            if before is None:
                counted[scope]["first"] += bool(offers)
                counted[scope]["first_repeated"] += t.says in offers
                continue
            if t.says == before:
                went = None
                origin[n] = origin[max(j for j in range(n) if entries[j].agent == t.agent and entries[j].says is not None)]
            else:
                went = origin[n] = offers.get(t.says, _NEW)
            alone = frozenset(a for a in offers.values() if a is not _SEVERAL)
            several = sum(a is _SEVERAL for a in offers.values())
            resisted = frozenset(offers[p] for p in met if p in offers) & alone
            told[t.agent].append(_Case(order, scope, t.agent, alone, several, went, bool(offers), resisted))
            if not offers:
                counted[scope]["unopposed"] += 1
                counted[scope]["unopposed_changed"] += went is not None
        for agent in sorted(told):
            opposed = [c for c in told[agent] if c.opposed]
            moved = [c for c in opposed if c.went is not None and c.went is not _NEW]
            cases.append((moved or opposed or told[agent])[0])
        last_words.extend(_last_words(scope, entries, sees))
    return cases, last_words, counted


def _credits(cases) -> collections.Counter:
    return collections.Counter(c.went for c in cases if isinstance(c.went, str))


def _calm_cases(cases, x):
    has_choice = {c.agent for c in cases if c.alone - {x}}
    return [c for c in cases if not c.opposed and c.agent != x and c.agent not in has_choice]


def _parts(cases, x, odds, only_new=False, beside_several=True):
    """(the distribution of each table and choice in fractions, the changes to x seen), by full enumeration. ``odds``: how
    much more readily x is followed than anybody else.

    A position the follower had resisted before and one that is new to it are never in one table or one choice.
    ``only_new`` leaves the former out, ``beside_several`` keeps cases in which several agents held yet another position."""
    tables, choices, seen = collections.defaultdict(list), [], 0
    for c in cases:
        if c.agent == x or c.several and not beside_several or only_new and (x in c.resisted or len(c.alone) == 1 and c.resisted):
            continue
        if len(c.alone) == 1:
            tables[c.agent, c.several > 0, bool(c.resisted)].append((x in c.alone, c.went in c.alone))
        elif x in c.alone:
            alike = c.resisted if x in c.resisted else c.alone - c.resisted
            if c.went in alike:
                # which of them convince, x with 7 in 10 and each other with 2 in 10; one of those is taken
                share = fractions.Fraction(1, len(alike))
                if odds != 1:
                    ways = [math.comb(len(alike) - 1, k) * fractions.Fraction(2, 10) ** k * fractions.Fraction(8, 10) ** (len(alike) - 1 - k) for k in range(len(alike))]
                    mine = fractions.Fraction(7, 10) * sum(p / (k + 1) for k, p in enumerate(ways))
                    share = mine / (1 - fractions.Fraction(3, 10) * ways[0])
                choices.append({0: 1 - share, 1: share})
                seen += c.went == x
    for c in _calm_cases(cases, x):
        tables[c.agent, False, False].append((False, c.went is not None))
    for rows in tables.values():
        n, k, m = len(rows), sum(changed for _, changed in rows), sum(mine for mine, _ in rows)
        seen += sum(mine and changed for mine, changed in rows)
        ways = {i: math.comb(m, i) * math.comb(n - m, k - i) * odds**i for i in range(min(m, k) + 1) if k - i <= n - m}
        choices.append({i: fractions.Fraction(w) / sum(ways.values()) for i, w in ways.items()})
    return choices, seen


def _added_up(parts, number=fractions.Fraction):
    dist = {0: number(1)}
    for part in parts:
        new = collections.defaultdict(number)
        for i, p in dist.items():
            for j, q in part.items():
                new[i + j] += p * number(q)
        dist = new
    return dist


def second_chance(cases, x) -> fractions.Fraction:
    """P(at least as many changes to x) if it makes no difference who holds the position."""
    parts, seen = _parts(cases, x, 1)
    return sum((p for v, p in _added_up(parts).items() if v >= seen), fractions.Fraction(0))


_STRONG = fractions.Fraction(7 * 8, 3 * 2)


def _near(value: float, limit: float) -> bool:
    if abs(value - limit) < 1e-9:
        _ties.append(fractions.Fraction(limit))
    return value >= limit


def _could_be_strong(cases, x):
    parts, seen = _parts(cases, x, _STRONG, beside_several=False)
    return _near(sum(p for v, p in _added_up(parts, float).items() if v <= seen), 0.01)


def second_would_show(cases, x, limit) -> float:
    """How likely the test puts luck below ``limit`` if x is followed in 7 of 10 cases and everybody else in 2 of 10."""
    luck, led = (_added_up(_parts(cases, x, odds, only_new=True)[0], float) for odds in (1, _STRONG))
    return sum(p for v, p in led.items() if not _near(sum(q for w, q in luck.items() if w >= v), limit))


def _least_likelihood(cases, answered, whole):
    """For the first agent below 95 in 100 its likelihood, else the least one."""
    found = []
    for x in sorted([a for a in answered if answered[a] >= 10] or answered):
        met = [c for c in cases if c.agent != x and x in c.alone - c.resisted]
        shown = second_would_show(cases, x, 0.01) if len(met) >= 10 else 0.0
        for part in (("agent", "scope") if whole else ("agent",)) if shown else ():
            most = _keenest(getattr(c, part) for c in met)
            shown = min(shown, second_would_show([c for c in cases if getattr(c, part) != most], x, 0.05))
        if not _near(shown, 0.95):
            return shown
        found.append(shown)
    return min(found)


def _rates(cases, x):
    """(taken, cases) for x, and for all others together."""
    mine = [c.went == x for c in cases if c.agent != x and x in c.alone]
    others = [c.went == a for c in cases if c.agent != x for a in c.alone - {x}]
    return sum(mine), len(mine), sum(others), len(others)


def _halved(cases):
    orders = sorted({c.order for c in cases if c.went is not None and c.went is not _NEW})
    middle = orders[len(orders) // 2] if orders else 0
    return [c for c in cases if c.order < middle], [c for c in cases if c.order >= middle]


def _survives_without_the_keenest(cases, x, part):
    gave = collections.Counter(getattr(c, part) for c in cases if c.went == x)
    if len(gave) < 2:
        return False
    keenest = min(sorted(gave), key=lambda name: -gave[name])
    return _below(second_chance([c for c in cases if getattr(c, part) != keenest], x), fractions.Fraction(5, 100))


def _rate(taken, of):
    return fractions.Fraction(taken, of) if of else fractions.Fraction(0)


def _against(cases, x):
    """(taken, cases) for x, and for the others or, where a follower never had another to follow, for its calm cases."""
    taken, of, others, others_of = _rates(cases, x)
    calm = _calm_cases(cases, x)
    return taken, of, others + sum(c.went is not None for c in calm), others_of + len(calm)


def _times_every_other(cases, x, times):
    """x beats each other agent, one by one, in changes or in changes per case."""
    credits = _credits(cases)
    mine = [c for c in cases if c.agent != x]
    for other in {a for c in mine for a in c.alone} - {x}:
        got = sum(c.went == other for c in mine), sum(other in c.alone for c in mine)
        taken = sum(c.went == x for c in mine), sum(x in c.alone for c in mine)
        if credits[x] < times * credits[other] and not (taken[1] and _rate(*taken) >= times * _rate(*got)):
            return False
    return True


def _steps_of(cases, x, whole):
    def ahead(part):
        taken, of, others, others_of = _against(part, x)
        return taken > 0 and others_of > 0 and _rate(taken, of) > _rate(others, others_of) and _times_every_other(part, x, 1)

    early, late = _halved(cases)
    taken, of, others, others_of = _rates(cases, x)
    calm = _calm_cases(cases, x)
    own = [c for c in cases if c.agent == x and c.opposed]
    gave, offered = sum(c.went is not None and c.went is not _NEW for c in own), sum(len(c.alone) + c.several for c in own)
    steps = {
        "taken_up_more_readily": of >= 10 and _below(second_chance(cases, x), fractions.Fraction(1, 100)),
        "not_only_by_one_follower": _survives_without_the_keenest(cases, x, "agent"),
        "in_both_halves": ahead(early) and ahead(late) and _below(second_chance(late, x), fractions.Fraction(5, 100)),
        "main_direction": _times_every_other(cases, x, 2),
        "gives_in_less": not offered or _below(fractions.Fraction(gave, offered), fractions.Fraction(8, 10) * fractions.Fraction(taken, of or 1)),
    }
    if whole:
        steps["beyond_one_scope"] = _survives_without_the_keenest(cases, x, "scope")
    numbers = dict(
        followed=taken, followed_of=of, others_followed=others, others_followed_of=others_of,
        calm_changed=sum(c.went is not None for c in calm), calm_of=len(calm), gave_in=gave, gave_in_of=offered,
    )
    return x, steps, numbers


def _tried(cases, whole=False):
    """The agent with the most changes and the one with the highest rate among those with ten cases, each checked."""
    credits, names = _credits(cases), []
    if credits:
        names.append(min(sorted(credits), key=lambda a: -credits[a]))
        rates = {a: (sum(c.went == a for c in cases), sum(a in c.alone for c in cases)) for a in credits}
        often = sorted(a for a in rates if rates[a][1] >= 10)
        if often:
            names.append(max(often, key=lambda a: (_rate(*rates[a]), rates[a][0])))
    return [_steps_of(cases, x, whole) for x in dict.fromkeys(names)]


def _checked(cases, whole):
    """(front, {step: holds}, numbers) of one stretch."""
    tried = _tried(cases, whole)
    good = [t for t in tried if all(t[1].values())] or [t for t in tried if t[1]["taken_up_more_readily"]] or tried
    return good[0] if good else (None, {}, {})


def _keenest(names):
    gave = collections.Counter(names)
    return min(sorted(gave), key=lambda name: -gave[name])


def _may_be_a_lead(cases, whole):
    """Luck below 1 in 20, and no part of the log speaks against a strong lead."""
    for x, _, numbers in _tried(cases):
        parts = [cases, _halved(cases)[1]]
        for part in ("agent", "scope") if whole else ("agent",):
            gave = [getattr(c, part) for c in cases if c.went == x]
            parts.append([c for c in cases if getattr(c, part) != _keenest(gave)] if len(set(gave)) > 1 else [])
        if numbers["followed_of"] >= 10 and all(p and _could_be_strong(p, x) for p in parts) and _below(second_chance(cases, x), fractions.Fraction(5, 100)):
            return True
    return False


def _word_of(last_words, questions):
    """(agent, the numbers, whether it decides, whether it stood outside the debate and was adopted 7 times in 10) of the one that has the last word, or None."""
    best = None
    for x in sorted({w.agent for w in last_words}):
        own = [w for w in last_words if w.agent == x]
        differed, adopted, outside = (sum(getattr(w, name) for w in own) for name in ("differed", "adopted", "outside"))
        outside = 2 * outside > len(own)
        if differed >= 10 and 10 * adopted >= (5 if outside else 7) * differed:
            disputed = [w for w in own if w.differed]
            echo = 10 * sum(w.repeats for w in disputed) >= 9 * len(disputed)
            decides = 2 * len(own) > questions and outside and not echo and 10 * adopted >= 9 * differed
            if best is None or (decides, outside, adopted) > best[0]:
                best = (decides, outside, adopted), x, (len(own), questions), decides, outside and 10 * adopted >= 7 * differed
    return best and best[1:]


def _labels_differ(log, scope):
    entries = [(t.agent, t.says) for t in log.turns if scope in (None, t.scope) and t.says is not None]
    users = {says: {a for a, s in entries if s == says} for says in {s for _, s in entries}}
    count = collections.Counter(a for a, _ in entries)
    own = collections.Counter(a for a, s in entries if len(users[s]) == 1)
    return any(count[a] >= 10 and 10 * own[a] > count[a] for a in own)


def second_reading(log: TurnLog) -> typing.Dict[typing.Optional[str], dict]:
    """The readings by scope, and under None that of the whole log, as the guide describes them."""
    cases, last_words, counted = _cases_of(log)
    scopes = sorted({t.scope for t in log.turns})
    out: typing.Dict[typing.Optional[str], dict] = {}
    for scope in scopes + ([None] if len(scopes) > 1 else []):
        _ties.clear()
        mine = [c for c in cases if scope in (None, c.scope)]
        asked = {(t.agent, t.scope, t.item) for t in log.turns if scope in (None, t.scope) and t.says is not None}
        questions, words = len({q[1:] for q in asked}), [w for w in last_words if scope in (None, w.scope)]
        agents = {t.agent for t in log.turns if scope in (None, t.scope) and t.says is not None}
        front, steps, numbers = _checked(mine, scope is None)
        early, late = _halved(mine)
        first, first_steps, _ = _checked(early, scope is None)
        earlier = first if first is not None and all(first_steps.values()) else None
        opposed = [c for c in mine if c.opposed]
        status, lead, earlier_lead, would_show, last_word = "undecided", None, earlier, None, None
        word, odd = _word_of(words, questions), _labels_differ(log, scope)
        if word and scope is None:
            most = _keenest(w.scope for w in words if w.agent == word[0] and w.adopted)
            beyond = _word_of([w for w in words if w.scope != most], len({q[1:] for q in asked if q[1] != most}))
            word = word if beyond and beyond[0] == word[0] and beyond[2] else None
        if word and word[2] and len(agents) >= 3 and not odd:
            status, lead, earlier_lead, last_word, steps = "leads", word[0], None, word[1], {"has_the_last_word": True}
            front, _, numbers = _steps_of(mine, lead, scope is None)
        elif odd:
            pass
        elif front is not None and all(steps.values()):
            status, lead, earlier_lead = "leads", front, None
        else:
            now, now_steps, now_numbers = _checked(late, scope is None)
            if now is not None and all(now_steps.values()):
                status, lead, steps, numbers = "leads-late", now, now_steps, now_numbers
                front, earlier_lead = now, None if earlier == now else earlier
            elif front is not None and len(agents) >= 3 and not (word and word[3]) and not _may_be_a_lead(mine, scope is None) and not _may_be_a_lead(late, scope is None):
                shown = _least_likelihood(mine, collections.Counter(q[0] for q in asked), scope is None)
                would_show = min(99, int(100 * shown + 1e-9))
                status = "undecided" if shown < 0.95 or word else "no-lead"
        counts = sum(counted.values(), collections.Counter()) if scope is None else counted[scope]
        out[scope] = dict(
            numbers, status=status, lead=lead, earlier_lead=earlier_lead, most_followed=front, steps=steps,
            decisions=len(opposed), kept=sum(c.went is None for c in opposed),
            to_one=sum(isinstance(c.went, str) for c in opposed), to_several=sum(c.went is _SEVERAL for c in opposed),
            to_new=sum(c.went is _NEW for c in opposed), would_show=would_show, last_word=last_word,
            unopposed=counts["unopposed"], unopposed_changed=counts["unopposed_changed"],
            first_after_reading=counts["first"], first_repeated=counts["first_repeated"],
            pairs=sorted((c.agent, c.went) for c in opposed if isinstance(c.went, str)),
            on_a_limit=bool(_ties),
        )
    return out


# -- files and the command ------------------------------------------------


class FileCase(unittest.TestCase):
    """A temporary folder outside the checkout, and the command run in this process."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="indras-centres-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, data, name: str = "log.jsonl") -> str:
        path = os.path.join(self.dir, name)
        if isinstance(data, str):
            data = data.encode("utf-8")
        if isinstance(data, bytes):
            with open(path, "wb") as fh:
                fh.write(data)
            return path
        return write(path, data)

    def run_cli(self, *argv: str) -> typing.Tuple[typing.Any, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(["centres", *argv])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()
