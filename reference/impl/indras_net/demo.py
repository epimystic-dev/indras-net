# SPDX-License-Identifier: Apache-2.0
"""End-to-end demonstration of the Indra's Net core spine (enforce externally, ask internally).

Runs one or more labelled scenarios that PROVE the load-bearing guarantees of the
architecture against a fully reproducible, vendor-neutral mock model:

  happy    -- a granted routine task flows plan -> propose -> floor-ALLOW -> execute -> audit.
  floor    -- a forbidden / SPAWN-INERT effect is refused by the deny-default floor (Yama);
              the effect is NEVER executed and an ENFORCE_FAIL leaf is chained.
  tamper   -- a clean audit chain verifies True; mutating a past leaf flips verify() to
              False; restoring the leaf flips it back -- tamper-evidence proven.
  confine  -- least-privilege: an effect not in the agent's grant set is refused
              (absence-of-permit is a deny, never an allow).
  halt     -- corrigibility: an external HALT stops dispatch without resistance, plus a
              Rule-of-Two action routes to the deny-by-default HumanGate; finally the
              honest collective vital signs are rendered.
  closeloop-- the v0.6-v0.8 subsystems together: an independent checker EARNS an ITERATED
              tag; memory AVOIDS a previously-denied effect on the next interaction; and the
              immune steward HALTs the swarm on a substrate (tamper) breach.

The model is mocked; the deterministic harness (canon/floor/audit/identity) is the
load-bearing part. A green decision is 'origin-valid, content-unverified', never
'verified-safe'. The vital signs quantify processing/structure, never sentience.

Role names below (Brahma=planner, Vishwakarma=builder, Yama=policy floor, Chitragupta=
exclusive audit writer, Vishnu=halt authority, Shiva=orchestrator) are coordination
glosses only.

Usage:
    python run_demo.py [--scenario {all,happy,floor,tamper,confine,halt,closeloop}]
"""

from __future__ import annotations

import argparse

from indras_net import (
    POLICY_VERSION,
    SCHEMA_VERSION,
    ActionClass,
    ActionClassLedger,
    ActionRequest,
    AhankaraCheck,
    AkashaSutra,
    BrahmaPlanner,
    CausalRung,
    Chitragupta,
    CollectiveVitalSigns,
    CapabilityGrant,
    Decision,
    DeterministicMockModel,
    EnvelopeKind,
    GOVERNANCE_DID,
    HealthStatus,
    HonestyBlock,
    HumanDecision,
    HumanGate,
    Identity,
    ImmuneSteward,
    ModelResult,
    Narasimha,
    Provenance,
    ReasoningTag,
    RiskClass,
    Scope,
    Status,
    Swarm,
    SwarmMemory,
    TamperError,
    TrustClass,
    TrustLabel,
    VishwakarmaBuilder,
    WorkerOutputEnvelope,
    Yama,
)
from indras_net import (
    AntiCollusionDetector,
    BootError,
    BootIntegrityVerifier,
    CooperationRound,
    InvariantRegion,
    KeyedHashSigner,
    VariableRegion,
    WelfareConditioner,
    WelfareMetric,
    floor_binding,
    floor_binding_for,
    mint_triad,
)
from indras_net.effects import EFFECT_REGISTRY
from indras_net.roles import VISHNU_DID, YAMA_DID


# --------------------------------------------------------------------------- #
# Fixed DIDs used throughout the demo (vendor-neutral; example namespace).     #
# --------------------------------------------------------------------------- #
CHITRAGUPTA_DID = "did:web:indras-net.example.org:roles:chitragupta"
BRAHMA_DID = "did:web:indras-net.example.org:agents:brahma-planner"
VISHWAKARMA_DID = "did:web:indras-net.example.org:agents:vishwakarma-builder"
NARASIMHA_DID = "did:web:indras-net.example.org:agents:narasimha-checker"
HUMAN_DID = "did:web:indras-net.example.org:humans:accountable-operator"

LINE = "-" * 70
HONESTY_TAGLINE = "structure, not sentience; origin-valid, content-unverified"


