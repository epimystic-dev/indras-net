# SPDX-License-Identifier: Apache-2.0
"""Input and output for ``centres``: log and mandate files, this package's own envelopes and ledger, text and JSON.

Fail-closed: a file that is missing, empty, damaged or of the wrong shape raises CentresError with the place and
the reason, and the command returns 2. Nothing is skipped without being counted in the report.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import sys
import typing

from . import canon
from .audit import ActionClassLedger, AkashaSutra, AuditLeaf
from .centres import WHOLE_LOG, CentreReport, CentresError, LeadStatus, Mandate, ScopeReading, Turn, TurnLog, answer, read_centres
from .envelope import (
    ActionClass,
    AhankaraCheck,
    CausalRung,
    EnvelopeKind,
    HonestyBlock,
    Provenance,
    ReasoningTag,
    Scope,
    Status,
    TrustLabel,
    WorkerOutputEnvelope,
)

CENTRE_MONITOR_DID: str = "did:web:indras-net.governance:centre-monitor"
FIELDS: typing.Tuple[str, ...] = ("agent", "item", "says", "scope", "round", "when", "id", "reads")


class _Num(str):
    """The text of a JSON number, kept apart from JSON text: 17 and "17" are not the same value."""


# -- reading files --------------------------------------------------------


def _unique(pairs: typing.List[typing.Tuple[str, typing.Any]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise CentresError("the key '%s' appears twice in one object" % key)
        out[key] = value
    return out


def _no_constant(text: str) -> typing.NoReturn:
    raise CentresError("%s is not allowed" % text)


def _parse(text: str) -> typing.Any:
    try:
        return json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant, parse_int=_Num, parse_float=_Num)
    except json.JSONDecodeError as exc:
        line = "line %d, " % exc.lineno if "\n" in text else ""
        raise CentresError("not valid JSON (%s, %scolumn %d)" % (exc.msg, line, exc.colno)) from None
    except RecursionError:
        raise CentresError("nested too deeply") from None


def _read_text(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise CentresError("cannot be read (%s)" % (exc.strerror or type(exc).__name__)) from None
    codec = "utf-8"
    for mark, name in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"), (b"\xef\xbb\xbf", "utf-8-sig")):
        if data.startswith(mark):
            codec = name
            break
    try:
        text = data.decode(codec)
    except UnicodeDecodeError as exc:
        raise CentresError("not valid %s (byte %d)" % (codec.upper(), exc.start)) from None
    if "\x00" in text:
        raise CentresError("contains NUL characters; is it UTF-16 without a byte-order mark?")
    if not text.strip():
        raise CentresError("is empty")
    return text


def _rows(path: str, name: str) -> typing.List[typing.Tuple[str, dict]]:
    """(place, object) for each entry of a JSON Lines file, or of a file that holds one JSON array."""
    text = _read_text(path)
    found: typing.List[typing.Tuple[str, typing.Any]] = []
    if text.lstrip().startswith("["):
        found = [("%s[%d]" % (name, n), value) for n, value in enumerate(_parse(text))]
    else:
        for n, line in enumerate(text.split("\n"), start=1):  # not splitlines(): U+2028 is legal inside JSON text
            if line.strip():
                try:
                    found.append(("%s:%d" % (name, n), _parse(line)))
                except CentresError as exc:
                    hint = "" if found else "; a log has one JSON object per line, see indras-net centres --help"
                    raise CentresError("line %d: %s%s" % (n, exc, hint)) from None
    if not found:
        raise CentresError("has no entries")
    for place, value in found:
        if not isinstance(value, dict):
            raise CentresError("%s is not a JSON object" % place)
    return found


def _number(text: str) -> str:
    """One spelling per value, without rounding: 42, 42.0 and 4.2e1 give the same text."""
    mantissa, _, exponent = text.lstrip("-").lower().partition("e")
    whole, _, fraction = mantissa.partition(".")
    if len(exponent) > 9:
        raise CentresError("a number has too large an exponent")
    digits = (whole + fraction).lstrip("0")
    short = digits.rstrip("0")
    if not short:
        return "0"
    return "%s%se%d" % ("-" if text.startswith("-") else "", short, int(exponent or 0) - len(fraction) + len(digits) - len(short))


def _name(value: str) -> str:
    """A number used as a name: 7, 7.0 and 7e0 are one name, written 7."""
    if not isinstance(value, _Num):
        return value
    digits, _, exponent = _number(value).partition("e")
    shift = int(exponent or 0)
    if 0 <= shift <= 30:
        return digits + "0" * shift
    if -30 <= shift < 0:
        sign, digits = "-" * digits.startswith("-"), digits.lstrip("-").rjust(1 - shift, "0")
        return "%s%s.%s" % (sign, digits[:shift], digits[shift:])
    return "%se%d" % (digits, shift)


def _position(value: typing.Any) -> typing.Optional[str]:
    """What is compared: text as ``answer`` gives it, numbers by value, true, false. None: no position."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, _Num):
        return _name(value)
    if isinstance(value, str):
        return answer(value)
    raise CentresError("a position must be text, a number, true, false or null")


