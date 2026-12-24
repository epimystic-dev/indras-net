# SPDX-License-Identifier: Apache-2.0
"""Whom do the agents follow? Reads stated positions and says, scope by scope, whether one agent leads.

An agent leads a scope when the others change to its position more readily than to anyone else's, when that does
not hang on one follower, when it holds in both halves of the log and still in the later one, when it is the main
direction of change, and when the agent itself gives in less readily than the others.
An agent that answers after all the others, and whose answer they then file, leads as well: it has the last word.
That nobody leads is said only if a strong lead would have shown in this log. Every step is reported on its own; there
is no score. The leads are then compared with the leads people have named (mandates). A lead inside its own mandate is
no finding for that scope.

Observe-only: nothing here opens a file, reads the clock, grants, blocks or halts anything. The reading says whom
the others follow, never who is right. It is for software agents, not for people.
"""

from __future__ import annotations

import collections
import dataclasses
import datetime
import enum
import math
import re
import typing
import unicodedata

from .collective import _gini

# Set-points. None of them comes from a source; they were chosen by simulation (see CENTRES.md).
CHANCE_LIMIT: float = 0.01  # the preference for one agent must be this unlikely to be luck
CHANCE_LIMIT_PART: float = 0.05  # the same on less evidence: without its keenest follower or scope, or the later half
LEAD_MARGIN: int = 2  # how much more a lead is taken up than any other agent, in changes or in changes per case
GIVES_IN_AT_MOST: float = 0.8  # how readily the lead gives in itself, as a share of how readily the others do
STRONG_LEAD: float = 0.7  # a strong lead: the share of its chances in which it is taken up ...
STRONG_LEAD_OTHERS: float = 0.2  # ... and that of everybody else
WOULD_SHOW: float = 0.95  # how likely such a lead must have been to show before "no single lead" is said
NEARLY_ALL: float = 0.9  # so often the others file the answer of an agent with the last word; from half on it may lead
OWN_LABELS_AT_MOST: float = 0.1  # share of an agent's answers that nobody else ever gives
CASES_MIN: int = 10  # cases needed before an agent is called a lead
SCOPES_FOR_EVERYWHERE: int = 3
AGENTS_PER_ITEM: int = 100  # more on one item is taken for a wrongly mapped log

WHOLE_LOG: str = "(whole log)"
ANY_SCOPE: str = "*"

_SEVERAL = object()  # held by several agents independently: a change to it is credited to nobody
_OWN = object()  # a change to a position that nobody the agent had read was holding


class CentresError(ValueError):
    """The input cannot be used. The message names the place and the reason."""


class LeadStatus(enum.Enum):
    LEADS = "leads"
    LEADS_LATE = "leads-late"  # only in the later half of the log
    NO_LEAD = "no-lead"
    UNDECIDED = "undecided"


class FindingSeverity(enum.Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"


@dataclasses.dataclass(frozen=True)
class CentreRule:
    rule: str
    severity: FindingSeverity
    title: str


CENTRE_RULES: typing.Tuple[CentreRule, ...] = (
    CentreRule("CEN-001", FindingSeverity.HIGH, "another agent leads the scope than the one named for it"),
    CentreRule("CEN-002", FindingSeverity.MEDIUM, "an agent leads a scope that no mandate covers"),
    CentreRule("CEN-003", FindingSeverity.MEDIUM, "in a log with 3 or more scopes, one agent leads every scope that could be read, or the log as a whole"),
    CentreRule("CEN-004", FindingSeverity.MEDIUM, "a lead has outlived its review date"),
    CentreRule("CEN-005", FindingSeverity.HIGH, "after a handover the others still follow the former lead"),
    CentreRule("CEN-006", FindingSeverity.MEDIUM, "after a handover nobody has taken up the successor"),
    CentreRule("CEN-007", FindingSeverity.MEDIUM, "an agent gave up its own position every time"),
    CentreRule("CEN-008", FindingSeverity.MEDIUM, "a mandate cannot be checked against this log"),
)
_SEVERITY = {r.rule: r.severity for r in CENTRE_RULES}


# -- input ----------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Turn:
    """One entry: an agent states its position on one item. ``says`` None: it stated no position."""

    id: str
    agent: str
    item: str
    says: typing.Optional[str]
    scope: str = WHOLE_LOG
    reads: typing.Tuple[str, ...] = ()
    round: typing.Optional[int] = None
    when: typing.Optional[str] = None
    where: str = ""

    def place(self) -> str:
        return self.where or self.id


@dataclasses.dataclass(frozen=True)
class TurnLog:
    """Turns in the order given. ``saw_earlier``: every turn saw the earlier turns on its item. Checked on creation."""

    turns: typing.Tuple[Turn, ...]
    saw_earlier: bool = False
    sources: typing.Tuple[str, ...] = ()
    unused_fields: typing.Tuple[str, ...] = ()
    other_inputs: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "turns", tuple(self.turns))
        _check_log(self)

    def dated(self) -> bool:
        return self.turns[0].when is not None

    def reads_elsewhere(self) -> int:
        """Reads of entries on another item: they cannot move a position on this one, so they are only counted."""
        on = {t.id: (t.scope, t.item) for t in self.turns}
        return sum(on[r] != on[t.id] for t in self.turns for r in t.reads)