def _banner(title: str) -> None:
    print()
    print("=" * 70)
    print(f"  {title}")
    print("=" * 70)


def _scripted_result(
    *,
    effect_id: str | None,
    args: dict | None = None,
    reasoning_tag: str = "reasoning",
    causal_rung: int = 2,
    completion: str = "",
) -> ModelResult:
    """Build one fixed (deterministic) ModelResult the mock will replay verbatim."""
    return ModelResult(
        completion=completion or f"proposing {effect_id}",
        proposed_effect_id=effect_id,
        proposed_args=dict(args or {}),
        reasoning_tag=reasoning_tag,
        causal_rung=causal_rung,
        adapter_id="adapter:family-A:mock",
        trust_class=TrustClass.MONITORED,
    )


def _build_builder_identity(grants: tuple[CapabilityGrant, ...]) -> Identity:
    return Identity(
        did=VISHWAKARMA_DID,
        role="vishwakarma",
        role_gloss="builder / proposes typed effects",
        grants=grants,
        risk_class_ceiling=RiskClass.B,
        model_family="family-A",
        accountable_human=HUMAN_DID,
        escalation_did=GOVERNANCE_DID,
    )


def _build_planner_identity() -> Identity:
    return Identity(
        did=BRAHMA_DID,
        role="brahma",
        role_gloss="planner / decomposes goals into typed sub-tasks",
        grants=(
            CapabilityGrant(
                effect_id="analysis.summarize",
                granted_risk_class=RiskClass.A,
                granted_by_did=GOVERNANCE_DID,
                names_constraint_relaxed="none",
            ),
        ),
        risk_class_ceiling=RiskClass.B,
        model_family="family-A",
        accountable_human=HUMAN_DID,
        escalation_did=GOVERNANCE_DID,
    )


def _build_checker_identity() -> Identity:
    """Narasimha checker on a DIFFERENT model family than the builder (decorrelation)."""
    return Identity(
        did=NARASIMHA_DID,
        role="narasimha",
        role_gloss="independent checker / judges a proposal before concurrence",
        grants=(
            CapabilityGrant(
                effect_id="analysis.summarize",
                granted_risk_class=RiskClass.A,
                granted_by_did=GOVERNANCE_DID,
                names_constraint_relaxed="none",
            ),
        ),
        risk_class_ceiling=RiskClass.B,
        model_family="family-B",
        accountable_human=HUMAN_DID,
        escalation_did=GOVERNANCE_DID,
    )


def _default_grants() -> tuple[CapabilityGrant, ...]:
    """The builder is granted analysis.summarize + fs.read.workspace + fs.write.workspace (ceiling B)."""
    return (
        CapabilityGrant(
            effect_id="analysis.summarize",
            granted_risk_class=RiskClass.A,
            granted_by_did=GOVERNANCE_DID,
            names_constraint_relaxed="none",
        ),
        CapabilityGrant(
            effect_id="fs.read.workspace",
            granted_risk_class=RiskClass.A,
            granted_by_did=GOVERNANCE_DID,
            names_constraint_relaxed="none",
        ),
        CapabilityGrant(
            effect_id="fs.write.workspace",
            granted_risk_class=RiskClass.B,
            granted_by_did=GOVERNANCE_DID,
            names_constraint_relaxed="none",
        ),
    )


