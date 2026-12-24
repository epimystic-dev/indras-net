# SPDX-License-Identifier: Apache-2.0
"""A saved ledger notices deleted records, is never overwritten, and has one writer at a time.

An anchor file next to the ledger counts its leaves; an operating-system lock keeps a second writer
out; a saved record must have exactly the fields that its hash covers; a failed write leaves no
trace. Signed checkpoints that need the optional crypto extra are tested in ``test_signing.py``.
All files live under a tempfile dir and are cleaned up.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from indras_net import (
    ActionClassLedger,
    AkashaSutra,
    AuditError,
    GENESIS_HASH,
    KeyedHashSigner,
    LedgerLockedError,
    TamperError,
    audit,
    demo,
    identity,
    market,
    roles,
    runtime,
    sign_checkpoint,
    signing,
)

from . import _helpers as H
from .test_restart_safety import _IMPL_ROOT, _TempDirCase

_TASK = "summarize the quarterly report"

# A run whose model call prints "ready" and then waits for a line on stdin.
_SLOW_RUN = """
import sys
from indras_net import DeterministicMockModel, cli, demo

class Slow(DeterministicMockModel):
    calls = 0
    def complete(self, task, context):
        Slow.calls += 1
        if Slow.calls == 1:
            print("ready", flush=True)
            sys.stdin.readline()
        return super().complete(task, context)

