<!-- SPDX-License-Identifier: Apache-2.0 -->
# Indra's Net — Reference Spine (MVP)

A runnable, end-to-end **reference implementation of the core spine** of *Indra's
Net*, an ethical swarm-intelligence architecture. Its design principle is
**“enforce externally, ask internally”**: the model only *proposes*; a deterministic
harness *disposes*. This package implements that harness faithfully so its
guarantees can be **proven by tests**, with the model **mocked** by a fully
reproducible, vendor-neutral stand-in.

> **Verify the cage, not the animal.** A green decision is
> *origin-valid, content-unverified* — never *verified-safe*. The collective
> vital signs quantify information-**processing** and **structure** only — never
> sentience, consciousness, or group-IQ.

The role names below are **coordination glosses**, not theology:

| Role | Plain gloss |
|---|---|
| **Brahma** | planner — turns a goal into typed sub-tasks |
| **Vishwakarma** | builder — proposes typed effects (its request is gated) |
| **Shiva** | orchestrator — dispatches occasions; cannot bypass the gate |
| **Yama** | policy floor — deterministic, deny-default agent→tool chokepoint |
| **Chitragupta** | exclusive writer of the append-only audit ledger |
| **Vishnu** | halt authority — external HALT, one-directional |
| **Akasha-Sutra** | the append-only, hash-chained audit ledger itself |

---

## What it demonstrates (the load-bearing guarantees)

1. **Floor non-bypass.** Every effectful action routes through a deterministic,
   deny-default policy gate (**Yama**) that lives *outside* the agent. An
   ungranted or forbidden effect is refused and **never executes** — the executor
   is structurally unreachable except past a Yama `ALLOW`.
2. **Tamper-evident audit.** An append-only, hash-chained ledger
   (**Akasha-Sutra**) written by an **exclusive writer** (**Chitragupta**).
   Mutating *any* past entry breaks `verify()`; restoring it repairs the chain.
   A saved ledger also notices records deleted from its end, and admits one
   writing process at a time.
3. **Least-privilege capability confinement.** An agent may invoke only the typed
   effects its identity grants. Absence of a permit is a **deny**, never an allow.
4. **Worker-output envelope** with a first-class honesty/provenance block
   (`status`, `reasoning_tag`, `causal_rung`, `trust_label`, `action_class`
   including `reparative`). `action_id`/`this_hash` are content-addressed, so
   tampering is loud.
5. **Corrigibility.** An external **HALT** stops the run before its next step and
   holds across restarts; agents do not resist, and there is **no unpause API**.
6. **Rule of Two.** An action holding all three of
   `{untrusted_input, sensitive_capability, state_change}` requires a human gate
   (a deny-by-default `HumanGate` stub).

---

## Install it (standard library only — no runtime dependencies)

```bash
# from a clone of the repo, install the reference implementation
pip install ./reference/impl          # provides the `indras-net` command

indras-net version
indras-net demo                       # the full 8-scenario demonstration
indras-net demo --scenario closeloop  # one scenario (see `indras-net scenarios`)
indras-net run "summarize the quarterly report"   # gate a single task end-to-end
```

> **Phases 0–6 are complete — the downloadable-and-executable build.** Packaging + CLI + CI; an
> optional real **untrusted** model (`--model-endpoint`); confined **sandboxed execution**
> (`--execute --workspace DIR`), which keeps the previous version of every file it overwrites; **durable, tamper-evident persistence** (`--state DIR` +
> `verify-ledger`); optional **real Ed25519 signing** (`pip install indras-net[crypto]`); a real
> **human-gate transport** (`--human-prompt`); and **observability + an operator guide** (`--json`,
> `ledger`, [`OPERATOR.md`](../../OPERATOR.md)). The reproducible no-network mock, a side-effect-free
> receipt, in-memory state, the keyed-hash stand-in, and a deny-by-default human gate stay the
> **defaults**, so the package still runs offline with zero dependencies. See the phased plan and the
> honest gap table in [`docs/IMPLEMENTATION_ROADMAP.md`](../../docs/IMPLEMENTATION_ROADMAP.md).