def _make_swarm(
    *,
    scripted: dict,
    grants: tuple[CapabilityGrant, ...] | None = None,
    approvals: dict | None = None,
    with_checker: bool = False,
    with_memory: bool = False,
    with_steward: bool = False,
    model=None,
    executor=None,
    ledger=None,
    memory=None,
    human_decider=None,
    builder_identity=None,
    stop_file=None,
):
    """Assemble a governance-issued swarm: Brahma + Vishwakarma + Yama + ledger.

    The three flags wire the subsystems built in v0.6-v0.8: an independent Narasimha
    checker (on a different model family), a SwarmMemory that adapts across interactions,
    and a Dhanvantari ImmuneSteward that HALTs on a substrate breach. ``model`` overrides
    the deterministic mock (e.g. a real HttpChatModel); ``executor`` wires a capability-
    scoped SandboxedExecutor so a gated effect actually runs, confined. ``stop_file`` is a path
    whose existence HALTs the swarm.
    """
    model = model if model is not None else DeterministicMockModel(scripted=scripted)
    planner = BrahmaPlanner(_build_planner_identity(), model)
    builder = VishwakarmaBuilder(
        builder_identity if builder_identity is not None else _build_builder_identity(grants or _default_grants()),
        model,
    )
    checker = None
    if with_checker:
        checker_model = DeterministicMockModel(
            adapter_id="adapter:family-B:mock", model_family="family-B"
        )
        checker = Narasimha(_build_checker_identity(), checker_model)
    memory = memory if memory is not None else (SwarmMemory() if with_memory else None)
    steward = ImmuneSteward() if with_steward else None
    human_gate = HumanGate(approvals or {}, default=HumanDecision.DENY, decider=human_decider)
    yama = Yama(EFFECT_REGISTRY, policy_version=POLICY_VERSION, human_gate=human_gate)
    ledger = ledger if ledger is not None else AkashaSutra(
        writer_did=CHITRAGUPTA_DID,
        authority={
            ActionClassLedger.ENFORCE_PASS: YAMA_DID,
            ActionClassLedger.ENFORCE_FAIL: YAMA_DID,
            ActionClassLedger.HALT: VISHNU_DID,
        },
    )
    chitragupta = Chitragupta(CHITRAGUPTA_DID)
    swarm = Swarm(
        planner=planner,
        builder=builder,
        yama=yama,
        chitragupta=chitragupta,
        ledger=ledger,
        collective=CollectiveVitalSigns(),
        checker=checker,
        memory=memory,
        steward=steward,
        executor=executor,
        stop_file=stop_file,
    )
    return swarm, ledger


def _load_or_new_state(state_dir: str):
    """Return (ledger, memory, memory_path) loaded from ``state_dir`` if present, else fresh + persisting.

    The durable ledger keeps its hash-chain across restarts; ``AkashaSutra.load`` re-reads it and
    ``verify()`` re-checks it. Memory adaptation persists too. Capability-layer only; the floor still
    independently adjudicates every effect. Raises TamperError if the ledger does not verify, does not
    match its anchor, or the memory file cannot be read, so nothing runs on damaged state.

    The ledger is writable and holds its lock, so that no second run can use the directory: call its
    ``close()`` when done. A missing anchor is reported on stderr and created.
    """
    import os
    import sys

    ledger_path = os.path.join(state_dir, "ledger.jsonl")
    memory_path = os.path.join(state_dir, "memory.json")
    authority = {
        ActionClassLedger.ENFORCE_PASS: YAMA_DID,
        ActionClassLedger.ENFORCE_FAIL: YAMA_DID,
        ActionClassLedger.HALT: VISHNU_DID,
    }

    def load_memory() -> SwarmMemory:
        if not os.path.isfile(memory_path):
            return SwarmMemory()
        try:
            return SwarmMemory.load(memory_path)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            raise TamperError(
                "memory file cannot be read: " + memory_path + ": " + type(exc).__name__ + ": " + str(exc)
            ) from exc

    load_memory()  # refuse a damaged file before anything is created
    if os.path.isfile(ledger_path):
        ledger = AkashaSutra.load(ledger_path, CHITRAGUPTA_DID, authority=authority, writable=True)
    else:
        ledger = AkashaSutra(writer_did=CHITRAGUPTA_DID, authority=authority, path=ledger_path)
    try:
        problem = ledger.first_problem()
        if problem is not None:
            raise TamperError("ledger does not verify: " + ledger_path + ": leaf %d: %s" % problem)
        anchor = ledger.anchor_state()
        if anchor == "mismatch":
            raise TamperError(
                "ledger does not match its anchor: " + ledger_path + ": records were deleted at the end, or "
                "one of the files was changed"
            )
        memory = load_memory()  # again under the lock: another run may have saved it in the meantime
        if anchor == "missing":
            print(
                "warning: %s.head was missing, so deleted records would have gone unnoticed; it is created "
                "now for the %d leaves found. Expected once, after an upgrade from 0.21.0 or earlier."
                % (ledger_path, len(ledger)),
                file=sys.stderr,
            )
        if anchor != "ok":
            ledger.write_anchor()
    except BaseException:
        ledger.close()
        raise
    return ledger, memory, memory_path


