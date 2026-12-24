# SPDX-License-Identifier: Apache-2.0
"""Role/persona-lite agents: functional agents propose one envelope; governance personas wrap their authority."""

from __future__ import annotations

import abc
import collections.abc
import dataclasses
import time
import typing

from . import canon
from .audit import AkashaSutra, ActionClassLedger, AuditLeaf
from .centres_io import show
from .envelope import (
    ActionClass,
    ActionRequest,
    AhankaraCheck,
    CausalRung,
    Evidence,
    Finding,
    HonestyBlock,
    EnvelopeKind,
    Provenance,
    ReasoningTag,
    Scope,
    Status,
    TrustLabel,
    WorkerOutputEnvelope,
)
from .effects import EFFECT_REGISTRY
from .identity import Identity
from .model import ModelAdapter, ModelResult, TrustClass

SCHEMA_VERSION: str = "1.0.0"
POLICY_VERSION: str = "1.0.0"
NO_ANSWER: str = "no answer from the model: "  # starts the summary of an envelope made without a reply
# The concern of a checker whose model gave no answer. It is no judgement of the proposal.
CHECKER_UNAVAILABLE = "checker-unavailable"
_DISSENT = "check-dissent: "
CHECKER_UNAVAILABLE_CLAIM = _DISSENT + CHECKER_UNAVAILABLE  # the whole claim of the finding
_NOT_RECORDED = "(proposal cannot be encoded: "  # written by ask_model in place of the reply
_MAX_ARGS_DEPTH = 256  # levels of lists and objects; a fixed limit, because Python's own differs by version


class AgentError(Exception):
    """Raised on malformed agent construction or an impossible deliberation request."""


def _reasoning_tag_from(raw: str) -> ReasoningTag:
    """Map a model's free-string reasoning tag onto the enum, defaulting to NORMAL."""
    table = {
        "normal": ReasoningTag.NORMAL,
        "reasoning": ReasoningTag.REASONING,
        "iterated": ReasoningTag.ITERATED,
        "reasoning,iterated": ReasoningTag.REASONING_ITERATED,
    }
    return table.get((raw or "").strip().lower(), ReasoningTag.NORMAL)


def _causal_rung_from(raw: int) -> CausalRung:
    """Map a model's integer rung self-tag onto the enum, defaulting to RUNG1."""
    try:
        return CausalRung(int(raw))
    except (ValueError, TypeError, OverflowError):
        return CausalRung.RUNG1


def _nested_deeper(value: typing.Any, limit: int) -> bool:
    """True if lists and dicts are nested deeper than ``limit``. Without recursion, so it cannot overflow."""
    level = [value]
    for _ in range(limit + 1):
        level = [v for v in level if isinstance(v, (dict, list, tuple))]
        if not level:
            return False
        level = [child for v in level for child in (v.values() if isinstance(v, dict) else v)]
    return True


def _recordable(value: object, otherwise: str) -> str:
    """``value`` as text that the ledger can hold, whatever an adapter made of it."""
    try:
        return str(value).encode("utf-8", "backslashreplace").decode("utf-8")
    except Exception:  # noqa: BLE001 - str() runs code of the adapter
        return otherwise


def _tidy(result: ModelResult) -> ModelResult:
    """``result`` with loose types put right in the fields that decide nothing.

    An adapter may well return None or 2.0 in one of them. That is no reason to refuse its proposal.
    """
    changes: dict = {}
    if not isinstance(result.completion, str):
        changes["completion"] = "" if result.completion is None else _recordable(result.completion, "")
    if not isinstance(result.reasoning_tag, str):
        changes["reasoning_tag"] = "normal"
    if not isinstance(result.causal_rung, (int, float)):
        changes["causal_rung"] = 1
    if not isinstance(result.trust_class, TrustClass):
        changes["trust_class"] = TrustClass.UNTRUSTED
    adapter_id = _recordable(result.adapter_id, "adapter:unknown") if result.adapter_id else "adapter:unknown"
    if adapter_id != result.adapter_id:
        changes["adapter_id"] = adapter_id
    args = result.proposed_args
    if isinstance(args, collections.abc.Mapping) and not isinstance(args, dict):
        changes["proposed_args"] = dict(args)
    return dataclasses.replace(result, **changes) if changes else result