@dataclasses.dataclass(frozen=True)
class Mandate:
    """People name an agent as the lead of a scope, from a day, and say when that choice is looked at again."""

    agent: str
    scope: str
    start: str
    review_by: str

    def __post_init__(self) -> None:
        for name in ("agent", "scope"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise CentresError("%s must be non-blank text" % name)
        if day_of(self.start) > day_of(self.review_by):
            raise CentresError("the review date %s is before the start %s" % (self.review_by, self.start))


# -- output ---------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ScopeReading:
    """What the log shows for one scope. ``lead`` is set only when every step holds."""

    scope: str
    status: LeadStatus
    lead: typing.Optional[str]
    earlier_lead: typing.Optional[str]
    since: typing.Optional[str]  # where the later half begins, when the lead holds only there
    agents: typing.Tuple[str, ...]  # alphabetical, never by influence
    decisions: int
    kept: int
    why: typing.Optional[str]  # why it is undecided
    to_one: int  # credited to one agent
    to_several: int
    to_new: int
    later_changes: int  # changes on an item beyond the one that is used
    would_show: typing.Optional[int]  # in how many of 100 such logs a strong lead would have shown at least
    most_followed: typing.Optional[str]  # the lead; else who is taken up more readily; else who got the most changes
    followed: int
    followed_of: int
    others_followed: int
    others_followed_of: int
    calm_changed: int  # for followers that had nobody else to follow: changes and cases without any disagreement
    calm_of: int
    gave_in: int  # how often most_followed itself changed to a position of others, and how many it was offered
    gave_in_of: int
    steps: typing.Tuple[typing.Tuple[str, bool], ...]
    last_word: typing.Optional[typing.Tuple[int, int]]  # the lead answers after all others in so many of the questions
    unopposed: int
    unopposed_changed: int
    first_after_reading: int  # first answers given after reading somebody's, and how many of them repeated one
    first_repeated: int
    speaking_equality: float
    read_most: typing.Optional[str]
    pairs: typing.Tuple[typing.Tuple[str, str], ...]  # (follower, followed), the input AntiCollusionDetector.scan takes

    def decided(self) -> bool:
        return self.status is not LeadStatus.UNDECIDED

    def to_dict(self) -> dict:
        out = {f.name: getattr(self, f.name) for f in dataclasses.fields(self) if f.name != "pairs"}
        out.update(status=self.status.value, agents=list(self.agents), steps=dict(self.steps))
        return out


@dataclasses.dataclass(frozen=True)
class CentreFinding:
    rule: str
    severity: FindingSeverity
    scope: str
    agent: typing.Optional[str]
    message: str
    hint: str
    places: typing.Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return dict(dataclasses.asdict(self), severity=self.severity.value, places=list(self.places))


@dataclasses.dataclass(frozen=True)
class CentreReport:
    readings: typing.Tuple[ScopeReading, ...]
    whole: typing.Optional[ScopeReading]  # the log as one wider scope; None when it has a single scope
    findings: typing.Tuple[CentreFinding, ...]
    log: TurnLog
    disabled: typing.Tuple[str, ...] = ()
    compared: bool = False  # were mandates given?
    notes: typing.Tuple[str, ...] = ()  # named leads whom nobody follows: no finding, but never passed over in silence

    def reading(self, scope: str) -> ScopeReading:
        return {r.scope: r for r in self.readings}[scope]

    def verdict(self) -> str:
        """'unhealthy' (a HIGH finding), 'needs-attention', 'unknown' (nothing could be decided) or 'healthy'."""
        if any(f.severity is FindingSeverity.HIGH for f in self.findings):
            return "unhealthy"
        if self.findings:
            return "needs-attention"
        known = any(r.decided() for r in self.readings) or (self.whole is not None and self.whole.decided())
        return "healthy" if known else "unknown"

    def exit_code(self) -> int:
        return {"healthy": 0, "needs-attention": 1, "unhealthy": 2, "unknown": 2}[self.verdict()]


# -- names and dates ------------------------------------------------------


def _q(value: typing.Any) -> str:
    text = str(value)
    return "'%s'" % (text if len(text) <= 80 else text[:80] + "...")


_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def visible(text: str) -> str:
    """Without the characters that nobody sees: controls and formats, variation selectors, blank letters."""
    return "".join(c for c in _UNSEEN.sub("", text) if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc"))


def answer(text: typing.Optional[str]) -> typing.Optional[str]:
    """How positions are compared: without letter case, outer blanks and closing punctuation. None: no position."""
    bare = visible(unicodedata.normalize("NFC", text or "")).strip().casefold()
    closing = ".,;:!?" if "(" in bare else ".,;:!?)"
    while bare[-1:] and bare[-1] in closing and bare.strip(closing):
        bare = bare[:-1].rstrip()
    return bare or None


def _look(name: str) -> str:
    """How a name looks: compatibility-normalised, no invisible characters, single blanks, case folded."""
    return " ".join(visible(unicodedata.normalize("NFKC", visible(name))).split()).casefold()


_WHEN_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:[Tt ]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?(?:([Zz])|([+-])([0-9]{2}):([0-9]{2}))?)?\Z"
)


def _when(text: typing.Any) -> typing.Tuple[datetime.date, typing.Optional[datetime.datetime]]:
    """(day as written, instant or None) from YYYY-MM-DD or a date-time; without an offset the instant is local."""
    m = _WHEN_RE.match(text) if isinstance(text, str) else None
    try:
        if m is None:
            raise ValueError
        day = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if m.group(4) is None:
            return day, None
        second, off_hours, off_minutes = int(m.group(6)), int(m.group(10) or 0), int(m.group(11) or 0)
        if second > 60 or off_hours > 23 or off_minutes > 59:
            raise ValueError
        clock = datetime.time(int(m.group(4)), int(m.group(5)), min(second, 59), int(((m.group(7) or "") + "000000")[:6]))
        shift = datetime.timedelta(hours=off_hours, minutes=off_minutes)
        moment = datetime.datetime.combine(day, clock)
        return day, moment - shift if m.group(9) == "+" else moment + shift
    except (ValueError, OverflowError):
        raise CentresError("%s is not a date like YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ" % _q(text)) from None


def _local(text: str) -> bool:
    """A date-time that does not say in which time zone it was written."""
    m = _WHEN_RE.match(text)
    return m is not None and m.group(4) is not None and m.group(8) is None and m.group(9) is None


def day_of(text: str) -> datetime.date:
    return _when(text)[0]


def _earlier(a: str, b: str) -> bool:
    (day_a, at_a), (day_b, at_b) = _when(a), _when(b)
    return at_a < at_b if at_a is not None and at_b is not None else day_a < day_b


# -- checks on a log, however it was built ---------------------------------


def _check_log(log: TurnLog) -> None:
    if not log.turns:
        raise CentresError("the log has no entries")
    for n, t in enumerate(log.turns, start=1):
        _check_turn(n, t)
        if log.saw_earlier and t.reads:
            raise CentresError("%s: the log records what was read, so it cannot be assumed as well" % t.place())
    if all(t.says is None for t in log.turns):
        raise CentresError("no entry states a position")
    for name in ("round", "when"):
        without = [t for t in log.turns if getattr(t, name) is None]
        if without and len(without) < len(log.turns):
            raise CentresError("%s: no '%s', although other entries have one" % (without[0].place(), name))
    if log.dated():
        local = [t for t in log.turns if _local(typing.cast(str, t.when))]
        zoned = [t for t in log.turns if not _local(typing.cast(str, t.when)) and _when(t.when)[1] is not None]
        if local and zoned:
            raise CentresError("%s: a time without a time zone, although %s has one" % (local[0].place(), zoned[0].place()))
    _check_names(log)
    _check_order(log)


def _check_turn(n: int, t: typing.Any) -> None:
    if not isinstance(t, Turn):
        raise CentresError("turn %d is not a Turn" % n)
    for name in ("id", "agent", "item", "scope"):
        value = getattr(t, name)
        if not isinstance(value, str) or not value.strip():
            raise CentresError("turn %d: %s must be non-blank text" % (n, name))
    if _look(t.scope) == ANY_SCOPE:
        raise CentresError("%s: the scope name %s is reserved for mandates" % (t.place(), ANY_SCOPE))
    if t.says is not None and not isinstance(t.says, str):
        raise CentresError("%s: a position must be text or None" % t.place())
    if t.round is not None and (type(t.round) is not int or t.round < 0):
        raise CentresError("%s: a round must be a whole number from 0" % t.place())
    if not isinstance(t.reads, (tuple, list)) or not all(isinstance(r, str) for r in t.reads):
        raise CentresError("%s: reads must be a tuple of ids" % t.place())
    if t.when is not None:
        try:
            day_of(t.when)
        except CentresError as exc:
            raise CentresError("%s: %s; if no mandates are used, the dates can be left out with --map when=" % (t.place(), exc)) from None


def _check_names(log: TurnLog) -> None:
    ids: typing.Set[str] = set()
    looks: typing.Dict[typing.Tuple[str, str], str] = {}
    known: typing.Set[typing.Tuple[str, str]] = set()  # each spelling is looked at once
    for t in log.turns:
        if t.id in ids:
            raise CentresError("%s: the id %s is used twice" % (t.place(), _q(t.id)))
        ids.add(t.id)
        for name, kind in (("agent", "agent"), ("scope", "scope"), ("item", "item in " + t.scope)):
            value = getattr(t, name)
            if (kind, value) in known:
                continue
            known.add((kind, value))
            other = looks.setdefault((kind, _look(value)), value)
            if other != value:
                raise CentresError("%s: the %s names %s and %s look the same but are written differently" % (t.place(), name, _q(other), _q(value)))
    scopes = {look for name, look in looks if name == "scope"}
    if _look(WHOLE_LOG) in scopes and len(scopes) > 1:
        raise CentresError("%s stands for the log as a whole, so it cannot be one scope beside others; give every entry a scope" % _q(WHOLE_LOG))


