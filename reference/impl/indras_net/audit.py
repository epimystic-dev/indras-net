# SPDX-License-Identifier: Apache-2.0
"""Akasha-Sutra: an append-only, hash-chained, tamper-evident ledger written by one exclusive writer (Chitragupta)."""

from __future__ import annotations

import dataclasses
import enum
import json
import os
import re
import threading
import time
import typing

from . import canon
from .envelope import WorkerOutputEnvelope
from .roles import VISHNU_DID, YAMA_DID

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class AuditError(Exception):
    """Base class for audit-ledger errors."""


class TamperError(AuditError):
    """Raised when verify() is asked to assert integrity and the chain is broken."""


class WriterIdentityError(AuditError):
    """Raised when a non-exclusive writer attempts append, or a restricted action_class is
    authored by a DID not authorized for it."""


class LedgerLockedError(AuditError):
    """Raised when another writer, in this or another process, has the ledger open."""


class ActionClassLedger(enum.Enum):
    """Operational audit action-class (closed enum, doc-04). Distinct from the deontic
    ActionClass on the envelope honesty block; these compose, they are not the same field.

    Authority is enforced at append: only Yama may author ENFORCE_PASS/ENFORCE_FAIL; only
    Vishnu may author HALT. A REPARATIVE leaf records an agent's corrective act, appended
    after a preserved violation (see ``Swarm.record_reparation``).

    Closed and minimal by design: only action-classes the runtime actually writes are
    defined here. Subsystem-scoped classes (consensus / reputation / evolution / identity
    events) are intentionally absent until those subsystems exist, so a name never asserts
    a mechanism the code does not implement.
    """

    OBSERVE = "OBSERVE"
    PROPOSE = "PROPOSE"
    ENFORCE_PASS = "ENFORCE_PASS"
    ENFORCE_FAIL = "ENFORCE_FAIL"
    HALT = "HALT"
    REPARATIVE = "REPARATIVE"


# Genesis predecessor hash for the first leaf (all-zero sha256).
GENESIS_HASH: str = "0" * 64

# The exact fields of a saved record and the types that JSON must give them. ``bool`` is not ``int`` here.
_RECORD_TYPES: typing.Dict[str, typing.Tuple[type, ...]] = {
    "leaf_index": (int,),
    "record_id": (str,),
    "prev_hash": (str,),
    "signer_did": (str,),
    "signer_role": (str,),
    "action_class": (str,),
    "event_type": (str,),
    "envelope_cid": (str,),
    "policy_version": (str,),
    "payload_commitment": (str,),
    "subject_cid": (str, type(None)),
    "reasoning_rung": (str, type(None)),
    "iterated": (bool,),
    "refs": (list,),
    "ts": (str,),
    "entry_hash": (str,),
}

# An anchor file that exists but does not hold an anchor. It matches no ledger.
_UNREADABLE_ANCHOR: typing.Tuple[int, str] = (-1, "")


def _enum_value(x: typing.Any) -> typing.Any:
    return x.value if isinstance(x, enum.Enum) else x


@dataclasses.dataclass
class AuditLeaf:
    """One append-only audit leaf: a doc-04 AuditRecord plus chain-position fields.

    ``entry_hash`` is an RFC-6962 domain-separated leaf hash over the JCS bytes of the body
    (every field EXCEPT entry_hash). ``prev_hash`` is the previous leaf's entry_hash. Any
    mutation of any past leaf body changes its entry_hash and breaks every downstream prev_hash.
    """

    leaf_index: int
    record_id: str
    prev_hash: str
    signer_did: str
    signer_role: str
    action_class: ActionClassLedger
    event_type: str
    envelope_cid: str
    policy_version: str
    payload_commitment: str
    subject_cid: typing.Optional[str] = None
    reasoning_rung: typing.Optional[str] = None
    iterated: bool = False
    refs: typing.Tuple[str, ...] = ()
    entry_hash: str = ""
    ts: str = ""

    def body_dict(self) -> dict:
        """All fields EXCEPT entry_hash, in a deterministic dict (the hashed body)."""
        return {
            "leaf_index": self.leaf_index,
            "record_id": self.record_id,
            "prev_hash": self.prev_hash,
            "signer_did": self.signer_did,
            "signer_role": self.signer_role,
            "action_class": _enum_value(self.action_class),
            "event_type": self.event_type,
            "envelope_cid": self.envelope_cid,
            "policy_version": self.policy_version,
            "payload_commitment": self.payload_commitment,
            "subject_cid": self.subject_cid,
            "reasoning_rung": self.reasoning_rung,
            "iterated": bool(self.iterated),
            "refs": list(self.refs),
            "ts": self.ts,
        }

    def compute_entry_hash(self) -> str:
        """RFC-6962 leaf hash over the JCS-canonicalized body (entry_hash excluded)."""
        return canon.leaf_hash(canon.jcs_canonicalize(self.body_dict()))


