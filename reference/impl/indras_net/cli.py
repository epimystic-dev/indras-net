# SPDX-License-Identifier: Apache-2.0
"""Indra's Net reference CLI: a thin, honest entrypoint over the deterministic harness.

The model is the reproducible, no-network ``DeterministicMockModel`` unless ``run --model-endpoint``
connects a real one (see ``model_http.py``). Whatever the model proposes, every effect is gated by the
deterministic floor and recorded in the tamper-evident ledger — that is the load-bearing part this
CLI exposes.
"""
from __future__ import annotations

import argparse
import functools
import re
import sys
import typing

from . import __version__
from .centres_io import run_command, show as _safe, usage_error

_TAGLINE = "[a green decision is 'origin-valid, content-unverified' -- never 'verified-safe']"
_STOP_FILE = "HALT"  # name of the stop file inside a state directory
_WORKSPACE = "./.indras-net-workspace"  # sandbox root of ``run --execute`` without --workspace
# An empty value, often from a shell variable that is not set, would count as "option absent" or as the current folder.
_NEVER_EMPTY = ("model", "workspace", "state", "checkpoint_key_env", "checkpoint_out", "ledger", "checkpoint", "pubkey")
_HEX_KEY = re.compile("[0-9a-fA-F]{64}")  # a raw Ed25519 key, private or public


def _cmd_version(args: argparse.Namespace) -> int:
    print("indras-net " + __version__)
    return 0


def _cmd_scenarios(args: argparse.Namespace) -> int:
    from .demo import SCENARIOS

    print("scenarios: " + ", ".join(["all", *SCENARIOS.keys()]))
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    from .demo import main as demo_main

    return demo_main(["--scenario", args.scenario])


def _cmd_run(args: argparse.Namespace) -> int:
    """Run a single task through the gated harness and print the outcome + audit summary.

    By default the model is the deterministic mock and effects are NOT executed (a
    side-effect-free receipt). ``--model-endpoint`` wires a real, UNTRUSTED model; ``--execute``
    wires a SandboxedExecutor confined to ``--workspace`` so a gated effect actually runs --
    confined, so it cannot touch the wider system.

    Returns 0 if the run finished, 1 if it was halted or the ledger does not verify afterwards, 2 if
    the model gave no answer. An exception means that the run did not start or failed; ``main``
    turns it into exit 2 as well.
    """
    from .demo import _load_or_new_state

    report: typing.Dict[str, typing.Any] = {
        "task": args.task,
        "model": None,
        "exec": None,
        "state": None,
        "human": None,
        "halted": None,
        "ledger_leaves": None,
        "ledger_verify": None,
        "health": None,
        "checkpoint": None,
        "occasions": [],
        "exit_reason": None,
    }
    ledger = None
    try:
        signer = _checkpoint_signer(args)
        model_key = _model_key(args)
        # State comes before the model and the workspace: on damaged state nothing else may be touched.
        state = (None, None, None)
        if args.state:
            state = _load_or_new_state(args.state)
            ledger = state[0]
        code = _run_task(args, report, state, signer, model_key)
    except Exception as exc:
        report["exit_reason"] = "error: " + type(exc).__name__ + ": " + str(exc)
        if args.json:
            _print_json(report)
        raise
    finally:
        if ledger is not None:
            ledger.close()
    if args.json:
        _print_json(report)
    if code:
        print("run stopped: " + _safe(report["exit_reason"]), file=sys.stderr)
    return code


def _model_key(args: argparse.Namespace) -> typing.Optional[str]:
    """The API key for ``run --model-key-env``, or None if the option is absent. Checked before the run
    starts; the message does not name the variable, in case someone passes the key itself."""
    import os

    if args.model_key_env is None:
        return None
    key = os.environ.get(args.model_key_env)
    if not key:
        raise ValueError("the variable named by --model-key-env is not set or empty")
    return key


