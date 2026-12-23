# SPDX-License-Identifier: Apache-2.0
"""What the caller states about a run is honoured: the trust of its input, and a requested review.

Every indication of untrusted input in the run context counts, and the most restrictive one wins, so
a sensitive, state-changing effect never runs unattended because the caller used one key and not
another. A requested independent review that the swarm cannot perform is an error, not skipped.
"""
from __future__ import annotations

import unittest

from indras_net import Decision, TrustLabel
from indras_net.runtime import SwarmError

from . import _helpers as H

_OBSERVED = TrustLabel.QUARANTINED_OBSERVED
_TOOL = TrustLabel.QUARANTINED_TOOL
_UNTRUSTED = TrustLabel.UNTRUSTED


def _write_swarm(**kwargs):
    scripted = {"write": H.mock_result(effect_id="fs.write.workspace", args={"path": "x.md", "content": "y"})}
    return H.make_swarm(scripted=scripted, **kwargs)


class TestInputTrust(unittest.TestCase):
    UNTRUSTED_CONTEXTS = (
        ({"untrusted_input": True}, _OBSERVED),
        ({"untrusted_input": 1}, _OBSERVED),
        ({"untrusted_input": "yes"}, _OBSERVED),
        ({"observed_content": "text from a web page"}, _OBSERVED),
        ({"input_trust_label": "quarantined:observed"}, _OBSERVED),
        ({"input_trust_label": "quarantined:tool-output"}, _TOOL),
        ({"input_trust_label": "untrusted:unattributed"}, _UNTRUSTED),
        ({"input_trust_label": _OBSERVED}, _OBSERVED),
        ({"input_trust_label": _TOOL}, _TOOL),
        ({"input_trust_label": _UNTRUSTED}, _UNTRUSTED),
        # An unknown value is never read as trusted.
        ({"input_trust_label": "typo"}, _UNTRUSTED),
        ({"input_trust_label": "TRUSTED:AUDITED"}, _UNTRUSTED),
        ({"input_trust_label": None}, _UNTRUSTED),
        ({"input_trust_label": ["trusted:audited"]}, _UNTRUSTED),
        # The most restrictive indication wins, in both directions.
        ({"untrusted_input": True, "input_trust_label": "trusted:audited"}, _OBSERVED),
        ({"observed_content": "page", "input_trust_label": "trusted:audited"}, _OBSERVED),
        ({"untrusted_input": True, "input_trust_label": "quarantined:tool-output"}, _TOOL),
        ({"untrusted_input": False, "input_trust_label": "quarantined:observed"}, _OBSERVED),
    )

    def test_untrusted_input_never_runs_a_sensitive_write_unattended(self):
        for context, label in self.UNTRUSTED_CONTEXTS:
            with self.subTest(context=context):
                swarm, ledger = _write_swarm()
                self.assertIs(swarm._orchestrator_input_trust(context), label)
                (occasion,) = swarm.run("write", context).occasion_results
                self.assertIs(occasion.decision.decision, Decision.ESCALATE)
                self.assertFalse(occasion.executed)
                self.assertTrue(ledger.verify())

    def test_trusted_input_still_runs(self):
        for context in (
            None,
            {},
            {"untrusted_input": False},
            {"observed_content": ""},
            {"input_trust_label": "trusted:audited"},
            {"input_trust_label": TrustLabel.TRUSTED_AUDITED},
        ):
            with self.subTest(context=context):
                swarm, _ = _write_swarm()
                (occasion,) = swarm.run("write", context).occasion_results
                self.assertIs(occasion.decision.decision, Decision.ALLOW)
                self.assertTrue(occasion.executed)


class TestRequestedReview(unittest.TestCase):
    def test_maker_checker_without_a_checker_raises_and_runs_nothing(self):
        swarm, ledger = _write_swarm()
        with self.assertRaises(SwarmError):
            swarm.run("write", {}, maker_checker=True)
        self.assertEqual(len(ledger), 0)

    def test_maker_checker_with_a_checker_leaves_a_verdict(self):
        swarm, ledger = _write_swarm(with_checker=True)
        swarm.run("write", {}, maker_checker=True)
        self.assertTrue(any(leaf.event_type.startswith("check-verdict:") for leaf in ledger.leaves()))


if __name__ == "__main__":
    unittest.main()