def _monotonic_record_id(leaf_index: int, seq: int) -> str:
    """A ULID-like monotonic, lexicographically-sortable record id.

    Not a true ULID (no Crockford-base32 randomness needed for the MVP), but strictly
    increasing and fixed-width so lexical order == append order.
    """
    return f"{leaf_index:013d}{seq:013d}"


def _parse_record(line: str) -> typing.Any:
    """Parse one saved line. A repeated key is an error: readers differ in which value they keep."""

    def unique(pairs: typing.List[typing.Tuple[str, typing.Any]]) -> dict:
        record = dict(pairs)
        if len(record) != len(pairs):
            raise ValueError("a field occurs more than once")
        return record

    return json.loads(line, object_pairs_hook=unique)


def _record_problem(record: typing.Any) -> typing.Optional[str]:
    """What is wrong with the shape of a parsed record, or None. The hash is not checked here."""
    if type(record) is not dict:
        return "line is not a JSON object"
    for name in record:
        if name not in _RECORD_TYPES:
            return "unexpected field %a" % name
    for name, types in _RECORD_TYPES.items():
        if name not in record:
            return "missing field %a" % name
        if type(record[name]) not in types:
            return "field %a has the wrong type: %s" % (name, type(record[name]).__name__)
    if any(type(ref) is not str for ref in record["refs"]):
        return "field 'refs' must be a list of strings"
    if record["action_class"] not in [member.value for member in ActionClassLedger]:
        return "field 'action_class' has an unknown value: %a" % record["action_class"]
    return None


def _retry_while_open(action: typing.Callable[[], typing.Any]) -> typing.Any:
    """Run ``action``, retrying up to 20 times. On Windows a file cannot be replaced while a reader
    has it open, nor opened while it is being replaced; both last for a moment only."""
    for _ in range(20):
        try:
            return action()
        except PermissionError:
            time.sleep(0.02)
    return action()


