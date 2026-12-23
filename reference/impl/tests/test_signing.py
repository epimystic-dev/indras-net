# SPDX-License-Identifier: Apache-2.0
"""Phase-4 signing tests.

The stand-in is honest about being origin-shaped (not a real signature); the real Ed25519 path
(optional ``cryptography`` extra) rejects forged and tampered signatures; the signed checkpoint
detects a rewritten head, also on the command line; and the model layer holds no keys. Ed25519 tests skip when the extra is
absent (CI installs it).
"""
from __future__ import annotations

import inspect
import json
import os
import unittest
from unittest import mock

import indras_net.model as model_mod
import indras_net.model_http as model_http_mod
from indras_net import (
    AkashaSutra,
    Ed25519Signer,
    KeyedHashSigner,
    crypto_available,
    sign_checkpoint,
    verify_checkpoint,
)

from . import _helpers as H
from .test_restart_safety import _TempDirCase

_HAS_CRYPTO = crypto_available()


class TestKeyedHashStandIn(unittest.TestCase):
    def test_roundtrip_and_wrong_payload(self):
        s = KeyedHashSigner("did:web:indras-net.roles:chitragupta")
        sig = s.sign(b"some bytes")
        self.assertTrue(KeyedHashSigner.verify(s.public_key, b"some bytes", sig))
        self.assertFalse(KeyedHashSigner.verify(s.public_key, b"other bytes", sig))


@unittest.skipUnless(_HAS_CRYPTO, "cryptography extra not installed")
class TestEd25519Real(unittest.TestCase):
    def test_sign_verify_roundtrip(self):
        s = Ed25519Signer()
        sig = s.sign(b"payload")
        self.assertTrue(Ed25519Signer.verify(s.public_key, b"payload", sig))

    def test_forged_signature_rejected(self):
        s = Ed25519Signer()
        self.assertFalse(Ed25519Signer.verify(s.public_key, b"payload", "00" * 64))

    def test_tampered_payload_rejected(self):
        s = Ed25519Signer()
        sig = s.sign(b"payload")
        self.assertFalse(Ed25519Signer.verify(s.public_key, b"TAMPERED", sig))

    def test_wrong_public_key_rejected(self):
        s1, s2 = Ed25519Signer(), Ed25519Signer()
        sig = s1.sign(b"payload")
        self.assertFalse(Ed25519Signer.verify(s2.public_key, b"payload", sig), "another key must not verify")

    def test_private_bytes_roundtrip(self):
        s = Ed25519Signer()
        clone = Ed25519Signer(private_bytes=s.private_bytes())
        self.assertEqual(clone.public_key, s.public_key)
        self.assertTrue(Ed25519Signer.verify(s.public_key, b"x", clone.sign(b"x")))


class TestSignedCheckpoint(unittest.TestCase):
    def test_checkpoint_roundtrip_and_head_change_detected(self):
        signer = KeyedHashSigner("did:web:indras-net.roles:chitragupta")
        cp = sign_checkpoint(signer, 5, "abc123")
        trust = {"trusted_public_key": signer.public_key, "algorithm": signer.algorithm}
        self.assertTrue(verify_checkpoint(cp, 5, "abc123", **trust))
        self.assertFalse(verify_checkpoint(cp, 5, "DIFFERENT", **trust), "a changed head_hash must not verify")
        self.assertFalse(verify_checkpoint(cp, 6, "abc123", **trust), "a changed head_index must not verify")

    @unittest.skipUnless(_HAS_CRYPTO, "cryptography extra not installed")
    def test_real_checkpoint_cannot_be_forged_for_another_head(self):
        signer = Ed25519Signer()
        cp = sign_checkpoint(signer, 10, "headA")
        self.assertTrue(verify_checkpoint(cp, 10, "headA", trusted_public_key=signer.public_key))
        # an attacker who rewrote the chain to head 'headB' cannot present a valid checkpoint for it
        forged = dict(cp, head_hash="headB")
        self.assertFalse(verify_checkpoint(forged, 10, "headB", trusted_public_key=signer.public_key))