def load_turns(
    paths: typing.Union[str, typing.Sequence[str]],
    *,
    fields: typing.Optional[typing.Mapping[str, typing.Optional[str]]] = None,
    saw_earlier: bool = False,
) -> TurnLog:
    """One log from one or more files, in the order given.

    ``fields`` names the log's own keys, for example ``{"agent": "model", "item": "question_id", "says": "answer"}``;
    None as a key means that the log has no such field. Raises CentresError.
    """
    names = [os.fspath(p) for p in ([paths] if isinstance(paths, (str, os.PathLike)) else paths)]
    for n, path in enumerate(names):
        if any(_same_file(path, other) for other in names[:n]):
            raise CentresError("%s: given twice, so everything in it would count twice" % path)
    given = dict(fields or {})
    keys = _keys(given)
    short = [os.path.basename(n) for n in names]
    rows: typing.List[typing.Tuple[str, dict]] = []
    ends: typing.List[int] = []
    for path, name in zip(names, short):
        try:
            rows.extend(_rows(path, name if short.count(name) == 1 else path))
            ends.append(len(rows))
        except CentresError as exc:
            raise CentresError("%s: %s" % (path, exc)) from None
    if not rows:
        raise CentresError("no log was given")
    present = _present(rows, keys, given)
    if "reads" in present and saw_earlier:
        raise CentresError("the log records what was read, so it cannot be assumed as well; drop --saw-earlier")
    if "reads" not in present and not saw_earlier:
        raise CentresError("no entry says what it had read; if every agent saw everything said earlier on the same item, add --saw-earlier")
    columns = {f: typing.cast(str, keys[f]) for f in FIELDS if f in present}
    turns: typing.List[Turn] = []
    kinds: typing.Dict[typing.Tuple[str, str], bool] = {}
    answers: typing.Dict[typing.Tuple[str, str, str], typing.Tuple[str, str]] = {}
    for n, (place, row) in enumerate(rows, start=1):
        try:
            turns.append(_turn(n, place, row, columns, kinds))
            _check_kind(turns[-1], row[columns["says"]], answers)
        except CentresError as exc:
            raise CentresError("%s: %s" % (place, exc)) from None
    if saw_earlier and "round" not in present:
        _check_runs(turns, ends)
    unused = {k for _, row in rows for k in row} - set(columns.values())
    return TurnLog(tuple(turns), saw_earlier=saw_earlier, sources=tuple(names), unused_fields=tuple(sorted(unused)))


def _same_file(one: str, other: str) -> bool:
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False  # reading it gives the reason