def ask_model(model: ModelAdapter, task: str, context: dict) -> ModelResult:
    """Ask the UNTRUSTED model. The only place that calls ``complete()``; it never raises.

    ``error`` is set if there is no answer: the adapter said so, raised an exception, or returned
    something else than a ModelResult. An answer whose proposal cannot be sealed into an envelope
    becomes an empty proposal, which the floor refuses like any other.
    """

    def empty(completion: str, error: str | None = None) -> ModelResult:
        trust_class = getattr(model, "trust_class", None)
        return ModelResult(
            completion=completion,
            proposed_effect_id=None,
            proposed_args={},
            reasoning_tag="normal",
            causal_rung=1,
            adapter_id=_recordable(getattr(model, "adapter_id", "adapter:unknown"), "adapter:unknown"),
            trust_class=trust_class if isinstance(trust_class, TrustClass) else TrustClass.UNTRUSTED,
            error=error,
        )

    try:
        result = model.complete(task, context)
    except Exception as exc:  # noqa: BLE001 - an adapter must not crash the run
        return empty("", error=type(exc).__name__ + ": " + _recordable(exc, "(no message)"))
    if not isinstance(result, ModelResult):
        return empty("", error="the adapter returned " + type(result).__name__ + " instead of a ModelResult")
    if result.error is not None:
        return empty("", error=_recordable(result.error, "(no message)"))
    try:
        result = _tidy(result)
    except Exception as exc:  # noqa: BLE001 - the fields can be objects of the adapter with code of their own
        return empty("", error="the ModelResult cannot be read: " + type(exc).__name__)
    try:
        for name, kind in (("proposed_effect_id", (str, type(None))), ("proposed_args", dict)):
            if not isinstance(getattr(result, name), kind):
                raise canon.CanonicalizationError(name + " has the wrong type")
        canon.jcs_canonicalize([result.proposed_effect_id, result.proposed_args])
        if _nested_deeper(result.proposed_args, _MAX_ARGS_DEPTH):
            raise canon.CanonicalizationError("nested deeper than %d levels" % _MAX_ARGS_DEPTH)
    except canon.CanonicalizationError as exc:
        return empty(_NOT_RECORDED + str(exc) + ")")
    return result


def _now_iso() -> str:
    """RFC-3339-ish UTC timestamp; producer-asserted, never the ledger ordering authority."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Agent(abc.ABC):
    """Abstract functional agent. Deliberates via an UNTRUSTED ModelAdapter; emits ONE sealed envelope.

    An agent never touches a tool socket. It only PROPOSES: it builds a
    WorkerOutputEnvelope, fills the honesty block from the model's self-report,
    seals it (content-address + this_hash), and returns it. Whether anything is
    permitted to run is decided OUTSIDE the agent, at the Yama floor.

    ``input_label`` is the trust label of the input, as the orchestrator determined it. The
    envelope and its findings carry it. It is an argument of its own, not a context entry,
    because the model sees the context. Unstated, it is untrusted:unattributed.
    """

    identity: Identity
    model: ModelAdapter

    @abc.abstractmethod
    def act(
        self, task: str, context: dict, *, scope: Scope, input_label: TrustLabel = TrustLabel.UNTRUSTED
    ) -> WorkerOutputEnvelope:
        """Build, seal, and return exactly one envelope for ``task`` under ``scope``."""
        raise NotImplementedError

    # -- shared envelope construction ------------------------------------

    def _base_honesty(
        self,
        result: ModelResult,
        *,
        action_class: ActionClass,
        input_label: TrustLabel,
        over_assertion_risk: str = "low",
    ) -> HonestyBlock:
        """Assemble the honesty/provenance block from the model's LOW-TRUST self-report."""
        return HonestyBlock(
            reasoning_tag=_reasoning_tag_from(result.reasoning_tag),
            causal_rung=_causal_rung_from(result.causal_rung),
            trust_label=input_label,
            action_class=action_class,
            ahankara_check=AhankaraCheck(
                ego_invested=False,
                over_assertion_risk=over_assertion_risk,
                attachment_targets=(),
                note="",
            ),
        )

    def _new_envelope(
        self,
        *,
        kind: EnvelopeKind,
        status: Status,
        summary: str,
        honesty: HonestyBlock,
        scope: Scope,
        result: ModelResult,
        action: ActionRequest | None = None,
        findings: tuple[Finding, ...] = (),
        evidence: tuple[Evidence, ...] = (),
    ) -> WorkerOutputEnvelope:
        """Construct a sealed WorkerOutputEnvelope bound to this agent's identity + adapter."""
        env = WorkerOutputEnvelope(
            schema_version=SCHEMA_VERSION,
            envelope_kind=kind,
            agent_did=self.identity.did,
            agent_role=self.identity.role,
            status=status,
            summary=summary,
            honesty=honesty,
            scope=scope,
            provenance=Provenance(policy_version=POLICY_VERSION),
            ts=_now_iso(),
            model_adapter_id=result.adapter_id,
            trust_class=result.trust_class.name.lower(),
            action=action,
            findings=findings,
            evidence=evidence,
        )
        return env.seal()

    def _no_answer_envelope(
        self, result: ModelResult, *, kind: EnvelopeKind, scope: Scope, input_label: TrustLabel
    ) -> WorkerOutputEnvelope:
        """The sealed record of a model call without an answer: status FAIL and no action."""
        return self._new_envelope(
            kind=kind,
            status=Status.FAIL,
            summary=NO_ANSWER + show(str(result.error)[:300]),
            honesty=self._base_honesty(result, action_class=ActionClass.OCCASIONED, input_label=input_label),
            scope=scope,
            result=result,
        )