@unittest.skipUnless(_HAS_CRYPTO, "cryptography extra not installed")
class TestCheckpointCommands(_TempDirCase):
    """``run --checkpoint-key-env`` and ``verify-ledger --checkpoint``, here because CI installs the extra
    for this module."""

    def setUp(self) -> None:
        super().setUp()
        self.signer = Ed25519Signer()
        self.checkpoint = os.path.join(self.state, "checkpoint.json")

    def _run(self, *options):
        with mock.patch.dict(os.environ, {"INDRAS_TEST_KEY": self.signer.private_bytes().hex()}):
            return self.cli("run", "x", "--state", self.state, "--checkpoint-key-env", "INDRAS_TEST_KEY", *options)

    def _check(self, pubkey=None, path=None):
        path, pubkey = path or self.checkpoint, pubkey or self.signer.public_key
        return self.cli("verify-ledger", "--state", self.state, "--checkpoint", path, "--pubkey", pubkey)

    def test_round_trip(self):
        code, out, _err = self._run()
        self.assertEqual(code, 0)
        self.assertIn("checkpoint: signed through leaf 2: ", out)
        code, out, _err = self._check(self.signer.public_key.upper())
        self.assertEqual(code, 0)
        self.assertIn("signed through leaf 2; 0 newer leaves are not signed\n", out)

        self.assertEqual(self.cli("run", "x", "--state", self.state)[0], 0)
        self.assertIn("signed through leaf 2; 3 newer leaves are not signed\n", self._check()[1])

        other = os.path.join(self.dir, "other.json")
        code, out, _err = self._run("--checkpoint-out", other, "--json")
        self.assertEqual((code, json.loads(out)["checkpoint"]), (0, other))
        self.assertEqual(self._check(path=other)[0], 0)

    def test_a_wrong_key_a_rewritten_and_a_shortened_ledger_are_noticed(self):
        self.assertEqual(self._run()[0], 0)
        code, out, _err = self._check(Ed25519Signer().public_key)
        self.assertEqual(code, 1)
        self.assertIn("not a valid signature by this key", out)

        genuine = AkashaSutra.load(self.ledger_path, H.CHITRAGUPTA_DID).leaves()
        # Whoever can write the directory can replace the ledger and its anchor consistently.
        for count, problem in ((3, "not a valid signature"), (2, "covers leaf 2, but the ledger has only 2 leaves")):
            with AkashaSutra(H.CHITRAGUPTA_DID, path=self.ledger_path, overwrite=True) as forged:
                for leaf in genuine[:count]:
                    forged.append(
                        signer_did=leaf.signer_did,
                        signer_role=leaf.signer_role,
                        action_class=leaf.action_class,
                        event_type="forged",
                        envelope=H.build_envelope(),
                        writer_did=H.CHITRAGUPTA_DID,
                    )
            self.assertEqual(self.cli("verify-ledger", "--state", self.state)[0], 0)
            code, out, _err = self._check()
            self.assertEqual(code, 1)
            self.assertIn(problem, out)

    def test_a_checkpoint_that_names_no_leaf_is_refused(self):
        self.assertEqual(self._run()[0], 0)
        checkpoint = json.loads(self.read(self.checkpoint))
        for index in (-1, None, "2", True):
            with open(self.checkpoint, "w", encoding="utf-8") as handle:
                json.dump(dict(checkpoint, head_index=index), handle)
            code, out, _err = self._check()
            self.assertEqual(code, 1)
            self.assertIn("names no leaf", out)

    def test_a_ledger_that_does_not_verify_is_not_signed(self):
        with mock.patch.object(AkashaSutra, "verify", return_value=False):
            self.assertEqual(self._run()[0], 1)
        self.assertFalse(os.path.exists(self.checkpoint))


class TestKeysOutsideModelLayer(unittest.TestCase):
    def test_model_modules_hold_no_signing_keys(self):
        src = inspect.getsource(model_mod) + inspect.getsource(model_http_mod)
        for forbidden in ("signing", "PrivateKey", "private_bytes", "private_key"):
            self.assertNotIn(forbidden, src, "the model layer must not touch signing/keys")


if __name__ == "__main__":
    unittest.main()
