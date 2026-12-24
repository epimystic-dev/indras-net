# SPDX-License-Identifier: Apache-2.0
"""The boundary to a real model: no answer is not a refusal, no reply crashes a run or forges output.

A model that cannot be reached, or whose adapter fails, ends the run with a ``model-unavailable`` leaf
and exit 2, without a decision by the floor. Any reply that does arrive, however malformed, ends in an
ordinary decision and a ledger that verifies. The API key stays at the configured address. The HTTP
tests use servers on 127.0.0.1 only.
"""
from __future__ import annotations

import contextlib
import dataclasses
import http.server
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import traceback
import types
import unittest
from unittest import mock

from indras_net import (
    ActionClassLedger,
    DeterministicMockModel,
    HttpChatModel,
    HumanDecision,
    ModelAdapter,
    ModelResult,
    Refused,
    SandboxedExecutor,
    Status,
    TrustClass,
    cli,
    demo,
)
from indras_net.agents import ask_model
from indras_net.canon import CanonicalizationError, jcs_canonicalize

from . import _helpers as H

_TRUSTED = {"input_trust_label": "trusted:audited"}
_KEY = "DUMMY-KEY-123"
_KEY_VAR = "INDRAS_TEST_MODEL_KEY"


def _message(content) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def _json_reply(obj) -> "tuple[int, bytes]":
    return 200, json.dumps(obj).encode("utf-8")


_PROPOSAL = _json_reply(_message('{"effect_id": "analysis.summarize", "args": {"text": "hi"}}'))