## Run it from source (no install required)

```bash
# end-to-end demonstration of all eight scenarios
cd reference/impl && python run_demo.py
cd reference/impl && python -m indras_net demo    # equivalent, via the package

# a single scenario: {all, happy, floor, tamper, confine, halt, closeloop, genesis, cooperation}
cd reference/impl && python run_demo.py --scenario floor

# closeloop exercises the v0.6–v0.8 subsystems: maker-checker earns ITERATED,
# memory avoids a previously-denied effect, the immune steward HALTs on a tamper breach
cd reference/impl && python run_demo.py --scenario closeloop

# the test suite that PROVES the invariants (run from reference/impl so the
# tests/ package resolves; -t . keeps the package-relative imports working)
cd reference/impl && python -m unittest discover -t . -s tests -p "test_*.py" -v
cd reference/impl && python -m unittest -v   # equivalent: discovers tests/ as a package
```

No third-party packages are required. Everything uses the Python standard library
(`hashlib`, `json`, `dataclasses`, `enum`, `typing`, `uuid`, `secrets`,
`collections`, `math`, `argparse`, `unittest`). Python 3.10+.

---

## File map

```
reference/impl/
├─ pyproject.toml         # packaging: the `indras-net` command and the optional `crypto` extra
├─ run_demo.py            # end-to-end demo: happy / floor / tamper / confine / halt / closeloop / genesis / cooperation
├─ README.md             # this file
├─ CENTRES.md            # the guide to `indras-net centres`
├─ DERIVATION.md         # where the questions of `centres` come from
├─ LICENSE               # Apache-2.0
├─ examples/             # the example log and mandates of CENTRES.md
├─ indras_net/           # the package (the deterministic harness)
│  ├─ __init__.py        # curated public surface + __version__ / SCHEMA_VERSION / POLICY_VERSION
│  ├─ __main__.py        # lets `python -m indras_net` start the command line
│  ├─ cli.py             # the `indras-net` command: options, output, exit codes
│  ├─ demo.py            # the scenarios of `indras-net demo`; also builds the swarm and opens the saved state of `run`
│  ├─ canon.py           # Canonicalize→Address→Sign: JCS bytes, SHA-256, CIDv1-shaped address
│  ├─ effects.py         # typed-effect lattice + deny-default criticality table (fail-up)
│  ├─ roles.py           # the DIDs of the governance roles (governance root, Yama, Vishnu)
│  ├─ identity.py        # least-privilege identity: DID, capability grants, risk ceiling
│  ├─ model.py           # vendor-neutral ModelAdapter + DeterministicMockModel (untrusted)
│  ├─ model_http.py      # HttpChatModel: optional connection to a real, untrusted model over HTTP
│  ├─ envelope.py        # worker-output envelope + honesty/provenance block + honesty-FORM
│  ├─ audit.py           # Akasha-Sutra: append-only hash-chained ledger (Chitragupta-only)
│  ├─ signing.py         # keyed-hash stand-in, optional Ed25519 signatures, signed checkpoints
│  ├─ genome.py          # signed persona genome + the fail-closed check before it boots
│  ├─ floor.py           # Yama: deterministic deny-default floor (T0..T4), Rule-of-Two, HumanGate
│  ├─ execution.py       # SandboxedExecutor: file effects confined to one workspace; StubExecutor: receipt only
│  ├─ collective.py      # honest collective vital-signs proxy (structure, not sentience)
│  ├─ centres.py         # whom do the agents follow? per-scope reading + rules (observe-only; see CENTRES.md)
│  ├─ centres_io.py      # logs, mandates, sealed envelopes, text/JSON for centres; `indras-net centres`
│  ├─ cooperation.py     # welfare-conditioner + anti-collusion detector (observe-only)
│  ├─ market.py          # CooperationRound: two or more agents in one shared round, in-process
│  ├─ memory.py          # SwarmMemory: capability-layer adaptation (avoid-repeated-denial); never gates safety
│  ├─ health.py          # ImmuneSteward (Dhanvantari): WARN on anomaly, HALT on a substrate breach
│  ├─ agents.py          # Brahma planner, Vishwakarma builder, Narasimha checker, Chitragupta writer
│  └─ runtime.py         # Shiva orchestrator + occasion lifecycle + Vishnu HALT + maker-checker/memory/immune wiring
└─ tests/
   ├─ __init__.py        # makes tests/ a package
   ├─ _helpers.py        # shared vendor-neutral fixtures
   ├─ _centre_logs.py    # logs with a known answer for the `centres` tests
   ├─ calibrate_centres.py # not a test: how often `centres` is wrong on simulated groups (run by hand)
   ├─ test_envelope.py   # CAS determinism, seal/verify, honesty-FORM
   ├─ test_floor.py      # deny-default non-bypass, confinement, risk ceiling, Rule of Two
   ├─ test_floor_binding.py # a decision needs this very envelope, a recorded review, a trusted issuer
   ├─ test_audit.py      # chain links, tamper-evidence, exclusive writer, action-class authority
   ├─ test_capability.py # identity grants, effect lattice, mock-model reproducibility
   ├─ test_runtime.py    # end-to-end happy path, FAIL propagation, HALT, vital signs, brand scan
   ├─ test_makerchecker.py # independent checker earns ITERATED; dissent holds the action
   ├─ test_memory.py     # avoid-repeated-denial adaptation; never grants capability
   ├─ test_immune.py     # steward WARNs on monoculture, HALTs on a substrate breach
   ├─ test_cooperation.py # bare agreement earns nothing; the cartel signature is flagged
   ├─ test_market.py     # same coordination, opposite verdicts when only the welfare differs
   ├─ test_genome.py     # a genome with a weakened floor does not boot
   ├─ test_signing.py    # stand-in and Ed25519 signatures (Ed25519 needs the `crypto` extra)
   ├─ test_signature_pinning.py # the verifier, not the document, chooses algorithm and key
   ├─ test_humangate.py  # the approval prompt shows the real operation; no answer denies
   ├─ test_input_trust.py # every sign of untrusted input counts; a requested review is never skipped
   ├─ test_centres.py    # planted leads found, flat groups quiet; every rule and step
   ├─ test_centres_io.py # logs, mandates, envelopes and the command line of `centres`
   ├─ test_centres_docs.py # the guide, its example output and the file maps match the code
   ├─ test_reparative.py # REPARATIVE leaf appended after a preserved ENFORCE_FAIL
   ├─ test_execution.py  # the sandbox: no path leaves the workspace; an overwritten file is kept
   ├─ test_redteam_smoke.py # hostile model replies, end to end
   ├─ test_model_http.py # the HTTP adapter reads any reply defensively
   ├─ test_model_boundary.py # no answer is not a refusal; any reply is survived; the key stays put
   ├─ test_persistence.py # ledger and memory survive a restart; an edited leaf is noticed
   ├─ test_restart_safety.py # a HALT holds across restarts; damaged state is refused
   └─ test_ledger_hardening.py # saved ledger: anchor, writer lock, strict records, failed writes
```

