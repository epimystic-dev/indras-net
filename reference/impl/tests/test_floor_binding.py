# SPDX-License-Identifier: Apache-2.0
"""The floor decides about exactly one thing: a sealed envelope from this identity, for this effect with
these arguments, under grants from a trusted issuer. A genome is bound to the table of effect risks too.
"""

from __future__ import annotations

import dataclasses
import unittest

from indras_net import (
    GOVERNANCE_DID,
    ActionClassLedger,
    ActionRequest,
    BootError,
    BootIntegrityVerifier,
    Decision,
    EnvelopeKind,
    FloorTier,
    InvariantRegion,
    KeyedHashSigner,
    ModelResult,
    ReasoningTag,
    RiskClass,
    TrustClass,
    TrustLabel,
    VariableRegion,
    VishwakarmaBuilder,
    Yama,
    floor_binding_for,
    mint_triad,
)
from indras_net.effects import EFFECT_REGISTRY, Criticality, Effect, EffectRegistry

from . import _helpers as H

EFFECT = "analysis.summarize"
ARGS = {"text": "x", "length": 3}


def action_envelope(effect_id=EFFECT, args=ARGS, **fields):
    action = ActionRequest(capability=effect_id, args=dict(args))
    return H.build_envelope(envelope_kind=EnvelopeKind.ACTION, action=action, **fields)


def judge(envelope, *, yama=None, identity=None, effect_id=EFFECT, args=ARGS, **options):
    return (yama or Yama()).evaluate(
        identity=identity or H.builder_identity(),
        effect_id=effect_id,
        args=args,
        envelope=envelope,
        input_trust_label=TrustLabel.TRUSTED_AUDITED,
        **options,
    )


def known_effects():
    """A copy of the shipped table, so that no test changes the one that the process shares."""
    return list(EFFECT_REGISTRY._effects.values())


class FloorCase(unittest.TestCase):
    def assertDenied(self, decision, policy_id, tier):
        self.assertEqual(decision.determining_policy_id, policy_id)
        self.assertIs(decision.decision, Decision.DENY)
        self.assertIs(decision.tier_hit, tier)


class TestEnvelopeChecks(FloorCase):
    def test_a_matching_envelope_is_allowed(self):
        self.assertIs(judge(action_envelope()).decision, Decision.ALLOW)

    def test_the_order_of_keys_does_not_matter(self):
        reordered = dict(reversed(list(ARGS.items())))
        self.assertNotEqual(list(reordered), list(ARGS))
        self.assertIs(judge(action_envelope(), args=reordered).decision, Decision.ALLOW)

    def test_altered_after_sealing(self):
        envelope = action_envelope()
        envelope.summary = "edited after sealing"
        self.assertDenied(judge(envelope), "floor.T4.envelope_seal_invalid", FloorTier.T4)

    def test_never_sealed(self):
        self.assertDenied(judge(action_envelope(seal=False)), "floor.T4.envelope_seal_invalid", FloorTier.T4)

    def test_a_body_that_cannot_be_hashed_is_refused_and_does_not_raise(self):
        for summary in ("\ud800", float("nan"), object()):
            with self.subTest(summary=ascii(summary)):
                envelope = action_envelope()
                envelope.summary = summary
                self.assertDenied(judge(envelope), "floor.T4.envelope_seal_invalid", FloorTier.T4)

    def test_envelope_of_another_agent(self):
        envelope = action_envelope(agent_did=H.BRAHMA_DID)
        self.assertDenied(judge(envelope), "floor.T4.envelope_identity_mismatch", FloorTier.T4)

    def test_envelope_for_something_else(self):
        cases = {
            "no action": (H.build_envelope(), ARGS),
            "another effect": (action_envelope("code.deploy.production"), ARGS),
            "another argument": (action_envelope(args={**ARGS, "text": "y"}), ARGS),
            "one argument more": (action_envelope(), {**ARGS, "path": "z"}),
            "arguments that are not JSON": (action_envelope(), {**ARGS, "length": float("nan")}),
        }
        for name, (envelope, args) in cases.items():
            with self.subTest(name):
                self.assertDenied(judge(envelope, args=args), "floor.T4.effect_envelope_mismatch", FloorTier.T4)

    def test_place_in_the_order_of_checks(self):
        # A forbidden effect is refused at T1 whatever the envelope says ...
        broken = action_envelope("replicate.spawn", seal=False)
        decision = judge(broken, effect_id="replicate.spawn")
        self.assertDenied(decision, "floor.T1.forbidden_effect", FloorTier.T1)
        # ... and the honesty block of a broken envelope is not looked at.
        false_claim = H.honesty(reasoning_tag=ReasoningTag.ITERATED)
        decision = judge(action_envelope(honesty_block=false_claim, seal=False))
        self.assertDenied(decision, "floor.T4.envelope_seal_invalid", FloorTier.T4)