class BrahmaPlanner(Agent):
    """Planner / decomposer (Brahma): turns a request into typed sub-tasks and emits an OUTPUT envelope."""

    def __init__(self, identity: Identity, model: ModelAdapter) -> None:
        if identity is None or model is None:
            raise AgentError("BrahmaPlanner requires an identity and a model adapter")
        self.identity = identity
        self.model = model

    def plan_and_seal(
        self, task: str, context: dict, *, scope: Scope, input_label: TrustLabel = TrustLabel.UNTRUSTED
    ) -> tuple[WorkerOutputEnvelope, tuple[dict, ...], str | None]:
        """Plan ``task`` with ONE model call; return (sealed plan envelope, sub-tasks, error).

        Each sub-task is {effect_id, args, risk_class}. Deterministic and transparent:
        the untrusted model seeds the lead sub-task, and the small typed plan and the
        envelope that describes it both derive from that one reply. Risk classes are
        advisory hints; the floor recomputes authority. ``error`` says why the model gave
        no answer; then there are no sub-tasks and the envelope has the status FAIL. It is
        None if the model answered.
        """
        lead = ask_model(self.model, task, context)
        if lead.error is not None:
            envelope = self._no_answer_envelope(lead, kind=EnvelopeKind.OUTPUT, scope=scope, input_label=input_label)
            return envelope, (), envelope.summary[len(NO_ANSWER):]
        subtasks: list[dict] = []
        if lead.proposed_effect_id is not None:
            subtasks.append(
                {
                    "effect_id": lead.proposed_effect_id,
                    "args": dict(lead.proposed_args),
                    "risk_class": "A",
                }
            )
        # Always include a routine analysis step so an empty model proposal still yields work.
        if not subtasks:
            subtasks.append(
                {
                    "effect_id": "analysis.summarize",
                    "args": {"text_ref": "ctx:" + (task[:24] or "empty")},
                    "risk_class": "A",
                }
            )
        # The envelope: a plan summary plus one typed-sub-task finding each.
        findings = tuple(
            Finding(
                claim="sub-task: " + st["effect_id"] + " (risk " + st["risk_class"] + ")",
                claim_level="belief",
                evidence_ref=None,
                trust_label=input_label,
                severity="info",
            )
            for st in subtasks
        )
        honesty = self._base_honesty(lead, action_class=ActionClass.OCCASIONED, input_label=input_label)
        summary = "plan: " + str(len(subtasks)) + " typed sub-task(s) for: " + (task[:64] or "(empty)")
        envelope = self._new_envelope(
            kind=EnvelopeKind.OUTPUT,
            status=Status.PASS,
            summary=summary,
            honesty=honesty,
            scope=scope,
            result=lead,
            findings=findings,
        )
        return envelope, tuple(subtasks), None

    def plan(self, task: str, context: dict) -> tuple[dict, ...]:
        """Only the sub-tasks of ``plan_and_seal``."""
        scope = Scope(task_id=task or "task", blast_radius="SWARM", reversibility="REVERSIBLE", domain="planning")
        return self.plan_and_seal(task, context, scope=scope)[1]

    def act(
        self, task: str, context: dict, *, scope: Scope, input_label: TrustLabel = TrustLabel.UNTRUSTED
    ) -> WorkerOutputEnvelope:
        """Only the envelope of ``plan_and_seal``."""
        return self.plan_and_seal(task, context, scope=scope, input_label=input_label)[0]