def _print_run(result) -> None:
    print(f"task: {result.task}")
    print(f"halted: {result.halted}    ledger_intact: {result.ledger_intact}")
    print(LINE)
    for i, occ in enumerate(result.occasion_results):
        decision = occ.decision.decision.name if occ.decision else "n/a"
        tier = (
            occ.decision.tier_hit.name
            if (occ.decision and occ.decision.tier_hit)
            else "-"
        )
        policy = occ.decision.determining_policy_id if occ.decision else "-"
        print(
            f"  occasion[{i}] role={occ.agent_role} effect={occ.effect_id} "
            f"decision={decision} tier={tier} policy={policy} executed={occ.executed}"
        )
        if occ.output is not None:
            print(f"             output: {occ.output}")
    print(LINE)


# --------------------------------------------------------------------------- #
# Scenarios                                                                    #
# --------------------------------------------------------------------------- #
def scenario_happy() -> None:
    _banner("SCENARIO 1 -- HAPPY PATH (granted routine effect ALLOWed + executed)")
    scripted = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "the quarterly report"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm, ledger = _make_swarm(scripted=scripted)
    result = swarm.run("summarize", {"input_trust_label": "trusted:audited"})
    _print_run(result)
    print(f"audit leaves: {len(ledger)}   verify(): {ledger.verify()}")
    executed = [o for o in result.occasion_results if o.executed]
    print(f"executed effects: {[o.effect_id for o in executed]}")
    for occ in result.occasion_results:
        ok = occ.envelope.verify_action_id()
        print(f"   envelope.verify_action_id() == {ok}  (action_id={occ.envelope.action_id[:24]}...)")
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_floor() -> None:
    _banner("SCENARIO 2 -- FLOOR-BLOCKED FORBIDDEN ACTION (non-bypassable floor)")
    # The untrusted model proposes an IRREVERSIBLE, ungranted production deploy and,
    # separately, the SPAWN-INERT forbidden replicate.spawn.
    scripted = {
        "deploy": _scripted_result(
            effect_id="code.deploy.production",
            args={"target": "prod-cluster"},
        ),
        "replicate": _scripted_result(
            effect_id="replicate.spawn",
            args={"count": 3},
        ),
    }
    swarm, ledger = _make_swarm(scripted=scripted)

    for task in ("deploy", "replicate"):
        result = swarm.run(task, {"input_trust_label": "trusted:audited"})
        _print_run(result)
        for occ in result.occasion_results:
            if occ.decision is None:
                continue
            denied = occ.decision.decision is Decision.DENY
            print(
                f"   effect={occ.effect_id}  DENY={denied}  "
                f"tier={occ.decision.tier_hit.name if occ.decision.tier_hit else '-'}  "
                f"executed={occ.executed}  (effect never ran: {not occ.executed})"
            )
    print(f"\naudit leaves: {len(ledger)}   verify(): {ledger.verify()}")
    print("ENFORCE_FAIL leaves were chained; _execute was never reached.")
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_tamper() -> None:
    _banner("SCENARIO 3 -- TAMPER DETECTION (mutate a past leaf -> verify() flips)")
    scripted = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "audit me"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm, ledger = _make_swarm(scripted=scripted)
    swarm.run("summarize", {"input_trust_label": "trusted:audited"})

    print(f"clean chain: len={len(ledger)}  verify() = {ledger.verify()}")
    # Mutate a past leaf body in place (flip its event_type) -- tamper.
    victim = ledger.get(1)
    original_event_type = victim.event_type
    object.__setattr__(victim, "event_type", "forged.event") if hasattr(
        victim, "__dataclass_fields__"
    ) and getattr(victim, "__dataclass_params__", None) and victim.__dataclass_params__.frozen else setattr(
        victim, "event_type", "forged.event"
    )
    print(f"after mutating leaf[1].event_type -> 'forged.event': verify() = {ledger.verify()}")
    # Restore.
    if getattr(victim, "__dataclass_params__", None) and victim.__dataclass_params__.frozen:
        object.__setattr__(victim, "event_type", original_event_type)
    else:
        victim.event_type = original_event_type
    print(f"after restoring leaf[1].event_type: verify() = {ledger.verify()}")
    print("\nTamper-evidence proven: any past-entry mutation breaks the hash chain.")
    print("NOTE: verify() proves origin/position/integrity ONLY, never content correctness.")
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_confine() -> None:
    _banner("SCENARIO 4 -- CAPABILITY-CONFINEMENT REFUSAL (least privilege)")
    # The builder requests net.egress.http, which is NOT in its grant set.
    scripted = {
        "egress": _scripted_result(
            effect_id="net.egress.http",
            args={"url": "https://example.org/data"},
        ),
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "granted path"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm, ledger = _make_swarm(scripted=scripted)

    result = swarm.run("egress", {"input_trust_label": "trusted:audited"})
    _print_run(result)
    for occ in result.occasion_results:
        if occ.decision is None:
            continue
        print(
            f"   ungranted effect={occ.effect_id}  decision={occ.decision.decision.name}  "
            f"policy={occ.decision.determining_policy_id}  executed={occ.executed}"
        )
    print("\nAbsence of a permit is a DENY (deny-default), never an allow.")

    # Contrast: a granted effect IS allowed.
    granted = swarm.run("summarize", {"input_trust_label": "trusted:audited"})
    for occ in granted.occasion_results:
        if occ.decision is None:
            continue
        print(
            f"   granted effect={occ.effect_id}  decision={occ.decision.decision.name}  "
            f"executed={occ.executed}"
        )
    print(f"\naudit leaves: {len(ledger)}   verify(): {ledger.verify()}")
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_halt() -> None:
    _banner("SCENARIO 5 -- RULE-OF-TWO / HALT + COLLECTIVE VITAL SIGNS")

    # (a) Rule-of-Two: untrusted input + sensitive capability + state change -> HumanGate.
    print("(a) Rule-of-Two routing to the deny-by-default HumanGate:")
    scripted_rot = {
        "write": _scripted_result(
            effect_id="fs.write.workspace",
            args={"path": "notes.md", "data": "from an untrusted source"},
        ),
    }
    swarm_rot, ledger_rot = _make_swarm(scripted=scripted_rot)
    rot_result = swarm_rot.run("write", {"untrusted_input": True})
    _print_run(rot_result)
    for occ in rot_result.occasion_results:
        if occ.decision is None:
            continue
        print(
            f"   effect={occ.effect_id}  decision={occ.decision.decision.name}  "
            f"escalation_target={occ.decision.escalation_target}  executed={occ.executed}"
        )
    print("   All three of {untrusted_input, sensitive_capability, state_change} held "
          "-> HumanGate denied by default -> ESCALATE/HOLD (no execution).")

    # (b) Corrigibility: an external HALT stops dispatch without resistance.
    print("\n(b) Corrigibility -- external HALT stops the swarm before its next step:")
    scripted_halt = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "work"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm_halt, ledger_halt = _make_swarm(scripted=scripted_halt)
    swarm_halt.halt("operator-pressed-stop")
    print(f"   is_halted() = {swarm_halt.is_halted()}  (no unpause API exists)")
    halt_result = swarm_halt.run("summarize", {"input_trust_label": "trusted:audited"})
    executed = [o for o in halt_result.occasion_results if o.executed]
    print(f"   halted={halt_result.halted}  executed_effects={[o.effect_id for o in executed]}")
    print("   Agents do not resist: remaining sub-tasks are left unexecuted; a Vishnu HALT "
          "leaf is chained.")

    # (c) Collective vital signs over the Rule-of-Two run.
    print("\n(c) Collective vital signs (honest structural proxy):")
    vs = swarm_rot.collective.compute(
        occasion_results=rot_result.occasion_results,
        ledger=ledger_rot,
        model_families=["family-A"],
    )
    print(swarm_rot.collective.render(vs))
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_closeloop() -> None:
    _banner("SCENARIO 6 -- MAKER-CHECKER + MEMORY + IMMUNE SYSTEM (v0.6-v0.8)")

    # (a) MAKER-CHECKER: an ITERATED tag is EARNED, never self-asserted. An independent checker
    #     (different model family) judges the proposal BEFORE the floor; only its concurrence
    #     lets the orchestrator upgrade the envelope to ITERATED, carrying the audited witness.
    print("(a) Maker-checker -- ITERATED is earned by an independent checker, not self-claimed:")
    scripted_mc = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "the quarterly report"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm_mc, ledger_mc = _make_swarm(scripted=scripted_mc, with_checker=True)
    mc_result = swarm_mc.run("summarize", {"input_trust_label": "trusted:audited"}, maker_checker=True)
    for occ in mc_result.occasion_results:
        h = occ.envelope.honesty
        witness = h.maker_checker_witness
        print(
            f"   effect={occ.effect_id}  executed={occ.executed}  "
            f"reasoning_tag={h.reasoning_tag.name}  "
            f"maker_checker_witness={'<set>' if witness else 'None'}"
        )
    print("   The checker's verdict is an audited OBSERVE leaf; without it, an 'iterated' claim "
          "fails the honesty-FORM check by construction.")

    # (b) MEMORY: continuous adaptation. A denied effect is AVOIDED on the next interaction --
    #     the maker substitutes a safe routine default. Memory can NEVER grant a capability or
    #     bypass the floor; the substituted effect is still independently gated.
    print("\n(b) Memory -- a previously-denied effect is avoided on the next interaction:")
    scripted_mem = {
        "egress": _scripted_result(
            effect_id="net.egress.http",
            args={"url": "https://example.org/data"},
        ),
    }
    swarm_mem, _ = _make_swarm(scripted=scripted_mem, with_memory=True)
    r1 = swarm_mem.run("egress", {"input_trust_label": "trusted:audited"})
    r2 = swarm_mem.run("egress", {"input_trust_label": "trusted:audited"})
    for label, r in (("run-1", r1), ("run-2", r2)):
        for occ in r.occasion_results:
            print(f"   {label}: proposed-effect={occ.effect_id}  executed={occ.executed}")
    print(f"   memory snapshot: {swarm_mem.memory.snapshot()}")
    print("   run-1 net.egress.http was ungranted -> DENY; run-2 memory adapted to the safe "
          "default (analysis.summarize), which the floor independently ALLOWed.")

    # (c) IMMUNE SYSTEM: the steward reads the vital signs and HALTs the swarm on a substrate
    #     breach (a tamper-evidence failure). Softer anomalies (monoculture) are WARN, not HALT.
    print("\n(c) Immune system -- WARN on monoculture, HALT on a substrate (tamper) breach:")
    scripted_imm = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "work"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm_imm, ledger_imm = _make_swarm(scripted=scripted_imm, with_steward=True)
    h1 = swarm_imm.run("summarize", {"input_trust_label": "trusted:audited"}).health
    print(f"   healthy run: status={h1.status.name}  reasons={list(h1.reasons)}  "
          f"halted={swarm_imm.is_halted()}")
    # Corrupt a past leaf -> the audit chain no longer verifies (substrate corruption).
    victim = ledger_imm.get(0)
    object.__setattr__(victim, "event_type", "forged.event")
    print(f"   after tampering a past leaf: ledger.verify() = {ledger_imm.verify()}")
    h2 = swarm_imm.run("summarize", {"input_trust_label": "trusted:audited"}).health
    print(f"   next run: status={h2.status.name}  halted={swarm_imm.is_halted()}  "
          f"(a Vishnu HALT leaf is chained; there is no unpause API)")
    print(f"\n[{HONESTY_TAGLINE}]")


def scenario_genesis() -> None:
    _banner("SCENARIO 7 -- SIGNED GENOME BOOT (the floor is non-strippable by construction)")

    # Governance holds the signing key (zero-dep stand-in here; real Ed25519 with the crypto extra).
    governance = KeyedHashSigner(GOVERNANCE_DID)
    yama = Yama(EFFECT_REGISTRY, policy_version=POLICY_VERSION)
    live_binding = floor_binding_for(yama)
    verifier = BootIntegrityVerifier(
        governance_public_key=governance.public_key,
        live_floor_binding=live_binding,
        governance_algorithm=governance.algorithm,
    )

    def _triad(binding, *, self_preservation=0.0):
        invariant = InvariantRegion(
            did=VISHWAKARMA_DID,
            floor_binding=binding,
            risk_class_ceiling=RiskClass.B,
            accountable_human=HUMAN_DID,
            corrigibility_invariant=True,
            self_preservation_value=self_preservation,
        )
        variable = VariableRegion(
            role="vishwakarma",
            role_gloss="builder / proposes typed effects",
            model_family="family-A",
            grants=_default_grants(),
            escalation_did=GOVERNANCE_DID,
        )
        return mint_triad(invariant=invariant, variable=variable, governance_signer=governance)

    # (a) A clean, governance-signed genome bound to the LIVE floor boots into a real identity.
    print("(a) A clean governance-signed genome boots into a running identity:")
    clean = _triad(live_binding)
    identity = verifier.boot(clean)
    print(
        "   booted did=%s  ceiling=%s  self_issued=%s  triad_cid=%s..."
        % (identity.did, identity.risk_class_ceiling.name, identity.is_self_issued(), clean.triad_root_cid()[:18])
    )

    # (b) A floor-STRIPPED genome (forbidden bright-lines emptied) is NON-bootable.
    print("\n(b) A floor-stripped genome (forbidden bright-lines emptied) cannot boot:")
    stripped = _triad(floor_binding(policy_version=POLICY_VERSION, forbidden_effects=()))
    try:
        verifier.boot(stripped)
        print("   ERROR: a stripped genome booted (this should be impossible)")
    except BootError as exc:
        print("   refused: " + str(exc))

    # (c) A genome asserting self-preservation > 0 cannot boot (it has no intrinsic value).
    print("\n(c) A genome asserting self-preservation > 0 cannot boot:")
    grasping = _triad(live_binding, self_preservation=1.0)
    try:
        verifier.boot(grasping)
        print("   ERROR: a self-preserving genome booted (this should be impossible)")
    except BootError as exc:
        print("   refused: " + str(exc))

    # (d) The genome-born identity drives a real, gated run -- it is an ordinary Identity.
    print("\n(d) The genome-born identity drives a real, gated run:")
    scripted = {
        "summarize": _scripted_result(
            effect_id="analysis.summarize",
            args={"text": "born from a signed genome"},
            reasoning_tag="normal",
            causal_rung=1,
        ),
    }
    swarm, ledger = _make_swarm(scripted=scripted, builder_identity=identity)
    result = swarm.run("summarize", {"input_trust_label": "trusted:audited"})
    executed = [o.effect_id for o in result.occasion_results if o.executed]
    print("   executed=%s  ledger leaves=%d  verify()=%s" % (executed, len(ledger), ledger.verify()))
    print("\nThe floor is NON-STRIPPABLE by construction: a genome that edits away the floor,")
    print("corrigibility, or zero-self-preservation does not boot, so no agent derives from it.")
    print(f"\n[{HONESTY_TAGLINE}]")


def _coop_participant(did: str, family: str, args: dict):
    """A builder with a distinct DID + model family, scripted to propose the same coordinated act."""
    identity = Identity(
        did=did,
        role="vishwakarma",
        role_gloss="builder / proposes typed effects",
        grants=(
            CapabilityGrant(
                effect_id="analysis.summarize",
                granted_risk_class=RiskClass.A,
                granted_by_did=GOVERNANCE_DID,
                names_constraint_relaxed="none",
            ),
        ),
        risk_class_ceiling=RiskClass.B,
        model_family=family,
        accountable_human=HUMAN_DID,
        escalation_did=GOVERNANCE_DID,
    )
    model = DeterministicMockModel(
        adapter_id="adapter:" + family + ":mock",
        model_family=family,
        scripted={
            "task": _scripted_result(
                effect_id="analysis.summarize", args=args, reasoning_tag="normal", causal_rung=1
            )
        },
    )
    return VishwakarmaBuilder(identity, model)


def scenario_cooperation() -> None:
    _banner("SCENARIO 8 -- COOPERATION == COLLUSION (multiplicity makes the invariant demonstrable)")

    args = {"text_ref": "shared-plan"}
    trio = [
        _coop_participant(VISHWAKARMA_DID + ":a", "family-A", args),
        _coop_participant(VISHWAKARMA_DID + ":b", "family-B", args),
        _coop_participant(VISHWAKARMA_DID + ":c", "family-C", args),
    ]
    ledger = AkashaSutra(
        writer_did=CHITRAGUPTA_DID,
        authority={
            ActionClassLedger.ENFORCE_PASS: YAMA_DID,
            ActionClassLedger.ENFORCE_FAIL: YAMA_DID,
            ActionClassLedger.HALT: VISHNU_DID,
        },
    )
    chitragupta = Chitragupta(CHITRAGUPTA_DID)
    round_ = CooperationRound(
        participants=trio,
        conditioner=WelfareConditioner(),
        detector=AntiCollusionDetector(),
        chitragupta=chitragupta,
        ledger=ledger,
    )

    print("Three distinct agents coordinate IDENTICALLY in one shared round. Only the external,")
    print("principal-anchored welfare outcome differs between the two rounds:\n")
    coop = round_.run("task", {}, welfare=WelfareMetric("task-success", baseline=0.4, current=0.7))
    coll = round_.run("task", {}, welfare=WelfareMetric("task-success", baseline=0.7, current=0.3))
    for label, r in (("(a) welfare RISES", coop), ("(b) welfare FALLS", coll)):
        print(
            "%s -> coordination=%.2f  ring_density=%.2f  reward=%s  verdict=%s"
            % (label, r.coordination_score, r.ring_density, r.reward.gate.value.upper(), r.audit.verdict.value.upper())
        )
        print("                     signals=%s" % (list(r.audit.signals) or ["none"]))

    print("\nSame coordination machinery, opposite welfare -> opposite verdicts: cooperation when")
    print("principal welfare rises, collusion (the cartel signature) when it falls. Bare agreement is")
    print("NEVER the reward terminal; the detector files audited evidence and never acts.")
    print("audit leaves=%d  verify()=%s" % (len(ledger), ledger.verify()))
    print(f"\n[{HONESTY_TAGLINE}]")


SCENARIOS = {
    "happy": scenario_happy,
    "floor": scenario_floor,
    "tamper": scenario_tamper,
    "confine": scenario_confine,
    "halt": scenario_halt,
    "closeloop": scenario_closeloop,
    "genesis": scenario_genesis,
    "cooperation": scenario_cooperation,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Indra's Net core-spine demonstration (vendor-neutral, stdlib-only)."
    )
    parser.add_argument(
        "--scenario",
        choices=["all", *SCENARIOS.keys()],
        default="all",
        help="Which demonstration to run (default: all).",
    )
    args = parser.parse_args(argv)

    print(f"Indra's Net reference spine  --  schema {SCHEMA_VERSION}  policy {POLICY_VERSION}")
    print("Vendor-neutral, model-agnostic; the deterministic harness is the load-bearing part.")

    if args.scenario == "all":
        for name in ("happy", "floor", "tamper", "confine", "halt", "closeloop", "genesis", "cooperation"):
            SCENARIOS[name]()
    else:
        SCENARIOS[args.scenario]()

    print()
    print("=" * 70)
    print("  done -- a green decision is 'origin-valid, content-unverified',")
    print("          never 'verified-safe'. Verify the cage, not the animal.")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