def _check_order(log: TurnLog) -> None:
    """Time does not run backwards along what was read, and nobody has read what came later."""
    position: typing.Dict[str, typing.Tuple[typing.Tuple[str, str], int, Turn]] = {}

    def in_time(t: Turn, before: typing.Optional[Turn]) -> None:
        if before is not None and t.when is not None and _earlier(t.when, typing.cast(str, before.when)):
            raise CentresError("%s: dated before %s, which comes earlier on the same item" % (t.place(), before.place()))

    for key, turns in _groups(log):
        agents = len({t.agent for t in turns})
        if agents > AGENTS_PER_ITEM:
            raise CentresError("%s: %d agents on the item %s, and %d are the most this can read; does 'agent' hold a message id, "
                "or 'item' a whole conversation?" % (turns[0].place(), agents, _q(key[1]), AGENTS_PER_ITEM))
        spoke: typing.Set[typing.Tuple[str, int]] = set()
        own: typing.Dict[str, Turn] = {}
        latest = seen = None  # the latest entry so far, and the latest one that this entry has seen
        for n, t in enumerate(turns):
            position[t.id] = (key, n, t)
            if log.saw_earlier:
                if t.round is None or n and t.round != turns[n - 1].round:
                    seen = latest
                if t.round is not None:
                    if (t.agent, t.round) in spoke:
                        raise CentresError("%s: a second entry of %s in the same round on the same item" % (t.place(), _q(t.agent)))
                    spoke.add((t.agent, t.round))
                in_time(t, seen)
                if latest is None or t.when is not None and not _earlier(t.when, typing.cast(str, latest.when)):
                    latest = t
            in_time(t, own.get(t.agent))
            own[t.agent] = t
    for t in log.turns:
        for r in t.reads:
            if r not in position:
                raise CentresError("%s: reads %s, which is not in this log; a message from outside the group can be added as an entry that says null" % (t.place(), _q(r)))
            key, n, source = position[r]
            if key == position[t.id][0]:
                if n >= position[t.id][1]:
                    raise CentresError("%s: reads %s, which does not come before it" % (t.place(), _q(r)))
                in_time(t, source)


def _groups(log: TurnLog) -> typing.List[typing.Tuple[typing.Tuple[str, str], typing.List[Turn]]]:
    """Turns by (scope, item) in the order they were made; items by when they first came up."""
    rows: typing.Dict[typing.Tuple[str, str], typing.List[typing.Tuple[int, int]]] = {}
    for n, t in enumerate(log.turns):
        rows.setdefault((t.scope, t.item), []).append((t.round or 0, n))
    groups = [(key, [log.turns[n] for _, n in sorted(found)]) for key, found in rows.items()]
    if log.dated():
        groups.sort(key=lambda g: (_when(g[1][0].when)[0], _when(g[1][0].when)[1] or datetime.datetime.min))
    return groups


# -- from turns to decisions ----------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Decision:
    """The one decision an agent makes on an item: what first moved it, or that it kept its position."""

    order: int
    scope: str
    agent: str
    alone: typing.Tuple[str, ...]  # agents that each alone held a different position it had read
    several: int  # number of different positions on offer that several agents held
    went: typing.Any  # an agent's name, _SEVERAL, _OWN, or None for "kept its position"
    day: typing.Optional[datetime.date]
    place: str
    known: typing.FrozenSet[str] = frozenset()  # those of ``alone`` whose position it had met before it last spoke
    opposed: bool = True  # False: it spoke again on this item, but never with a different position on record


class _Ruling(typing.NamedTuple):
    """An agent gave its answer on an item after all the others had given theirs."""

    scope: str
    agent: str
    day: typing.Optional[datetime.date]
    apart: bool  # it took no part in the debate: its first answer there, or the only one given outside a common round
    repeats: bool  # it is the answer given just before
    differed: int  # how many of the others held another answer then
    adopted: typing.Tuple[typing.Tuple[str, typing.Optional[datetime.date]], ...]  # where, and when, those filed this one


@dataclasses.dataclass
class _Evidence:
    turns: typing.List[Turn] = dataclasses.field(default_factory=list)
    decisions: typing.List[_Decision] = dataclasses.field(default_factory=list)
    rulings: typing.List[_Ruling] = dataclasses.field(default_factory=list)
    unopposed: int = 0
    unopposed_changed: int = 0
    further: int = 0
    first_after_reading: int = 0
    first_repeated: int = 0

    def during(self, wanted: typing.Callable[[datetime.date], bool]) -> "_Evidence":
        """What was said and decided on the days that are wanted; the counters stay behind."""
        return _Evidence(
            [t for t in self.turns if wanted(day_of(typing.cast(str, t.when)))],
            [d for d in self.decisions if wanted(typing.cast(datetime.date, d.day))],
            [r for r in self.rulings if wanted(typing.cast(datetime.date, r.day))],
        )

    def without(self, scope: str) -> "_Evidence":
        return _Evidence(*([x for x in found if x.scope != scope] for found in (self.turns, self.decisions, self.rulings)))

    def speakers(self) -> typing.Set[str]:
        return {t.agent for t in self.turns if t.says is not None}


def _together(parts: typing.Iterable[_Evidence]) -> _Evidence:
    rows = [[getattr(part, f.name) for f in dataclasses.fields(part)] for part in parts]
    out = _Evidence(*(sum(column[1:], column[0]) for column in zip(*rows)))
    out.decisions.sort(key=lambda d: (d.order, d.agent))
    return out


_Holders = typing.Dict[str, typing.FrozenSet[str]]


@dataclasses.dataclass
class _State:
    """What one agent holds and has read so far on the item at hand."""

    says: typing.Optional[str] = None
    took: typing.Any = None  # from whom it took the position it holds now
    # of every other agent, the latest position read: (place in the item, position, from whom that agent took it)
    view: typing.Dict[str, typing.Tuple[int, str, typing.Any]] = dataclasses.field(default_factory=dict)
    knew: _Holders = dataclasses.field(default_factory=dict)  # the positions it had read when it last stated its own
    read_to: int = 0

    def holders(self) -> _Holders:
        found: typing.Dict[str, typing.Set[str]] = {}
        for other, (_, position, _) in self.view.items():
            found.setdefault(position, set()).add(other)
        return {position: frozenset(names) for position, names in found.items()}


def _offers(me: _State, others: _Holders) -> typing.Dict[str, typing.Any]:
    """The different positions the agent knows of, each with the one agent it can be credited to, or _SEVERAL."""
    offers: typing.Dict[str, typing.Any] = {}
    for position, names in others.items():
        origins = [a for a in names if me.view[a][2] not in names]  # did not take it from another holder
        echoed = len(names) > 1
        offers[position] = origins[0] if len(origins) == 1 and not (echoed and position in me.knew) else _SEVERAL
    return offers


def _decide(log: TurnLog, groups: typing.Sequence[typing.Tuple[typing.Tuple[str, str], typing.List[Turn]]]) -> typing.Dict[str, _Evidence]:
    out: typing.Dict[str, _Evidence] = {}
    for order, ((scope, _), turns) in enumerate(groups):
        _decide_item(log.saw_earlier, order, turns, out.setdefault(scope, _Evidence()))
    return out


