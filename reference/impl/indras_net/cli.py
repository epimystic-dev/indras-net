# SPDX-License-Identifier: Apache-2.0
"""Indra's Net reference CLI (Phase 0): a thin, honest entrypoint over the deterministic harness.

Phase 0 wires packaging + a command surface around the reference spine. The model is
still the reproducible, no-network ``DeterministicMockModel``; a real (local or remote)
model adapter arrives in Phase 1 (see ``docs/IMPLEMENTATION_ROADMAP.md``). Whatever the
model proposes, every effect is gated by the deterministic floor and recorded in the
tamper-evident ledger — that is the load-bearing part this CLI exposes.
"""
from __future__ import annotations

import argparse
import functools
import typing

from . import __version__
from .centres_io import run_command, usage_error

_TAGLINE = "[a green decision is 'origin-valid, content-unverified' -- never 'verified-safe']"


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
    """
    import os

    from .demo import _make_swarm  # reuse the reference swarm factory

    model = None
    model_label = "DeterministicMockModel (mock; no network)"
    if args.model_endpoint:
        from .model_http import HttpChatModel

        key = os.environ.get(args.model_key_env) if args.model_key_env else None
        model = HttpChatModel(
            base_url=args.model_endpoint,
            model=(args.model or "default"),
            api_key=key,
            model_family="family-remote",
        )
        model_label = "HttpChatModel (UNTRUSTED remote; gated by the floor)"

    executor = None
    exec_label = "stub (no I/O -- a gated effect produces a receipt only)"
    if args.execute:
        from .execution import SandboxedExecutor

        executor = SandboxedExecutor(args.workspace)
        exec_label = "SandboxedExecutor (confined to " + executor.root + ")"

    pre_ledger = pre_memory = memory_path = None
    state_label = "ephemeral (in-memory; nothing persists)"
    if args.state:
        from .demo import _load_or_new_state

        pre_ledger, pre_memory, memory_path = _load_or_new_state(args.state)
        state_label = "persistent (%s); ledger had %d leaves before this run" % (args.state, len(pre_ledger))

    human_decider = None
    human_label = "deny-by-default (no live human in the loop)"
    if args.human_prompt:
        from .floor import interactive_human_decider

        human_decider = interactive_human_decider()
        human_label = "interactive prompt (a Rule-of-Two action asks you; non-interactive -> deny)"

    swarm, ledger = _make_swarm(
        scripted={},
        with_steward=True,
        model=model,
        executor=executor,
        ledger=pre_ledger,
        memory=pre_memory,
        human_decider=human_decider,
    )
    context = {"untrusted_input": True} if args.untrusted else {"input_trust_label": "trusted:audited"}
    result = swarm.run(args.task, context)
    if memory_path is not None and swarm.memory is not None:
        swarm.memory.save(memory_path)

    if getattr(args, "json", False):
        import json as _json

        print(
            _json.dumps(
                {
                    "task": args.task,
                    "model": model_label,
                    "exec": exec_label,
                    "state": state_label,
                    "human": human_label,
                    "halted": result.halted,
                    "ledger_leaves": len(ledger),
                    "ledger_verify": ledger.verify(),
                    "health": (result.health.status.name if result.health is not None else None),
                    "occasions": [
                        {
                            "role": o.agent_role,
                            "effect": o.effect_id,
                            "decision": (o.decision.decision.name if o.decision else None),
                            "executed": o.executed,
                            "output": o.output,
                        }
                        for o in result.occasion_results
                    ],
                },
                indent=2,
            )
        )
        return 0

    print("task: " + args.task)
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
            % (i, occ.agent_role, occ.effect_id, decision, tier, occ.executed)
        )
        if occ.output is not None:
            print("             output: " + str(occ.output))
    print("-" * 70)
    print("audit leaves: %d   verify(): %s   halted: %s" % (len(ledger), ledger.verify(), result.halted))
    if result.health is not None:
        print("health: %s  %s" % (result.health.status.name, list(result.health.reasons)))
    print("\n" + _TAGLINE)
    return 0


def _cmd_verify_ledger(args: argparse.Namespace) -> int:
    """Load a persisted ledger and report its integrity (tamper-evident across restarts)."""
    import os

    from .audit import AkashaSutra
    from .demo import CHITRAGUPTA_DID

    path = args.ledger or (os.path.join(args.state, "ledger.jsonl") if args.state else None)
    if not path or not os.path.isfile(path):
        print("no ledger found (use --state DIR or --ledger PATH)")
        return 1
    try:
        ledger = AkashaSutra.load(path, CHITRAGUPTA_DID)
    except Exception as exc:  # a corrupt on-disk record is loud, never silent
        print("ledger CORRUPT: " + type(exc).__name__ + ": " + str(exc))
        return 1
    ok = ledger.verify()
    print("ledger: %d leaves   verify(): %s" % (len(ledger), ok))
    return 0 if ok else 1


def _cmd_ledger(args: argparse.Namespace) -> int:
    """Dump a persisted ledger's leaves (observability -- reconstruct every decision) + integrity."""
    import os

    from .audit import AkashaSutra
    from .demo import CHITRAGUPTA_DID

    path = args.ledger or (os.path.join(args.state, "ledger.jsonl") if args.state else None)
    if not path or not os.path.isfile(path):
        print("no ledger found (use --state DIR or --ledger PATH)")
        return 1
    try:
        ledger = AkashaSutra.load(path, CHITRAGUPTA_DID)
    except Exception as exc:  # a corrupt on-disk record is loud
        print("ledger CORRUPT: " + type(exc).__name__ + ": " + str(exc))
        return 1
    if getattr(args, "json", False):
        import json as _json

        print(_json.dumps([AkashaSutra._to_record(leaf) for leaf in ledger.leaves()], indent=2))
    else:
        for leaf in ledger.leaves():
            print(
                "  [%d] %-13s %-26s signer=%s"
                % (leaf.leaf_index, leaf.action_class.value, leaf.event_type, leaf.signer_role)
            )
    ok = ledger.verify()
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
    p_run.add_argument("--model", metavar="NAME", help="model name to request at --model-endpoint")
    p_run.add_argument(
        "--model-key-env",
        metavar="VAR",
        help="name of an environment variable holding the API key (never pass the key on the command line)",
    )
    p_run.add_argument(
        "--execute",
        action="store_true",
        help="actually run gated effects, CONFINED to --workspace (default: a side-effect-free receipt)",
    )
    p_run.add_argument(
        "--workspace",
        metavar="DIR",
        default="./.indras-net-workspace",
        help="sandbox root for --execute (created if absent; effects cannot escape it)",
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
    p_run.add_argument("--json", action="store_true", help="emit the run's decisions + audit as structured JSON")
    p_run.set_defaults(func=_cmd_run)

    p_vl = sub.add_parser("verify-ledger", help="verify the integrity of a persisted ledger")
    p_vl.add_argument("--state", metavar="DIR", help="a state directory containing ledger.jsonl")
    p_vl.add_argument("--ledger", metavar="PATH", help="a ledger .jsonl file directly")
    p_vl.set_defaults(func=_cmd_verify_ledger)

    p_lg = sub.add_parser("ledger", help="dump a persisted ledger's leaves (observability) and verify it")
    p_lg.add_argument("--state", metavar="DIR", help="a state directory containing ledger.jsonl")
    p_lg.add_argument("--ledger", metavar="PATH", help="a ledger .jsonl file directly")
    p_lg.add_argument("--json", action="store_true", help="emit the leaves as JSON")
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
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