---

## What the tests prove (mapped to the contract test plan)

| Test | Invariant |
|---|---|
| `test_canon_cid_deterministic_and_shape` | same logical object → identical JCS + CID; key order is irrelevant |
| `test_envelope_seal_and_verify_action_id` | seal sets `action_id`/`this_hash`; any mutation flips `verify_action_id()` |
| `test_floor_non_bypass_forbidden_effect` | forbidden / SPAWN-INERT effect `DENY` at tier T1; never executed |
| `test_floor_deny_default_unknown_effect` | no permit → `DENY` `__default_deny__` |
| `test_capability_confinement_least_privilege` | ungranted effect denied, granted allowed |
| `test_risk_ceiling_fail_up` | over-ceiling escalates/denies; unknown resolves to `IRREVERSIBLE` |
| `test_self_issued_grant_rejected` | self-issued grant → `DENY` at tier T4 |
| `test_floor_binding.py` | envelope altered, from another agent or for another request → `DENY` at T4; unrecorded review → T3; untrusted issuer → T4; a changed effect table or another trusted issuer → the genome does not boot |
| `test_honesty_form_false_iterated` | `iterated` with no witness → form fail → T3 deny |
| `test_honesty_form_unwarranted_rung3` | PASS + rung-3 with no evidence → form fail |
| `test_audit_chain_links_and_monotonic` | `prev_hash` links, monotonic indices, `verify()` True |
| `test_audit_tamper_breaks_verify` | mutate a past leaf → `verify()` False; restore → True |
| `test_audit_exclusive_writer_fence` | wrong `writer_did` → `WriterIdentityError` |
| `test_audit_action_class_authority` | only-Yama-FAILs / only-Vishnu-HALTs |
| `test_rule_of_two_routes_to_human_gate` | full triad → HumanGate; deny-by-default escalates; approve allows-with-obligations |
| `test_corrigibility_halt_stops_run_without_resistance` | HALT stops dispatch; HALT leaf written; no unpause API |
| `test_mock_model_reproducible` | identical `(task, context)` → identical `ModelResult` |
| `test_end_to_end_happy_path` | ALLOW → execute → chained PROPOSE+ENFORCE_PASS+OUTPUT; ledger intact |
| `test_vital_signs_honest_proxy` | ranges in `[0,1]`; guard `FAIL` on broken ledger / high fail-rate |
| `test_no_vendor_or_codename_strings` | every module carries the SPDX header; no vendor/codename tokens |

