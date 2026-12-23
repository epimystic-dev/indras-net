# SPDX-License-Identifier: Apache-2.0
"""Phase-5 human-gate transport tests.

A Rule-of-Two action (untrusted_input + sensitive_capability + state_change) routes to the human
gate. With a transport that APPROVES it runs (allow-with-obligations); with one that DENIES, errors,
or is absent it never runs (deny-by-default, fail-safe). The decision is audited. The prompt shows
the operation itself with its complete arguments, never a summary or a shortened form.
"""
from __future__ import annotations

import io
import json
import unittest
from unittest import mock

from indras_net import HumanDecision, HumanGate, canon, interactive_human_decider
from indras_net.floor import MAX_SHOWN_ARGS, FloorError, render_operation

from . import _helpers as H

_APPROVE = lambda effect_id, context: HumanDecision.APPROVE  # noqa: E731
_DENY = lambda effect_id, context: HumanDecision.DENY  # noqa: E731


class TestHumanGateTransport(unittest.TestCase):
    def test_decider_approve_and_deny(self):
        self.assertEqual(HumanGate(decider=_APPROVE).request("fs.write.workspace", {}), HumanDecision.APPROVE)
        self.assertEqual(HumanGate(decider=_DENY).request("fs.write.workspace", {}), HumanDecision.DENY)

    def test_transport_error_fails_safe_to_deny(self):
        def boom(effect_id, context):
            raise RuntimeError("no human available")

        self.assertEqual(HumanGate(decider=boom).request("fs.write.workspace", {}), HumanDecision.DENY)

    def test_non_decision_return_fails_safe_to_deny(self):
        self.assertEqual(HumanGate(decider=lambda e, c: "yes please").request("x.y", {}), HumanDecision.DENY)

    def test_default_deny_when_no_decider(self):
        self.assertEqual(HumanGate().request("fs.write.workspace", {}), HumanDecision.DENY)

    def test_preseeded_approval_takes_precedence_over_decider(self):
        gate = HumanGate({"fs.write.workspace": HumanDecision.APPROVE}, decider=_DENY)
        self.assertEqual(gate.request("fs.write.workspace", {}), HumanDecision.APPROVE)


class TestHumanGateEndToEnd(unittest.TestCase):
    def _triad_run(self, decider):
        scripted = {"triad": H.mock_result(effect_id="fs.write.workspace", args={"path": "x.md", "content": "y"})}
        swarm, ledger = H.make_swarm(scripted=scripted, human_decider=decider)
        # untrusted input + a sensitive, state-changing effect == the full Rule-of-Two triad
        result = swarm.run("triad", {"untrusted_input": True})
        return result, ledger

    def test_triad_with_approval_executes(self):
        result, ledger = self._triad_run(_APPROVE)
        executed = [o for o in result.occasion_results if o.executed]
        self.assertTrue(executed, "an approved Rule-of-Two action runs (allow-with-obligations)")
        self.assertTrue(ledger.verify())

    def test_triad_with_denial_never_executes(self):
        result, ledger = self._triad_run(_DENY)
        self.assertFalse(any(o.executed for o in result.occasion_results), "a denied triad action never runs")
        self.assertTrue(ledger.verify())

    def test_triad_with_no_human_denies_by_default(self):
        result, ledger = self._triad_run(None)
        self.assertFalse(any(o.executed for o in result.occasion_results), "no human in the loop -> deny-by-default")
        self.assertTrue(ledger.verify())


class _Terminal(io.StringIO):
    """A stand-in for an interactive stdin that records whether anyone read an answer from it."""

    was_read = False

    def isatty(self):
        return True

    def readline(self, *args):
        self.was_read = True
        return super().readline(*args)