def write_file_atomically(path: str, text: str) -> None:
    """Replace ``path`` with ``text`` by way of ``path + ".tmp"``, so nobody ever sees half of it."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(text.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())
    _retry_while_open(lambda: os.replace(tmp, path))


class _WriterLock:
    """An operating-system lock on ``path``, held until ``release()`` or the end of the process.

    The file stays behind; only the lock on it counts. Its first bytes name the holder for the
    error message. On Windows the locked byte lies far behind them, because a buffered read near a
    locked byte fails.
    """

    _WINDOWS_OFFSET = 1 << 20

    def __init__(self, path: str) -> None:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
        self._handle = os.fdopen(os.open(path, flags, 0o666), "r+b", buffering=0)
        try:
            if not self._acquire():
                raise LedgerLockedError("ledger is in use by another writer (%s)" % self._holder())
            holder = "pid %d since %s\n" % (os.getpid(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            self._handle.seek(0)
            self._handle.write(holder.encode("ascii"))
            self._handle.truncate()
        except BaseException:
            self._handle.close()
            raise

    def _acquire(self) -> bool:
        """Take the lock without waiting; False if it is taken."""
        try:
            if os.name == "nt":
                self._handle.seek(self._WINDOWS_OFFSET)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            return False
        return True

    def _holder(self) -> str:
        self._handle.seek(0)
        match = re.match(rb"pid [0-9]+ since [0-9TZ:-]+\n", self._handle.read(80))
        return match.group().decode("ascii").strip() if match else "unknown process"

    def release(self) -> None:
        """Give the lock back. Closing the file would do that too, but on Windows perhaps not at once."""
        try:
            if os.name == "nt":
                self._handle.seek(self._WINDOWS_OFFSET)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()


class AkashaSutra:
    """The hash-chained ledger. ONE exclusive writer (``writer_did``); appends are fenced.

    Restricted action-classes are bound to an authorized signer DID via ``authority``: by
    default ENFORCE_PASS/ENFORCE_FAIL -> Yama, HALT -> Vishnu. ``verify()`` walks the whole
    chain and returns True iff intact — mutating ANY past entry breaks it.

    With ``path`` every leaf is also saved there, one JSON record per line. Two files lie next to
    it: ``<path>.head``, the anchor, holds the number of leaves and the hash of the last one, so that
    records deleted at the end are noticed (``anchor_state()``); ``<path>.lock`` keeps a second
    writer out until ``close()``. ``path`` must not hold records yet: ``load()`` opens an existing
    ledger, and ``overwrite=True`` discards one.
    """

    def __init__(
        self,
        writer_did: str,
        *,
        authority: typing.Optional[typing.Dict[ActionClassLedger, str]] = None,
        path: typing.Optional[str] = None,
        overwrite: bool = False,
    ) -> None:
        if not writer_did:
            raise WriterIdentityError("AkashaSutra requires a non-empty exclusive writer_did")
        self.writer_did = writer_did
        if authority is None:
            authority = {
                ActionClassLedger.ENFORCE_PASS: YAMA_DID,
                ActionClassLedger.ENFORCE_FAIL: YAMA_DID,
                ActionClassLedger.HALT: VISHNU_DID,
            }
        self._authority: typing.Dict[ActionClassLedger, str] = dict(authority)
        self._leaves: typing.List[AuditLeaf] = []
        self._seq: int = 0
        # Makes an append atomic for other threads of this process.
        self._lock = threading.RLock()
        # Optional durable backing (Phase 3). When set, each appended leaf is fsync'd to a JSONL
        # file as a fresh line; ``AkashaSutra.load`` reconstructs the chain and re-verifies it.
        # Default (None) is in-memory -- the proof-of-invariants behaviour, unchanged.
        self._path: typing.Optional[str] = None
        self._writable = True
        self._writer_lock: typing.Optional[_WriterLock] = None
        # The anchor file as last read or written: (leaf_count, entry_hash), None if there is none.
        self._anchor: typing.Optional[typing.Tuple[int, str]] = None
        if path is not None:
            self._path = path = os.fspath(path)
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._writer_lock = _WriterLock(path + ".lock")
            try:
                if not overwrite:
                    if os.path.exists(path) and os.path.getsize(path) > 0:
                        raise AuditError("ledger exists already; open it with AkashaSutra.load: " + path)
                    self._anchor = self._read_anchor()
                    if self.anchor_state() == "mismatch":
                        raise AuditError("ledger is missing or was emptied, but " + path + ".head counts its leaves")
                with open(path, "wb"):  # create/truncate a fresh persisted ledger
                    pass
                self.write_anchor()
            except BaseException:
                self.close()
                raise

    def close(self) -> None:
        """Release the ledger for other writers. It can still be read, but not appended to."""
        with self._lock:
            self._writable = False
            if self._writer_lock is not None:
                self._writer_lock.release()
                self._writer_lock = None

    def __enter__(self) -> "AkashaSutra":
        return self

    def __exit__(self, *exc_info: typing.Any) -> None:
        self.close()

    def append(
        self,
        *,
        signer_did: str,
        signer_role: str,
        action_class: ActionClassLedger,
        event_type: str,
        envelope: WorkerOutputEnvelope,
        writer_did: str,
        subject_cid: typing.Optional[str] = None,
        refs: typing.Iterable[str] = (),
    ) -> AuditLeaf:
        """Append one leaf. Enforces the exclusive-writer fence and the action-class authority map.

        Raises WriterIdentityError if ``writer_did`` != the registered exclusive writer, or if
        ``action_class`` is restricted and ``signer_did`` is not its authorized DID. Raises
        AuditError if the ledger is read-only or closed. Safe to call from several threads.

        The leaf is saved before it is added in memory. If saving fails, neither has it. If only the
        anchor could not be written, both have it, and the error is raised all the same.
        """
        if writer_did != self.writer_did:
            raise WriterIdentityError(
                f"exclusive-writer fence: writer_did {writer_did!r} != {self.writer_did!r}"
            )
        required = self._authority.get(action_class)
        if required is not None and signer_did != required:
            raise WriterIdentityError(
                f"action_class {action_class.name} may only be authored by {required!r}, "
                f"not {signer_did!r}"
            )

        with self._lock:
            if not self._writable:
                raise AuditError("ledger is read-only or closed; nothing was appended")
            leaf_index = len(self._leaves)
            prev_hash = self._leaves[-1].entry_hash if self._leaves else GENESIS_HASH
            record_id = _monotonic_record_id(leaf_index, self._seq)
            ts = self._now()

            # payload_commitment: a salted hash over the envelope's canonical content body. Lets a
            # third party later be shown (salt, payload) and recompute, without the payload on-log.
            env_cid = envelope.action_id or envelope.compute_action_id()
            salt = canon.sha256_hex(record_id.encode("utf-8"))
            payload_commitment = canon.sha256_hex(salt.encode("utf-8") + b"." + envelope.content_bytes())

            leaf = AuditLeaf(
                leaf_index=leaf_index,
                record_id=record_id,
                prev_hash=prev_hash,
                signer_did=signer_did,
                signer_role=signer_role,
                action_class=action_class,
                event_type=event_type,
                envelope_cid=env_cid,
                policy_version=envelope.provenance.policy_version,
                payload_commitment=payload_commitment,
                subject_cid=subject_cid,
                reasoning_rung=_rung_str(envelope),
                iterated=_iterated_flag(envelope),
                refs=tuple(refs),
                ts=ts,
            )
            leaf.entry_hash = leaf.compute_entry_hash()
            if self._path is not None:
                if self.anchor_state() == "lags-by-one":
                    self.write_anchor()  # never let the anchor fall two leaves behind
                self._persist_leaf(leaf)
            self._leaves.append(leaf)
            self._seq += 1
            if self._path is not None:
                self.write_anchor()
            return leaf

    def verify(self) -> bool:
        """Walk the chain; return True iff fully intact, i.e. ``first_problem()`` is None.

        Any mutation, reorder, or gap flips this False. Leaves missing at the END leave a shorter but
        intact chain, so a saved ledger also needs ``anchor_state()``.
        """
        return self.first_problem() is None

    def first_problem(self) -> typing.Optional[typing.Tuple[int, str]]:
        """The index of the first bad leaf and what is wrong with it, or None if the chain is intact.

        Recomputes each entry_hash, asserts it matches the stored value, asserts each prev_hash
        equals the previous entry_hash (GENESIS_HASH for the first), asserts leaf_index and
        record_id are strictly monotonic, and that each restricted action_class names its author.
        """
        prev = GENESIS_HASH
        last_record_id = ""
        for i, leaf in enumerate(self.leaves()):
            if leaf.leaf_index != i:
                return i, "leaf_index is %a" % leaf.leaf_index
            if leaf.prev_hash != prev:
                return i, "prev_hash is not the entry_hash of the leaf before it"
            try:
                intact = leaf.entry_hash == leaf.compute_entry_hash()
            except canon.CanonicalizationError:
                intact = False
            if not intact:
                return i, "content does not match entry_hash"
            if leaf.record_id <= last_record_id:
                return i, "record_id does not increase"
            required = self._authority.get(leaf.action_class)
            if required is not None and leaf.signer_did != required:
                return i, "%s is signed by %a, not by %a" % (leaf.action_class.name, leaf.signer_did, required)
            prev = leaf.entry_hash
            last_record_id = leaf.record_id
        return None

    def anchor_state(self) -> str:
        """Compare the leaves with the anchor file, as it was when last read or written.

        ``in-memory``: the ledger has no file. ``ok``: the anchor names the last leaf.
        ``lags-by-one``: it names the leaf before (a crash between the two writes). ``missing``:
        there is no anchor file. ``mismatch``: anything else, e.g. deleted leaves. The anchor lies
        next to the ledger, so it catches accidents, not someone who edits both files.
        """
        with self._lock:
            if self._path is None:
                return "in-memory"
            if self._anchor is None:
                return "missing"
            count = len(self._leaves)
            if self._anchor == (count, self.head_hash()):
                return "ok"
            if count and self._anchor == (count - 1, self._leaves[-1].prev_hash):
                return "lags-by-one"
            return "mismatch"

    def write_anchor(self) -> None:
        """Make the anchor file name the last leaf. ``append`` does this itself; call it only to accept
        a loaded ledger whose anchor is missing or behind."""
        with self._lock:
            if self._path is None or not self._writable:
                raise AuditError("ledger has no file or is read-only; no anchor was written")
            anchor = (len(self._leaves), self.head_hash())
            text = json.dumps({"leaf_count": anchor[0], "entry_hash": anchor[1]}) + "\n"
            write_file_atomically(self._path + ".head", text)
            self._anchor = anchor

    def _read_anchor(self) -> typing.Optional[typing.Tuple[int, str]]:
        """The content of the anchor file, None if there is none."""

        def read() -> bytes:
            with open(self._path + ".head", "rb") as handle:
                return handle.read()

        try:
            data = json.loads(_retry_while_open(read).decode("utf-8"))
        except FileNotFoundError:
            return None
        except (ValueError, RecursionError):
            return _UNREADABLE_ANCHOR
        if type(data) is not dict or type(data.get("leaf_count")) is not int or type(data.get("entry_hash")) is not str:
            return _UNREADABLE_ANCHOR
        return data["leaf_count"], data["entry_hash"]

    def head_hash(self) -> str:
        return self._leaves[-1].entry_hash if self._leaves else GENESIS_HASH

    def __len__(self) -> int:
        return len(self._leaves)

    def leaves(self) -> typing.Tuple[AuditLeaf, ...]:
        """Read-only snapshot copy of the leaves."""
        return tuple(self._leaves)

    def get(self, leaf_index: int) -> AuditLeaf:
        return self._leaves[leaf_index]

    def find(self, record_id: str) -> typing.Optional[AuditLeaf]:
        """The leaf with this ``record_id``, or None."""
        for leaf in self.leaves():
            if leaf.record_id == record_id:
                return leaf
        return None

    # -- durable persistence (Phase 3) -----------------------------------

    @staticmethod
    def _to_record(leaf: AuditLeaf) -> dict:
        """The full on-disk record for a leaf: the hashed body plus its entry_hash."""
        record = leaf.body_dict()  # action_class as value, refs as list, entry_hash excluded
        record["entry_hash"] = leaf.entry_hash
        return record

    @staticmethod
    def _from_record(record: dict) -> AuditLeaf:
        """Reconstruct a leaf from its on-disk record (inverse of ``_to_record``).

        The record must have exactly the fields of the hashed body plus entry_hash, each with its
        exact type; otherwise TamperError names the field. An extra field would not be covered by
        the hash, but other readers of the file would see it.
        """
        problem = _record_problem(record)
        if problem is not None:
            raise TamperError(problem)
        fields = dict(record)
        fields["action_class"] = ActionClassLedger(record["action_class"])
        fields["refs"] = tuple(record["refs"])
        return AuditLeaf(**fields)

    def _persist_leaf(self, leaf: AuditLeaf) -> None:
        """Append one leaf as a fresh JSONL line, fsync'd. Append-only by construction.

        If writing fails, the file is cut back to its previous length, so no half line remains.
        """
        line = json.dumps(self._to_record(leaf), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        problem = _record_problem(json.loads(line))
        if problem is not None:  # it could never be loaded again
            raise AuditError("leaf cannot be saved: " + problem)
        # Unbuffered, so that nothing is written later than the failure. "r+b" does not recreate a lost file.
        with open(self._path, "r+b", buffering=0) as handle:
            length = handle.seek(0, os.SEEK_END)
            data = (line + "\n").encode("utf-8")
            if length:
                handle.seek(length - 1)
                if handle.read(1) != b"\n":  # the last line lost its line end; do not glue two records
                    data = b"\n" + data
            try:
                while data:
                    data = data[handle.write(data):]
                os.fsync(handle.fileno())
            except BaseException:
                self._writable = False  # stays so if the file cannot be cut back
                handle.truncate(length)
                self._writable = True
                raise

    @classmethod
    def load(
        cls,
        path: str,
        writer_did: str,
        *,
        authority: typing.Optional[typing.Dict[ActionClassLedger, str]] = None,
        writable: bool = False,
    ) -> "AkashaSutra":
        """Reconstruct a ledger from a persisted JSONL file: read-only, unless ``writable=True``.

        A writable ledger takes the writer lock before it reads the file, so that it cannot hold an
        outdated copy, and continues persisting to the same file; ``close()`` it when done. If the
        lock is taken, raises LedgerLockedError. A read-only ledger takes no lock and refuses appends.

        A corrupt or unparseable line raises ``TamperError`` (a corrupted on-disk read is loud,
        never silent). The reconstructed chain is NOT auto-trusted: call ``verify()`` and
        ``anchor_state()`` after load.
        """
        ledger = cls(writer_did, authority=authority)  # in-memory init (no truncation)
        ledger._path = path = os.fspath(path)
        ledger._writable = writable
        if writable:
            ledger._writer_lock = _WriterLock(path + ".lock")
        try:
            # A reader takes no lock, so a writer may append meanwhile. If the anchor is the same before
            # and after, the ledger was at most one leaf ahead of it; otherwise look again.
            ledger._anchor = ledger._read_anchor()
            for _ in range(20):
                ledger._leaves = cls._read_leaves(path)
                before, ledger._anchor = ledger._anchor, ledger._read_anchor()
                if before == ledger._anchor:
                    break
            ledger._seq = len(ledger._leaves)
        except BaseException:
            ledger.close()
            raise
        return ledger

    @classmethod
    def _read_leaves(cls, path: str) -> typing.List[AuditLeaf]:
        leaves: typing.List[AuditLeaf] = []
        with open(path, "rb") as handle:
            for lineno, raw in enumerate(handle):
                try:
                    line = raw.decode("utf-8").strip()
                    if line:
                        leaves.append(cls._from_record(_parse_record(line)))
                except (ValueError, RecursionError, TamperError) as exc:
                    raise TamperError(f"corrupt ledger record at line {lineno}: {exc}") from exc
        return leaves

    @staticmethod
    def _now() -> str:
        # RFC-3339-ish UTC stamp; advisory only (causal order is the chain, not this field).
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _rung_str(envelope: WorkerOutputEnvelope) -> typing.Optional[str]:
    rung = getattr(envelope.honesty, "causal_rung", None)
    if rung is None:
        return None
    val = rung.value if hasattr(rung, "value") else rung
    return f"rung{val}"


def _iterated_flag(envelope: WorkerOutputEnvelope) -> bool:
    tag = getattr(envelope.honesty, "reasoning_tag", None)
    val = tag.value if hasattr(tag, "value") else (tag or "")
    return "iterated" in str(val)