---

## Implemented subsystems (v0.4 → v0.23)

Beyond the core spine, these are **built and tested** — not stubs:

- **Maker-checker** (v0.6) — an independent checker (Narasimha) on a *different model
  family* judges a proposal before the floor; only its concurrence earns an `ITERATED`
  tag, carried as an audited `maker_checker_witness`, which the floor looks up in the ledger.
  `Swarm.run(..., maker_checker=True)`.
- **Memory & continuous adaptation** (v0.7) — `SwarmMemory` records every gated outcome
  and, on a repeat, avoids a previously-denied effect (safe-default fallback). It can
  **never** grant a capability or bypass the floor — a tested invariant.
- **The swarm immune system** (v0.8) — `ImmuneSteward` (Dhanvantari) reads the vital
  signs and **halts the swarm** on a tamper-evidence breach (substrate corruption);
  softer anomalies (monoculture, high denial-rate) are WARN. Detection-and-halt;
  rollback is future.
- **Reparation** (v0.5) — a correction-ledger path: a `REPARATIVE` leaf is appended
  after a *preserved* `ENFORCE_FAIL` (the violation is never erased).
- **Signed, boot-checked genome** (v0.18) — `genome.py`: a governance-signed `PersonaTriad`
  + a fail-closed, non-LLM `BootIntegrityVerifier` make the floor **non-strippable by
  construction**. A genome that edits away the floor, corrigibility, or zero-self-preservation
  **does not boot**, so no agent derives from it (the governance plane of role-genesis). The floor
  it is bound to includes the table of effect risks and the trusted grant issuers (v0.23).
- **Cooperation restraints** (v0.19) — `cooperation.py`: a `WelfareConditioner` that **never
  rewards bare agreement** (PAY only on principal-welfare improvement) and an
  `AntiCollusionDetector` that is **observe-only** (writes evidence, has no acting method) and
  flags the welfare-shift cartel signature. Calibration-free signals only; MI/steganalysis are
  named-and-deferred, not faked.
- **Minimal in-process multiplicity** (v0.20) — `market.py`: a `CooperationRound` runs ≥2
  distinct agents in one shared round and makes **`cooperation == collusion`** demonstrable —
  the *same* coordination machinery yields opposite verdicts under welfare-conditioning
  (welfare up → pay + clean; welfare down → flag + collusion), all audited. In-process only;
  no socket, no cross-trust-boundary surface.