demo.DeterministicMockModel = Slow
sys.exit(cli.main(["run", "x", "--state", sys.argv[1]]))
"""


def _append(ledger: AkashaSutra, count: int = 1, **fields) -> None:
    for i in range(count):
        ledger.append(
            **{
                "signer_did": H.CHITRAGUPTA_DID,
                "signer_role": "chitragupta",
                "action_class": ActionClassLedger.OBSERVE,
                "event_type": "t%d" % i,
                "envelope": H.build_envelope(summary="leaf-%d" % i),
                "writer_did": H.CHITRAGUPTA_DID,
                **fields,
            }
        )


class _LedgerCase(_TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.ledger_path
        self.head = self.path + ".head"

    def new(self, count: int = 0, **kwargs) -> AkashaSutra:
        ledger = AkashaSutra(H.CHITRAGUPTA_DID, path=self.path, **kwargs)
        self.addCleanup(ledger.close)
        _append(ledger, count)
        return ledger

    def load(self, **kwargs) -> AkashaSutra:
        ledger = AkashaSutra.load(self.path, H.CHITRAGUPTA_DID, **kwargs)
        self.addCleanup(ledger.close)
        return ledger

    def write(self, path: str, data: bytes) -> None:
        with open(path, "wb") as handle:
            handle.write(data)

    def verify_ledger(self, *options):
        """(exit code, report) of ``verify-ledger --json``."""
        code, out, _err = self.cli("verify-ledger", "--state", self.state, "--json", *options)
        return code, json.loads(out)


class TestAnchor(_LedgerCase):
    def test_the_anchor_follows_every_append(self):
        self.assertEqual(H.plain_ledger().anchor_state(), "in-memory")
        ledger = self.new()
        self.assertEqual(json.loads(self.read(self.head)), {"leaf_count": 0, "entry_hash": GENESIS_HASH})
        for count in (1, 2, 3):
            _append(ledger)
            self.assertEqual(json.loads(self.read(self.head)), {"leaf_count": count, "entry_hash": ledger.head_hash()})
            self.assertEqual(ledger.anchor_state(), "ok")
            self.assertEqual(self.load().anchor_state(), "ok")

    def test_deleted_records_are_noticed(self):
        self.assertEqual(self.cli("run", _TASK, "--state", self.state)[0], 0)
        lines = self.read(self.path).splitlines(True)
        self.assertEqual(self.verify_ledger()[0], 0)
        for kept in (len(lines) - 1, len(lines) - 2, 0):
            with self.subTest(kept=kept):
                data = b"".join(lines[:kept])
                self.write(self.path, data)
                self.assertTrue(self.load().verify(), "the shorter chain is intact, only the anchor tells")
                self.assertEqual(self.load().anchor_state(), "mismatch")
                code, report = self.verify_ledger("--allow-unanchored")
                self.assertEqual((code, report["anchor"], report["leaf_count"]), (1, "mismatch", kept))
                code, out, err = self.cli("run", _TASK, "--state", self.state)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("ledger does not match its anchor", err)
                self.assertEqual(self.read(self.path), data, "the evidence is left alone")

    def test_a_deleted_ledger_file_is_noticed_by_the_next_run(self):
        self.new(3).close()
        os.remove(self.path)
        anchor = self.read(self.head)
        code, _out, err = self.cli("run", _TASK, "--state", self.state)
        self.assertEqual(code, 2)
        self.assertIn("ledger is missing or was emptied", err)
        self.assertEqual(self.read(self.head), anchor)

    def test_a_missing_anchor_is_an_error_unless_allowed_and_the_next_run_creates_it(self):
        self.new(3).close()
        os.remove(self.head)
        code, report = self.verify_ledger()
        self.assertEqual((code, report["verify"], report["anchor"]), (1, True, "missing"))
        self.assertIn("no .head file", report["problem"])
        self.assertEqual(self.verify_ledger("--allow-unanchored")[0], 0)
        self.assertFalse(os.path.exists(self.head), "checking writes nothing")

        code, _out, err = self.cli("run", _TASK, "--state", self.state)
        self.assertEqual(code, 0)
        self.assertIn("ledger.jsonl.head was missing", err)
        self.assertIn("after an upgrade from 0.21.0 or earlier", err)  # 0.22.0 was the first to write the file
        self.assertEqual(self.verify_ledger()[0], 0)
        self.assertEqual(self.cli("run", _TASK, "--state", self.state)[2], "", "the warning comes once")

    def test_an_anchor_one_leaf_behind_is_accepted_and_repaired(self):
        for count in (1, 3):
            with self.subTest(count=count):
                ledger = self.new(count - 1, overwrite=True)
                behind = self.read(self.head)
                _append(ledger)
                ledger.close()
                self.write(self.head, behind)
                code, out, _err = self.cli("verify-ledger", "--state", self.state)
                self.assertEqual(code, 0)
                self.assertIn("anchor: lags-by-one\nnote: ", out)

                repaired, _memory, _path = demo._load_or_new_state(self.state)
                repaired.close()
                self.assertEqual(len(repaired), count)
                self.assertEqual(self.load().anchor_state(), "ok")

    def test_any_other_anchor_is_a_mismatch(self):
        ledger = self.new(3)
        ledger.close()
        good = {"leaf_count": 3, "entry_hash": ledger.head_hash()}
        for anchor in (
            dict(good, leaf_count=1, entry_hash=ledger.get(0).entry_hash),
            dict(good, leaf_count=2),
            dict(good, leaf_count=4),
            dict(good, leaf_count=3.0),
            dict(good, entry_hash="0" * 64),
            [3, ledger.head_hash()],
        ):
            with self.subTest(anchor=anchor):
                self.write(self.head, json.dumps(anchor).encode())
                self.assertEqual(self.load().anchor_state(), "mismatch")
        for data in (b"", b"{", b"\xff", b"[" * 100000):
            with self.subTest(data=data[:5]):
                self.write(self.head, data)
                self.assertEqual(self.load().anchor_state(), "mismatch")

    def test_a_failed_anchor_write_never_leaves_the_anchor_two_leaves_behind(self):
        ledger = self.new(2)
        with mock.patch.object(audit.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                _append(ledger)
            self.assertEqual((len(ledger), self.load().anchor_state()), (3, "lags-by-one"))
            with self.assertRaises(OSError):
                _append(ledger)
        self.assertEqual(len(ledger), 3, "the second leaf was not written")
        self.assertEqual(self.load().leaves(), ledger.leaves())
        _append(ledger)
        self.assertEqual((len(self.load()), self.load().anchor_state()), (4, "ok"))

    def test_a_reader_may_have_the_anchor_open(self):
        ledger = self.new()
        real, attempts = os.replace, []

        def busy(source, target):
            attempts.append(target)
            if len(attempts) <= 20:
                raise PermissionError("in use")
            real(source, target)

        with mock.patch.object(audit.os, "replace", busy), mock.patch.object(audit.time, "sleep") as sleep:
            _append(ledger)
        self.assertEqual(sleep.call_args_list, [mock.call(0.02)] * 20)
        self.assertEqual(self.load().anchor_state(), "ok")

    def test_reading_while_a_writer_appends_is_no_false_alarm(self):
        ledger = self.new(1)
        read_leaves, pending = AkashaSutra._read_leaves, [2, 1]

        def read_then_write(path):
            leaves = read_leaves(path)
            if pending:
                _append(ledger, pending.pop())
            return leaves

        with mock.patch.object(AkashaSutra, "_read_leaves", read_then_write):
            reader = self.load()
        self.assertEqual((len(reader), reader.anchor_state()), (4, "ok"))


class TestFirstProblem(_LedgerCase):
    def test_it_names_the_leaf_and_the_reason(self):
        for field, value, expected in (
            ("event_type", "forged", "content does not match entry_hash"),
            ("event_type", "\ud800", "content does not match entry_hash"),
            ("leaf_index", 7, "leaf_index is 7"),
            ("prev_hash", GENESIS_HASH, "prev_hash is not the entry_hash of the leaf before it"),
        ):
            with self.subTest(field=field, value=value):
                ledger = H.plain_ledger()
                _append(ledger, 3)
                self.assertIsNone(ledger.first_problem())
                setattr(ledger.get(1), field, value)
                self.assertEqual(ledger.first_problem(), (1, expected))
                self.assertFalse(ledger.verify())

    def test_a_restricted_leaf_must_name_its_author(self):
        for action_class, author in (
            (ActionClassLedger.ENFORCE_PASS, roles.YAMA_DID),
            (ActionClassLedger.ENFORCE_FAIL, roles.YAMA_DID),
            (ActionClassLedger.HALT, roles.VISHNU_DID),
        ):
            with self.subTest(action_class=action_class):
                ledger = AkashaSutra(H.CHITRAGUPTA_DID)
                _append(ledger, 2, action_class=action_class, signer_did=author)
                self.assertTrue(ledger.verify())
                # Someone rewrites the chain with another author and consistent hashes.
                first, second = ledger.leaves()
                first.signer_did = "did:web:builder"
                first.entry_hash = first.compute_entry_hash()
                second.prev_hash = first.entry_hash
                second.entry_hash = second.compute_entry_hash()
                index, message = ledger.first_problem()
                self.assertEqual(index, 0)
                self.assertIn("is signed by 'did:web:builder'", message)

    def test_verify_ledger_prints_it(self):
        self.assertEqual(self.cli("run", _TASK, "--state", self.state)[0], 0)
        self.tamper()
        code, out, _err = self.cli("verify-ledger", "--state", self.state)
        self.assertEqual(code, 1)
        self.assertIn("problem: leaf 1: content does not match entry_hash\n", out)
        self.assertIn("leaf 1: content does not match", self.verify_ledger()[1]["problem"])


class TestStrictRecords(_LedgerCase):
    def _assert_refused(self, line: bytes, reason: str) -> None:
        self.write(self.path, line + b"\n")
        with self.assertRaisesRegex(TamperError, reason):
            self.load()
        self.assertEqual(self.verify_ledger()[0], 1)

    def test_a_record_has_exactly_the_hashed_fields(self):
        self.new(1).close()
        good = json.loads(self.read(self.path))
        self._assert_refused(json.dumps(dict(good, override=True)).encode(), "unexpected field 'override'")
        for field in good:
            with self.subTest(missing=field):
                record = {k: v for k, v in good.items() if k != field}
                self._assert_refused(json.dumps(record).encode(), "missing field '%s'" % field)

    def test_every_field_has_its_exact_type(self):
        self.new(1).close()
        good = json.loads(self.read(self.path))
        for field, value in (
            ("leaf_index", True),
            ("leaf_index", 0.0),
            ("record_id", 5),
            ("signer_did", None),
            ("subject_cid", 5),
            ("iterated", 0),
            ("refs", "abc"),
            ("refs", ["a", 5]),
            ("ts", None),
            ("entry_hash", []),
        ):
            with self.subTest(field=field, value=value):
                self._assert_refused(json.dumps(dict(good, **{field: value})).encode(), "field '%s'" % field)

    def test_a_repeated_field_and_unreadable_bytes_are_refused(self):
        self.new(1).close()
        line = self.read(self.path).strip()
        self._assert_refused(b'{"event_type":"other",' + line[1:], "more than once")
        self._assert_refused(b"\xff", "corrupt ledger record at line 0")
        self._assert_refused(b"[" * 100000, "corrupt ledger record at line 0")

    def test_a_leaf_that_could_not_be_loaded_again_is_not_saved(self):
        ledger = self.new(1)
        before = self.read(self.path)
        with self.assertRaisesRegex(AuditError, "leaf cannot be saved: field 'refs'"):
            _append(ledger, refs=(5,))
        self.assertEqual((len(ledger), self.read(self.path)), (1, before))


class TestNeverOverwrite(_LedgerCase):
    def test_the_constructor_refuses_an_existing_ledger(self):
        self.new(3).close()
        before = self.read(self.path), self.read(self.head)
        with self.assertRaisesRegex(AuditError, "ledger exists already"):
            self.new()
        self.assertEqual((self.read(self.path), self.read(self.head)), before)
        self.assertEqual(len(self.load(writable=True)), 3, "the failed attempt keeps no lock")

    def test_overwrite_starts_anew(self):
        self.new(3).close()
        self.new(1, overwrite=True)
        self.assertEqual((len(self.load()), self.load().anchor_state()), (1, "ok"))

    def test_an_empty_file_is_accepted(self):
        os.mkdir(self.state)
        self.write(self.path, b"")
        self.new(1)
        self.assertTrue(self.load().verify())


class TestOneWriter(_LedgerCase):
    def _start(self, *argv) -> subprocess.Popen:
        process = subprocess.Popen(
            [sys.executable, "-B", *argv],
            cwd=_IMPL_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def _slow_run(self) -> subprocess.Popen:
        """Start a run and return once it is inside its first model call."""
        process = self._start("-c", _SLOW_RUN, self.state)
        self.assertEqual(process.stdout.readline(), "ready\n")
        return process

    def test_a_second_writer_is_refused_until_the_first_closes(self):
        with self.new(1) as ledger:
            with self.assertRaisesRegex(
                LedgerLockedError, r"^ledger is in use by another writer \(pid %d since \S+Z\)$" % os.getpid()
            ):
                self.load(writable=True)
            with self.assertRaises(LedgerLockedError):
                self.new(overwrite=True)
            self.assertEqual(len(self.load()), 1, "a reader needs no lock")
            _append(ledger)
        self.assertEqual(len(self.load(writable=True)), 2)

    def test_loading_is_read_only_by_default_and_closing_ends_writing(self):
        ledger = self.new(1)
        ledger.close()
        ledger.close()
        reader = self.load()
        for target in (ledger, reader):
            with self.assertRaises(AuditError):
                _append(target)
            with self.assertRaises(AuditError):
                target.write_anchor()
            self.assertEqual((len(target), target.verify(), target.anchor_state()), (1, True, "ok"))
        self.assertEqual(len(self.load()), 1)

    def test_a_ledger_that_cannot_be_loaded_keeps_no_lock(self):
        self.new(1).close()
        good = self.read(self.path)
        self.write(self.path, b"{\n")
        with self.assertRaises(TamperError):
            self.load(writable=True)
        self.write(self.path, good)
        self.load(writable=True)

    def test_two_overlapping_runs(self):
        first = self._slow_run()
        second = self._start("-m", "indras_net", "run", "x", "--state", self.state)
        out, err = second.communicate(timeout=60)
        self.assertEqual((second.returncode, out), (2, ""))
        self.assertIn("error: LedgerLockedError: ledger is in use by another writer (pid %d since" % first.pid, err)
        _out, err = first.communicate("\n", timeout=60)
        self.assertEqual(first.returncode, 0, err)
        self.assertEqual(self.verify_ledger()[0], 0)

    def test_a_killed_run_leaves_no_lock_behind(self):
        holder = self._slow_run()
        holder.kill()
        holder.wait(timeout=60)
        deadline = time.monotonic() + 20  # the system may take a moment to release the lock
        while True:
            code, _out, err = self.cli("run", "x", "--state", self.state)
            if "LedgerLockedError" not in err or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.verify_ledger()[0], 0)


class TestDiskBeforeMemory(_LedgerCase):
    def test_a_failed_write_leaves_no_trace(self):
        class FullDisk(io.FileIO):
            def write(self, data):
                super().write(data[:40])
                raise OSError("disk full")

        ledger, _memory, _path = demo._load_or_new_state(self.state)
        self.addCleanup(ledger.close)
        swarm, _ledger = demo._make_swarm(scripted={}, ledger=ledger)
        swarm.run("a", {})
        leaves, before = len(ledger), self.read(self.path)

        with mock.patch.object(audit, "open", lambda path, *a, **k: FullDisk(path, "r+"), create=True):
            with self.assertRaisesRegex(OSError, "disk full"):
                swarm.run("b", {})
        self.assertEqual(self.read(self.path), before)
        self.assertEqual((len(ledger), ledger.verify()), (leaves, True))

        swarm.run("c", {})
        self.assertEqual(self.load().leaves(), ledger.leaves())
        self.assertEqual((self.load().verify(), self.load().anchor_state()), (True, "ok"))

    def test_two_records_are_never_glued_together(self):
        self.new(2).close()
        self.write(self.path, self.read(self.path).rstrip(b"\n"))
        _append(self.load(writable=True))
        self.assertEqual((len(self.load()), self.load().verify()), (3, True))

    def test_appending_is_atomic_for_threads(self):
        def slow_now():
            time.sleep(0.002)  # widen the window inside append()
            return "now"

        ledger = self.new()
        with mock.patch.object(AkashaSutra, "_now", staticmethod(slow_now)):
            threads = [threading.Thread(target=_append, args=(ledger, 5)) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((len(ledger), ledger.first_problem()), (20, None))
        self.assertEqual(self.load().leaves(), ledger.leaves())


class TestRoles(unittest.TestCase):
    def test_a_ledger_with_default_authority_serves_a_swarm(self):
        ledger = AkashaSutra(demo.CHITRAGUPTA_DID)
        swarm, _ledger = demo._make_swarm(scripted={}, ledger=ledger)
        result = swarm.run("t", {})
        self.assertTrue(result.occasion_results[0].executed)
        swarm.halt()
        self.assertEqual(ledger.leaves()[-1].signer_did, roles.VISHNU_DID)
        self.assertTrue(ledger.verify())

    def test_every_module_uses_the_same_identifiers(self):
        self.assertEqual(roles.GOVERNANCE_DID, "did:web:indras-net.governance")
        self.assertEqual(roles.YAMA_DID, "did:web:indras-net.governance:yama")
        self.assertEqual(roles.VISHNU_DID, "did:web:indras-net.governance:vishnu")
        self.assertEqual(market.MONITOR_DID, "did:web:indras-net.governance:anti-collusion-monitor")
        self.assertEqual(identity.GOVERNANCE_DID, roles.GOVERNANCE_DID)
        for module in (audit, runtime, demo):
            self.assertEqual((module.YAMA_DID, module.VISHNU_DID), (roles.YAMA_DID, roles.VISHNU_DID))


class TestCheckpointOptions(_LedgerCase):
    """What can be checked without the crypto extra."""

    KEY = "ab" * 32

    def test_a_standin_checkpoint_is_refused(self):
        ledger = self.new(2)
        ledger.close()
        path = os.path.join(self.dir, "cp.json")
        checkpoint = sign_checkpoint(KeyedHashSigner(self.KEY), 1, ledger.head_hash())
        self.write(path, json.dumps(checkpoint).encode())
        code, out, err = self.cli("verify-ledger", "--state", self.state, "--checkpoint", path, "--pubkey", self.KEY)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not an Ed25519 checkpoint", err)

    def test_without_the_extra_nothing_can_be_checked_or_signed(self):
        absent = mock.patch.object(signing, "_ed25519", side_effect=signing.SigningError("not installed"))
        with absent, mock.patch.dict(os.environ, {"INDRAS_TEST_KEY": self.KEY}):
            code, out, err = self.cli("run", "x", "--state", self.state, "--checkpoint-key-env", "INDRAS_TEST_KEY")
            self.assertEqual((code, out, err), (2, "", "error: SigningError: not installed\n"))
            self.assertFalse(os.path.exists(self.state))

            self.new(1).close()
            path = os.path.join(self.dir, "cp.json")
            self.write(path, b'{"algorithm": "ed25519"}')
            code, out, err = self.cli(
                "verify-ledger", "--state", self.state, "--checkpoint", path, "--pubkey", self.KEY
            )
        self.assertEqual((code, out), (2, ""))
        self.assertIn("requires the optional 'cryptography' extra", err)

    def test_an_unusable_key_stops_the_run_before_it_starts(self):
        for value in (None, "", "secret-value", self.KEY + "00"):
            with self.subTest(value=value):
                with mock.patch.dict(os.environ, {} if value is None else {"INDRAS_TEST_KEY": value}):
                    code, out, err = self.cli(
                        "run", "x", "--state", self.state, "--checkpoint-key-env", "INDRAS_TEST_KEY"
                    )
                self.assertEqual((code, out), (2, ""))
                self.assertIn("64 hex digits", err)
                self.assertNotIn(value or "secret", err)
                self.assertFalse(os.path.exists(self.state))
        self.new(1).close()
        code, _out, err = self.cli("verify-ledger", "--state", self.state, "--checkpoint", "x", "--pubkey", "short")
        self.assertEqual(code, 2)
        self.assertIn("--pubkey must be", err)

    def test_options_that_need_each_other(self):
        for argv in (
            ["run", "x", "--checkpoint-key-env", "K"],
            ["run", "x", "--state", self.state, "--checkpoint-out", "f"],
            ["verify-ledger", "--state", self.state, "--checkpoint", "f"],
            ["verify-ledger", "--state", self.state, "--pubkey", self.KEY],
        ):
            with self.subTest(argv=argv), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    self.cli(*argv)
                self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