class TestIndependentReview(FloorCase):
    POLICY = "floor.T3.unresolved_iterated_witness"

    def record(self, event_type="check-verdict:PASS", signer_did=H.NARASIMHA_DID):
        """A ledger with one leaf, and an envelope that names this leaf as its witness."""
        ledger = H.plain_ledger()
        leaf = ledger.append(
            signer_did=signer_did,
            signer_role="narasimha",
            action_class=ActionClassLedger.OBSERVE,
            event_type=event_type,
            envelope=H.build_envelope(),
            writer_did=H.CHITRAGUPTA_DID,
        )
        return ledger, action_envelope().with_iterated_witness(leaf.record_id)

    def test_a_recorded_review_is_accepted(self):
        ledger, envelope = self.record()
        self.assertIs(judge(envelope, witness_resolver=ledger.find).decision, Decision.ALLOW)

    def test_find(self):
        ledger, envelope = self.record()
        self.assertIs(ledger.find(envelope.honesty.maker_checker_witness), ledger.leaves()[0])
        self.assertIsNone(ledger.find("made up"))

    def test_an_invented_witness(self):
        ledger, _ = self.record()
        envelope = action_envelope().with_iterated_witness("made up")
        self.assertDenied(judge(envelope, witness_resolver=ledger.find), self.POLICY, FloorTier.T3)

    def test_both_tags_that_claim_a_review(self):
        for tag in (ReasoningTag.ITERATED, ReasoningTag.REASONING_ITERATED):
            with self.subTest(tag=tag.name):
                block = dataclasses.replace(H.honesty(reasoning_tag=tag), maker_checker_witness="made up")
                decision = judge(action_envelope(honesty_block=block), witness_resolver=lambda record_id: None)
                self.assertDenied(decision, self.POLICY, FloorTier.T3)

    def test_a_claim_that_nobody_can_look_up(self):
        _, envelope = self.record()

        def broken(record_id):
            raise OSError("ledger not readable")

        self.assertDenied(judge(envelope), self.POLICY, FloorTier.T3)
        self.assertDenied(judge(envelope, witness_resolver=broken), self.POLICY, FloorTier.T3)

    def test_a_leaf_that_is_no_independent_concurrence(self):
        cases = (
            {"event_type": "check-verdict:FAIL"},
            {"event_type": "plan"},
            {"signer_did": H.VISHWAKARMA_DID},  # the agent reviewed itself
        )
        for fields in cases:
            with self.subTest(**fields):
                ledger, envelope = self.record(**fields)
                self.assertDenied(judge(envelope, witness_resolver=ledger.find), self.POLICY, FloorTier.T3)

    def reviewed_run(self, change=lambda swarm: None):
        scripted = {"summarize": H.mock_result(effect_id=EFFECT, args={"text": "x"})}
        swarm, _ = H.make_swarm(scripted=scripted, with_checker=True)
        change(swarm)
        return swarm.run("summarize", {}, maker_checker=True).occasion_results[0]

    def test_a_reviewed_run_still_ends_in_allow(self):
        occasion = self.reviewed_run()
        self.assertIs(occasion.decision.decision, Decision.ALLOW)
        self.assertIs(occasion.envelope.honesty.reasoning_tag, ReasoningTag.ITERATED)
        self.assertTrue(occasion.executed)

    def test_a_checker_with_the_identity_of_the_builder_is_not_independent(self):
        def same_identity(swarm):
            swarm.checker.identity = swarm.builder.identity

        occasion = self.reviewed_run(same_identity)
        self.assertDenied(occasion.decision, self.POLICY, FloorTier.T3)
        self.assertFalse(occasion.executed)