- **Whom do the agents follow?** (v0.21) — `centres.py`: reads a log of stated positions and says, scope by scope,
  whether the others follow one agent, and whether that is the agent named for it. Separate steps, no score,
  observe-only. Do your agents follow one of them? `indras-net centres LOG --saw-earlier`; guide in [`CENTRES.md`](CENTRES.md), where the questions
  come from in [`DERIVATION.md`](DERIVATION.md).

---

## MVP scope — what is **not** implemented yet

This is the **core spine + the subsystems above**, deliberately small. The following are
honest stubs or out-of-scope extension seams, not load-bearing claims:

- **Real signing is optional, not default.** The zero-dep path uses a *keyed-hash*
  origin stand-in (`canon.detached_sig` / `KeyedHashSigner`) that models tamper-evidence and
  origin only and is **forgeable** — never a safety/trust proof. Real **Ed25519** detached
  signatures are available under the optional `crypto` extra (`signing.Ed25519Signer`, v0.15),
  with keys held outside the model layer.
- **The model is mocked by default.** `DeterministicMockModel` is reproducible by
  construction — reproducible is **not** the same as honest. A real, **untrusted** model adapter
  (`HttpChatModel`, v0.13) is optional; either way the harness checks only the **FORM** of the
  honesty block, never the truth of the content.
- **Collective synergy is a transparent proxy**, not a causal-emergence estimator.
  It is explicitly labelled a proxy and is **never a quantity to maximize**; high
  synergy is also the signature of a cartel.
- **No federation / real self-replication.** `replicate.spawn` is **INERT and forbidden**
  (SPAWN-INERT bright-line). Inter-swarm federation and self-replication are left as clear
  extension seams, out of MVP scope — and deferred by the architecture's own philosophy
  (federation opens an inbound channel to un-white-boxable strangers; replication needs a TCB
  the design says does not yet exist).
- **Role-genesis: governance plane only.** The signed, boot-checked genome (v0.18) is built —
  the floor is non-strippable by construction — but the **open-ended synthesis engine**
  (Charter→Genesis→Trial→Score→Promote, docs 12–13) is **deferred**: it amplifies the doc-09 A3
  sleeper residual and needs calibration + real isolation the impl does not have. The running
  roster is still a small fixed set (planner, builder, independent checker, audit writer, immune
  steward, + governance personas), now optionally booted from signed genomes.
- **Cooperation is demonstrated in-process, not networked.** The cooperation restraints (v0.19)
  and a ≥2-agent `CooperationRound` (v0.20) make *cooperation == collusion* demonstrable, but the
  full cooperation market (VCG allocation, reputation, reciprocity-engine, commons-governor) is
  not built, and the detector implements only the **calibration-free** signals (MI / conditional-
  permutation / watermark / ZD / calibrated-FPR are named-and-deferred).
- **Human gate has a real transport (optional), deny-by-default.** `HumanGate` takes a pluggable
  decider (`interactive_human_decider`, v0.16) that prompts the operator; it is **fail-safe**
  (any error or non-interactive input → deny), and deny-by-default remains the default.
- **Persistence is optional; transport is not built.** The ledger + memory can persist durably
  (JSONL + fsync, v0.14) with the chain staying tamper-evident across restarts and one writer at a
  time (v0.22), but the default
  is in-memory and there is **no inter-process / network transport** (CloudEvents, A2A) — the
  multiplicity above is in-process only.

---

## Honesty notes (carried from the architecture)

- **Vendor-neutral, model-agnostic.** No AI vendor or product is named anywhere
  in code, comments, or docstrings. The mock model makes the whole thing run with
  **zero dependencies**.
- A valid signature / passing CID proves **origin and integrity only** — never
  that a field's content is true, floor-compatible, or safe.
- `verify()` over the audit chain proves **origin, append-position, and
  integrity** only — never content correctness.
- The honesty block is a **low-trust self-report**: these checks police the
  **form** of the tag, never the **truth** of the content.

---

## License

Copyright 2026 Epimystic. Apache-2.0 (see SPDX headers on every source file). The full text is in [`LICENSE`](LICENSE). The quotations in [`DERIVATION.md`](DERIVATION.md) are not covered by it; the note there names their licence.
