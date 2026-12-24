<!-- SPDX-License-Identifier: Apache-2.0 -->
# Operator Guide — running Indra's Net safely

> *The model only proposes; a deterministic harness disposes, and writes down everything. This guide tells you what is trusted, what is not, and how to run it without surprising your machine.*

This is the runbook for the runnable reference implementation in [`reference/impl/`](reference/impl/). It is honest about its limits: it is a **reference implementation**, not a hardened production deployment. The *cage* (the deterministic floor, the tamper-evident audit, the sandbox) is real and tested; the *animal* (a real model) is yours to bring, and is **untrusted by design**.

---

## Install

```bash
pip install ./reference/impl                 # zero runtime dependencies
pip install "./reference/impl[crypto]"       # + real Ed25519 signing (optional)
indras-net version
```

The package runs **offline with zero dependencies** out of the box: a reproducible mock model, a side-effect-free executor, in-memory state, a keyed-hash signature stand-in, and a deny-by-default human gate. Everything "real" is **explicit opt-in**.

---

## The trust model (read this first)

**Trusted (small, deterministic, no model in it):**

- the **policy floor** (deny-default, non-overridable FAIL) — deterministic code over typed inputs;
- **content-addressing** — a stale/tampered read fails its hash;
- the **append-only audit ledger** written by one exclusive writer;
- a **real signature** (with the `[crypto]` extra) — proves origin/integrity only.

**NOT trusted (everything probabilistic, and the conveniences):**

- **the model** and **everything it proposes** — by design. A proposal is gated, never obeyed.
- a green decision means **`origin-valid, content-unverified`**, *never* `verified-safe`.
- the **keyed-hash signature stand-in** (the zero-dep default) is **forgeable** — it is origin-shaped, not a real signature. Use the `[crypto]` extra for real Ed25519.
- the **collective vital signs** quantify information processing/structure only — **never** sentience or "group-IQ".

> **Verify the cage, not the animal.**

---

## Running it

```bash
indras-net demo                          # the 8-scenario demonstration of the guarantees
indras-net run "summarize the report"    # gate one task (mock model, no I/O, in-memory) -- safe default
indras-net run "..." --json              # the same, as structured JSON (every decision)
```

**Opting into the real, with their safety posture:**