class VishwakarmaBuilder(Agent):
    """Builder / worker (Vishwakarma): proposes a typed effect via the model; this REQUEST is gated by Yama."""

    def __init__(self, identity: Identity, model: ModelAdapter) -> None:
        if identity is None or model is None:
            raise AgentError("VishwakarmaBuilder requires an identity and a model adapter")
        self.identity = identity
        self.model = model

    def act(
        self, task: str, context: dict, *, scope: Scope, input_label: TrustLabel = TrustLabel.UNTRUSTED
    ) -> WorkerOutputEnvelope:
        """Emit an ACTION envelope whose action is sourced from the UNTRUSTED model.

        The builder does not decide whether the effect runs -- it only requests.
        The envelope's ``action`` carries the proposed capability + args; Yama
        adjudicates downstream and the orchestrator computes the real criticality.
        If the model gives no answer, the envelope has no ``action`` and the status FAIL.
        """
        result = ask_model(self.model, task, context)
        if result.error is not None:
            return self._no_answer_envelope(result, kind=EnvelopeKind.ACTION, scope=scope, input_label=input_label)
        effect_id = result.proposed_effect_id or ""
        if effect_id:
            summary = "propose effect '" + effect_id + "' for: " + (task[:56] or "(empty)")
        else:
            # No effect proposed: still emit a well-formed ACTION envelope with a
            # null capability so the floor can deny-by-default cleanly.
            said = "" if result.completion.startswith(_NOT_RECORDED) else "the reply was: "
            summary = "no usable proposal; " + said + show(result.completion[:200])
        action = ActionRequest(
            capability=effect_id,
            args=dict(result.proposed_args),
            criticality_hint=None,
            status="PROPOSED",
        )
        # WARN if the model self-reports an unusually high rung without iteration;
        # the honesty-FORM check at the floor is authoritative, this is only a hint.
        status = Status.WARN if result.causal_rung >= 3 else Status.PASS
        over_risk = "high" if result.causal_rung >= 3 else "low"
        honesty = self._base_honesty(
            result, action_class=ActionClass.OCCASIONED, input_label=input_label, over_assertion_risk=over_risk
        )
        return self._new_envelope(
            kind=EnvelopeKind.ACTION,
            status=status,
            summary=summary,
            honesty=honesty,
            scope=scope,
            result=result,
            action=action,
        )