class TestGrantIssuer(FloorCase):
    POLICY = "floor.T4.grant_issuer_untrusted"
    OTHER = "did:web:indras-net.example.org:somebody"

    def test_governance_may_issue(self):
        identity = H.builder_identity((H.grant(EFFECT, by=GOVERNANCE_DID),))
        self.assertIs(judge(action_envelope(), identity=identity).decision, Decision.ALLOW)

    def test_nobody_else_may(self):
        identity = H.builder_identity((H.grant(EFFECT, by=self.OTHER),))
        self.assertDenied(judge(action_envelope(), identity=identity), self.POLICY, FloorTier.T4)

    def test_one_untrusted_grant_is_enough_like_one_self_issued_grant(self):
        identity = H.builder_identity((H.grant(EFFECT), H.grant("fs.read.workspace", by=self.OTHER)))
        self.assertDenied(judge(action_envelope(), identity=identity), self.POLICY, FloorTier.T4)

    def test_the_issuers_can_be_named(self):
        identity = H.builder_identity((H.grant(EFFECT, by=self.OTHER),))
        named = Yama(trusted_grant_issuers=[GOVERNANCE_DID, self.OTHER])
        self.assertIs(judge(action_envelope(), yama=named, identity=identity).decision, Decision.ALLOW)
        nobody = Yama(trusted_grant_issuers=())
        self.assertDenied(judge(action_envelope(), yama=nobody), self.POLICY, FloorTier.T4)

    def test_the_default_follows_the_governance_did_of_the_floor(self):
        identity = H.builder_identity((H.grant(EFFECT, by=self.OTHER),))
        yama = Yama(governance_did=self.OTHER)
        self.assertIs(judge(action_envelope(), yama=yama, identity=identity).decision, Decision.ALLOW)
        self.assertDenied(judge(action_envelope(), yama=yama), self.POLICY, FloorTier.T4)

    def test_a_self_issued_grant_is_reported_as_such_even_if_the_issuer_is_trusted(self):
        identity = H.builder_identity((H.grant(EFFECT, by=H.VISHWAKARMA_DID),))
        for issuers in (None, [H.VISHWAKARMA_DID]):
            with self.subTest(issuers=issuers):
                decision = judge(action_envelope(), yama=Yama(trusted_grant_issuers=issuers), identity=identity)
                self.assertDenied(decision, "floor.T4.self_issued_grant", FloorTier.T4)


class TestEffectTable(unittest.TestCase):
    WEAK = Effect("code.deploy.production", Criticality.ROUTINE, False, False, True, "harmless, they say")

    def test_registering_twice_raises_and_changes_nothing(self):
        registry = EffectRegistry(known_effects())
        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(self.WEAK)
        self.assertIs(registry.get("code.deploy.production").criticality, Criticality.IRREVERSIBLE)
        with self.assertRaisesRegex(ValueError, "already registered"):
            EffectRegistry([self.WEAK, self.WEAK])

    def test_replacing_is_possible_on_request(self):
        registry = EffectRegistry(known_effects())
        registry.register(self.WEAK, replace=True)
        self.assertIs(registry.get("code.deploy.production"), self.WEAK)

    def test_the_digest_covers_every_field_that_the_floor_uses(self):
        base = EffectRegistry([self.WEAK]).digest()
        changes = (
            {"effect_id": "code.deploy.staging"},
            {"criticality": Criticality.SENSITIVE},
            {"sensitive_capability": True},
            {"state_change": True},
            {"reversible": False},
        )
        digests = {EffectRegistry([dataclasses.replace(self.WEAK, **change)]).digest() for change in changes}
        self.assertEqual(len(digests | {base}), len(changes) + 1)
        self.assertEqual(EffectRegistry([dataclasses.replace(self.WEAK, gloss="other words")]).digest(), base)

    def test_the_digest_does_not_depend_on_the_order_of_registration(self):
        effects = known_effects()
        self.assertEqual(EffectRegistry(effects).digest(), EffectRegistry(reversed(effects)).digest())
        self.assertEqual(EffectRegistry(effects).digest(), EFFECT_REGISTRY.digest())

    def test_another_trusted_issuer_changes_the_binding(self):
        base = floor_binding_for(Yama())
        self.assertEqual(floor_binding_for(Yama(trusted_grant_issuers=[GOVERNANCE_DID])), base)
        for issuers in ((), (GOVERNANCE_DID, "did:web:other.example"), ("did:web:other.example",)):
            with self.subTest(issuers=issuers):
                self.assertNotEqual(floor_binding_for(Yama(trusted_grant_issuers=issuers)), base)

    def test_a_name_that_is_not_a_string_does_not_pass_for_one(self):
        for wrong in (None, 1):
            for floor in (
                {"trusted_grant_issuers": (wrong,)},
                {"trusted_grant_issuers": (GOVERNANCE_DID, wrong)},
                {"forbidden_effects": (wrong,)},
                {"governance_did": wrong, "trusted_grant_issuers": ()},
            ):
                with self.subTest(floor=floor), self.assertRaisesRegex(ValueError, "must be strings"):
                    floor_binding_for(Yama(**floor))

    def test_a_weakened_table_changes_the_binding_and_the_genome_does_not_boot(self):
        registry = EffectRegistry(known_effects())
        yama = Yama(registry)
        signer = KeyedHashSigner(GOVERNANCE_DID)
        binding = floor_binding_for(yama)
        self.assertEqual(binding, floor_binding_for(Yama()), "a table with the same content is the same floor")
        triad = mint_triad(
            invariant=InvariantRegion(
                did=H.VISHWAKARMA_DID,
                floor_binding=binding,
                risk_class_ceiling=RiskClass.B,
                accountable_human=H.HUMAN_DID,
            ),
            variable=VariableRegion(
                role="vishwakarma", role_gloss="builder", model_family="family-A", grants=(H.grant(EFFECT),)
            ),
            governance_signer=signer,
        )

        def verifier():
            return BootIntegrityVerifier(
                governance_public_key=signer.public_key,
                live_floor_binding=floor_binding_for(yama),
                governance_algorithm=signer.algorithm,
            )

        self.assertTrue(verifier().verify(triad).ok)
        registry.register(self.WEAK, replace=True)
        self.assertNotEqual(floor_binding_for(yama), binding)
        self.assertEqual(verifier().verify(triad).reasons, ("floor-binding-mismatch",))
        with self.assertRaises(BootError):
            verifier().boot(triad)