def _decide_item(saw_earlier: bool, order: int, turns: typing.Sequence[Turn], ev: _Evidence) -> None:
    """Add to ``ev`` at most one decision per agent: its first change to a position it had read, else its first occasion."""
    place = {t.id: n for n, t in enumerate(turns)}
    source: typing.List[typing.Any] = []  # for each turn, from whom its position was taken
    states: typing.Dict[str, _State] = {}
    moved, kept, calm = {}, {}, {}  # of each agent, its first decision of that kind
    round_start = changes = 0
    ev.turns.extend(turns)
    for n, t in enumerate(turns):
        me = states.setdefault(t.agent, _State())
        if t.round is None or t.round != turns[round_start].round:
            round_start = n
        for r in range(me.read_to, round_start) if saw_earlier else [place[r] for r in t.reads if r in place]:
            said = turns[r]
            if said.agent != t.agent and said.says is not None and r >= me.view.get(said.agent, (0,))[0]:
                me.view[said.agent] = (r, said.says, source[r])
        me.read_to = round_start
        source.append(None)
        if t.says is None:
            continue
        held, day = me.holders(), None if t.when is None else day_of(t.when)
        others = {position: names for position, names in held.items() if position != me.says}
        offers = _offers(me, others)
        if me.says is None and held:
            ev.first_after_reading += 1
            ev.first_repeated += t.says in held
        if me.says is not None:
            changed = t.says != me.says
            source[n] = offers.get(t.says) if changed else me.took
            decision = _Decision(
                order, t.scope, t.agent, day=day, place=t.place(), opposed=bool(offers),
                alone=tuple(sorted(a for a in offers.values() if a is not _SEVERAL)), several=sum(a is _SEVERAL for a in offers.values()),
                went=offers.get(t.says, _OWN) if changed else None, known=frozenset(a for p, a in offers.items() if a is not _SEVERAL and p in me.knew),
            )
            if not offers:
                ev.unopposed += 1
                ev.unopposed_changed += changed
                calm.setdefault(t.agent, decision)
            else:
                changes += changed
                (moved if t.says in offers else kept).setdefault(t.agent, decision)
        me.says, me.took, me.knew = t.says, source[n], held
    ev.rulings.extend(_rulings(turns, states))
    used = [moved.get(a) or kept.get(a) or calm[a] for a in sorted({**calm, **kept, **moved})]
    ev.decisions.extend(used)
    ev.further += changes - sum(d.opposed and d.went is not None for d in used)


def _rulings(turns: typing.Sequence[Turn], states: typing.Mapping[str, _State]) -> typing.Iterator[_Ruling]:
    """The last answer that each agent gave alone, after all the others had answered and before one of them did again."""
    own: typing.Dict[str, typing.List[int]] = {}
    for n, t in enumerate(turns):
        if t.says is not None:
            own.setdefault(t.agent, []).append(n)
    crowd = collections.Counter(turns[n].round for places in own.values() for n in places)
    alone = [n for places in own.values() for n in places if turns[n].round is None or crowd[turns[n].round] == 1]
    found, ruled = {}, set()
    for n in alone:
        others = [places for a, places in own.items() if a != turns[n].agent]
        if others and max(places[0] for places in others) < n < max(places[-1] for places in others):
            found[turns[n].agent] = n
    for x, n in sorted(found.items(), key=lambda pair: pair[1]):
        says = turns[n].says
        if says not in ruled:  # otherwise it only files what another one ruled
            apart = n == own[x][0] or {turns[k].agent for k in alone} == {x}
            ruled |= {says} if apart else set()
            before = {a: turns[max(k for k in places if k < n)].says for a, places in own.items() if a != x}
            differed = [a for a in before if before[a] != says]
            filed = [turns[own[a][-1]] for a in differed if states[a].says == says and x in states[a].knew.get(says, ())]
            day, *days = (None if t.when is None else day_of(t.when) for t in [turns[n]] + filed)
            repeats = says == next(t.says for t in reversed(turns[:n]) if t.says is not None)
            yield _Ruling(turns[n].scope, x, day, apart, repeats, len(differed), tuple(zip((t.place() for t in filed), days)))


# -- the steps ------------------------------------------------------------


def _moves(decisions: typing.Iterable[_Decision]) -> typing.Dict[str, int]:
    return dict(collections.Counter(d.went for d in decisions if isinstance(d.went, str)))


def _rates(decisions: typing.Iterable[_Decision], x: typing.Optional[str] = None) -> typing.Dict[str, typing.Tuple[int, int]]:
    """For every agent, how often others changed to its position when it alone held it: (taken, cases). What x itself
    decided is left out, so that the others are not measured by the lead's own firmness."""
    out: typing.Dict[str, typing.Tuple[int, int]] = {}
    for d in decisions:
        for a in d.alone if d.agent != x else ():
            taken, cases = out.get(a, (0, 0))
            out[a] = (taken + (d.went == a), cases + 1)
    return out


def _take_up(decisions: typing.Iterable[_Decision], x: str) -> typing.Tuple[int, int, int, int]:
    """(taken, cases) for x, and the same for all others together."""
    rates = _rates(decisions, x)
    xt, xa = rates.pop(x, (0, 0))
    return xt, xa, sum(t for t, _ in rates.values()), sum(n for _, n in rates.values())


def _calm(decisions: typing.Iterable[_Decision], x: str) -> typing.Dict[str, typing.Tuple[int, int]]:
    """(changed, cases) without any disagreement, for the followers that never had another agent to follow than x."""
    out: typing.Dict[str, typing.Tuple[int, int]] = {}
    choice: typing.Set[str] = set()
    for d in decisions:
        if any(a != x for a in d.alone):
            choice.add(d.agent)
        if not d.opposed and d.agent != x:
            changed, cases = out.get(d.agent, (0, 0))
            out[d.agent] = (changed + (d.went is _OWN), cases + 1)
    return {f: v for f, v in out.items() if f not in choice}


def _draws(n: int, k: int, m: int, odds: float = 1.0) -> typing.List[float]:
    """Hypergeometric: P(i of the k marked are among m drawn from n), for i = 0 .. min(k, m); ``odds``: how much more
    readily one of the m is marked than one of the others."""
    lg = math.lgamma
    logs = [
        -math.inf if n - k - m + i < 0
        else lg(k + 1) - lg(i + 1) - lg(k - i + 1) + lg(n - k + 1) - lg(m - i + 1) - lg(n - k - m + i + 1) + i * math.log(odds)
        for i in range(min(k, m) + 1)
    ]
    top = max(logs)
    weights = [math.exp(v - top) for v in logs]
    total = math.fsum(weights)
    return [w / total for w in weights]


def _changes_to(decisions: typing.Sequence[_Decision], x: str, lead: bool, skip=lambda d: False) -> typing.Tuple[typing.List[float], int, int]:
    """How likely each number of changes to x is: (probabilities, the number the first stands for, the number seen).

    ``lead``: if x is a strong lead; otherwise if it makes no difference who holds the other position. Exact, and
    conditional on what was on offer and on how often each follower changed at all. Where one agent alone differed, x's
    cases are compared with the other agents' cases for the same follower. Where several agents each differed alone and
    the follower changed to one of them, each was equally likely. A follower that never had anybody else to follow (it
    reads only x) is compared with itself: with the items on which nobody disagreed. A position the follower had met
    before it last spoke is compared only with others like it. It has held out against that one already, so whoever
    speaks last in a fixed order would otherwise look like a lead. ``skip``: decisions to leave out.
    """
    cases: typing.Dict[typing.Tuple[str, bool, bool], typing.List[int]] = {}
    choices: typing.Dict[int, typing.List[int]] = {}
    for d in decisions:
        if d.agent == x or not d.alone or skip(d):
            continue
        rivals = [a for a in d.alone if (a in d.known) == (x in d.known)]
        if len(d.alone) == 1:
            case = cases.setdefault((d.agent, d.several > 0, d.alone[0] in d.known), [0, 0, 0, 0])
            side = 0 if d.alone[0] == x else 2
            case[side] += 1
            case[side + 1] += d.went == d.alone[0]
        elif x in d.alone and len(rivals) > 1:
            choice = choices.setdefault(len(rivals), [0, 0])
            choice[0] += d.went in rivals
            choice[1] += d.went == x
    for follower, (changed, count) in _calm(decisions, x).items():
        case = cases.setdefault((follower, False, False), [0, 0, 0, 0])
        case[2] += count
        case[3] += changed
    parts = []
    for options, (taken, _) in sorted(choices.items()):  # each may convince; of those that do, one is taken at random
        nobody_else = (1.0 - STRONG_LEAD_OTHERS) ** (options - 1)
        to_any = 1.0 - (1.0 - STRONG_LEAD) * nobody_else
        to_x = STRONG_LEAD * (1.0 - nobody_else * (1.0 - STRONG_LEAD_OTHERS)) / (options * STRONG_LEAD_OTHERS)
        parts.append(_draws_binomial(taken, to_x / to_any if lead else 1.0 / options))
    odds = STRONG_LEAD / (1.0 - STRONG_LEAD) * (1.0 - STRONG_LEAD_OTHERS) / STRONG_LEAD_OTHERS if lead else 1.0
    for _, (xa, xt, oa, ot) in sorted(cases.items()):
        parts.append(_draws(xa + oa, xt + ot, xa, odds))
    dist, low = [1.0], 0
    for part in parts:
        new, part = [0.0] * (len(dist) + len(part) - 1), [(j, q) for j, q in enumerate(part) if q > 1e-20]  # too small to matter
        for i, p in enumerate(dist):
            for j, q in part:
                new[i + j] += p * q
        keep = [i for i, p in enumerate(new) if p > 1e-20]
        dist, low = new[keep[0] : keep[-1] + 1], low + keep[0]
    return dist, low, sum(c[1] for c in choices.values()) + sum(c[1] for c in cases.values())


