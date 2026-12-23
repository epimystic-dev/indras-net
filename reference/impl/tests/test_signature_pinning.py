# SPDX-License-Identifier: Apache-2.0
"""The verifying side chooses the signature algorithm and the key, never the signed document.

A forger writes every field of a forged genome or checkpoint, including the algorithm and the public
key it names. If the verifier followed them, naming the keyless stand-in instead of Ed25519 would be
enough to forge either one with public information only. Tests that need a genuine Ed25519 signature
skip when the optional ``cryptography`` extra is absent; the forgeries are tested either way.
"""
from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from indras_net import (
    BootError,
    BootIntegrityVerifier,
    Ed25519Signer,
    InvariantRegion,
    KeyedHashSigner,
    RiskClass,
    VariableRegion,
    Yama,
    crypto_available,
    floor_binding_for,
    mint_triad,
    sign_checkpoint,
    signing,
    verify_checkpoint,
)

STANDIN = "keyed-sha256-standin"
# Stands for the operator's PUBLIC Ed25519 key: 32 bytes in hex, known to everyone.
OPERATOR_KEY = "ab" * 32

_HAS_CRYPTO = crypto_available()


def _without_crypto():
    """Behave as if the optional package were not installed."""
    return mock.patch.object(signing, "_ed25519", side_effect=signing.SigningError("not installed"))


class TestGenomePinning(unittest.TestCase):
    def setUp(self) -> None:
        self.binding = floor_binding_for(Yama())

    def _genome(self, signer):
        return mint_triad(
            invariant=InvariantRegion("did:web:persona.example", self.binding, RiskClass.D, "did:web:human.example"),
            variable=VariableRegion("role", "gloss", "family-A"),
            governance_signer=signer,
        )

    def _verifier(self, key: str, **kwargs) -> BootIntegrityVerifier:
        return BootIntegrityVerifier(governance_public_key=key, live_floor_binding=self.binding, **kwargs)

    def test_standin_genome_is_rejected_by_an_ed25519_verifier(self):
        forged = self._genome(KeyedHashSigner(OPERATOR_KEY))
        for kwargs in ({}, {"governance_algorithm": "ed25519"}):
            verifier = self._verifier(OPERATOR_KEY, **kwargs)
            verdict = verifier.verify(forged)
            self.assertFalse(verdict.ok, "a genome forged from the public key alone must not boot")
            self.assertIn("algorithm-mismatch", verdict.reasons)
            self.assertIn("invariant-signature-invalid", verdict.reasons)
            self.assertIn("triad-signature-invalid", verdict.reasons)
            with self.assertRaises(BootError):
                verifier.boot(forged)

    def test_relabelled_standin_genome_is_rejected(self):
        forged = dataclasses.replace(self._genome(KeyedHashSigner(OPERATOR_KEY)), algorithm="ed25519")
        verdict = self._verifier(OPERATOR_KEY).verify(forged)
        self.assertEqual(verdict.reasons, ("invariant-signature-invalid", "triad-signature-invalid"))

    def test_unknown_algorithm_in_the_genome_is_rejected(self):
        # Before the repair, every name other than "ed25519" selected the stand-in.
        genome = dataclasses.replace(self._genome(KeyedHashSigner(OPERATOR_KEY)), algorithm="anything")
        for algorithm in ("ed25519", STANDIN):
            verdict = self._verifier(OPERATOR_KEY, governance_algorithm=algorithm).verify(genome)
            self.assertIn("algorithm-mismatch", verdict.reasons)

    def test_verifier_that_names_the_standin_accepts_it(self):
        verifier = self._verifier(OPERATOR_KEY, governance_algorithm=STANDIN)
        verdict = verifier.verify(self._genome(KeyedHashSigner(OPERATOR_KEY)))
        self.assertTrue(verdict.ok, verdict.reasons)

    def test_unknown_governance_algorithm_is_a_value_error(self):
        for algorithm in ("", "ED25519", "none", None, ["ed25519"]):
            with self.assertRaises(ValueError, msg=repr(algorithm)):
                self._verifier(OPERATOR_KEY, governance_algorithm=algorithm)

    @unittest.skipUnless(_HAS_CRYPTO, "cryptography extra not installed")
    def test_real_genome_accepted_and_foreign_key_rejected(self):
        operator, attacker = Ed25519Signer(), Ed25519Signer()
        verifier = self._verifier(operator.public_key)
        genuine = self._genome(operator)
        self.assertTrue(verifier.verify(genuine).ok, verifier.verify(genuine).reasons)

        foreign = self._genome(attacker)
        self.assertIn("untrusted-signer", verifier.verify(foreign).reasons)
        posing = dataclasses.replace(foreign, signer_public_key=operator.public_key)
        self.assertIn("triad-signature-invalid", verifier.verify(posing).reasons)
        self.assertFalse(verifier.verify(self._genome(KeyedHashSigner(operator.public_key))).ok)

        with _without_crypto():
            self.assertFalse(verifier.verify(genuine).ok, "what cannot be checked must not boot")