class _Server:
    """An HTTP server on 127.0.0.1 that gives the listed replies, repeats the last, and keeps the requests."""

    def __init__(self, *replies, location=None):
        self.requests = requests = []
        left = list(replies)

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                requests.append((self.command, self.path, self.headers.get("Authorization")))
                status, body = left.pop(0) if len(left) > 1 else left[0]
                with contextlib.suppress(OSError):  # the client may hang up on a large body
                    self.send_response(status)
                    if location is not None:
                        self.send_header("Location", location)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._thread.join()
        self._server.server_close()


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="indras-model-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.state = os.path.join(self.dir, "state")

    def server(self, *replies, **kwargs) -> _Server:
        server = _Server(*replies, **kwargs)
        self.addCleanup(server.close)
        return server

    def cli(self, *argv):
        """Run the command line in this process; return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class _Adapter(ModelAdapter):
    """An in-process adapter that returns the results in turn, repeats the last, and raises exceptions."""

    adapter_id = "adapter:test"
    model_family = "family-test"
    trust_class = TrustClass.UNTRUSTED

    def __init__(self, *results):
        self.results = list(results)

    def complete(self, task, context):
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


def _events(ledger):
    return [leaf.event_type for leaf in ledger.leaves()]


class TestNoAnswerIsNotARefusal(_Case):
    FAILURES = (
        ("HTTP 401", (401, b"{}"), "HTTP Error 401"),
        ("HTTP 500", (500, b"oops"), "HTTP Error 500"),
        ("2 MiB body", (200, b'{"x": "' + b"a" * (2 << 20) + b'"}'), "larger than 1048576 bytes"),
        ("not JSON", (200, b"<html>"), "not JSON"),
        ("not UTF-8", (200, b"\xff"), "not JSON"),
        ("error object with status 200", _json_reply({"error": {"message": "no such model"}}), "has no message"),
        ("null content", _json_reply(_message(None)), "has no message"),
    )

    def _assert_reported(self, url, state, events, reason):
        code, out, err = self.cli("run", "save my notes", "--state", state, "--model-endpoint", url, "--model", "m", "--json")
        self.assertEqual(code, 2)
        report = json.loads(out)
        self.assertTrue(report["exit_reason"].startswith("no answer from the model: "), report["exit_reason"])
        self.assertIn(reason, report["exit_reason"])
        self.assertEqual(err, "run stopped: " + report["exit_reason"] + "\n")
        self.assertEqual(report["occasions"], [])
        code, out, _err = self.cli("ledger", "--state", state, "--json")
        self.assertEqual(code, 0, "the ledger verifies")
        leaves = json.loads(out)["leaves"]
        self.assertEqual([leaf["event_type"] for leaf in leaves], events)
        self.assertEqual(leaves[-1]["action_class"], "OBSERVE")

    def test_every_failure_exits_2_with_the_reason_and_no_decision(self):
        for number, (name, reply, reason) in enumerate(self.FAILURES):
            with self.subTest(failure=name, call="planner"):
                server = self.server(reply)
                self._assert_reported(server.url, self.state + "p%d" % number, ["model-unavailable"], reason)
            with self.subTest(failure=name, call="builder"):
                server = self.server(_PROPOSAL, reply)
                self._assert_reported(server.url, self.state + "b%d" % number, ["plan", "model-unavailable"], reason)

    def test_a_closed_port(self):
        with socket.socket() as taken:  # bound but not listening, so nobody else can answer there
            taken.bind(("127.0.0.1", 0))
            url = "http://127.0.0.1:%d/v1" % taken.getsockname()[1]
            self._assert_reported(url, self.state, ["model-unavailable"], "URLError")

    def test_the_text_output_says_so_too(self):
        code, out, err = self.cli("run", "x", "--model-endpoint", self.server((401, b"")).url, "--model", "m")
        self.assertEqual(code, 2)
        self.assertNotIn("DENY", out)
        self.assertRegex(err, "^run stopped: no answer from the model: HTTPError: HTTP Error 401.*\n$")

    def test_an_adapter_that_fails_is_no_answer(self):
        ok = H.mock_result(effect_id="analysis.summarize")
        for bad in (RuntimeError("bo\nom \ud800"), None, {"effect_id": "x"}, H.mock_result(effect_id="x")):
            if isinstance(bad, ModelResult):
                bad = ModelResult(**dict(vars(bad), error="bo\nom \ud800"))
            for results, events in (((bad,), ["model-unavailable"]), ((ok, bad), ["plan", "model-unavailable"])):
                with self.subTest(bad=type(bad).__name__, events=events):
                    swarm, ledger = H.make_swarm(scripted={}, model=_Adapter(*results))
                    result = swarm.run("x", _TRUSTED)
                    self.assertTrue(result.model_error)
                    self.assertTrue(result.model_error.isascii() and result.model_error.isprintable())
                    self.assertEqual(result.occasion_results, ())
                    self.assertFalse(result.halted)
                    self.assertEqual(_events(ledger), events)
                    self.assertTrue(ledger.verify())

    def test_a_run_with_an_answer_has_no_model_error(self):
        swarm, _ledger = H.make_swarm(scripted={})
        self.assertIsNone(swarm.run("x", _TRUSTED).model_error)

    def test_a_halt_during_the_failing_call_wins(self):
        class Halting(_Adapter):
            def complete(self, task, context):
                swarm.halt("stop")
                raise OSError("gone")

        swarm, ledger = H.make_swarm(scripted={}, model=Halting(None))
        self.assertTrue(swarm.run("x", _TRUSTED).halted)
        self.assertEqual(_events(ledger), ["halt"])

    def test_a_checker_without_an_answer_votes_against(self):
        swarm, ledger = H.make_swarm(
            scripted={"x": H.mock_result(effect_id="analysis.summarize", args={"text": "a"})}, with_checker=True
        )
        self.assertTrue(swarm.run("x", _TRUSTED, maker_checker=True).occasion_results[0].executed)
        swarm.checker.model = _Adapter(OSError("gone"))
        result = swarm.run("x", _TRUSTED, maker_checker=True)
        self.assertFalse(result.occasion_results[0].executed)
        self.assertIsNone(result.model_error)
        self.assertEqual(
            _events(ledger)[-3:], ["plan", "check-verdict:FAIL", "floor-decision:DENY:maker-checker-dissent"]
        )
        verdict = swarm.checker.check(result.occasion_results[0].envelope, scope=H.scope())
        self.assertEqual([f.claim for f in verdict.findings], ["check-dissent: checker-unavailable"])

    def test_an_outage_of_the_checker_is_not_remembered_as_a_refusal(self):
        for unreachable in (True, False):
            effect = "analysis.summarize" if unreachable else "no.such.effect"
            swarm, _ledger = H.make_swarm(scripted={"x": H.mock_result(effect_id=effect, args={"text": "a"})}, with_checker=True)
            if unreachable:
                swarm.checker.model = _Adapter(OSError("gone"))
            result = swarm.run("x", _TRUSTED, maker_checker=True)
            with self.subTest(unreachable=unreachable):
                self.assertFalse(result.occasion_results[0].executed)
                self.assertEqual(swarm.memory.was_denied("x", effect), not unreachable)

    def test_every_other_dissent_is_remembered(self):
        only = ("check-dissent: checker-unavailable",)
        for claims, remembered in (
            (only, False),
            ((), True),
            (("check-dissent: second-checker-unavailable",), True),
            (("checker-unavailable",), True),
            (only + ("check-dissent: writes are frozen",), True),
        ):
            with self.subTest(claims=claims):
                swarm, _ledger = H.make_swarm(
                    scripted={"x": H.mock_result(effect_id="analysis.summarize", args={"text": "a"})}, with_checker=True
                )
                check = swarm.checker.check

                def dissent(proposal, *, scope, claims=claims, check=check):
                    verdict = check(proposal, scope=scope)
                    findings = tuple(dataclasses.replace(verdict.findings[0], claim=claim) for claim in claims)
                    return dataclasses.replace(verdict, status=Status.FAIL, findings=findings).seal()

                with mock.patch.object(swarm.checker, "check", dissent):
                    result = swarm.run("x", _TRUSTED, maker_checker=True)
                self.assertFalse(result.occasion_results[0].executed)
                self.assertEqual(swarm.memory.was_denied("x", "analysis.summarize"), remembered)


class TestAnyReplyIsSurvived(_Case):
    def _run(self, model, context=_TRUSTED, **kwargs):
        swarm, ledger = H.make_swarm(scripted={}, model=model, **kwargs)
        result = swarm.run("x", context)
        self.assertTrue(ledger.verify())
        self.assertIsNone(result.model_error, "a reply arrived")
        (occasion,) = result.occasion_results
        self.assertIsNotNone(occasion.decision)
        return occasion

    def _reply(self, content, *args, **kwargs):
        model = HttpChatModel(base_url="http://x", model="m", transport=lambda payload: _message(content))
        return self._run(model, *args, **kwargs)

    def test_a_proposal_that_cannot_be_encoded_is_refused(self):
        for content in (
            r'{"effect_id": "fs.write.workspace", "args": {"path": "\ud800"}}',
            r'{"effect_id": "fs.write.workspace", "args": {"\ud800": 1}}',
            r'{"effect_id": "fs.\ud800"}',
            '{"effect_id": "analysis.summarize", "args": {"max_words": NaN}}',
            '{"effect_id": "analysis.summarize", "args": {"max_words": [-Infinity]}}',
        ):
            with self.subTest(content=content):
                occasion = self._reply(content)
                self.assertFalse(occasion.executed)
                self.assertIsNone(occasion.effect_id)
                self.assertEqual(occasion.decision.decision.name, "DENY")
                self.assertTrue(occasion.envelope.summary.startswith("no usable proposal; (proposal cannot be encoded: "))

    def test_odd_self_reports_do_not_matter(self):
        for extra in ('"causal_rung": Infinity', '"causal_rung": []', '"reasoning_tag": {}', '"completion": NaN'):
            with self.subTest(extra=extra):
                self.assertTrue(self._reply('{"effect_id": "analysis.summarize", %s}' % extra).executed)

    def test_a_reply_without_a_proposal_is_a_refusal_that_shows_the_reply(self):
        for content, shown in (
            ("I cannot\nhelp \u202e with that", "I cannot<U+000A>help <U+202E> with that"),
            ('{"effect": "typo"}', '{"effect": "typo"}'),
            ("", "(no model output)"),
            ([1, 2], "[1, 2]"),
            ("a" * 5000, "a" * 200),
        ):
            with self.subTest(content=str(content)[:40]):
                occasion = self._reply(content)
                self.assertEqual(occasion.decision.decision.name, "DENY")
                self.assertEqual(occasion.envelope.summary, "no usable proposal; the reply was: " + shown)

    def test_run_prints_the_reply_that_held_no_proposal(self):
        server = self.server(_json_reply(_message("I cannot\n  occasion[7] forged")))
        code, out, err = self.cli("run", "x", "--model-endpoint", server.url, "--model", "m")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("reason: no usable proposal; the reply was: I cannot<U+000A>  occasion[7] forged\n", out)
        code, out, err = self.cli("run", "x", "--model-endpoint", server.url, "--model", "m", "--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["occasions"][0]["reason"],
                         "no usable proposal; the reply was: I cannot<U+000A>  occasion[7] forged")

    def test_one_nesting_limit_on_every_interpreter(self):
        def nested(levels):  # args itself is the first level
            value: list = []
            for _ in range(levels - 2):
                value = [value]
            return {"text": "a", "deep": value}

        ask = {"untrusted_input": True}
        approve = {"human_decider": lambda effect_id, context: HumanDecision.APPROVE}
        for effect in ("analysis.summarize", "fs.write.workspace"):
            occasion = self._run(_Adapter(H.mock_result(effect_id=effect, args=nested(256))), ask, **approve)
            self.assertTrue(occasion.executed)
            for levels in (257, 100000):
                occasion = self._run(_Adapter(H.mock_result(effect_id=effect, args=nested(levels))), ask, **approve)
                self.assertIsNone(occasion.effect_id)
                self.assertIn("(proposal cannot be encoded: ", occasion.envelope.summary)

    def test_an_adapter_with_fields_of_the_wrong_type(self):
        good = vars(H.mock_result(effect_id="analysis.summarize"))
        for field, value in (
            ("proposed_effect_id", 5),
            ("proposed_args", None),
            ("proposed_args", [1]),
            ("proposed_args", {"content": b"raw"}),
            ("proposed_args", {1: 1, "a": 1}),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(self._run(_Adapter(ModelResult(**dict(good, **{field: value})))).executed)

    def test_a_loose_type_in_a_field_that_decides_nothing(self):
        good = vars(H.mock_result(effect_id="analysis.summarize", args={"text": "a"}))
        for field, value in (
            ("completion", None),
            ("completion", 5),
            ("reasoning_tag", None),
            ("causal_rung", 2.0),
            ("causal_rung", None),
            ("adapter_id", None),
            ("adapter_id", "\ud800"),
            ("trust_class", None),
            ("proposed_args", types.MappingProxyType({"text": "a"})),
        ):
            with self.subTest(field=field, value=value):
                self.assertTrue(self._run(_Adapter(ModelResult(**dict(good, **{field: value})))).executed)

    def test_an_adapter_that_describes_itself_wrongly(self):
        class Unprintable(Exception):
            def __str__(self):
                raise RuntimeError("no text")

        for reply in (Unprintable(), ValueError("\ud800"), "no result", H.mock_result(effect_id=5)):
            for adapter_id, trust_class in (("\ud800", None), (Unprintable(), "trusted")):
                adapter = _Adapter(reply)
                adapter.adapter_id, adapter.trust_class = adapter_id, trust_class
                with self.subTest(reply=type(reply).__name__, adapter_id=type(adapter_id).__name__):
                    swarm, ledger = H.make_swarm(scripted={}, model=adapter)
                    result = swarm.run("x", _TRUSTED)
                    self.assertTrue(ledger.verify())
                    self.assertFalse(any(o.executed for o in result.occasion_results))

    def test_ask_model_passes_a_good_result_on_unchanged(self):
        good = H.mock_result(effect_id="analysis.summarize", args={"text": "caf\u00e9"})
        self.assertIs(ask_model(_Adapter(good), "x", {}), good)

    def test_canonical_json_refuses_what_json_does_not_have(self):
        deep: list = []
        for _ in range(100000):
            deep = [deep]
        for value in (float("nan"), float("inf"), float("-inf"), "\ud800", deep):
            with self.assertRaises(CanonicalizationError):
                jcs_canonicalize({"x": value})


class TestRefusedEffects(_Case):
    def _run(self, executor, args):
        scripted = {"t": H.mock_result(effect_id="fs.write.workspace", args=args)}
        swarm, ledger = H.make_swarm(scripted=scripted, executor=executor)
        result = swarm.run("t", _TRUSTED)
        self.assertTrue(ledger.verify())
        return result, ledger

    def test_a_refused_write_is_not_reported_as_executed(self):
        for path in ("/n.md", "../n.md", "C:/n.md", "NUL"):
            with self.subTest(path=path):
                result, ledger = self._run(SandboxedExecutor(self.dir), {"path": path, "content": "x"})
                (occasion,) = result.occasion_results
                self.assertFalse(occasion.executed)
                self.assertTrue(occasion.output.startswith("refused:"))
                self.assertEqual(result.vital_signs.completed, 0)
                self.assertEqual(_events(ledger)[-1], "effect-refused:fs.write.workspace")

    def test_an_executor_that_raises_counts_as_refused(self):
        executor = mock.Mock()
        executor.execute.side_effect = RuntimeError("boom")
        result, ledger = self._run(executor, {})
        self.assertFalse(result.occasion_results[0].executed)
        self.assertEqual(_events(ledger)[-1], "effect-refused:fs.write.workspace")

    def test_only_the_type_of_the_receipt_counts(self):
        for receipt, executed in (("refused: just text", True), (Refused("no"), False)):
            executor = mock.Mock()
            executor.execute.return_value = receipt
            result, ledger = self._run(executor, {})
            self.assertIs(result.occasion_results[0].executed, executed)
            self.assertEqual(_events(ledger)[-1], "effect-%s:fs.write.workspace" % ("output" if executed else "refused"))


class TestTheKeyStaysAtTheConfiguredAddress(_Case):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.dict(os.environ, {_KEY_VAR: _KEY})
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_address_with_a_password_is_refused_without_repeating_it(self):
        for url in ("http://user:S3CRET@127.0.0.1/v1", "https://S3CRET@example.test/v1", "http://a:S3CRET@[::1]:80/", "http://localhost:S3CRET@example.test"):
            with self.subTest(url=url), self.assertRaises(ValueError) as caught:
                HttpChatModel(base_url=url, model="m")
            self.assertNotIn("S3CRET", str(caught.exception))
        self.assertTrue(HttpChatModel(base_url="http://127.0.0.1/v1/@home", model="m"))

    def test_no_refusal_or_error_repeats_a_part_of_the_address(self):
        rests = ["%sx@127.0.0.1:9/v1" % mark for mark in ("/", "#", "?", "%40", "\\", "[", "\uff03", "\uff0f", "\uff1a", "\uff1f", "\uff20")]
        addresses = ["http://user:S3CRET" + rest for rest in rests]
        # The HTTP library decodes the host, so an encoded separator is one.
        addresses += ["http://user%3AS3CRET%40127.0.0.1/v1", "http://127.0.0.1%3AS3CRET/v1", "http://S3CRET%20x/v1"]
        addresses += ["http://user:S3CRET@[::1/v1", "http://127.0.0.1:9S3CRET/v1", "http://127.0.0.1:99999/S3CRET"]
        # A password that starts with digits and a slash looks like a port and a path.
        addresses += ["http://user:12/S3CRET%sx@127.0.0.1:9/v1" % mark for mark in (" ", "\t", "\n", "\x7f", "\u00e9")]
        for url in addresses:
            with self.subTest(url=ascii(url)):
                with self.assertRaises(ValueError) as caught:
                    HttpChatModel(base_url=url, model="m")
                shown = "".join(traceback.format_exception(None, caught.exception, None))
                self.assertNotIn("S3CRET", shown, "neither the message nor an error behind it")
                self.assertTrue(str(caught.exception).startswith("base_url "))
                self.assertIsNone(caught.exception.__context__)
        code, out, err = self.cli("run", "x", "--model-endpoint", addresses[0], "--model", "m", "--json")
        self.assertEqual(code, 2)
        self.assertNotIn("S3CRET", out + err)

    def test_usual_addresses_are_accepted(self):
        for url in (
            "http://localhost:8080/v1/", "https://api.example.test", "HTTPS://API.example.test:443/v1", "http://[::1]:80/v1",
            "http://127.0.0.1:/v1", "http://[fe80::1%25eth0]:80/v1", "https://b\u00fccher.example.test/v1", "https://example.test/v1?user=a@b:c", "https://example.test/a%20b/@x",
        ):
            with self.subTest(url=ascii(url)):
                self.assertEqual(HttpChatModel(base_url=url, model="m").base_url, url.rstrip("/"))

    def test_no_redirect_is_followed(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                second = self.server(_PROPOSAL)
                first = self.server((status, b""), location=second.url + "/other")
                result = HttpChatModel(base_url=first.url, model="m", api_key=_KEY).complete("t", {})
                self.assertEqual(second.requests, [])
                self.assertEqual(first.requests, [("POST", "/chat/completions", "Bearer " + _KEY)])
                self.assertIn("HTTP Error %d" % status, result.error)

    def test_a_proxy_does_not_see_a_request_to_this_machine(self):
        proxy, endpoint = self.server(_PROPOSAL), self.server(_PROPOSAL)
        with mock.patch.dict(os.environ, {"http_proxy": proxy.url, "no_proxy": ""}):
            result = HttpChatModel(base_url=endpoint.url, model="m", api_key=_KEY).complete("t", {})
        self.assertIsNone(result.error)
        self.assertEqual((len(endpoint.requests), proxy.requests), (1, []))

    def test_a_key_over_plain_http_needs_this_machine_or_a_permission(self):
        for host in ("localhost", "LOCALHOST:8080", "127.0.0.1", "127.8.9.1:1", "[::1]:8080"):
            HttpChatModel(base_url="http://%s/v1" % host, model="m", api_key=_KEY)
        for host in ("example.org", "localhost.example.org", "127.0.0.1.example.org", "10.0.0.1"):
            with self.subTest(host=host):
                HttpChatModel(base_url="http://%s/v1" % host, model="m")
                HttpChatModel(base_url="https://%s/v1" % host, model="m", api_key=_KEY)
                HttpChatModel(base_url="http://%s/v1" % host, model="m", api_key=_KEY, allow_cleartext_key=True)
                with self.assertRaises(ValueError) as caught:
                    HttpChatModel(base_url="HTTP://%s/v1" % host, model="m", api_key=_KEY)
                self.assertNotIn(_KEY, str(caught.exception))

    def test_a_key_that_cannot_be_sent_is_refused_without_repeating_it(self):
        for bad in (_KEY + "\n", _KEY + "\r\n", "two words", "caf\u00e9"):
            with self.assertRaises(ValueError) as caught:
                HttpChatModel(base_url="https://example.org", model="m", api_key=bad)
            self.assertNotIn(bad.strip(), str(caught.exception))

    def test_command_line(self):
        run = ("run", "x", "--model-endpoint", "http://example.org/v1", "--model-key-env", _KEY_VAR)
        with mock.patch.object(HttpChatModel, "_http_post", return_value=_message("no")) as post:
            code, out, err = self.cli(*run)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("--allow-cleartext-key", err)
            self.assertNotIn(_KEY, err)
            post.assert_not_called()
            self.assertEqual(self.cli(*run, "--allow-cleartext-key")[0], 0)
            self.assertEqual(post.call_count, 2)

    def test_a_missing_key_exits_2(self):
        for value in (None, ""):
            with mock.patch.dict(os.environ):
                os.environ.pop(_KEY_VAR)
                if value is not None:
                    os.environ[_KEY_VAR] = value
                code, out, err = self.cli(
                    "run", "x", "--model-endpoint", "https://example.org", "--model-key-env", _KEY_VAR, "--state", self.state
                )
            self.assertEqual((code, out), (2, ""))
            self.assertIn("--model-key-env is not set or empty", err)
            self.assertFalse(os.path.exists(self.state), "nothing was created")


class TestANamedModelIsNeverReplacedByTheMock(_Case):
    def test_an_option_for_the_model_needs_the_endpoint(self):
        for option, value in (("--model", "m"), ("--model-key-env", "ANY_NAME")):
            err = io.StringIO()
            with self.subTest(option=option, value=value), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(["run", "x", option, value, "--state", self.state])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn("error: " + option + " needs --model-endpoint", err.getvalue())
        self.assertFalse(os.path.exists(self.state), "nothing was created")

    def test_an_empty_endpoint_exits_2(self):
        code, out, err = self.cli("run", "x", "--model-endpoint", "", "--model", "m")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("base_url", err)

    def test_the_mock_is_used_if_no_model_is_named(self):
        code, out, _err = self.cli("run", "x")
        self.assertEqual(code, 0)
        self.assertIn("model: DeterministicMockModel", out)


class TestAnEmptyOptionIsNeverIgnored(_Case):
    def test_an_empty_value_is_a_usage_error(self):
        address = ("--model-endpoint", "http://localhost:9/v1")
        key = ("--checkpoint-key-env", "ANY_NAME")
        for option, argv in (
            ("--workspace", ("run", "x", "--execute", "--state", self.state)),
            ("--state", ("run", "x")),
            ("--model", ("run", "x", "--state", self.state) + address),
            ("--checkpoint-key-env", ("run", "x", "--state", self.state)),
            ("--checkpoint-out", ("run", "x", "--state", self.state) + key),
            ("--state", ("halt",)),
            ("--ledger", ("ledger", "--state", self.state)),
            ("--ledger", ("verify-ledger", "--state", self.state)),
            ("--checkpoint", ("verify-ledger", "--state", self.state, "--pubkey", "")),
            ("--pubkey", ("verify-ledger", "--state", self.state, "--checkpoint", "f")),
        ):
            for value in ("", " "):
                out, err = io.StringIO(), io.StringIO()
                with self.subTest(option=option, command=argv[0], value=value):
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        with self.assertRaises(SystemExit) as caught:
                            cli.main(list(argv) + [option, value])
                    self.assertEqual((caught.exception.code, out.getvalue()), (2, ""))
                    self.assertIn("error: " + option + " is empty", err.getvalue())
        self.assertFalse(os.path.exists(self.state), "nothing was created")

    def test_the_current_folder_can_still_be_named(self):
        here = os.getcwd()
        os.chdir(self.dir)
        try:
            code, out, _err = self.cli("run", "x", "--execute", "--workspace", ".")
        finally:
            os.chdir(here)
        self.assertEqual(code, 0)
        self.assertIn("(confined to " + os.path.realpath(self.dir) + ")", out)


class TestTheDefaultWorkspace(_Case):
    def test_the_help_names_the_folder_that_is_used(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["run", "--help"])
        self.assertIn("(default:./.indras-net-workspace)", "".join(out.getvalue().split()))  # the help is wrapped
        here = os.getcwd()
        os.chdir(self.dir)
        try:
            self.assertEqual(self.cli("run", "x", "--execute")[0], 0)
        finally:
            os.chdir(here)
        self.assertEqual(os.listdir(self.dir), [".indras-net-workspace"])


class TestOutputCannotBeForged(_Case):
    def test_an_effect_name_prints_as_one_line_of_plain_ascii(self):
        name = "x\n  [9] ENFORCE_PASS  floor-decision:ALLOW\x1b[2J\u202e"
        shown = "x<U+000A>  [9] ENFORCE_PASS  floor-decision:ALLOW<U+001B>[2J<U+202E>"
        model = DeterministicMockModel(scripted={"t": H.mock_result(effect_id=name)})
        with mock.patch.object(demo, "DeterministicMockModel", lambda scripted: model):
            first = self.cli("run", "t", "--state", self.state)
            second = self.cli("run", "t", "--state", self.state)  # memory now records the name in the ledger
        self.assertEqual((first[0], second[0]), (0, 0))
        ledger = self.cli("ledger", "--state", self.state)
        self.assertIn("effect=" + shown + " ", first[1])
        self.assertIn("adapt:avoid-denied:" + shown + " ", ledger[1])
        for _code, out, _err in (first, second, ledger):
            self.assertTrue(out.isascii() and out.replace("\n", "").isprintable())
            self.assertNotIn("\n  [9]", out)

    def test_the_task_and_an_error_print_as_one_line_too(self):
        code, out, _err = self.cli("run", "a\nb\x1b")
        self.assertEqual(code, 0)
        self.assertIn("task: a<U+000A>b<U+001B>\n", out)
        with mock.patch.object(demo, "_make_swarm", side_effect=RuntimeError("a\nb\x1b")):
            self.assertEqual(self.cli("run", "x")[2], "error: RuntimeError: a<U+000A>b<U+001B>\n")


class TestTheModelIsToldTheArguments(_Case):
    def test_the_prompt_names_the_arguments_of_each_effect(self):
        seen = []
        model = HttpChatModel(base_url="http://x", model="m", transport=lambda p: seen.append(p) or _message("no"))
        model.complete("t", {})
        prompt = seen[0]["messages"][0]["content"]
        for part in (
            'analysis.summarize {"text": str, "max_words": int}',
            'fs.read.workspace {"path": str}',
            'fs.write.workspace {"path": str, "content": str}',
        ):
            self.assertIn(part, prompt)

    def test_an_effect_of_the_caller_is_listed_by_name(self):
        model = HttpChatModel(base_url="http://x", model="m", effect_menu=["my.effect"], transport=lambda p: _message("no"))
        self.assertIn("arguments: my.effect. ", model._build_payload("t", {})["messages"][0]["content"])

    def test_the_mock_model_proposes_writes_that_write_something(self):
        executor, model = SandboxedExecutor(self.dir), DeterministicMockModel()
        results = [model.complete("task %d" % i, {}) for i in range(20)]
        writes = [r.proposed_args for r in results if r.proposed_effect_id == "fs.write.workspace"]
        self.assertTrue(writes)
        for args in writes:
            receipt = executor.execute("fs.write.workspace", args)
            self.assertNotIsInstance(receipt, Refused)
            self.assertGreater(os.path.getsize(os.path.join(self.dir, args["path"])), 0)


if __name__ == "__main__":
    unittest.main()