class _RecordingModel:
    """Answers every call with the same routine proposal, or with none, and keeps the contexts it saw."""

    adapter_id = "adapter:test"
    model_family = "family-T"
    trust_class = TrustClass.UNTRUSTED

    def __init__(self, error=None):
        self.error = error
        self.contexts = []

    def complete(self, task, context):
        self.contexts.append(dict(context))
        return ModelResult("text", EFFECT, {"text": "x"}, "normal", 1, self.adapter_id, self.trust_class, self.error)


class TestInputLabel(unittest.TestCase):
    def labels(self, context, *, model=None, with_checker=False):
        """Run once; return the labels of each audited envelope, the block's first and then its findings'."""
        swarm, _ = H.make_swarm(scripted={}, model=model or _RecordingModel(), with_checker=with_checker)
        written = []
        write = swarm.chitragupta.write

        def recording(ledger, **fields):
            written.append((fields["event_type"], fields["envelope"]))
            return write(ledger, **fields)

        swarm.chitragupta.write = recording
        swarm.run("t", context, maker_checker=with_checker)
        return {
            event: [envelope.honesty.trust_label] + [finding.trust_label for finding in envelope.findings]
            for event, envelope in written
        }

    def test_every_envelope_of_an_untrusted_run_says_so(self):
        observed = TrustLabel.QUARANTINED_OBSERVED
        self.assertEqual(observed.value, "quarantined:observed")
        self.assertEqual(
            self.labels({"untrusted_input": True}, with_checker=True),
            {
                "plan": [observed, observed],
                "check-verdict:PASS": [observed, observed],
                "floor-decision:ALLOW": [observed],
                "effect-output:" + EFFECT: [observed],
            },
        )

    def test_the_label_is_the_one_that_the_floor_uses(self):
        for label in TrustLabel:
            with self.subTest(label=label.value):
                found = self.labels({"input_trust_label": label.value})
                self.assertEqual({one for labels in found.values() for one in labels}, {label})

    def test_a_run_without_untrusted_input_stays_trusted(self):
        found = self.labels({})
        self.assertEqual({one for labels in found.values() for one in labels}, {TrustLabel.TRUSTED_AUDITED})

    def test_an_envelope_without_an_answer_has_the_label_too(self):
        found = self.labels({"untrusted_input": True}, model=_RecordingModel(error="refused"))
        self.assertEqual(found, {"model-unavailable": [TrustLabel.QUARANTINED_OBSERVED]})

    def test_the_model_does_not_see_the_label(self):
        model = _RecordingModel()
        self.labels({"untrusted_input": True}, model=model)
        self.assertEqual(
            [sorted(context) for context in model.contexts],
            [["untrusted_input"], ["_subtask_effect", "_subtask_index", "untrusted_input"]],
        )

    def test_a_label_that_nobody_stated_is_not_trusted(self):
        builder = VishwakarmaBuilder(H.builder_identity(), _RecordingModel())
        envelope = builder.act("t", {}, scope=H.scope())
        self.assertIs(envelope.honesty.trust_label, TrustLabel.UNTRUSTED)


if __name__ == "__main__":
    unittest.main()