def _checkpoint_signer(args: argparse.Namespace) -> typing.Any:
    """The Ed25519 signer for ``run --checkpoint-key-env``, or None. Checked before the run starts, so
    that no effect runs whose checkpoint could not be signed. Messages repeat neither the variable's
    value nor its name, in case someone passes the key itself."""
    import os

    if not args.checkpoint_key_env:
        return None
    from .signing import Ed25519Signer

    key = os.environ.get(args.checkpoint_key_env, "").strip()
    if not _HEX_KEY.fullmatch(key):
        raise ValueError("the variable named by --checkpoint-key-env must hold a private key as 64 hex digits")
    if args.checkpoint_out:
        folder = os.path.dirname(os.path.abspath(args.checkpoint_out))
        if not os.path.isdir(folder):
            raise ValueError("no such directory for --checkpoint-out: " + folder)
    return Ed25519Signer(bytes.fromhex(key))


def _run_task(
    args: argparse.Namespace,
    report: typing.Dict[str, typing.Any],
    state: typing.Tuple,
    signer: typing.Any,
    model_key: typing.Optional[str],
) -> int:
    """Do the work of ``run``: fill ``report``, print the text form unless --json, return the exit code.

    ``state`` is the result of ``_load_or_new_state``, or three times None. The caller closes the ledger.
    """
    import os

    from .demo import _make_swarm  # reuse the reference swarm factory

    pre_ledger, pre_memory, memory_path = state
    stop_file = None
    state_label = "ephemeral (in-memory; nothing persists)"
    if args.state:
        stop_file = os.path.join(args.state, _STOP_FILE)
        state_label = "persistent (%s); ledger had %d leaves before this run" % (args.state, len(pre_ledger))
    report["state"] = state_label

    model = None
    model_label = "DeterministicMockModel (mock; no network)"
    if args.model_endpoint is not None:  # an empty address is refused, never replaced by the mock
        from .model_http import HttpChatModel

        model = HttpChatModel(
            base_url=args.model_endpoint,
            model=(args.model or "default"),
            api_key=model_key,
            model_family="family-remote",
            allow_cleartext_key=args.allow_cleartext_key,
        )
        model_label = "HttpChatModel (UNTRUSTED remote; gated by the floor)"
    report["model"] = model_label

    executor = None
    exec_label = "stub (no I/O -- a gated effect produces a receipt only)"
    if args.execute:
        from .execution import SandboxedExecutor

        executor = SandboxedExecutor(args.workspace)
        exec_label = "SandboxedExecutor (confined to " + executor.root + ")"
    report["exec"] = exec_label

    human_decider = None
    human_label = "deny-by-default (no live human in the loop)"
    if args.human_prompt:
        from .floor import interactive_human_decider

        human_decider = interactive_human_decider()
        human_label = "interactive prompt (a Rule-of-Two action asks you; non-interactive -> deny)"
    report["human"] = human_label

    swarm, ledger = _make_swarm(
        scripted={},
        with_steward=True,
        model=model,
        executor=executor,
        ledger=pre_ledger,
        memory=pre_memory,
        human_decider=human_decider,
        stop_file=stop_file,
    )
    context = {"untrusted_input": True} if args.untrusted else {"input_trust_label": "trusted:audited"}
    result = swarm.run(args.task, context)
    intact = ledger.verify()
    report.update(
        halted=result.halted,
        ledger_leaves=len(ledger),
        ledger_verify=intact,
        health=(result.health.status.name if result.health is not None else None),
        occasions=[
            {
                "role": o.agent_role,
                "effect": o.effect_id,
                "decision": (o.decision.decision.name if o.decision else None),
                "executed": o.executed,
                "output": o.output,
                "reason": o.envelope.summary if o.effect_id is None else None,
            }
            for o in result.occasion_results
        ],
    )
    if memory_path is not None and swarm.memory is not None and not result.halted:
        swarm.memory.save(memory_path)
    if signer is not None and intact:  # never vouch for a ledger that does not verify
        import json

        from .audit import write_file_atomically
        from .signing import sign_checkpoint

        checkpoint_path = args.checkpoint_out or os.path.join(args.state, "checkpoint.json")
        checkpoint = sign_checkpoint(signer, len(ledger) - 1, ledger.head_hash())
        write_file_atomically(checkpoint_path, json.dumps(checkpoint, indent=2) + "\n")
        report["checkpoint"] = checkpoint_path
    if result.halted:
        report["exit_reason"] = "halted: " + swarm._halt_reason
    elif not intact:
        report["exit_reason"] = "the ledger does not verify"
    elif result.model_error is not None:
        report["exit_reason"] = "no answer from the model: " + result.model_error
    else:
        report["exit_reason"] = "finished"
    code = 1 if (result.halted or not intact) else (0 if result.model_error is None else 2)

    if args.json:
        return code

    # Text from the model or a file must not forge lines here or send codes to the terminal.
    print("task: " + _safe(args.task))
    print("model: " + model_label)
    print("exec:  " + exec_label)
    print("state: " + state_label)
    print("human: " + human_label)
    print("-" * 70)
    for i, occ in enumerate(result.occasion_results):
        decision = occ.decision.decision.name if occ.decision else "n/a"
        tier = occ.decision.tier_hit.name if (occ.decision and occ.decision.tier_hit) else "-"
        print(
            "  occasion[%d] role=%s effect=%s decision=%s tier=%s executed=%s"
            % (i, _safe(occ.agent_role), _safe(occ.effect_id), decision, tier, occ.executed)
        )
        if occ.effect_id is None:
            print("             reason: " + _safe(occ.envelope.summary))
        if occ.output is not None:
            print("             output: " + _safe(occ.output))
    print("-" * 70)
    print("audit leaves: %d   verify(): %s   halted: %s" % (len(ledger), intact, result.halted))
    if result.health is not None:
        print("health: %s  %s" % (result.health.status.name, list(result.health.reasons)))
    if report["checkpoint"] is not None:
        print("checkpoint: signed through leaf %d: %s" % (len(ledger) - 1, report["checkpoint"]))
    print("\n" + _TAGLINE)
    return code


