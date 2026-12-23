# SPDX-License-Identifier: Apache-2.0
"""The DIDs of the governance roles, defined once: the ledger checks against the values the runtime signs with."""

from __future__ import annotations

# Governance root. Capability-bearing grants must be issued by this authority,
# never self-issued by the agent (privilege-escalation guard, enforced at the floor).
GOVERNANCE_DID: str = "did:web:indras-net.governance"
# Policy decision point; the only author of ENFORCE_PASS / ENFORCE_FAIL leaves.
YAMA_DID: str = GOVERNANCE_DID + ":yama"
# Corrigibility principal whose only verb is HALT (no unpause exists); the only author of HALT leaves.
VISHNU_DID: str = GOVERNANCE_DID + ":vishnu"