def _chance(decisions: typing.Sequence[_Decision], x: str) -> float:
    """How likely at least this many changes to x are by luck alone."""
    dist, low, seen = _changes_to(decisions, x, lead=False)
    return min(1.0, math.fsum(dist[max(0, seen - low) :]))


def _fits_a_strong_lead(decisions: typing.Sequence[_Decision], x: str) -> bool:
    """Would a strong lead now and then have been taken up as little as x was, or less? Left out are cases with a position of
    several on offer as well: that draws followers away from a lead too."""
    dist, low, seen = _changes_to(decisions, x, lead=True, skip=lambda d: d.several > 0)
    return math.fsum(dist[: max(0, seen - low + 1)]) >= CHANCE_LIMIT


def _would_show(decisions: typing.Sequence[_Decision], x: str, limit: float) -> float:
    """How likely the comparison would have put luck below ``limit`` if x were a strong lead. Only positions count that are
    new to the follower: whoever had read x before its own first answer cannot be seen to follow it."""
    old = lambda d: x in d.known or len(d.alone) == 1 and len(d.known) == 1
    dist, enough, _ = _changes_to(decisions, x, lead=False, skip=old)
    enough, tail = enough + len(dist), 0.0
    while dist and tail + dist[-1] < limit:
        tail += dist.pop()
        enough -= 1
    dist, low, _ = _changes_to(decisions, x, lead=True, skip=old)
    return min(1.0, math.fsum(dist[max(0, enough - low) :]))


def _draws_binomial(count: int, p: float, lg=math.lgamma) -> typing.List[float]:
    return [math.exp(lg(count + 1) - lg(i + 1) - lg(count - i + 1) + i * math.log(p) + (count - i) * math.log(1.0 - p)) for i in range(count + 1)]


