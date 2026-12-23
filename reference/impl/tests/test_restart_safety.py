# SPDX-License-Identifier: Apache-2.0
"""A HALT is permanent and takes effect at every step of a run; damaged state is refused.

The HALT is read back from the ledger, so a restart does not clear it. A stop that arrives while a
model or a human is being asked prevents the effect. The command line refuses state that does not
verify before it touches anything else, and its exit codes tell finished, halted and refused apart.
All files live under a tempfile dir and are cleaned up.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from indras_net import (
    AkashaSutra,
    BrahmaPlanner,
    DeterministicMockModel,
    HumanDecision,
    SandboxedExecutor,
    Scope,
    Swarm,
    SwarmMemory,
    TamperError,
    cli,
    demo,
)

from . import _helpers as H

_IMPL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WRITE = H.mock_result(effect_id="fs.write.workspace", args={"path": "x.md", "content": "y"})
_TRUSTED = {"input_trust_label": "trusted:audited"}


class _Model(DeterministicMockModel):
    """Counts its calls and runs ``hook(call_number)`` during each of them."""

    def __init__(self, hook=None):
        super().__init__(scripted={"write": _WRITE})
        self.calls = 0
        self.hook = hook

    def complete(self, task, context):
        self.calls += 1
        if self.hook is not None:
            self.hook(self.calls)
        return super().complete(task, context)


def _events(ledger):
    return [leaf.event_type for leaf in ledger.leaves()]


class _TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="indras-halt-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.state = os.path.join(self.dir, "state")
        self.workspace = os.path.join(self.dir, "ws")
        self.ledger_path = os.path.join(self.state, "ledger.jsonl")

    def cli(self, *argv):
        """Run the command line in this process; return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def read(self, path) -> bytes:
        with open(path, "rb") as handle:
            return handle.read()

    def tamper(self) -> None:
        """Change a past leaf of the saved ledger without repairing its hash."""
        data = self.read(self.ledger_path)
        self.assertIn(b"floor-decision:ALLOW", data)
        with open(self.ledger_path, "wb") as handle:
            handle.write(data.replace(b"floor-decision:ALLOW", b"floor-decision:ALLOX", 1))