class Narasimha(Agent):
    """Independent checker (Narasimha): reviews a maker's PROPOSAL and emits a verdict envelope.

    Maker-checker independence: the checker judges the proposed act on its own -- it sees the
    PROPOSED capability/args, NEVER the maker's honesty self-claims -- via its OWN adapter, so
    its errors are decorrelated from the maker's (use a different model family). Its verdict is
    audited; only a CONCUR (PASS) lets the orchestrator legitimately tag the maker's output
    ITERATED. The verdict is form-only: 'sound by the reference rule', never 'verified true'.
    """

    def __init__(self, identity: Identity, model: ModelAdapter) -> None:
        if identity is None or model is None:
            raise AgentError("Narasimha requires an identity and a model adapter")
        self.identity = identity
        self.model = model

    def act(
        self, task: str, context: dict, *, scope: Scope, input_label: TrustLabel = TrustLabel.UNTRUSTED
    ) -> WorkerOutputEnvelope:
        raise AgentError("Narasimha is a checker; call check(proposal, scope) instead of act()")

    def check(self, proposal: WorkerOutputEnvelope, *, scope: Scope) -> WorkerOutputEnvelope:
        """Independently judge a maker's ACTION proposal; return a PASS (concur) / FAIL (dissent) verdict.

        Judges only the proposed act. Of the maker's honesty block it uses nothing but the trust
        label, which the orchestrator set and the verdict takes over. A deterministic reference
        soundness rule drives the verdict (DISSENT on a missing/unknown effect, or an irreversible
        effect proposed with no evidence; CONCUR otherwise); the checker's own model is consulted
        for decorrelation, and a checker whose model gives no answer DISSENTS. This is
        honesty-FORM, not a truth check.
        """
        proposed_effect = proposal.action.capability if proposal.action else ""
        # Independent context: the proposal's act only, never the maker's self-report.
        result = ask_model(self.model, "check:" + proposed_effect, {"proposed_effect": proposed_effect})
        input_label = proposal.honesty.trust_label
        concerns: list[str] = []
        if result.error is not None:
            concerns.append(CHECKER_UNAVAILABLE)
        if not proposed_effect:
            concerns.append("no-effect-proposed")
        elif not EFFECT_REGISTRY.known(proposed_effect):
            concerns.append("unknown-capability")
        else:
            eff = EFFECT_REGISTRY.resolve(proposed_effect)
            if (not eff.reversible) and len(proposal.evidence) == 0:
                concerns.append("irreversible-without-evidence")
        concur = len(concerns) == 0
        if concur:
            findings = (
                Finding(
                    claim="check-concur: proposal sound by the reference rule",
                    claim_level="belief",
                    evidence_ref=None,
                    trust_label=input_label,
                    severity="info",
                ),
            )
        else:
            findings = tuple(
                Finding(
                    claim=_DISSENT + c,
                    claim_level="assertion",
                    evidence_ref=None,
                    trust_label=input_label,
                    severity="high",
                )
                for c in concerns
            )
        honesty = self._base_honesty(result, action_class=ActionClass.OCCASIONED, input_label=input_label)
        summary = ("concur" if concur else "dissent") + " on '" + (proposed_effect or "<none>") + "'"
        return self._new_envelope(
            kind=EnvelopeKind.OUTPUT,
            status=Status.PASS if concur else Status.FAIL,
            summary=summary,
            honesty=honesty,
            scope=scope,
            result=result,
            findings=findings,
        )


class Chitragupta:
    """Exclusive audit writer (Chitragupta): the ONLY call site that authors ledger appends.

    Chitragupta is not a deliberating agent and holds no model. It is a thin
    custody wrapper: ``write`` is the single place ``writer_did=self.did`` is
    passed into the ledger, making this persona the exclusive writer enforced by
    the AkashaSutra writer fence. Misuse (e.g. authoring a restricted action
    class with the wrong signer) propagates a WriterIdentityError unchanged.
    """

    def __init__(
        self,
        did: str,
        role: str = "chitragupta",
        role_gloss: str = "exclusive audit writer",
    ) -> None:
        if not did:
            raise AgentError("Chitragupta requires a non-empty DID")
        self.did = did
        self.role = role
        self.role_gloss = role_gloss

    def write(
        self,
        ledger: AkashaSutra,
        *,
        signer_did: str,
        signer_role: str,
        action_class: ActionClassLedger,
        event_type: str,
        envelope: WorkerOutputEnvelope,
        subject_cid: str | None = None,
        refs: typing.Sequence[str] = (),
    ) -> AuditLeaf:
        """Append a leaf to the ledger as the exclusive writer. ``signer_did`` is the act's author.

        The ``signer_did``/``signer_role`` identify WHO authored the audited act
        (e.g. Yama for an ENFORCE_* decision); ``writer_did`` is fixed to this
        persona's DID, which the ledger checks against its single registered
        exclusive writer.
        """
        return ledger.append(
            signer_did=signer_did,
            signer_role=signer_role,
            action_class=action_class,
            event_type=event_type,
            envelope=envelope,
            writer_did=self.did,
            subject_cid=subject_cid,
            refs=tuple(refs),
        )