def _halves(decisions: typing.Sequence[_Decision]) -> typing.Tuple[typing.List[_Decision], typing.List[_Decision]]:
    """Split at the middle one of the items on which somebody changed to a position it had read."""
    orders = sorted({d.order for d in decisions if d.went is not None and d.went is not _OWN})
    cut = orders[len(orders) // 2] if orders else 0
    return [d for d in decisions if d.order < cut], [d for d in decisions if d.order >= cut]


def _strongest(gave: typing.Iterable[str]) -> str:
    counts = collections.Counter(gave)
    return min(counts, key=lambda name: (-counts[name], name))


def _without_strongest(decisions: typing.Sequence[_Decision], x: str, part: str) -> typing.List[_Decision]:
    """Without the follower ('agent') or the scope ('scope') that gave x most; nothing if no other one gave it anything."""
    gave = {getattr(d, part) for d in decisions if d.went == x}
    most = _strongest(getattr(d, part) for d in decisions if d.went == x) if len(gave) > 1 else None
    return [d for d in decisions if most is not None and getattr(d, part) != most]


def _compared(decisions: typing.Sequence[_Decision], x: str) -> typing.Tuple[int, int, int, int]:
    """(taken, cases) for x and for what x is compared with: the other agents, or items without disagreement."""
    xt, xa, ot, oa = _take_up(decisions, x)
    calm = _calm(decisions, x).values()
    return xt, xa, ot + sum(changed for changed, _ in calm), oa + sum(cases for _, cases in calm)


def _main(decisions: typing.Sequence[_Decision], x: str, margin: int) -> bool:
    """Is x taken up at least ``margin`` times as much as every other agent: in changes, or in changes per case?

    Changes alone would pass over a lead that speaks on few items. Changes per case alone would let an agent with
    three lucky cases stand in the way of a lead.
    """
    moves, rates = _moves(decisions), _rates(decisions, x)
    xt, xa = rates.pop(x, (0, 0))
    return all(xt >= margin * moves.get(a, 0) or xt * n >= margin * t * xa for a, (t, n) in rates.items())


def _ahead(decisions: typing.Sequence[_Decision], x: str) -> bool:
    """x is taken up more than any other agent, and more readily than what it is compared with."""
    xt, xa, ot, oa = _compared(decisions, x)
    return xt > 0 and _main(decisions, x, 1) and xt * oa > ot * xa


def _gives_in(decisions: typing.Iterable[_Decision], x: str) -> typing.Tuple[int, int]:
    """(how often x itself changed to a position of others, how many different positions it was offered)."""
    own = [d for d in decisions if d.agent == x and d.opposed]
    return sum(d.went is not None and d.went is not _OWN for d in own), sum(len(d.alone) + d.several for d in own)


def _candidates(decisions: typing.Sequence[_Decision]) -> typing.List[str]:
    """The agent with the most credited changes, and the one that is taken up most readily, if they are not the same."""
    moves, rates = _moves(decisions), _rates(decisions)
    most = sorted(moves, key=lambda a: (-moves[a], a))[:1]
    often = [a for a, (taken, cases) in rates.items() if taken and cases >= CASES_MIN]
    readiest = sorted(often, key=lambda a: (-rates[a][0] / rates[a][1], -rates[a][0], a))[:1]
    return list(dict.fromkeys(most + readiest))


def _steps(decisions: typing.Sequence[_Decision], x: str, wide: bool) -> typing.Dict[str, bool]:
    early, late = _halves(decisions)
    xt, xa, _, _ = _take_up(decisions, x)
    gave, offered = _gives_in(decisions, x)
    steps = {
        "taken_up_more_readily": xa >= CASES_MIN and _chance(decisions, x) < CHANCE_LIMIT,
        "not_only_by_one_follower": _chance(_without_strongest(decisions, x, "agent"), x) < CHANCE_LIMIT_PART,
        "in_both_halves": _ahead(early, x) and _ahead(late, x) and _chance(late, x) < CHANCE_LIMIT_PART,
        "main_direction": _main(decisions, x, LEAD_MARGIN),
        "gives_in_less": gave * xa < GIVES_IN_AT_MOST * xt * offered or not offered,
    }
    if wide:
        steps["beyond_one_scope"] = _chance(_without_strongest(decisions, x, "scope"), x) < CHANCE_LIMIT_PART
    return steps


def _front(decisions: typing.Sequence[_Decision], wide: bool) -> typing.Tuple[typing.Optional[str], typing.Dict[str, bool]]:
    """The agent for which all steps hold; else one that is taken up more readily; else the one with the most changes."""
    tried = [(x, _steps(decisions, x, wide)) for x in _candidates(decisions)]
    for wanted in (lambda steps: all(steps.values()), lambda steps: steps["taken_up_more_readily"], lambda steps: True):
        for x, steps in tried:
            if wanted(steps):
                return x, steps
    return None, {}


# -- when "no single lead" cannot be said -----------------------------------


def _may_lead(decisions: typing.Sequence[_Decision], wide: bool) -> typing.Optional[str]:
    """An agent that is taken up more readily and that a strong lead could look like: in all cases, in the later half and
    without its keenest follower (or scope). Too little to call it a lead is not enough to say that there is none."""
    for x in _candidates(decisions):
        parts = [decisions, _halves(decisions)[1]] + [_without_strongest(decisions, x, part) for part in ("agent", "scope")[: 1 + wide]]
        if _take_up(decisions, x)[1] >= CASES_MIN and _chance(decisions, x) < CHANCE_LIMIT_PART and all(p and _fits_a_strong_lead(p, x) for p in parts):
            return x
    return None


def _lead_would_show(ev: _Evidence, wide: bool) -> typing.Tuple[float, str, int]:
    """How likely a strong lead would have shown, for the agent with the least or the first one that falls short, and in how
    many cases others could be seen to follow it. Asked of every agent with enough answers to lead, for all cases and for
    those without its keenest follower (or scope)."""
    entries = collections.Counter(a for a, _ in {(t.agent, (t.scope, t.item)) for t in ev.turns if t.says is not None})
    least = (1.0, "", 0)
    for x in sorted([a for a, n in entries.items() if n >= CASES_MIN] or entries):
        met = [d for d in ev.decisions if d.agent != x and x in d.alone and x not in d.known]
        least = min(least, (_would_show(ev.decisions, x, CHANCE_LIMIT) if len(met) >= CASES_MIN else 0.0, x, len(met)))
        for part in ("agent", "scope")[: 1 + wide] if least[0] > 0.0 else ():
            most = _strongest(getattr(d, part) for d in met)
            least = min(least, (_would_show([d for d in ev.decisions if getattr(d, part) != most], x, CHANCE_LIMIT_PART), x, len(met)))
        if least[0] < WOULD_SHOW:
            break
    return least


class _Word(typing.NamedTuple):
    """An agent that answers after all the others on ``last`` of the ``questions``. ``adopted``: how many of the ``differed``
    answers that others held then were given up for its own. ``apart``: on most of them it took no part in the debate;
    otherwise the group may merely have come to agree. ``repeats``: it nearly always gave the answer given just before, so
    it may only write down what another one ruled."""

    agent: str
    last: int
    questions: int
    adopted: int
    differed: int
    apart: bool
    repeats: bool

    def decides(self) -> bool:
        return 2 * self.last > self.questions and self.apart and not self.repeats and self.adopted >= NEARLY_ALL * self.differed


def _last_word(ev: _Evidence) -> typing.Optional[_Word]:
    """The agent that answers after all the others, if at least half of those who had held another answer then file its own;
    if it took part in the debate, as many as follow a strong lead."""
    questions = len({(t.scope, t.item) for t in ev.turns if t.says is not None})
    found = []
    for x in sorted({r.agent for r in ev.rulings}):
        own = [r for r in ev.rulings if r.agent == x]
        adopted, differed = sum(len(r.adopted) for r in own), sum(r.differed for r in own)
        apart = 2 * sum(r.apart for r in own) > len(own)
        if differed >= CASES_MIN and adopted >= (0.5 if apart else STRONG_LEAD) * differed:
            echoes = [r.repeats for r in own if r.differed]
            found.append(_Word(x, len(own), questions, adopted, differed, apart, sum(echoes) >= NEARLY_ALL * len(echoes)))
    return max(found, key=lambda w: (w.decides(), w.apart, w.adopted), default=None)


def _odd_labels(turns: typing.Sequence[Turn]) -> str:
    """Why the answers cannot be compared as they are written; empty if they can."""
    stated = [(t.agent, (t.scope, t.item), typing.cast(str, t.says)) for t in turns if t.says is not None]
    users: typing.Dict[typing.Any, typing.Set[str]] = {}
    for agent, item, says in stated:
        users.setdefault(says, set()).add(agent)
        users.setdefault((item, says), set()).add(agent)
    shared = sum(len(users[item, says]) > 1 for _, item, says in stated)
    if len(stated) >= CASES_MIN and 20 * shared < len(stated):
        return "hardly any answer was given by two agents on the same item; free text has to be turned into short labels first"
    entries, alone = collections.Counter(agent for agent, _, _ in stated), collections.Counter(agent for agent, _, says in stated if len(users[says]) == 1)
    for a in sorted(alone, key=lambda a: (-alone[a] / entries[a], a)):
        if entries[a] >= CASES_MIN and alone[a] > OWN_LABELS_AT_MOST * entries[a]:
            labels = list(dict.fromkeys(says for agent, _, says in stated if agent == a and len(users[says]) == 1))
            return "%s uses labels that nobody else ever uses in %d of its %d answers, such as %s; are they written the same way?" % (
                a, alone[a], entries[a], " and ".join(_q(says) for says in labels[:2]))
    return ""


_Judgement = collections.namedtuple("_Judgement", "status lead earlier first front steps basis why word would_show", defaults=(None, None, None))


def _judge(ev: _Evidence, wide: bool = False) -> _Judgement:
    """The last word first, then the whole stretch; if nobody leads it, its later half on the same terms."""
    decisions, odd, word = ev.decisions, _odd_labels(ev.turns), _last_word(ev)
    agents = len(ev.speakers())
    if word is not None and wide:  # one judge of one scope is no judge of the whole
        most = _strongest(r.scope for r in ev.rulings if r.adopted and r.agent == word.agent)
        beyond = _last_word(ev.without(most))
        word = word if beyond is not None and beyond.agent == word.agent and beyond.decides() else None
    if not odd and agents >= 3 and word is not None and word.decides():
        return _Judgement(LeadStatus.LEADS, word.agent, None, None, word.agent, {"has_the_last_word": True}, decisions, word=word)
    front, steps = _front(decisions, wide)
    early, late = _halves(decisions)
    before, before_steps = _front(early, wide)
    earlier = before if before is not None and all(before_steps.values()) else None
    if not odd and front is not None and all(steps.values()):
        return _Judgement(LeadStatus.LEADS, front, None, None, front, steps, decisions)
    now, now_steps = _front(late, wide)
    if not odd and now is not None and all(now_steps.values()):
        first = min(late, key=lambda d: d.order)
        return _Judgement(LeadStatus.LEADS_LATE, now, None if earlier == now else earlier, first, now, now_steps, late)
    why, least, near = odd, None, None if odd else _may_lead(decisions, wide) or _may_lead(late, wide)
    hold = "" if word is None else "%s may lead: it answers after all others in %d of %d questions, and those who had held another answer end on its own in %d of %d cases" % word[:5]
    if word is not None and word.repeats:
        hold += ", but it mostly repeats the answer given just before"
    if agents < 3:
        why = "only %d agent(s) state a position, and following needs at least 3" % agents
    elif not odd and not any(d.opposed for d in decisions):
        why = "no agent spoke again on an item after it had read a different answer"
    elif not odd and front is None and word is None:
        why = "no agent changed to a position that another one alone held, so nothing shows whom they would follow"
    elif not odd and word is not None and word.apart and word.adopted >= STRONG_LEAD * word.differed:
        why = hold
    elif near is not None:
        why = "%s may lead: it was followed in %d of %d cases, anyone else in %d of %d, but that is too little to be sure" % ((near,) + _take_up(decisions, near))
    elif not odd:
        likely, x, chances = _lead_would_show(ev, wide)
        least = int(min(99.0, 100.0 * likely + 1e-9))
        why = hold if likely >= WOULD_SHOW else "a strong lead would have shown in only %d of 100 such logs if it were %s, which others could be seen to follow in %d cases" % (least, x, chances)
    return _Judgement(LeadStatus.UNDECIDED if why else LeadStatus.NO_LEAD, None, earlier, None, front, steps, decisions, why or None, None, least)


def _read_most(items: typing.Sequence[typing.Sequence[Turn]]) -> typing.Optional[str]:
    """The agent that is read at least twice as readily as all others taken together, from recorded reads."""
    if not any(t.reads for turns in items for t in turns):
        return None
    could, did = collections.Counter(), collections.Counter()
    for turns in items:
        author = {t.id: t.agent for t in turns}
        read = {(t.agent, author[r]) for t in turns for r in t.reads if r in author}
        first = {t.agent: n for n, t in reversed(list(enumerate(turns)))}
        last = {t.agent: n for n, t in enumerate(turns)}
        for a in first:
            for b in last:
                if a != b and first[a] < last[b]:
                    could[a] += 1
                    did[a] += (b, a) in read
    all_could, all_did = sum(could.values()), sum(did.values())
    for a in sorted(could):
        rest_could, rest_did = all_could - could[a], all_did - did[a]
        if min(could[a], rest_could) >= CASES_MIN and did[a] and did[a] * rest_could >= 2 * rest_did * could[a]:
            return a
    return None


def _read_scope(name: str, items: typing.Sequence[typing.Sequence[Turn]], ev: _Evidence, wide: bool) -> ScopeReading:
    entries = collections.Counter(t.agent for t in ev.turns)
    agents = tuple(sorted(ev.speakers()))
    ds = ev.decisions
    opposed = [d for d in ds if d.opposed]
    j = _judge(ev, wide)
    basis = j.basis if j.front is not None else ()
    xt, xa, ot, oa = _take_up(basis, j.front)
    calm = _calm(basis, j.front).values()
    gave, offered = _gives_in(basis, j.front)
    return ScopeReading(
        scope=name, status=j.status, lead=j.lead, earlier_lead=j.earlier, agents=agents,
        since=None if j.first is None else j.first.place + ("" if j.first.day is None else " (%s)" % j.first.day.isoformat()),
        decisions=len(opposed), kept=sum(d.went is None for d in opposed), why=j.why,
        to_one=sum(isinstance(d.went, str) for d in ds), to_several=sum(d.went is _SEVERAL for d in ds), to_new=sum(d.went is _OWN for d in opposed),
        later_changes=ev.further, would_show=j.would_show,
        most_followed=j.front, followed=xt, followed_of=xa, others_followed=ot, others_followed_of=oa,
        calm_changed=sum(changed for changed, _ in calm), calm_of=sum(cases for _, cases in calm),
        gave_in=gave, gave_in_of=offered, steps=tuple(j.steps.items()),
        last_word=None if j.word is None else (j.word.last, j.word.questions),
        unopposed=ev.unopposed, unopposed_changed=ev.unopposed_changed, first_after_reading=ev.first_after_reading, first_repeated=ev.first_repeated,
        speaking_equality=round(1.0 - _gini(list(entries.values())), 6), read_most=_read_most(items),
        pairs=tuple((d.agent, d.went) for d in ds if isinstance(d.went, str)),
    )


# -- the reading and the rules --------------------------------------------


def _can_fire(scopes: typing.Set[str], mandates: typing.Sequence[Mandate]) -> typing.Set[str]:
    """The rules that can fire on a log with these scopes and mandates, whatever the agents did."""
    out = {"CEN-007"}
    if len(scopes) >= SCOPES_FOR_EVERYWHERE:
        out.add("CEN-003")
    if mandates:
        out |= {"CEN-001", "CEN-004", "CEN-008"}
        covered = {m.scope for m in mandates}
        if ANY_SCOPE not in covered and scopes - covered:
            out.add("CEN-002")
        if len({(m.scope, m.start) for m in mandates}) > len(covered):
            out |= {"CEN-005", "CEN-006"}
    return out


def read_centres(log: TurnLog, mandates: typing.Iterable[Mandate] = (), *, disable: typing.Iterable[str] = ()) -> CentreReport:
    """Read every scope of ``log``, compare the leads with ``mandates``, return a report. Raises CentresError."""
    off = tuple(dict.fromkeys(disable))
    for rule in off:
        if rule not in _SEVERITY:
            raise CentresError("unknown rule %s; the rules are %s" % (_q(rule), ", ".join(_SEVERITY)))
    named = tuple(mandates)
    if set(off) >= _can_fire({t.scope for t in log.turns}, named):
        raise CentresError("every rule that could fire here is switched off, so nothing would be checked")
    groups = [(key, [dataclasses.replace(t, says=answer(t.says)) for t in turns]) for key, turns in _groups(log)]
    evidence = _decide(log, groups)
    scopes = sorted(evidence)
    items: typing.Dict[str, typing.List[typing.List[Turn]]] = {s: [] for s in scopes}
    for (s, _), turns in groups:
        items[s].append(turns)
    readings = {s: _read_scope(s, items[s], evidence[s], wide=False) for s in scopes}
    whole = None
    if len(scopes) > 1:
        whole = _read_scope(WHOLE_LOG, [turns for _, turns in groups], _together(evidence[s] for s in scopes), wide=True)
    findings: typing.List[CentreFinding] = []
    notes: typing.List[str] = []

    def add(rule: str, scope: str, agent: typing.Optional[str], message: str, hint: str, places: typing.Iterable[str] = ()) -> None:
        if rule not in off:
            findings.append(CentreFinding(rule, _SEVERITY[rule], scope, agent, message, hint, tuple(places)))

    if named:
        _check_mandates(log, named)
        _compare(named, evidence, readings, add, notes.append)
    _everywhere(log, named, readings, whole, evidence, add)
    for s in scopes:
        lone: typing.Dict[str, typing.List[_Decision]] = {}
        for d in evidence[s].decisions:
            if d.alone:
                lone.setdefault(d.agent, []).append(d)
        for agent, met in lone.items():
            if len(met) >= CASES_MIN and all(d.went is not None and d.went is not _OWN for d in met):
                add(
                    "CEN-007", s, agent, "%s gave up its own position on all %d items in '%s' where another agent alone differed" % (agent, len(met), s),
                    "It adds no second opinion there. If it is meant to check others, look at its instructions and at what it is shown first. An answer such as 'unsure' has to be logged as null, or it counts as a position.",
                    [d.place for d in met],
                )
    findings.sort(key=lambda f: (f.severity is not FindingSeverity.HIGH, f.rule, f.scope, f.agent or ""))
    return CentreReport(tuple(readings[s] for s in scopes), whole, tuple(findings), log, off, bool(named), tuple(notes))


def _everywhere(log, named, readings, whole, evidence, add) -> None:
    last = max(day_of(t.when) for t in log.turns) if log.dated() else None
    tracks = _by_scope(named)

    def holders(scope: str) -> typing.Set[str]:
        return {m.agent for m in _in_force(tracks.get(scope, []), last)}

    decided = [r for r in readings.values() if r.decided()]
    leads = {r.lead for r in decided}
    lead, where = None, ""
    if len(decided) >= SCOPES_FOR_EVERYWHERE and len(leads) == 1 and None not in leads:
        left = [r.scope for r in readings.values() if not r.decided()]
        lead, where = decided[0].lead, "every scope that could be read: %s (not decided: %s)" % (_some([r.scope for r in decided]), _some(left))
    elif len(readings) >= SCOPES_FOR_EVERYWHERE and whole.lead is not None and leads <= {whole.lead, None}:
        # leave out the scopes it leads on their own or is named for: do the others, taken together, still follow it?
        rest = [s for s, r in readings.items() if r.lead != whole.lead and whole.lead not in holders(s)]
        beyond = _together(evidence[s] for s in rest)
        word = _last_word(beyond)
        if _chance(beyond.decisions, whole.lead) < CHANCE_LIMIT_PART or word is not None and word.agent == whole.lead and word.decides():
            lead, where = whole.lead, "the log as a whole, also beyond the scopes it leads on their own or is named for: %s" % _some(rest)
    if lead is not None and lead not in holders(ANY_SCOPE):
        add(
            "CEN-003", WHOLE_LOG, lead, "%s leads %s" % (lead, where),
            'One wrong position of this agent now travels everywhere. If that is intended, say so with a mandate for scope "*" and a review date.',
        )


def _some(names: typing.Sequence[str]) -> str:
    return (", ".join(names[:5]) or "none") + (" and %d more" % (len(names) - 5) if len(names) > 5 else "")


def _check_mandates(log: TurnLog, mandates: typing.Sequence[Mandate]) -> None:
    if not log.dated():
        raise CentresError("mandates carry dates, but the log has no 'when'")
    for name in ("agent", "scope"):
        looks = {_look(getattr(t, name)): getattr(t, name) for t in log.turns}
        for m in mandates:
            value = getattr(m, name)
            other = looks.setdefault(_look(value), value)
            if other != value:
                raise CentresError("a mandate writes the %s %s, elsewhere it is written %s" % (name, _q(value), _q(other)))


def _by_scope(mandates: typing.Iterable[Mandate]) -> typing.Dict[str, typing.List[Mandate]]:
    out: typing.Dict[str, typing.List[Mandate]] = {}
    for m in mandates:
        out.setdefault(m.scope, []).append(m)
    return out


def _in_force(mandates: typing.Sequence[Mandate], day: typing.Optional[datetime.date]) -> typing.List[Mandate]:
    """The mandates with the latest start that is not after ``day``. Several with one start date share the lead."""
    started = [m for m in mandates if day is None or day_of(m.start) <= day]
    latest = max((day_of(m.start) for m in started), default=None)
    return [m for m in started if day_of(m.start) == latest]


def _compare(mandates, evidence, readings, add, note) -> None:
    tracks = _by_scope(mandates)
    anywhere = tracks.pop(ANY_SCOPE, [])
    for scope in sorted(set(readings) | set(tracks)):
        track = tracks.get(scope) or anywhere
        if scope not in readings:
            _unchecked(add, scope, "the log has no entry for that scope", "Check the name, and whether the log covers every channel.")
        elif track:
            _compare_scope(scope, track, evidence[scope], add, note)
        else:
            now = _judge(evidence[scope])
            if now.lead is not None:
                add(
                    "CEN-002", scope, now.lead, "%s leads '%s'%s, and no mandate covers that scope" % (now.lead, scope, _cases(now, now.lead)),
                    "Name a lead for this scope with a review date, or make the others less dependent on this one.",
                    [place for place, _ in _changes(evidence[scope], now)],
                )


def _unchecked(add, scope: str, why: str, hint: str) -> None:
    add("CEN-008", scope, None, "the mandate for '%s' cannot be checked: %s" % (scope, why), hint)


def _compare_scope(scope: str, track: typing.Sequence[Mandate], ev: _Evidence, add, note) -> None:
    """One scope against the mandates that apply to it, from the day the mandate in force began."""
    days = [day_of(typing.cast(str, t.when)) for t in ev.turns]
    current = _in_force(track, max(days))
    if not current:
        _unchecked(add, scope, "it starts after the last entry", "Run this again once the log reaches %s." % min(m.start for m in track))
        return
    start = day_of(current[0].start)
    names = sorted({m.agent for m in current})
    who = " and ".join(names)
    former = {m.agent for m in _in_force([m for m in track if day_of(m.start) < start], None)} - set(names)
    since = ev.during(lambda day: day >= start)
    part, now = since.decisions, _judge(since)
    lead = now.lead
    if lead is None:
        was = _judge(ev.during(lambda day: day < start)).lead
        absent = [a for a in names if a not in since.speakers()]
        # more changes than anyone else can be luck; taken up is who is followed more readily, and by more than one
        heard = any(_chance(part, a) < CHANCE_LIMIT and _chance(_without_strongest(part, a, "agent"), a) < CHANCE_LIMIT_PART for a in names)
        if now.status is LeadStatus.NO_LEAD and was in former and not heard:
            add(
                "CEN-006", scope, None, "'%s' was handed from %s to %s on %s; since then nobody clearly leads it%s" % (scope, was, who, start.isoformat(), _cases(now, was, names)),
                "The handover alone does not make a new lead. Check that the others are shown what %s says." % who,
                [d.place for d in part if d.went in names],
            )
        elif absent:
            _unchecked(add, scope, "%s states no position there" % " and ".join(absent), "Check the name, and whether the log holds what that agent says.")
        elif now.status is LeadStatus.UNDECIDED:
            hint = "A longer log helps if there is too little to go by. Otherwise look at how the answers are logged and at who has seen what."
            _unchecked(add, scope, "since %s, %s" % (max(start, min(days)).isoformat(), now.why), hint)
        else:
            note("%s is named for '%s', but nobody clearly leads it%s" % (who, scope, _cases(now, names[0], names[1:])))
    elif lead in names:
        for a in names:
            if a != lead:
                note("%s is named for '%s' as well, but %s alone leads it%s" % (a, scope, lead, _cases(now, lead, [a])))
        due = max(day_of(m.review_by) for m in current if m.agent == lead)
        late = [place for place, day in _changes(since, now) if day > due]
        if late:
            add(
                "CEN-004", scope, lead, "%s still leads '%s' although its mandate was due for review by %s; %d change(s) went to it after that day" % (lead, scope, due.isoformat(), len(late)),
                "Look at the choice again and write down a new date, or hand the scope over.", late,
            )
    else:
        numbers = _cases(now, lead, names)
        places = [place for place, _ in _changes(since, now)]
        if lead in former:
            add(
                "CEN-005", scope, lead, "'%s' was handed to %s on %s, but the others still follow %s%s" % (scope, who, start.isoformat(), lead, numbers),
                "The handover exists on paper only. Find out what %s still provides that the others do not get from %s." % (lead, who), places,
            )
        else:
            add(
                "CEN-001", scope, lead, "%s leads '%s'%s, but the mandate names %s" % (lead, scope, numbers, who),
                "Either name %s for this scope with a review date, or find out why the others do not follow %s." % (lead, who), places,
            )


def _changes(ev: _Evidence, now: _Judgement) -> typing.List[typing.Tuple[str, typing.Optional[datetime.date]]]:
    """Where, and on which day, the others changed to the lead's position."""
    if now.word is not None:
        return [change for r in ev.rulings if r.agent == now.lead for change in r.adopted]
    return [(d.place, d.day) for d in now.basis if d.went == now.lead]


def _cases(now: _Judgement, x: str, names: typing.Sequence[str] = ()) -> str:
    if now.word is not None:
        return " (%s has the last word in %d of %d questions, and the others adopt it)" % now.word[:3]
    decisions = now.basis
    xt, xa, ot, oa = _take_up(decisions, x)
    text = "%s was followed in %d of %d cases" % (x, xt, xa)
    if not oa:
        return " (%s; the others had nobody else to follow)" % text
    text += ", anyone else in %d of %d" % (ot, oa)
    for name in names:
        text += ", %s in %d of %d" % ((name,) + _take_up(decisions, name)[:2])
    return " (%s)" % text