class TestHaltIsPermanent(_TempDirCase):
    def test_halt_survives_a_restart(self):
        ledger, _memory, _path = demo._load_or_new_state(self.state)
        demo._make_swarm(scripted={}, ledger=ledger)[0].halt("stop")
        ledger.close()

        reloaded, _memory, _path = demo._load_or_new_state(self.state)
        self.addCleanup(reloaded.close)
        model = _Model()
        swarm, _ = demo._make_swarm(scripted={}, model=model, ledger=reloaded)
        self.assertTrue(swarm.is_halted())
        self.assertEqual(swarm.halt_record().leaf_index, 0)
        self.assertEqual(swarm._halt_reason, "persisted HALT at leaf 0")

        result = swarm.run("write", _TRUSTED)
        self.assertTrue(result.halted)
        self.assertEqual(result.occasion_results, ())
        self.assertEqual(model.calls, 0)
        self.assertEqual(len(reloaded), 1)

    def test_a_swarm_without_a_halt_leaf_starts_unhalted(self):
        swarm, _ledger = H.make_swarm(scripted={})
        self.assertIsNone(swarm.halt_record())
        self.assertFalse(swarm.is_halted())
        self.assertFalse(swarm.halt_requested())

    def test_a_second_halt_adds_no_leaf(self):
        swarm, ledger = H.make_swarm(scripted={})
        swarm.halt("first")
        swarm.halt("second")
        self.assertEqual(_events(ledger), ["halt"])
        self.assertEqual(swarm._halt_reason, "first")

    def test_a_halt_that_could_not_be_recorded_is_recorded_by_the_next_call(self):
        swarm, ledger = H.make_swarm(scripted={})
        with mock.patch.object(swarm.chitragupta, "write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                swarm.halt()
        self.assertTrue(swarm.is_halted())
        swarm.halt()
        self.assertEqual(_events(ledger), ["halt"])

    def test_a_halted_swarm_asks_no_model_and_writes_no_plan(self):
        model = _Model()
        swarm, ledger = H.make_swarm(scripted={}, model=model)
        swarm.halt()
        swarm.run("write", _TRUSTED)
        self.assertEqual(model.calls, 0)
        self.assertEqual(_events(ledger), ["halt"])


class TestHaltDuringARun(_TempDirCase):
    def _swarm(self, **kwargs):
        return H.make_swarm(scripted={}, executor=SandboxedExecutor(self.workspace), **kwargs)

    def _assert_stopped(self, result, ledger, events):
        self.assertTrue(result.halted)
        self.assertFalse(any(o.executed for o in result.occasion_results))
        self.assertEqual(os.listdir(self.workspace), [])
        self.assertEqual(_events(ledger), events)
        self.assertTrue(ledger.verify())

    def test_the_run_executes_when_nobody_halts(self):
        model = _Model()
        swarm, ledger = self._swarm(model=model)
        result = swarm.run("write", _TRUSTED)
        self.assertFalse(result.halted)
        self.assertEqual(os.listdir(self.workspace), ["x.md"])
        self.assertEqual(model.calls, 2, "one call to plan, one to propose")

    def test_halt_during_the_planners_model_call(self):
        swarm, ledger = self._swarm(model=_Model(lambda call: swarm.halt()))
        result = swarm.run("write", _TRUSTED)
        self._assert_stopped(result, ledger, ["halt"])
        self.assertEqual(result.occasion_results, ())

    def test_halt_during_the_builders_model_call(self):
        swarm, ledger = self._swarm(model=_Model(lambda call: swarm.halt() if call == 2 else None))
        result = swarm.run("write", _TRUSTED)
        self._assert_stopped(result, ledger, ["plan", "halt"])
        (occasion,) = result.occasion_results
        self.assertEqual(occasion.effect_id, "fs.write.workspace")
        self.assertIsNone(occasion.decision)

    def test_halt_while_the_human_is_asked(self):
        def decider(effect_id, context):
            swarm.halt()
            return HumanDecision.APPROVE

        swarm, ledger = self._swarm(model=_Model(), human_decider=decider)
        result = swarm.run("write", {"untrusted_input": True})
        self._assert_stopped(result, ledger, ["plan", "halt"])

    def test_halt_during_the_check(self):
        swarm, ledger = self._swarm(model=_Model(), with_checker=True)
        swarm.checker.model = _Model(lambda call: swarm.halt())
        result = swarm.run("write", _TRUSTED, maker_checker=True)
        self._assert_stopped(result, ledger, ["plan", "halt"])

    def test_halt_between_the_decision_and_the_effect(self):
        swarm, ledger = self._swarm(model=_Model())
        write = swarm.chitragupta.write

        def write_then_halt(target, **fields):
            leaf = write(target, **fields)
            if fields["event_type"] == "floor-decision:ALLOW":
                swarm.halt()
            return leaf

        with mock.patch.object(swarm.chitragupta, "write", write_then_halt):
            result = swarm.run("write", _TRUSTED)
        self._assert_stopped(result, ledger, ["plan", "floor-decision:ALLOW", "halt"])
        (occasion,) = result.occasion_results
        self.assertTrue(occasion.decision.allowed())
        self.assertEqual(occasion.audit_leaf_index, 1)

    def test_an_effect_that_has_run_is_recorded_even_after_a_halt(self):
        class HaltingExecutor:
            def execute(self, effect_id, args):
                swarm.halt()
                return "done"

        swarm, ledger = H.make_swarm(scripted={}, model=_Model(), executor=HaltingExecutor())
        result = swarm.run("write", _TRUSTED)
        self.assertTrue(result.halted)
        self.assertTrue(result.occasion_results[0].executed)
        self.assertEqual(
            _events(ledger), ["plan", "floor-decision:ALLOW", "halt", "effect-output:fs.write.workspace"]
        )

    def test_halt_from_another_thread_never_breaks_the_chain(self):
        def slow_now():
            time.sleep(0.005)  # widen the window inside append()
            return "now"

        with mock.patch.object(AkashaSutra, "_now", staticmethod(slow_now)):
            for _ in range(50):
                swarm, ledger = H.make_swarm(scripted={})
                thread = threading.Thread(target=swarm.halt)
                thread.start()
                swarm.run("x", _TRUSTED)
                thread.join()
                self.assertTrue(ledger.verify())


class TestPlanOnce(unittest.TestCase):
    def test_the_envelope_and_the_subtasks_come_from_one_reply(self):
        model = _Model()
        planner = BrahmaPlanner(H.planner_identity(), model)
        scope = Scope(task_id="write", blast_radius="SWARM", reversibility="REVERSIBLE", domain="planning")
        envelope, subtasks, error = planner.plan_and_seal("write", {}, scope=scope)
        self.assertEqual(model.calls, 1)
        self.assertIsNone(error)
        self.assertEqual([st["effect_id"] for st in subtasks], ["fs.write.workspace"])
        self.assertIn("fs.write.workspace", envelope.findings[0].claim)
        self.assertTrue(envelope.verify_action_id())
        self.assertEqual(planner.plan("write", {}), subtasks)
        self.assertEqual(planner.act("write", {}, scope=scope).findings, envelope.findings)
        self.assertEqual(model.calls, 3, "each wrapper makes one call")


class TestStopFile(_TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        os.mkdir(self.state)
        self.stop_file = os.path.join(self.state, "HALT")

    def _run(self, hook=None):
        self.model = _Model(hook)
        swarm, ledger = demo._make_swarm(scripted={}, model=self.model, stop_file=self.stop_file)
        return swarm, ledger, swarm.run("write", _TRUSTED)

    def test_a_stop_file_halts_before_the_first_model_call(self):
        self.assertEqual(self.cli("halt", "--state", self.state, "--reason", "drill")[0], 0)
        swarm, ledger, result = self._run()
        self.assertTrue(result.halted)
        self.assertEqual(self.model.calls, 0)
        self.assertEqual(_events(ledger), ["halt"])
        self.assertEqual(swarm._halt_reason, "stop file: drill")

    def test_a_stop_file_created_during_a_run_prevents_the_effect(self):
        _swarm, ledger, result = self._run(lambda call: self.cli("halt", "--state", self.state))
        self.assertTrue(result.halted)
        self.assertEqual(result.occasion_results, ())
        self.assertEqual(_events(ledger), ["halt"])

    def test_the_content_of_the_stop_file_does_not_matter(self):
        for content in (b"", b"{", b"[]", b"\xff", b'{"reason": "\\ud800"}'):
            with self.subTest(content=content):
                with open(self.stop_file, "wb") as handle:
                    handle.write(content)
                _swarm, ledger, result = self._run()
                self.assertTrue(result.halted)
                self.assertEqual(_events(ledger), ["halt"])

    def test_a_stop_file_that_cannot_be_examined_halts(self):
        with mock.patch("indras_net.runtime.os.lstat", side_effect=PermissionError("no access")):
            _swarm, _ledger, result = self._run()
        self.assertTrue(result.halted)

    def test_halt_command(self):
        code, _out, _err = self.cli("halt", "--state", self.state, "--reason", "drill")
        self.assertEqual(code, 0)
        saved = json.loads(self.read(self.stop_file))
        self.assertEqual(set(saved), {"reason", "ts"})
        self.assertEqual(saved["reason"], "drill")

        before = self.read(self.stop_file)
        self.assertEqual(self.cli("halt", "--state", self.state, "--reason", "again")[0], 0)
        self.assertEqual(self.read(self.stop_file), before, "the first HALT is kept")

        missing = os.path.join(self.dir, "missing")
        code, out, err = self.cli("halt", "--state", missing)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no such state directory", err)
        self.assertFalse(os.path.exists(missing))


class TestDamagedStateIsRefused(_TempDirCase):
    def test_a_tampered_ledger_stops_the_command_before_anything_is_touched(self):
        self.assertEqual(self.cli("run", "x", "--state", self.state)[0], 0)
        self.tamper()
        before = self.read(self.ledger_path)
        done = subprocess.run(
            [sys.executable, "-B", "-m", "indras_net", "run", "x", "--state", self.state]
            + ["--execute", "--workspace", self.workspace],
            cwd=_IMPL_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertIn("error: TamperError: ledger does not verify", done.stderr)
        self.assertFalse(os.path.exists(self.workspace))
        self.assertEqual(self.read(self.ledger_path), before)

    def test_an_unreadable_memory_file_is_refused(self):
        os.mkdir(self.state)
        path = os.path.join(self.state, "memory.json")
        damaged = (
            b"{", b"\xff", b"[]", b"null", b'{"denied": [["a"]]}', b'{"denied": 1}',
            b'{"denied": [["a", "b", null]]}', b'{"episodes": [{}]}', b'{"episodes": [1]}', b'{"allowed": [{"a": 1}]}',
        )
        for content in damaged:
            with self.subTest(content=content):
                with open(path, "wb") as handle:
                    handle.write(content)
                with self.assertRaises(TamperError):
                    demo._load_or_new_state(self.state)
        code, out, err = self.cli("run", "x", "--state", self.state)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("memory file cannot be read", err)
        self.assertEqual(os.listdir(self.state), ["memory.json"], "nothing was created")

    def test_a_malformed_leaf_is_a_tamper_error(self):
        self.assertEqual(self.cli("run", "x", "--state", self.state)[0], 0)
        record = json.loads(self.read(self.ledger_path).splitlines()[0])
        for field, value in (("refs", 5), ("refs", None), ("action_class", []), ("action_class", "NOPE"), ("record_id", 5)):
            with self.subTest(field=field, value=value):
                with open(self.ledger_path, "w", encoding="utf-8") as handle:
                    handle.write(json.dumps(dict(record, **{field: value})) + "\n")
                with self.assertRaises(TamperError):
                    AkashaSutra.load(self.ledger_path, H.CHITRAGUPTA_DID)
        self.assertEqual(self.cli("verify-ledger", "--state", self.state)[0], 1)
        self.assertEqual(self.cli("ledger", "--state", self.state)[0], 1)


class TestExitCodesAndOutput(_TempDirCase):
    def test_run_exits_0_when_finished_and_also_when_the_floor_refuses(self):
        self.assertEqual(self.cli("run", "x", "--state", self.state)[0], 0)
        deny = {"write": H.mock_result(effect_id="replicate.spawn")}
        with mock.patch.object(demo, "DeterministicMockModel", lambda scripted: DeterministicMockModel(scripted=deny)):
            code, out, _err = self.cli("run", "write", "--json")
        self.assertEqual(json.loads(out)["occasions"][0]["decision"], "DENY")
        self.assertEqual(code, 0)

    def test_halt_then_run_exits_1_and_saves_no_memory(self):
        self.assertEqual(self.cli("run", "x", "--state", self.state)[0], 0)
        memory_path = os.path.join(self.state, "memory.json")
        before = self.read(memory_path)
        self.assertEqual(self.cli("halt", "--state", self.state)[0], 0)
        with mock.patch.object(SwarmMemory, "save") as save:
            code, out, err = self.cli("run", "x", "--state", self.state, "--json")
            self.assertEqual(code, 1)
            report = json.loads(out)
            self.assertTrue(report["halted"])
            self.assertEqual(report["occasions"], [])
            self.assertEqual(report["exit_reason"], "halted: stop file: operator request")
            self.assertIn("halted: stop file: operator request", err)

            # The HALT is in the ledger now, so it holds without the stop file too.
            leaves = report["ledger_leaves"]
            os.remove(os.path.join(self.state, "HALT"))
            code, out, _err = self.cli("run", "x", "--state", self.state, "--json")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["exit_reason"], "halted: persisted HALT at leaf %d" % (leaves - 1))
            self.assertEqual(json.loads(out)["ledger_leaves"], leaves)
        save.assert_not_called()
        self.assertEqual(self.read(memory_path), before)

    def test_json_output_is_one_json_value(self):
        code, out, err = self.cli("run", "x", "--state", self.state, "--json")
        report = json.loads(out)
        self.assertEqual((code, report["exit_reason"], err), (0, "finished", ""))

        code, out, err = self.cli("ledger", "--state", self.state, "--json")
        dump = json.loads(out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(set(dump), {"leaves", "leaf_count", "verify"})
        self.assertEqual(len(dump["leaves"]), dump["leaf_count"])
        self.assertEqual(dump["leaf_count"], report["ledger_leaves"])
        self.assertIs(dump["verify"], True)

        code, out, err = self.cli("verify-ledger", "--state", self.state, "--json")
        self.assertEqual((code, err), (0, ""))
        expected = {"leaf_count": dump["leaf_count"], "verify": True, "anchor": "ok"}
        self.assertEqual(json.loads(out), dict(expected, signed_through=None, problem=None))

        self.tamper()
        code, out, _err = self.cli("run", "x", "--state", self.state, "--json")
        self.assertEqual(code, 2)
        self.assertIn("TamperError", json.loads(out)["exit_reason"])
        for command in ("ledger", "verify-ledger"):
            code, out, _err = self.cli(command, "--state", self.state, "--json")
            self.assertEqual((code, json.loads(out)["verify"]), (1, False))

        with open(self.ledger_path, "a", encoding="utf-8") as handle:
            handle.write("{ not json\n")
        for command in ("ledger", "verify-ledger"):
            code, out, err = self.cli(command, "--state", self.state, "--json")
            self.assertEqual((code, json.loads(out)["verify"]), (1, False))
            self.assertIn("ledger CORRUPT: TamperError", err)

    def test_no_ledger_exits_2_with_an_empty_stdout(self):
        for argv in (["ledger"], ["verify-ledger"], ["ledger", "--json"], ["verify-ledger", "--json"]):
            with self.subTest(argv=argv):
                code, out, err = self.cli(*argv, "--state", self.state)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("no ledger found", err)

    def test_an_unexpected_error_exits_2_not_1(self):
        with mock.patch.object(Swarm, "run", side_effect=RuntimeError("boom")):
            code, out, err = self.cli("run", "x")
            self.assertEqual((code, out, err), (2, "", "error: RuntimeError: boom\n"))
            code, out, _err = self.cli("run", "x", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["exit_reason"], "error: RuntimeError: boom")


if __name__ == "__main__":
    unittest.main()