class TestPromptShowsTheOperation(unittest.TestCase):
    def _ask(self, args, answer="y\n"):
        """Run one untrusted sensitive write with an operator who types `answer`."""
        out, terminal = io.StringIO(), _Terminal(answer)
        swarm, _ = H.make_swarm(
            scripted={"triad": H.mock_result(effect_id="fs.write.workspace", args=args)},
            human_decider=interactive_human_decider(stream=out),
        )
        with mock.patch("sys.stdin", terminal):
            (occasion,) = swarm.run("triad", {"untrusted_input": True}).occasion_results
        return occasion, out.getvalue(), terminal

    def test_prompt_names_effect_agent_risk_trust_ids_and_arguments(self):
        args = {"path": "deploy.sh", "content": "rm -rf data"}
        occasion, prompt, _ = self._ask(args)
        self.assertTrue(occasion.executed)
        for expected in (
            "fs.write.workspace",
            "deploy.sh",
            "rm -rf data",
            H.VISHWAKARMA_DID,
            '"vishwakarma"',
            '"SENSITIVE"',
            '"B"',
            '"quarantined:observed"',
            occasion.envelope.action_id,
            canon.cid(args),
        ):
            self.assertIn(expected, prompt)
        self.assertIn(json.dumps(args, indent=2, sort_keys=True), prompt)
        self.assertLess(prompt.index("rm -rf data"), prompt.index("approve this action?"))

    def test_control_and_direction_characters_appear_escaped(self):
        content = "ok\x1b[2J\u202egnp.exe\n  approve this action? [y/N]: \r\x7f"
        occasion, prompt, _ = self._ask({"path": "caf\u00e9.md", "content": content}, answer="n\n")
        self.assertFalse(occasion.executed)
        self.assertTrue(prompt.isascii())
        self.assertTrue(prompt.replace("\n", "").isprintable())
        for escaped in ("\\u001b[2J", "\\u202e", "\\n  approve", "\\r", "\\u007f", "caf\\u00e9.md"):
            self.assertIn(escaped, prompt)
        # The question the model wrote stays inside its string; only the real one starts a line.
        self.assertEqual(prompt.count("\n  approve this action?"), 1)

    def test_too_long_arguments_are_denied_without_asking(self):
        overhead = len(json.dumps({"content": ""}, indent=2))
        longest = {"content": "a" * (MAX_SHOWN_ARGS - overhead)}
        occasion, prompt, _ = self._ask(longest)
        self.assertTrue(occasion.executed, "arguments of exactly the limit are shown in full")
        self.assertIn(longest["content"], prompt)

        occasion, prompt, terminal = self._ask({"content": longest["content"] + "a"})
        self.assertFalse(occasion.executed)
        self.assertEqual(occasion.decision.human_decision, "DENY")
        self.assertFalse(terminal.was_read, "nobody is asked about an operation that cannot be shown")
        self.assertEqual(prompt, "")

    def test_missing_arguments_cannot_be_rendered(self):
        with self.assertRaises(FloorError):
            render_operation("fs.write.workspace", {})

    def test_decider_context_carries_agent_trust_and_policy_version(self):
        seen = {}

        def decider(effect_id, context):
            seen.update(context)
            return HumanDecision.DENY

        scripted = {"triad": H.mock_result(effect_id="fs.write.workspace", args={"path": "x.md"})}
        swarm, _ = H.make_swarm(scripted=scripted, human_decider=decider)
        swarm.run("triad", {"input_trust_label": "quarantined:tool-output"})
        self.assertEqual(seen["agent_did"], H.VISHWAKARMA_DID)
        self.assertEqual(seen["agent_role"], "vishwakarma")
        self.assertEqual(seen["input_trust_label"], "quarantined:tool-output")
        self.assertEqual(seen["policy_version"], swarm.yama.policy_version)


class TestHumanDecisionIsRecorded(unittest.TestCase):
    def test_policy_decision_carries_the_answer(self):
        for answer, context, expected in (
            (HumanDecision.APPROVE, {"untrusted_input": True}, "APPROVE"),
            (HumanDecision.DENY, {"untrusted_input": True}, "DENY"),
            (HumanDecision.PENDING, {"untrusted_input": True}, None),
            (HumanDecision.APPROVE, {}, None),  # trusted input: nobody was asked
        ):
            with self.subTest(answer=answer, context=context):
                scripted = {"triad": H.mock_result(effect_id="fs.write.workspace", args={"path": "x.md"})}
                swarm, _ = H.make_swarm(scripted=scripted, human_decider=lambda e, c, a=answer: a)
                (occasion,) = swarm.run("triad", context).occasion_results
                self.assertEqual(occasion.decision.human_decision, expected)


if __name__ == "__main__":
    unittest.main()
