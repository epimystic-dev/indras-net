# SPDX-License-Identifier: Apache-2.0
"""How often ``centres`` is wrong on simulated groups. Not a test, but run by hand:

    python -m tests.calibrate_centres [LOGS [TABLE [ROW]]]

TABLE is ``groups`` (one subject, the default), ``scopes`` (how often CEN-003 fires on logs with several subjects) or
``layouts`` (groups that talk, vote or are wired as in practice). ROW picks the rows whose name contains that text.

Everybody answers alone, then sees the round before and answers again, twice. An agent changes to a position that one
other agent holds with probability ``one``, to one that several hold with probability ``many``; to the lead's with
``lead``. ``star``: the others read only the first agent. ``twins``: the second and third agent always say the same.
The seeds are fixed. The tables in CENTRES.md come from ``1000 groups``, ``1000 layouts`` and ``300 scopes``.
"""
from __future__ import annotations

import dataclasses
import random
import sys
import typing

from indras_net.centres import LeadStatus, Mandate, Turn, TurnLog, read_centres

ROWS: typing.Tuple[typing.Tuple[str, dict], ...] = (
    ("no lead, 4 agents, 40 questions", dict(items=40)),
    ("no lead, 4 agents, 60 questions", dict(items=60)),
    ("no lead, 4 agents, 100 questions", dict(items=100)),
    ("no lead, 6 agents, 100 questions", dict(agents=6, items=100)),
    ("no lead, one agent answers all questions, the others 40%", dict(agents=5, items=100, takes_part={1: 0.4, 2: 0.4, 3: 0.4, 4: 0.4})),
    ("no lead, agents only change their minds at random", dict(items=100, one=0.0, many=0.0, random_change=0.5)),
    ("no lead, but one agent follows the first", dict(items=100, one=0.2, many=0.5, lead=0.9, fans=(1,))),
    ("no lead, 3 agents: one never changes, one mostly gives in", dict(agents=3, items=100, gives_in={0: 0.0, 1: 2.5})),
    ("no lead, 3 agents: two always agree, both sides give in alike", dict(agents=3, items=100, one=0.5, many=0.5, twins=True)),
    ("slight preference (50% against 30%), 4 agents, 100 questions", dict(items=100, lead=0.5)),
    ("lead (70% against 20%), 4 agents, 20 questions", dict(items=20, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%), 4 agents, 40 questions", dict(items=40, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%), 4 agents, 100 questions", dict(items=100, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%), 6 agents, 40 questions", dict(agents=6, items=40, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%), 6 agents, 100 questions", dict(agents=6, items=100, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%), 12 agents, 100 questions", dict(agents=12, items=100, one=0.2, many=0.5, lead=0.7)),
    ("lead (70% against 20%) that takes part in half of the questions, 4 agents, 100 questions", dict(items=100, one=0.2, many=0.5, lead=0.7, takes_part={0: 0.5})),
    ("lead (90% against 20%) that takes part in 30% of the questions, 4 agents, 100 questions", dict(items=100, one=0.2, many=0.5, lead=0.9, takes_part={0: 0.3})),
    ("lead (70%), 4 agents, the others read only the lead, 40 questions", dict(items=40, one=0.2, many=0.5, lead=0.7, star=True)),
)


def group(
    rng: random.Random,
    *,
    items: int,
    agents: int = 4,
    answers: int = 4,
    rounds: int = 3,
    one: float = 0.3,
    many: float = 0.6,
    lead: typing.Optional[float] = None,
    fans: typing.Optional[typing.Sequence[int]] = None,
    takes_part: typing.Mapping[int, float] = {},
    gives_in: typing.Mapping[int, float] = {},
    random_change: float = 0.0,
    star: bool = False,
    twins: bool = False,
) -> TurnLog:
    turns: typing.List[Turn] = []
    for item in range(items):
        here = [a for a in range(agents) if rng.random() < takes_part.get(a, 1.0)]
        holds = {a: int(rng.random() * answers) for a in here}
        if twins:
            holds[2] = holds[1]
        ids: typing.Dict[int, str] = {}
        for r in range(rounds):
            now = dict(holds)
            seen = {a: [b for b in here if b != a and (not star or 0 in (a, b))] if r else [] for a in here}
            for a in here:
                offers = sorted({holds[b] for b in seen[a]} - {holds[a]})
                while offers:
                    position = offers.pop(int(rng.random() * len(offers)))
                    held_by = [b for b in seen[a] if holds[b] == position]
                    chance = many if len(held_by) > 1 else one
                    if lead is not None and 0 in held_by and (fans is None or a in fans):
                        chance = max(chance, lead)
                    if rng.random() < chance * gives_in.get(a, 1.0):
                        now[a] = position
                        break
                else:
                    if r and rng.random() < random_change:
                        now[a] = int(rng.random() * answers)
            if twins:
                now[2] = now[1]
            read = {a: tuple(ids[b] for b in seen[a]) if star else () for a in here}
            for a in here:
                ids[a] = str(len(turns))
                turns.append(Turn(id=ids[a], agent="a%02d" % a, item=str(item), says=str(now[a]), scope="s", reads=read[a], round=r))
            holds = now
    return TurnLog(tuple(turns), saw_earlier=not star)


_LED, _FLAT = dict(one=0.2, many=0.5, lead=0.7), dict(one=0.2, many=0.5)

# name, scopes, in how many of them (the first ones) a00 is named as the lead
EVERYWHERE: typing.Tuple[typing.Tuple[str, typing.List[dict], int], ...] = (
    ("no lead, 3 scopes of 34 questions", [dict(items=34)] * 3, 0),
    ("no lead, 8 scopes of 12 questions", [dict(items=12)] * 8, 0),
    ("lead in 1 of 4 scopes (40 questions), none in 3 small ones (12)", [dict(_LED, items=40)] + [dict(_FLAT, items=12)] * 3, 1),
    ("lead in 1 of 4 scopes (40 questions each)", [dict(_LED, items=40)] + [dict(_FLAT, items=40)] * 3, 1),
    ("lead in 2 of 4 scopes (40 questions each)", [dict(_LED, items=40)] * 2 + [dict(_FLAT, items=40)] * 2, 2),
    ("lead in 2 of 3 scopes (40 questions each)", [dict(_LED, items=40)] * 2 + [dict(_FLAT, items=40)], 2),
    ("lead in 2 of 3 scopes (100, 100 and 40 questions)", [dict(_LED, items=100)] * 2 + [dict(_FLAT, items=40)], 2),
    ("slight preference everywhere (50% against 30%), 4 scopes of 40", [dict(items=40, lead=0.5)] * 4, 0),
    ("lead in all of 8 small scopes (12 questions)", [dict(_LED, items=12)] * 8, 0),
    ("lead in all of 4 scopes (40 questions)", [dict(_LED, items=40)] * 4, 0),
)


def scopes(rng: random.Random, parts: typing.Sequence[dict]) -> TurnLog:
    out: typing.List[Turn] = []
    for k, setting in enumerate(parts):
        out += [dataclasses.replace(t, id="%d-%s" % (k, t.id), scope="s%d" % k, when="2026-10-20") for t in group(rng, **setting).turns]
    return TurnLog(tuple(out), saw_earlier=True)


def talk(
    rng: random.Random,
    *,
    items: int = 80,
    agents: int = 4,
    answers: int = 4,
    turns: int = 3,
    sees: str = "all",
    one: float = 0.3,
    many: float = 0.6,
    right: typing.Sequence[float] = (),
    truth: float = 1.0,
    twins: bool = False,
    again: float = 1.0,
    rotate: bool = False,
    lead: typing.Optional[int] = None,
    eager: float = 0.7,
    first: bool = True,
    repeats: float = 0.0,
) -> TurnLog:
    """Agents speak one after the other. ``sees``: all earlier messages, or the last one.

    The order is the same in every turn; ``rotate``: each turn begins with the next agent, so the first one speaks last
    in the first turn. ``again``: a position the agent had already met when it last spoke convinces so much less.

    ``right``: how often each agent finds the right answer (position 0) alone; the right answer then convinces
    ``truth`` times as easily as a wrong one. ``lead``: the agent whose position the others take over with probability
    ``eager``; ``first``: they look at its position before any other, otherwise in a random order. ``repeats``: how often a first answer simply repeats that of the first speaker. ``twins``: the last two agents run the same model and find the same.
    """
    said: typing.List[Turn] = []
    for item in range(items):
        own = []
        for a in range(agents):
            hit = rng.random() < right[a] if right else False
            own.append(0 if hit else int(rng.random() * answers) if not right else 1 + int(rng.random() * (answers - 1)))
        if twins:
            own[-1] = own[-2]
        holds: typing.Dict[int, int] = {}
        here: typing.List[typing.Tuple[int, int, str]] = []
        met: typing.Dict[int, typing.Set[int]] = {}
        for turn in range(turns):
            for a in [(k + turn + 1) % agents for k in range(agents)] if rotate else range(agents):
                shown = here if sees == "all" else here[-1:]
                if a not in holds:
                    holds[a] = here[0][1] if repeats and here and rng.random() < repeats else own[a]
                else:
                    latest = {b: position for b, position, _ in shown if b != a}
                    offers = sorted(set(latest.values()) - {holds[a]})
                    if lead is not None and first and latest.get(lead, holds[a]) != holds[a] and rng.random() < eager:
                        holds[a], offers = latest[lead], []
                    while offers:
                        position = offers.pop(int(rng.random() * len(offers)))
                        chance = (many if list(latest.values()).count(position) > 1 else one) * (again if position in met[a] else 1.0)
                        if not first and latest.get(lead) == position:
                            chance = max(chance, eager)
                        if rng.random() < min(1.0, chance * (truth if position == 0 else 1.0)):
                            holds[a] = position
                            break
                met[a] = met.get(a, set()) | {position for b, position, _ in shown if b != a}
                name = str(len(said))
                said.append(Turn(id=name, agent="a%02d" % a, item=str(item), says=str(holds[a]), scope="s", reads=tuple(i for _, _, i in shown)))
                here.append((a, holds[a], name))
    return TurnLog(tuple(said))


def judged(rng: random.Random, *, items: int = 80, agents: int = 3, answers: int = 4, obey: float = 1.0, in_turns: bool = False) -> TurnLog:
    """Everybody answers alone, then once more after reading the others; the judge (a00) picks one of the answers on the
    table, and everybody files the judge's answer, or with probability 1 - ``obey`` its own. ``in_turns``: no rounds, each
    one has also read those who spoke just before."""
    said: typing.List[Turn] = []

    def say(a: int, item: int, r: int, position: int) -> None:
        said.append(Turn(id=str(len(said)), agent="a%02d" % a, item=str(item), says=str(position), scope="s", round=None if in_turns else r))

    for item in range(items):
        holds = [int(rng.random() * answers) for _ in range(agents)]
        for a, position in enumerate(holds, start=1):
            say(a, item, 0, position)
        shown = holds if in_turns else list(holds)
        for a in range(agents):
            table = sorted(set(shown))
            holds[a] = table[int(rng.random() * len(table))] if rng.random() < 0.5 else holds[a]
            say(a + 1, item, 1, holds[a])
        ruling = holds[int(rng.random() * agents)]
        say(0, item, 2, ruling)
        for a in range(agents):
            say(a + 1, item, 3, ruling if rng.random() < obey else holds[a])
    return TurnLog(tuple(said), saw_earlier=True)


# name, how to make one log, the agent that is followed most by construction
LAYOUTS: typing.Tuple[typing.Tuple[str, typing.Callable[[random.Random], TurnLog], str], ...] = (
    ("talk in turns, everybody sees everything", lambda rng: talk(rng), ""),
    ("talk in turns, everybody sees only the last message", lambda rng: talk(rng, sees="last", one=0.5), ""),
    ("talk in turns, 3 agents, everybody sees only the last message", lambda rng: talk(rng, sees="last", one=0.5, agents=3), ""),
    ("talk in turns, a new view convinces 3 times as easily as a known one", lambda rng: talk(rng, one=0.5, again=1 / 3), ""),
    ("talk in turns, only new views convince", lambda rng: talk(rng, one=0.7, again=0.05), ""),
    ("talk in turns, only new views convince, each turn begins with the next agent", lambda rng: talk(rng, one=0.7, again=0.05, rotate=True), ""),
    ("talk in turns, 5 agents, two of them run the same model", lambda rng: talk(rng, agents=5, twins=True), ""),
    ("panel of 5 that votes yes or no, three rounds", lambda rng: group(rng, items=80, agents=5, answers=2, one=0.2, many=0.7), ""),
    ("panel of 3 that votes yes or no, three rounds", lambda rng: group(rng, items=80, agents=3, answers=2, one=0.3, many=0.7), ""),
    ("all equally good, a right answer convinces three times as easily", lambda rng: talk(rng, right=(0.5,) * 4, one=0.2, many=0.3, truth=3.0), ""),
    ("one is right more often, a right answer convinces three times as easily", lambda rng: talk(rng, right=(0.9, 0.4, 0.4, 0.4), one=0.2, many=0.3, truth=3.0), "a00"),
    ("workers read only their coordinator, both sides give in alike", lambda rng: group(rng, items=80, one=0.5, many=0.5, star=True), "a00"),
    ("lead (70% against 20%), talk in turns, it speaks first", lambda rng: talk(rng, one=0.2, many=0.5, lead=0), "a00"),
    ("lead (70% against 20%), talk in turns, it speaks first and is weighed like the others", lambda rng: talk(rng, one=0.2, many=0.5, lead=0, first=False), "a00"),
    ("lead (70% against 20%), talk in turns, 3 agents, it speaks first and is weighed like the others", lambda rng: talk(rng, agents=3, one=0.2, many=0.5, lead=0, first=False), "a00"),
    ("lead (70% against 20%), talk in turns, it speaks second", lambda rng: talk(rng, one=0.2, many=0.5, lead=1), "a01"),
    ("lead (70% against 20%), talk in turns, it speaks third", lambda rng: talk(rng, one=0.2, many=0.5, lead=2), "a02"),
    ("lead (70% against 20%), talk in turns, it speaks last", lambda rng: talk(rng, one=0.2, many=0.5, lead=3), "a03"),
    ("2 agents and a judge: two rounds, the judge picks one of the answers, everybody files that", lambda rng: judged(rng, agents=2), "a00"),
    ("3 agents and a judge: two rounds, the judge picks one of the answers, everybody files that", lambda rng: judged(rng), "a00"),
    ("3 agents and a judge: talk in turns, the judge picks one of the answers, everybody files that", lambda rng: judged(rng, in_turns=True), "a00"),
    ("2 agents and a judge: two rounds, but only 80% of the answers filed are the judge's", lambda rng: judged(rng, agents=2, obey=0.8), "a00"),
    ("9 of 10 first answers repeat the first speaker, then equal give and take", lambda rng: talk(rng, items=300, repeats=0.9), "a00"),
)


def _line(name: str, readings: typing.Sequence[typing.Any], wrong: str = "-") -> None:
    said = {status: sum(r.status is status for r in readings) for status in LeadStatus}
    led = said[LeadStatus.LEADS] + said[LeadStatus.LEADS_LATE]
    shares = tuple(100.0 * n / len(readings) for n in (led, said[LeadStatus.NO_LEAD], said[LeadStatus.UNDECIDED]))
    print("%-90s %5.1f%% %7.1f%% %9.1f%% %12s" % ((name,) + shares + (wrong,)), flush=True)


HEAD = "%-90s %6s %8s %10s %12s"


def groups_table(logs: int, only: str = "") -> None:
    print(HEAD % ("%d logs each" % logs, "lead", "no lead", "undecided", "wrong agent"))
    for name, setting in ROWS:
        if only in name:
            readings = [read_centres(group(random.Random(seed), **setting)).readings[0] for seed in range(logs)]
            wrong = sum(r.lead not in (None, "a00") for r in readings)
            _line(name, readings, "%.1f%%" % (100.0 * wrong / logs) if "lead" in setting else "-")


def scopes_table(logs: int, only: str = "") -> None:
    print("%-90s %14s %14s" % ("CEN-003 on %d logs each" % logs, "no mandates", "lead is named"))
    for name, parts, named in EVERYWHERE:
        if only in name:
            made = [scopes(random.Random(seed), parts) for seed in range(logs)]
            given = [Mandate("a00", "s%d" % k, "2026-10-01", "2026-12-31") for k in range(named)]
            shares = []
            for mandates in [[], given] if named else [[]]:
                fired = sum(any(f.rule == "CEN-003" for f in read_centres(log, mandates).findings) for log in made)
                shares.append("%.1f%%" % (100.0 * fired / logs))
            print("%-90s %14s %14s" % (name, shares[0], shares[1] if named else "-"), flush=True)


def layouts_table(logs: int, only: str = "") -> None:
    print(HEAD % ("%d logs each" % logs, "lead", "no lead", "undecided", "wrong agent"))
    for name, make, followed in LAYOUTS:
        if only in name:
            readings = [read_centres(make(random.Random(seed))).readings[0] for seed in range(logs)]
            wrong = sum(r.lead not in (None, followed) for r in readings)
            _line(name, readings, "%.1f%%" % (100.0 * wrong / logs) if followed else "-")


TABLES = {"groups": groups_table, "scopes": scopes_table, "layouts": layouts_table}


def main(argv: typing.Sequence[str]) -> int:
    logs, table, only = (list(argv) + ["100", "groups", ""][len(argv):])[:3]
    if len(argv) > 3 or not logs.isdecimal() or int(logs) < 1 or table not in TABLES:
        print("usage: python -m tests.calibrate_centres [LOGS [%s [ROW]]]" % "|".join(TABLES), file=sys.stderr)
        return 2
    TABLES[table](int(logs), only)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