class TestCheckpointPinning(unittest.TestCase):
    def test_standin_checkpoints_are_rejected_by_default(self):
        for key_id in ("attacker", OPERATOR_KEY):
            forged = sign_checkpoint(KeyedHashSigner(key_id), 7, "forged")
            for cp in (
                forged,
                dict(forged, algorithm="ed25519"),
                dict(forged, algorithm="ed25519", public_key=OPERATOR_KEY),
            ):
                self.assertFalse(verify_checkpoint(cp, 7, "forged", trusted_public_key=OPERATOR_KEY), cp)

    def test_standin_works_only_when_named_and_only_for_the_trusted_key(self):
        cp = sign_checkpoint(KeyedHashSigner("writer"), 7, "head")
        self.assertTrue(verify_checkpoint(cp, 7, "head", trusted_public_key="writer", algorithm=STANDIN))
        self.assertFalse(verify_checkpoint(cp, 7, "head", trusted_public_key="other", algorithm=STANDIN))
        accented = sign_checkpoint(KeyedHashSigner("\u00e9"), 7, "head")
        self.assertTrue(verify_checkpoint(accented, 7, "head", trusted_public_key="\u00e9", algorithm=STANDIN))
        # The signature is checked with the trusted key, not with the one the checkpoint claims.
        posing = dict(sign_checkpoint(KeyedHashSigner("attacker"), 7, "head"), public_key="writer")
        self.assertFalse(verify_checkpoint(posing, 7, "head", trusted_public_key="writer", algorithm=STANDIN))

    def test_unknown_algorithm_is_false(self):
        cp = dict(sign_checkpoint(KeyedHashSigner("writer"), 7, "head"), algorithm="anything")
        for algorithm in ("anything", "ed25519", STANDIN):
            self.assertFalse(verify_checkpoint(cp, 7, "head", trusted_public_key="writer", algorithm=algorithm))

    def test_the_trusted_key_is_required(self):
        with self.assertRaises(TypeError):
            verify_checkpoint(sign_checkpoint(KeyedHashSigner("writer"), 7, "head"), 7, "head")

    def test_malformed_fields_are_false_and_never_raise(self):
        cp = sign_checkpoint(KeyedHashSigner("writer"), 7, "head")
        for field in ("algorithm", "public_key", "signature"):
            for value in (None, 5, [], {}, "\u00e9", "\ud800"):
                bad = dict(cp, **{field: value})
                self.assertFalse(
                    verify_checkpoint(bad, 7, "head", trusted_public_key="writer", algorithm=STANDIN), (field, value)
                )

    @unittest.skipUnless(_HAS_CRYPTO, "cryptography extra not installed")
    def test_real_checkpoint_accepted_and_foreign_key_rejected(self):
        operator, attacker = Ed25519Signer(), Ed25519Signer()
        genuine = sign_checkpoint(operator, 7, "head")
        self.assertTrue(verify_checkpoint(genuine, 7, "head", trusted_public_key=operator.public_key))

        foreign = sign_checkpoint(attacker, 7, "head")
        self.assertFalse(verify_checkpoint(foreign, 7, "head", trusted_public_key=operator.public_key))
        posing = dict(foreign, public_key=operator.public_key)
        self.assertFalse(verify_checkpoint(posing, 7, "head", trusted_public_key=operator.public_key))

        with _without_crypto():
            self.assertFalse(verify_checkpoint(genuine, 7, "head", trusted_public_key=operator.public_key))


if __name__ == "__main__":
    unittest.main()