| Flag | Turns on | Default (safe) | Watch out for |
|---|---|---|---|
| `--model-endpoint URL --model NAME` | a real **untrusted** model over a chat-completions HTTP API | the reproducible mock | the model is *untrusted* — a hostile/malformed reply is parsed safely and gated, never obeyed. If it gives no answer, the run exits 2. `http(s)` only. Pass the key via `--model-key-env VAR`, **never on the command line**. `--model` or `--model-key-env` without `--model-endpoint` is a usage error. See [Connecting a model](#connecting-a-model). |
| `--execute --workspace DIR` | real, **sandboxed** effect execution | a side-effect-free receipt | effects are path-confined to `DIR` (no escape, no network, no subprocess). Point it at a **dedicated dir**, not a system path. Without `--workspace`, `DIR` is `.indras-net-workspace` in the current folder; it is created if absent. A file that is overwritten is [kept](#files-that-a-run-overwrites). |
| `--state DIR` | durable, tamper-evident ledger + memory | in-memory (nothing persists) | the ledger stays hash-chained across restarts; verify it with `verify-ledger`. One run at a time can use a directory. A HALT holds across restarts too, and damaged state is refused. See [Stopping and restarting](#stopping-and-restarting). |
| `--checkpoint-key-env VAR` | a signed checkpoint of the `--state` ledger after the run | no checkpoint | needs the `[crypto]` extra and a key pair. See [Signed checkpoints](#signed-checkpoints). |
| `--human-prompt` | a real human gate for Rule-of-Two actions | deny-by-default, no prompt | on a non-TTY (pipe/CI) it **denies** — there is no human to ask. See [Approving an action](#approving-an-action). |

A maximally-real run:

```bash
export MY_KEY=...   # if your endpoint needs one
indras-net run "draft and save release notes to notes.md" \
  --model-endpoint http://localhost:11434/v1 --model your-local-model --model-key-env MY_KEY \
  --execute --workspace ./ws --state ./state --human-prompt --untrusted
```

### Connecting a model

- **No answer is not a refusal.** If the endpoint cannot be reached, answers with an HTTP error or a redirect, or sends more than 1 MiB, something that is not JSON, or JSON without a message at `choices[0].message.content`, the run ends. It records a `model-unavailable` leaf, makes no floor decision, prints `run stopped: no answer from the model: ...` to stderr and exits 2. If only the independent checker gets no answer, it votes against the proposal, and the memory does not count that as a refusal of the effect.
- **A reply without a usable proposal is a refusal,** and `run` prints the first 200 characters of the reply under the occasion. For a proposal that cannot be recorded, for example one with half of a surrogate pair, with NaN, or nested deeper than 256 levels, it prints the cause instead.
- **The address holds no user name and no password.** Such an address is refused before the run starts, and so is one with an invalid port or a character that must be percent-encoded. The message does not repeat the address. Pass a key with `--model-key-env`.
- **The key goes to the configured address only.** Redirects are not followed, so configure the final address. Over plain `http` a key is sent only to `localhost` or a loopback address, and then never through a proxy; `--allow-cleartext-key` permits other hosts. If the variable named by `--model-key-env` is not set or empty, the run exits 2 before it starts.
- **Text from the model or a file cannot disguise the output.** `run` and `ledger` print every character of such text outside printable ASCII, line breaks included, as `<U+XXXX>`. The JSON output holds the task and the output of an effect as they are; the reply in `reason` and the error in `exit_reason` are written that way there too.

### Files that a run overwrites

- A write replaces a file whole or leaves it alone. Before it replaces one, it copies the old bytes to `.indras-net/previous/<sha256>` in the workspace and names that hash in its receipt. To undo the write, copy that file back.
- The new file has the permissions of the old one. On Linux and macOS it also keeps the owner and the group if the system allows it; otherwise it belongs to the user of the run.
- No proposal can read or write `.indras-net`. Nothing cleans it up: delete old versions yourself when you no longer need them.
- A write without the argument `content` (or `text`) is refused, and so is a write to a file that you made read-only. Windows also refuses it while another program has the file open; close it and run again.
- An effect that the sandbox refuses after the floor allowed it shows `executed=False` and is recorded as `effect-refused:<effect>`, not as `effect-output:<effect>`.

---

## Approving an action

An action needs your approval when three things hold together: the input is untrusted, the effect is sensitive, and the effect changes something. With `--human-prompt`, the prompt shows the operation itself, not a summary:

- the effect, the agent and its role, the criticality, the risk class and the trust label of the input;
- the `action_id` of the proposal and the content address (CID) of the arguments;
- the complete arguments as JSON. Control characters, line breaks inside a value and all non-ASCII text appear escaped (`\u001b`, `\n`, `\u202e`), so the content cannot disguise the prompt.

Read the arguments before you answer: they were written by the untrusted model. Only `y` or `yes` approves; any other answer denies. If the arguments take more than 20,000 characters, the action is denied without a prompt, because a shortened view would hide part of it. The prompt waits until you answer.

**Marking input as untrusted.** `--untrusted` does this on the command line. A program that calls `Swarm.run(task, context)` can set any of these context entries; the most restrictive one wins, so an entry can tighten the result but never relax it:

| Context entry | Input counts as |
|---|---|
| `untrusted_input` or `observed_content`, any truthy value | `quarantined:observed` |
| `input_trust_label`, a `TrustLabel` or its string value | that label |
| `input_trust_label`, any other value | `untrusted:unattributed` |
| none of these | `trusted:audited` |

Only `trusted:audited` input lets a sensitive, state-changing effect run without your approval.

---

## Stopping and restarting

```bash
indras-net halt --state ./state --reason "wrong target"   # stop every run that uses ./state, for good
```

The command creates the file `./state/HALT`. A running `run --state ./state` looks for it before the first model call, after every model call, after you have answered an approval prompt, and immediately before it records the decision and executes the effect. When it finds the file, it records a HALT in the ledger, executes nothing more and exits 1. A step that is already under way is not interrupted: an effect that has started finishes, and the reply to a model call in progress is discarded.

**A HALT is permanent.** It is read back from the ledger, so a restart does not clear it, and neither does deleting the `HALT` file once a run has recorded it. There is no command to resume. To continue, start with a new state directory and keep the old one as evidence. The health monitor records the same kind of HALT when the ledger stops verifying during a run.

**One run at a time.** A run holds an operating-system lock on `./state/ledger.jsonl.lock` from start to end. A second `run` on the same directory exits 2 with `LedgerLockedError` and names the process that holds it. The lock ends with its process, even after a crash, so there is nothing to clean up; the file itself stays. `halt`, `ledger` and `verify-ledger` work while a run is active. The lock may have no effect on a network file system.

**Damaged state is refused.** `run` exits 2 without asking a model, creating the workspace or changing the ledger or memory if `ledger.jsonl` does not verify, if records were deleted from it (see [Deleted records](#deleted-records)), or if `memory.json` cannot be read. Keep a damaged ledger as evidence and start with a new state directory. `memory.json` holds only which effects were refused or allowed before; if it alone is damaged, move it away and run again.

**Exit codes of `run`:**

| Exit | Meaning |
|---|---|
| 0 | The run finished, was not halted, and the ledger verifies. A refusal by the floor is a normal outcome. |
| 1 | Halted, now or earlier, or the ledger does not verify afterwards. |
| 2 | The model gave no answer, the run refused to start (damaged state, or another run is using it), usage error, or an unexpected error. |

**Empty values.** An empty path, address, model name, variable name or public key, for example from a shell variable that is not set, is a usage error with exit 2 in every command below and in `run`. To use the current folder, write `.`.

**The other commands:** `ledger` and `verify-ledger` exit 0 if the ledger verifies, 1 if it does not or cannot be read, and 2 if there is no ledger. `verify-ledger` also exits 1 if records were deleted or the `.head` file is missing, and if a given checkpoint fails; it exits 2 if the checkpoint cannot be checked at all. `ledger` only shows the chain and does not look for deleted records. `halt` exits 0 if the stop file was created or already existed, and 2 if the directory does not exist. Any command exits 2 on an unexpected error.

---

## Inspecting what happened (observability)

Every decision is in the audit trail. You can reconstruct a run end-to-end:

```bash
indras-net run "..." --state ./state --json   # the run's decisions as JSON
indras-net ledger --state ./state             # dump every audit leaf (plan -> floor -> output ...)
indras-net verify-ledger --state ./state      # integrity check; exits 1 on tamper/corruption
```

With `--json`, all three print exactly one JSON value to stdout. `run` always prints its object, and `exit_reason` says why it ended; `ledger` prints `{"leaves": [...], "leaf_count": N, "verify": true}`; `verify-ledger` prints `{"leaf_count": N, "verify": true, "anchor": "ok", "signed_through": null, "problem": null}`. `verify` covers only the chain, so rely on the exit code or on `problem`, which holds every reason for exit 1. If a ledger cannot be parsed, `verify` is `false` and `leaves`, `leaf_count` and `anchor` are `null`. Messages go to stderr.

A tampered ledger file fails `verify()` loudly, and `verify-ledger` names the first bad leaf. A corrupted line is reported, never silently accepted, and so is a record with a missing, extra or repeated field.

### Deleted records

A chain whose newest records were deleted is still a valid, shorter chain. Therefore each append also updates the anchor `ledger.jsonl.head`, which holds the number of leaves and the hash of the last one. `verify-ledger` prints its state:

| `anchor` | Meaning | `verify-ledger` | `run` |
|---|---|---|---|
| `ok` | it names the last leaf | exit 0 | continues |
| `lags-by-one` | it names the leaf before: a run is active, or was interrupted between the two writes | exit 0, with a note | repairs it and continues |
| `missing` | there is no `.head` file | exit 1; exit 0 with `--allow-unanchored` | warns, creates it and continues |
| `mismatch` | anything else, for example deleted records | exit 1 | exit 2 |

Copy or back up `ledger.jsonl` and `ledger.jsonl.head` together, and not during a run. The anchor catches accidents and careless edits. Someone who can edit both files can make them match; only a signed checkpoint reveals that.

**Upgrading a ledger from 0.21.0 or earlier.** It has no anchor yet. Check it once with `verify-ledger --state ./state --allow-unanchored`; the next `run` prints a warning and creates the anchor. Do not use an older version on the directory afterwards: it would append without updating the anchor, and the ledger would then be refused.

### Signed checkpoints

A checkpoint is a signature over the last leaf at that moment. It reveals any later change to the leaves it covers, even a complete rewrite, as long as the private key and the checkpoint are out of the writer's reach. It needs the `[crypto]` extra.

```bash
# once: create a key pair; the private key goes to checkpoint.key, the public key to the screen
(umask 077; python -c "from indras_net import Ed25519Signer as S; k = S(); open('checkpoint.key', 'x').write(k.private_bytes().hex()); print(k.public_key)")

# sign after a run; writes ./state/checkpoint.json, or the file given with --checkpoint-out
CHECKPOINT_KEY="$(cat checkpoint.key)" indras-net run "..." --state ./state --checkpoint-key-env CHECKPOINT_KEY

# check, with the public key you noted when you created the pair
indras-net verify-ledger --state ./state --checkpoint /safe/place/checkpoint.json --pubkey 64_HEX_DIGITS
```

- **Copy each checkpoint to another machine** right after the run. One that stays next to the ledger can be deleted or replaced by an older one.
- Note the public key separately. Never take it from the checkpoint file: a forger writes that field too.
- The check prints `signed through leaf N; M newer leaves are not signed`. A checkpoint says nothing about newer leaves, so sign after every run that matters.
- It exits 1 if the ledger is shorter than the checkpoint or the signature fails, and 2 if the extra is missing or the checkpoint is not Ed25519.
- A ledger that does not verify is not signed.

---

## What NOT to do

- **Do not trust a model's output because the run was green.** Green = origin-valid, content-unverified. The floor bounds *what can happen*, not whether the model was *right*.
- **Do not point `--execute` at a system directory.** Use a dedicated `--workspace`. The sandbox confines writes to that root, but the root is yours to choose wisely.
- **Do not rely on the default signature for integrity against a determined writer.** The keyed-hash stand-in is forgeable; install `[crypto]` and use a [signed checkpoint](#signed-checkpoints) for real protection.
- **Do not put secrets on the command line.** Use `--model-key-env`.
- **Do not treat any "synergy"/health number as a claim about consciousness.** It is structure only.

---

## Honest residuals (the threat model is documented, not hidden)

- **Sandbox:** path-confinement under a single-tenant, *model-only* threat model. A concurrent local attacker racing the filesystem (a TOCTOU symlink swap) is out of scope — a stronger OS/namespace/WASM sandbox closes it (`execution.py`).
- **Model connection:** the 30-second timeout applies to each network operation, so a server that sends one byte at a time can hold a call longer.
- **Ledger:** a single-leaf on-disk edit and deleted records are detected; a writer who rewrites the **whole** chain and its anchor can forge a consistent one **unless** a real signed checkpoint is kept elsewhere (the `[crypto]` extra), and then only the leaves it covers are protected. Witness-cosigning + an external anchor (doc 04) is future work.
- **Human gate:** synchronous prompt; no wall-clock timeout on a live TTY, and no async approvals queue yet. The non-interactive deny covers "no human available".
- **The whole loop is not validated end-to-end** against an adaptive multi-agent red team — see the consolidated [threat model](docs/09-threat-model.md) and the [implementation roadmap](docs/IMPLEMENTATION_ROADMAP.md).

---

*Companion to [`README.md`](README.md) and [`reference/impl/README.md`](reference/impl/README.md). Evidentiary status of every empirical claim: [`docs/REFERENCES.md`](docs/REFERENCES.md). Apache-2.0.*