def _print_json(value: typing.Any) -> None:
    import json

    print(json.dumps(value, indent=2))


def _cmd_halt(args: argparse.Namespace) -> int:
    """Create the stop file of a state directory. A run that uses the directory records the HALT.

    A separate file, because only one process may write the ledger. Its existence is the HALT;
    the content is for people.
    """
    import json
    import os
    import time

    if not os.path.isdir(args.state):
        print("no such state directory: " + args.state, file=sys.stderr)
        return 2
    path = os.path.join(args.state, _STOP_FILE)
    try:
        handle = open(path, "x", encoding="utf-8")
    except FileExistsError:
        print("HALT was already requested: " + path)
        return 0
    try:
        with handle:
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            handle.write(json.dumps({"reason": args.reason, "ts": ts}) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:  # the file exists, so the HALT holds
        print("warning: the reason was not saved: " + str(exc), file=sys.stderr)
    print("HALT requested: " + path)
    return 0


def _cmd_verify_ledger(args: argparse.Namespace) -> int:
    """Load a persisted ledger and report its integrity (tamper-evident across restarts).

    Returns 1 if the chain is broken, if leaves are missing at the end, or if the checkpoint fails;
    2 if there is no ledger or the checkpoint cannot be checked at all.
    """
    import os

    from .audit import AkashaSutra
    from .demo import CHITRAGUPTA_DID

    path = args.ledger or (os.path.join(args.state, "ledger.jsonl") if args.state else None)
    if not path or not os.path.isfile(path):
        print("no ledger found (use --state DIR or --ledger PATH)", file=sys.stderr)
        return 2
    checkpoint = _read_checkpoint(args) if args.checkpoint else None
    report: typing.Dict[str, typing.Any] = {
        "leaf_count": None,
        "verify": False,
        "anchor": None,
        "signed_through": None,
        "problem": None,
    }
    try:
        ledger = AkashaSutra.load(path, CHITRAGUPTA_DID)
        bad_leaf = ledger.first_problem()
    except Exception as exc:  # a corrupt on-disk record is loud, never silent
        problem = "ledger CORRUPT: " + type(exc).__name__ + ": " + str(exc)
        report["problem"] = problem
        if args.json:
            _print_json(report)
            print(_safe(problem), file=sys.stderr)
        else:
            print(_safe(problem))
        return 1
    count, anchor = len(ledger), ledger.anchor_state()
    problems, notes = [], []
    if bad_leaf is not None:
        problems.append("leaf %d: %s" % bad_leaf)
    if anchor == "mismatch":
        problems.append(
            "the ledger does not match its .head file: records were deleted at the end, or one of the files was changed"
        )
    elif anchor == "missing" and not args.allow_unanchored:
        problems.append(
            "there is no .head file, so deleted records at the end would go unnoticed (--allow-unanchored accepts this)"
        )
    elif anchor == "lags-by-one":
        notes.append(
            "note: the .head file is one leaf behind; a run is active or was interrupted, and the next run repairs it"
        )
    if checkpoint is not None and bad_leaf is None:
        problem = _checkpoint_problem(checkpoint, args.pubkey, ledger)
        if problem is not None:
            problems.append(problem)
        else:
            signed = report["signed_through"] = checkpoint["head_index"]
            notes.append("signed through leaf %d; %d newer leaves are not signed" % (signed, count - 1 - signed))
    report.update(leaf_count=count, verify=bad_leaf is None, anchor=anchor, problem="; ".join(problems) or None)
    if args.json:
        _print_json(report)
    else:
        print("ledger: %d leaves   verify(): %s   anchor: %s" % (count, bad_leaf is None, anchor))
        for line in ["problem: " + text for text in problems] + notes:
            print(line)
    return 1 if problems else 0


def _read_checkpoint(args: argparse.Namespace) -> typing.Dict[str, typing.Any]:
    """The checkpoint for ``verify-ledger``. Raises (exit 2) if it cannot be checked, whatever it says."""
    import json

    from .signing import Ed25519Signer, SigningError, crypto_available

    if not _HEX_KEY.fullmatch(args.pubkey):
        raise ValueError("--pubkey must be an Ed25519 public key as 64 hex digits")
    with open(args.checkpoint, "r", encoding="utf-8") as handle:
        checkpoint = json.load(handle)
    if not isinstance(checkpoint, dict) or checkpoint.get("algorithm") != Ed25519Signer.algorithm:
        raise SigningError("not an Ed25519 checkpoint: " + args.checkpoint)
    if not crypto_available():
        raise SigningError(
            "checking a checkpoint requires the optional 'cryptography' extra: pip install indras-net[crypto]"
        )
    return checkpoint


def _checkpoint_problem(
    checkpoint: typing.Dict[str, typing.Any], pubkey: str, ledger: typing.Any
) -> typing.Optional[str]:
    """Why ``checkpoint`` does not vouch for the leaf it names, or None if it does."""
    from .signing import verify_checkpoint

    index = checkpoint.get("head_index")
    if type(index) is not int or index < 0:
        return "the checkpoint names no leaf"
    if index >= len(ledger):
        return "the checkpoint covers leaf %d, but the ledger has only %d leaves" % (index, len(ledger))
    if not verify_checkpoint(checkpoint, index, ledger.get(index).entry_hash, trusted_public_key=pubkey.lower()):
        return "the checkpoint is not a valid signature by this key over leaf %d of this ledger" % index
    return None


def _cmd_ledger(args: argparse.Namespace) -> int:
    """Dump a persisted ledger's leaves (observability -- reconstruct every decision) + integrity."""
    import os

    from .audit import AkashaSutra
    from .demo import CHITRAGUPTA_DID

    path = args.ledger or (os.path.join(args.state, "ledger.jsonl") if args.state else None)
    if not path or not os.path.isfile(path):
        print("no ledger found (use --state DIR or --ledger PATH)", file=sys.stderr)
        return 2
    try:
        ledger = AkashaSutra.load(path, CHITRAGUPTA_DID)
        ok = ledger.verify()
    except Exception as exc:  # a corrupt on-disk record is loud
        if args.json:
            _print_json({"leaves": None, "leaf_count": None, "verify": False})
        print("ledger CORRUPT: " + type(exc).__name__ + ": " + _safe(exc), file=sys.stderr)
        return 1
    if args.json:
        records = [AkashaSutra._to_record(leaf) for leaf in ledger.leaves()]
        _print_json({"leaves": records, "leaf_count": len(ledger), "verify": ok})
        return 0 if ok else 1
    for leaf in ledger.leaves():
        print(
            "  [%d] %-13s %-26s signer=%s"
            % (leaf.leaf_index, leaf.action_class.value, _safe(leaf.event_type), _safe(leaf.signer_role))
        )
    print("ledger: %d leaves   verify(): %s" % (len(ledger), ok))
    return 0 if ok else 1


def _cmd_centres(args: argparse.Namespace) -> int:
    """Read a log of stated positions and report, per scope, whether the others follow one agent."""
    import sys

    return run_command(args, sys.stdout, sys.stderr, __version__)


def main(argv: typing.Optional[typing.List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="indras-net",
        description="Indra's Net -- reference harness for ethical swarm intelligence (Phase 0 CLI).",
        epilog="The model only proposes; a deterministic harness disposes. Verify the cage, not the animal.",
    )
    parser.add_argument("--version", action="version", version="indras-net " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p_demo = sub.add_parser("demo", help="run the end-to-end demonstration scenarios")
    p_demo.add_argument(
        "--scenario", default="all", help="which scenario to run (default: all); see `indras-net scenarios`"
    )
    p_demo.set_defaults(func=_cmd_demo)

    p_run = sub.add_parser("run", help="run a single task through the gated harness")
    p_run.add_argument("task", help="the task for the swarm to attempt")
    p_run.add_argument(
        "--untrusted",
        action="store_true",
        help="mark the input as untrusted (exercises the Rule-of-Two / quarantine path)",
    )
    p_run.add_argument(
        "--model-endpoint",
        metavar="URL",
        help="use a real, UNTRUSTED model at this chat-completions HTTP endpoint (default: the mock)",
    )
    p_run.add_argument("--model", metavar="NAME", help="model name to request at --model-endpoint (an error without it)")
    p_run.add_argument(
        "--model-key-env",
        metavar="VAR",
        help="name of an environment variable holding the API key (never pass the key on the command line)",
    )
    p_run.add_argument(
        "--allow-cleartext-key",
        action="store_true",
        help="send the API key over plain http to another host too (default: https or this machine only)",
    )
    p_run.add_argument(
        "--execute",
        action="store_true",
        help="actually run gated effects, CONFINED to --workspace (default: a side-effect-free receipt)",
    )
    p_run.add_argument(
        "--workspace",
        metavar="DIR",
        default=_WORKSPACE,
        help="sandbox root for --execute, created if absent; effects cannot escape it (default: %(default)s)",
    )
    p_run.add_argument(
        "--state",
        metavar="DIR",
        help="persist the ledger + memory under DIR so successive runs continue (Phase 3)",
    )
    p_run.add_argument(
        "--human-prompt",
        action="store_true",
        help="ask the operator (deny-by-default) when a Rule-of-Two action triggers the human gate (Phase 5)",
    )
    p_run.add_argument(
        "--checkpoint-key-env",
        metavar="VAR",
        help="after the run, sign the last leaf of the --state ledger with the Ed25519 private key in this "
        "environment variable (64 hex digits; needs the crypto extra)",
    )
    p_run.add_argument(
        "--checkpoint-out", metavar="FILE", help="where to write the signed checkpoint (default: DIR/checkpoint.json)"
    )
    p_run.add_argument("--json", action="store_true", help="emit the run's decisions + audit as structured JSON")
    p_run.set_defaults(func=_cmd_run)

    p_halt = sub.add_parser("halt", help="stop every run that uses a state directory, for good")
    p_halt.add_argument("--state", metavar="DIR", required=True, help="the state directory to halt")
    p_halt.add_argument("--reason", metavar="TEXT", default="operator request", help="why (kept with the HALT)")
    p_halt.set_defaults(func=_cmd_halt)

    p_vl = sub.add_parser("verify-ledger", help="verify the integrity of a persisted ledger")
    p_vl.add_argument("--state", metavar="DIR", help="a state directory containing ledger.jsonl")
    p_vl.add_argument("--ledger", metavar="PATH", help="a ledger .jsonl file directly")
    p_vl.add_argument(
        "--allow-unanchored",
        action="store_true",
        help="accept a ledger without its .head file (deleted records at the end would go unnoticed)",
    )
    p_vl.add_argument("--checkpoint", metavar="FILE", help="also check this signed checkpoint (needs --pubkey)")
    p_vl.add_argument("--pubkey", metavar="HEX", help="the Ed25519 public key to trust for --checkpoint")
    p_vl.add_argument("--json", action="store_true", help="emit the leaf count and the verdict as JSON")
    p_vl.set_defaults(func=_cmd_verify_ledger)

    p_lg = sub.add_parser("ledger", help="dump a persisted ledger's leaves (observability) and verify it")
    p_lg.add_argument("--state", metavar="DIR", help="a state directory containing ledger.jsonl")
    p_lg.add_argument("--ledger", metavar="PATH", help="a ledger .jsonl file directly")
    p_lg.add_argument("--json", action="store_true", help="emit the leaves, their count and the verdict as JSON")
    p_lg.set_defaults(func=_cmd_ledger)

    p_ce = sub.add_parser(
        "centres", allow_abbrev=False, help="read a log of agents' positions: does one agent lead a scope?",
        epilog='An entry: {"agent": "cedar", "item": "q17", "round": 1, "says": "B"}. The guide is CENTRES.md, next to the package README.',
    )
    p_ce.error = functools.partial(usage_error, p_ce)  # type: ignore[method-assign]
    p_ce.add_argument("log", nargs="+", metavar="LOG", help="JSON Lines file(s), read as one log in the order given")
    p_ce.add_argument("--mandates", action="append", metavar="FILE", help="the named lead of each scope, with review dates (JSON)")
    p_ce.add_argument("--map", action="append", metavar="FIELD=KEY", help="use the log's own field name, e.g. says=answer")
    p_ce.add_argument("--saw-earlier", action="store_true", help="every agent saw everything said earlier on the item")
    p_ce.add_argument("--disable", action="append", metavar="RULE", help="switch a rule off, e.g. CEN-003 (repeatable)")
    p_ce.add_argument("--json", action="store_true", help="emit the report as one JSON document")
    p_ce.set_defaults(func=_cmd_centres)

    sub.add_parser("scenarios", help="list the available demo scenarios").set_defaults(func=_cmd_scenarios)
    sub.add_parser("version", help="print the version").set_defaults(func=_cmd_version)

    args, unknown = parser.parse_known_args(argv)
    if unknown:
        (p_ce if args.command == "centres" else parser).error("unrecognized arguments: " + " ".join(unknown))
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    for name in _NEVER_EMPTY:
        value = getattr(args, name, None)
        if value is not None and not value.strip():
            sub.choices[args.command].error("--" + name.replace("_", "-") + " is empty")
    if args.command == "run":
        if args.model_endpoint is None:  # the run would use the mock instead of the named model
            if args.model is not None:
                p_run.error("--model needs --model-endpoint")
            if args.model_key_env is not None:
                p_run.error("--model-key-env needs --model-endpoint")
        if args.checkpoint_key_env and not args.state:
            p_run.error("--checkpoint-key-env needs --state")
        if args.checkpoint_out and not args.checkpoint_key_env:
            p_run.error("--checkpoint-out needs --checkpoint-key-env")
    if args.command == "verify-ledger" and bool(args.checkpoint) != bool(args.pubkey):
        p_vl.error("--checkpoint and --pubkey must be given together")
    try:
        return args.func(args)
    except Exception as exc:  # Python would exit 1, which means "halted" or "does not verify" here
        print("error: " + type(exc).__name__ + ": " + _safe(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