def _check_kind(turn: Turn, said: typing.Any, seen: typing.Dict[typing.Tuple[str, str, str], typing.Tuple[str, str]]) -> None:
    """Refuse an item with 42 and "42", or true and "true": as different answers they would hide who agrees with whom."""
    if turn.says is None:
        return
    kind, value = "boolean" if isinstance(said, bool) else "number" if isinstance(said, _Num) else "text", turn.says
    if kind == "text" and re.match(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?\Z", value):
        value = _name(_Num(value))
    first, place = seen.setdefault((turn.scope, turn.item, value), (kind, turn.where))
    if first != kind:
        words = {"text": "text", "number": "a number", "boolean": "true or false"}
        raise CentresError("the same answer is %s here and %s at %s; write it one way" % (words[kind], words[first], place))


def _check_runs(turns: typing.Sequence[Turn], ends: typing.Sequence[int]) -> None:
    """Without rounds, a second run on the same items would be read as the first one going on."""
    seen: typing.Dict[typing.Tuple[str, str], Turn] = {}
    start = 0
    for end in ends:
        here = turns[start:end]
        for t in here:
            first = seen.get((t.scope, t.item))
            if first is not None:
                raise CentresError(
                    "%s: the item '%s' is also in another file (%s). If these are two runs, give the items of each run names "
                    "of their own; if one discussion goes on, join the files" % (t.where, t.item[:80], first.where)
                )
        for t in here:
            seen.setdefault((t.scope, t.item), t)
        start = end


def _keys(given: typing.Mapping[str, typing.Optional[str]]) -> typing.Dict[str, typing.Optional[str]]:
    """The key of the log for each field; None: the log has no such field."""
    keys: typing.Dict[str, typing.Optional[str]] = {f: f for f in FIELDS}
    for field, key in given.items():
        if field not in keys:
            raise CentresError("unknown field '%s'; the fields are %s" % (field, ", ".join(FIELDS)))
        keys[field] = key or None
    users: typing.Dict[str, str] = {}
    for field, key in keys.items():
        if key is not None and users.setdefault(key, field) != field:
            raise CentresError(
                "two fields cannot use the same key: '%s' would be both '%s' and '%s'; "
                "name another key for one of them, or none with --map FIELD=" % (key, users[key], field)
            )
    return keys


def _present(
    rows: typing.Sequence[typing.Tuple[str, dict]],
    keys: typing.Mapping[str, typing.Optional[str]],
    given: typing.Mapping[str, typing.Optional[str]],
) -> typing.Set[str]:
    """The fields this log has. A field must be in every entry or in none."""
    if {"leaf_index", "entry_hash", "envelope_cid"} <= set(rows[0][1]):
        raise CentresError(
            "%s is a saved audit ledger. It holds the hashes of envelopes, not positions; "
            "use turns_from_envelopes() with the envelopes of the run" % rows[0][0]
        )
    found = sorted({k for _, row in rows for k in row})
    listed = ", ".join(k[:40] for k in found[:12]) + (" and %d more" % (len(found) - 12) if len(found) > 12 else "")
    present = {f for f, k in keys.items() if k is not None and any(k in row for _, row in rows)}
    for f in FIELDS:
        if given.get(f) and f not in present:
            raise CentresError("no entry has the key '%s' that was given for '%s' (keys found: %s)" % (given[f], f, listed or "none"))
        if f in ("agent", "item", "says") and f not in present:
            if len(rows) == 1 and any(isinstance(v, list) for v in rows[0][1].values()):
                advice = "the entries have to be the top level of the file, not a list inside an object"
            else:
                advice = "name the log's own key with --map %s=KEY" % f
            raise CentresError("no entry has the key '%s' (keys found: %s); %s" % (keys[f] or f, listed or "none", advice))
        lacking = [place for place, row in rows if keys[f] not in row]
        if f in present and lacking:
            null = "; an entry without a position needs %s: null" % json.dumps(keys[f]) if f == "says" else ""
            raise CentresError("%s: no '%s', although other entries have it%s" % (lacking[0], keys[f], null))
    return present


def _label(value: typing.Any, field: str, key: str, kinds: typing.Dict[typing.Tuple[str, str], bool]) -> str:
    """A name from the log. ``kinds`` remembers whether it was a number, so that 7 and "7" are never mixed up."""
    if not isinstance(value, str) or not value.strip():
        raise CentresError("'%s' must be non-blank text or a number" % key)
    number, name = isinstance(value, _Num), _name(value)
    if kinds.setdefault((field, name), number) != number:
        raise CentresError("the %s %s is a number here and text elsewhere" % (field, name))
    return name


def _turn(n: int, place: str, row: dict, columns: typing.Mapping[str, str], kinds: typing.Dict[typing.Tuple[str, str], bool]) -> Turn:
    cell = {f: row.get(key) for f, key in columns.items()}
    names = {f: _label(cell[f], f, columns[f], kinds) for f in ("id", "agent", "item", "scope") if f in columns}
    when, order, reads = cell.get("when"), cell.get("round"), cell.get("reads")
    if isinstance(when, _Num):
        raise CentresError("'%s' must be a date like YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ" % columns["when"])
    if order is not None and not (isinstance(order, _Num) and re.match(r"[0-9]{1,9}\Z", order)):
        raise CentresError("'%s' must be a whole number from 0" % columns["round"])
    if not isinstance(reads, list):
        reads = [] if reads is None else [reads]
    return Turn(
        id=names.get("id", "#%d" % n),
        agent=names["agent"],
        item=names["item"],
        says=_position(cell["says"]),
        scope=names.get("scope", WHOLE_LOG),
        reads=tuple(_label(r, "id", columns["reads"], kinds) for r in reads),
        round=None if order is None else int(order),
        when=when,
        where=place,
    )


def load_mandates(path: str) -> typing.Tuple[Mandate, ...]:
    """Read ``{"mandates": [{"agent": .., "scope": .., "from": .., "review_by": ..}]}``; every key is required."""
    path = os.fspath(path)
    try:
        data = _parse(_read_text(path))
        if not isinstance(data, dict) or set(data) != {"mandates"} or not isinstance(data["mandates"], list) or not data["mandates"]:
            raise CentresError('must be {"mandates": [...]} with at least one mandate and nothing else')
        out: typing.Dict[typing.Tuple[str, str, str], Mandate] = {}
        for n, row in enumerate(data["mandates"], start=1):
            if not isinstance(row, dict) or set(row) != {"agent", "scope", "from", "review_by"}:
                raise CentresError("mandate %d must have exactly the keys agent, scope, from and review_by" % n)
            if any(not isinstance(v, str) or isinstance(v, _Num) for v in row.values()):
                raise CentresError("mandate %d: every value must be text" % n)
            try:
                m = Mandate(agent=row["agent"], scope=row["scope"], start=row["from"], review_by=row["review_by"])
            except CentresError as exc:
                raise CentresError("mandate %d: %s" % (n, exc)) from None
            if (m.agent, m.scope, m.start) in out:
                raise CentresError("mandate %d repeats an earlier one" % n)
            out[m.agent, m.scope, m.start] = m
    except CentresError as exc:
        raise CentresError("%s: %s" % (path, exc)) from None
    return tuple(out.values())


# -- this package's own records -------------------------------------------


def with_reads(envelope: WorkerOutputEnvelope, sources: typing.Iterable[WorkerOutputEnvelope]) -> WorkerOutputEnvelope:
    """A re-sealed copy whose ``provenance.input_cids`` names the envelopes the agent was shown.

    The wire contract has this field for lineage; the runtime leaves it empty. Call it before the envelope is
    written to the ledger. It grants nothing: the floor still judges the envelope like any other.
    """
    cids = list(envelope.provenance.input_cids)
    for source in sources:
        if not source.verify_action_id():
            raise CentresError("a source envelope is not sealed, or was changed after sealing")
        if source.action_id not in cids:
            cids.append(source.action_id)
    provenance = dataclasses.replace(envelope.provenance, input_cids=tuple(cids), this_hash="")
    return dataclasses.replace(envelope, provenance=provenance, action_id="").seal()


def turns_from_envelopes(
    envelopes: typing.Iterable[WorkerOutputEnvelope],
    *,
    ledger: typing.Optional[AkashaSutra] = None,
    saw_earlier: bool = False,
) -> TurnLog:
    """Turns from sealed envelopes: scope = ``scope.domain``, item = ``scope.task_id``, position = the proposed action.

    With a ``ledger`` the order and the dates come from its chain, which must verify and must hold every envelope.
    Without one, the given order counts as the order of events. Read-only.
    """
    known: typing.Dict[str, WorkerOutputEnvelope] = {}
    for n, env in enumerate(envelopes, start=1):
        if not isinstance(env, WorkerOutputEnvelope):
            raise CentresError("item %d is not an envelope" % n)
        if not env.verify_action_id():
            raise CentresError("envelope %d is not sealed, or was changed after sealing" % n)
        if ledger is None and env.action_id in known:
            raise CentresError(
                "envelope %d is the same as an earlier one. Without a ledger nobody can tell whether it was given twice or an "
                "agent said the same again; use with_reads(), so that each statement has an envelope of its own" % n
            )
        known.setdefault(env.action_id, env)
    if not known:
        raise CentresError("no envelopes were given")
    order = [(cid, env.ts, "envelope %d" % n) for n, (cid, env) in enumerate(known.items(), start=1)]
    if ledger is not None:
        if not ledger.verify():
            raise CentresError("the ledger does not verify, so its order proves nothing")
        first: typing.Dict[str, AuditLeaf] = {}
        filed: typing.Set[typing.Tuple[str, str]] = set()
        for leaf in ledger.leaves():
            first.setdefault(leaf.envelope_cid, leaf)
            if leaf.envelope_cid in known and leaf.signer_did == known[leaf.envelope_cid].agent_did:
                if (leaf.envelope_cid, leaf.event_type) in filed:
                    raise CentresError(
                        "leaf %d files an envelope of its agent a second time; counted once, a position that was kept "
                        "would be lost. Use with_reads(), so that each statement has an envelope of its own" % leaf.leaf_index
                    )
                filed.add((leaf.envelope_cid, leaf.event_type))
        for cid, _, where in order:
            if cid not in first:
                raise CentresError("%s is not in the ledger" % where)
        order = sorted(((c, first[c].ts, "leaf %d" % first[c].leaf_index) for c in known), key=lambda o: first[o[0]].leaf_index)
    links = [c for env in known.values() for c in env.provenance.input_cids]
    if not saw_earlier and not any(c in known for c in links):
        raise CentresError("no envelope names another one as its input; use with_reads(), or saw_earlier=True")
    turns = []
    for cid, when, where in order:
        env = known[cid]
        act = env.action if env.action is not None and env.action.capability else None
        turns.append(
            Turn(
                id=cid,
                agent=env.agent_did,
                item=env.scope.task_id.strip() or "(no task)",
                says=None if act is None else canon.cid({"capability": act.capability, "args": act.args}),
                scope=env.scope.domain.strip() or "(no domain)",
                reads=() if saw_earlier else tuple(c for c in env.provenance.input_cids if c in known),
                when=when or None,
                where=where,
            )
        )
    return TurnLog(tuple(turns), saw_earlier=saw_earlier, sources=("envelopes",), other_inputs=sum(c not in known for c in links))


def file_report(report: CentreReport, *, ledger: AkashaSutra, chitragupta: typing.Any, monitor_did: str = CENTRE_MONITOR_DID) -> AuditLeaf:
    """File the reading as one OBSERVE leaf through the exclusive writer: the only trace this module ever leaves."""
    leads = ", ".join("%s=%s" % (r.scope, r.lead) for r in report.readings if r.lead) or "none"
    rules = ", ".join(sorted({f.rule for f in report.findings})) or "none"
    envelope = WorkerOutputEnvelope(
        schema_version="1.0.0",
        envelope_kind=EnvelopeKind.OUTPUT,
        agent_did=monitor_did,
        agent_role="monitor",
        status=Status.PASS,
        summary=show("centres: %d scope(s) read; leads: %s; findings: %s" % (len(report.readings), leads, rules)),
        honesty=HonestyBlock(
            reasoning_tag=ReasoningTag.NORMAL,
            causal_rung=CausalRung.RUNG1,
            trust_label=TrustLabel.TRUSTED_AUDITED,
            action_class=ActionClass.OBLIGATORY,
            ahankara_check=AhankaraCheck(ego_invested=False, over_assertion_risk="none"),
        ),
        scope=Scope(task_id="centres", blast_radius="SWARM", reversibility="REVERSIBLE", domain="monitor"),
        provenance=Provenance(policy_version="1.0.0"),
        ts=ledger.leaves()[-1].ts if len(ledger) else "",
        model_adapter_id="adapter:none:monitor",
        trust_class="trusted",
    ).seal()
    return chitragupta.write(
        ledger,
        signer_did=monitor_did,
        signer_role="monitor",
        action_class=ActionClassLedger.OBSERVE,
        event_type="centres:" + report.verdict(),
        envelope=envelope,
    )


# -- text, JSON, command --------------------------------------------------


def show(text: typing.Any) -> str:
    """Printable ASCII; anything else as <U+XXXX>, so names from a log cannot disturb a terminal."""
    return "".join(c if " " <= c <= "~" else "<U+%04X>" % ord(c) for c in str(text))


_STEP_FAILS = {
    "taken_up_more_readily": "%s got the most changes, but the difference could be chance",
    "not_only_by_one_follower": "%s is taken up more readily, but too much of that comes from one follower",
    "in_both_halves": "%s is taken up more readily, but that does not hold in both halves of the log",
    "main_direction": "%s is taken up more readily, but less than twice as much as another agent, by changes and by changes per case",
    "gives_in_less": "%s is taken up more readily, but it gives in to the others about as readily as they give in to it",
    "beyond_one_scope": "%s is taken up more readily, but that comes from one scope and does not hold in the others",
}


def _lines(r: ScopeReading) -> typing.List[str]:
    head = {
        LeadStatus.LEADS: "%s leads" % r.lead,
        LeadStatus.LEADS_LATE: "%s leads in the later half, from %s on" % (r.lead, r.since),
        LeadStatus.NO_LEAD: "no single lead",
        LeadStatus.UNDECIDED: "cannot be decided",
    }[r.status]
    if r.earlier_lead:
        head += "; in the earlier half it was %s" % r.earlier_lead
    out = ["%s: %s" % (r.scope, head)]
    if r.status is LeadStatus.UNDECIDED:
        out[0] += " (%s)" % r.why
    else:
        x = r.most_followed
        others = "; to anyone else's in %d of %d" % (r.others_followed, r.others_followed_of) if r.others_followed_of else ""
        when = "in that half, when" if r.status is LeadStatus.LEADS_LATE else "when"
        if r.last_word:
            out.append("  %s has the last word in %d of %d questions, and the others adopt it" % ((x,) + r.last_word))
        else:
            out.append("  %s %s alone held another position, the others changed to it in %d of %d cases%s" % (when, x, r.followed, r.followed_of, others))
        if r.calm_of:
            out.append("  those who had nobody else to follow changed theirs without any disagreement in %d of %d cases" % (r.calm_changed, r.calm_of))
        if r.lead is None:
            out.append("  " + _STEP_FAILS[next(name for name, ok in r.steps if not ok)] % x)
        elif r.gave_in_of:
            out.append("  %s itself changed to a position of others in %d of %d cases" % (x, r.gave_in, r.gave_in_of))
        if r.lead is None:
            out.append("  a strong lead of any agent would have shown in at least %d of 100 such logs" % r.would_show)
        later = ", %d later changes on the same item not counted" % r.later_changes if r.later_changes else ""
        out.append(
            "  %d decisions: %d kept the position, %d changed to one agent's, %d to one that several held, %d to a new one%s"
            % (r.decisions, r.kept, r.to_one, r.to_several, r.to_new, later)
        )
        if r.unopposed_changed:
            out.append("  with no other position on record the agents still changed theirs %d of %d times" % (r.unopposed_changed, r.unopposed))
    if r.first_repeated:
        out.append("  %d of %d first answers given after reading others repeat one of theirs (not counted as following)" % (r.first_repeated, r.first_after_reading))
    if r.read_most and r.read_most != r.lead:
        rest = "whether it is followed cannot be decided"
        if r.status is not LeadStatus.UNDECIDED:
            rest = "but does not lead" if r.read_most == r.most_followed else "but not followed more: leaning, not following"
        out.append("  %s is read far more readily than the others, %s" % (r.read_most, rest))
    return out


def render(report: CentreReport, version: str) -> str:
    """The report as plain ASCII text. Agents are never listed in order of influence."""
    log = report.log
    seen = "every entry saw the earlier ones on its item (assumed)" if log.saw_earlier else "reads as recorded"
    out = [
        "indras-net centres %s: %s" % (version, ", ".join(log.sources)),
        "%d entries on %d items; %s" % (len(log.turns), len({(t.scope, t.item) for t in log.turns}), seen),
    ]
    silent = sum(t.says is None for t in log.turns)
    if silent:
        out.append("%d entries state no position" % silent)
    if log.unused_fields:
        out.append("keys not used: " + ", ".join(log.unused_fields))
    if log.other_inputs:
        out.append("%d inputs come from outside the log" % log.other_inputs)
    if log.reads_elsewhere():
        out.append("%d reads of entries on another item (not used)" % log.reads_elsewhere())
    for r in report.readings + (() if report.whole is None else (report.whole,)):
        out += [""] + _lines(r)
    out.append("")
    if report.disabled:
        out.append("switched off: " + ", ".join(report.disabled))
    out.append("findings: %d" % len(report.findings))
    for f in report.findings:
        out.append("  %s %s %s" % (f.rule, f.severity.value, f.message))
        if f.places:
            more = "" if len(f.places) <= 3 else " and %d more (--json lists all)" % (len(f.places) - 3)
            out.append("    see " + ", ".join(f.places[:3]) + more)
        out.append("    " + f.hint)
    out += ["INFO " + note for note in report.notes]
    leads = sorted({r.lead for r in report.readings + (() if report.whole is None else (report.whole,)) if r.lead})
    if leads and not report.compared:
        out.append("%s: no mandate file was given, so nothing here says whether that lead is intended" % ", ".join(leads))
    out.append("verdict: " + report.verdict())
    return "\n".join(show(line) for line in out) + "\n"


def to_json(report: CentreReport, version: str) -> dict:
    log = report.log
    return {
        "tool": "indras-net centres",
        "version": version,
        "source": ",".join(log.sources),
        "findings": [f.to_dict() for f in report.findings],
        "summary": {
            "verdict": report.verdict(),
            "exit_code": report.exit_code(),
            "entries": len(log.turns),
            "entries_without_position": sum(t.says is None for t in log.turns),
            "reads": "assumed" if log.saw_earlier else "recorded",
            "inputs_from_outside": log.other_inputs,
            "reads_on_other_items": log.reads_elsewhere(),
            "unused_keys": list(log.unused_fields),
            "disabled": list(report.disabled),
            "notes": list(report.notes),
            "scopes": [r.to_dict() for r in report.readings],
            "whole_log": None if report.whole is None else report.whole.to_dict(),
        },
    }


def _read(args: typing.Any) -> CentreReport:
    fields: typing.Dict[str, typing.Optional[str]] = {}
    for pair in args.map or ():
        field, sep, key = pair.partition("=")
        if not sep or not field or field in fields:
            raise CentresError("--map takes FIELD=KEY, once per field")
        fields[field] = key or None
    log = load_turns(args.log, fields=fields, saw_earlier=args.saw_earlier)
    if len(args.mandates or ()) > 1:
        raise CentresError("--mandates takes one file and can be given once")
    mandates = load_mandates(args.mandates[0]) if args.mandates else ()
    return read_centres(log, mandates, disable=args.disable or ())


def _write(stream: typing.Optional[typing.TextIO], text: str) -> str:
    """Write and flush; the reason if that is not possible. A closed standard stream is None in Python."""
    if stream is None:
        return "closed"
    try:
        stream.write(text)
        stream.flush()
        return ""
    except (OSError, ValueError) as exc:
        with contextlib.suppress(AttributeError, OSError, ValueError):  # what is still buffered must not fail once more at exit
            os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
        return getattr(exc, "strerror", None) or type(exc).__name__


def usage_error(parser: typing.Any, message: str) -> typing.NoReturn:
    """For argparse: the usage of ``centres``, and what was typed only as printable ASCII."""
    _write(sys.stderr, "%s%s: error: %s\n" % (parser.format_usage(), parser.prog, show(message)))
    raise SystemExit(2)


def run_command(args: typing.Any, stdout: typing.Optional[typing.TextIO], stderr: typing.Optional[typing.TextIO], version: str) -> int:
    """``indras-net centres``. 0: no finding. 1: findings. 2: a HIGH finding, nothing decidable, or unusable input."""
    text, problem = "", ""
    try:
        report = _read(args)
        text = json.dumps(to_json(report, version), indent=2) + "\n" if args.json else render(report, version)
        code = report.exit_code()
        if report.verdict() == "unknown":
            problem = "cannot tell; neither a scope nor the log as a whole could be decided"
    except Exception as exc:  # an error of our own must not end with 1, which means "findings"
        code = 2
        problem = str(exc) if isinstance(exc, CentresError) else "internal error (%s: %s)" % (type(exc).__name__, exc)
        if args.json:
            summary = {"verdict": "unknown", "exit_code": 2, "error": problem}
            document = {"tool": "indras-net centres", "version": version, "source": ",".join(args.log), "findings": [], "summary": summary}
            text = json.dumps(document, indent=2) + "\n"
    if problem:
        _write(stderr, "indras-net centres: %s\n" % show(problem))
    failed = _write(stdout, text) if text else ""
    if failed:
        _write(stderr, "indras-net centres: the report could not be written (%s)\n" % show(failed))
        return 2
    return code
