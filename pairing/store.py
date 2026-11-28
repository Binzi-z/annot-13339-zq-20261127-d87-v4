"""Registration-desk state: injectable clock, append-only ledger, atomic redemption.

Design constraints from the task, made explicit:

* **One-shot consumption.** A credential can be redeemed at most once, ever.
  :meth:`PairingStore.redeem` must consume atomically: resolve, check liveness
  and write the ledger under one :class:`threading.Lock`, so two threads racing
  on the same credential cannot both win.

* **Imports never erase history.** Re-importing a codebook (new round, new
  book, same tokens) only swaps the *searchable* book.  The ledger is
  append-only and keyed by credential token, so a token that was already
  redeemed in an previous round stays redeemed.

* **No cross-device leakage.** Failures expose only a status and a coarse
  reason.  :class:`RedemptionExit` deliberately has no code, token, device or
  candidate field.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .codebook import (
    Codebook,
    Credential,
    SolveAmbiguous,
    SolveInvalid,
    SolveNotFound,
    SolveOk,
    SolveResult,
)


class LogicalClock:
    """Injectable, manually advanced logical clock.

    Time is a non-negative integer tick.  ``advance`` and ``set`` are explicit so
    tests can stand exactly on a validity boundary.  ``set`` may move time
    backwards, which is useful to prove that redemption is *not* undone by
    rewinding the clock.
    """

    __slots__ = ("_now",)

    def __init__(self, start: int = 0) -> None:
        if isinstance(start, bool) or not isinstance(start, int):
            raise TypeError("start must be int")
        if start < 0:
            raise ValueError("start must be >= 0")
        self._now = start

    def now(self) -> int:
        return self._now

    def advance(self, ticks: int = 1) -> int:
        if isinstance(ticks, bool) or not isinstance(ticks, int):
            raise TypeError("ticks must be int")
        if ticks < 0:
            raise ValueError("ticks must be >= 0")
        self._now += ticks
        return self._now

    def set(self, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("value must be int")
        if value < 0:
            raise ValueError("value must be >= 0")
        self._now = value
        return self._now

    def __call__(self) -> int:
        return self._now


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    sequence: int
    token: str
    book_id: str
    desk: str
    issue_round: int
    recipient: str
    cost: int
    at: int


@dataclass(frozen=True, slots=True)
class Redemption:
    """Successful, atomic consumption of exactly one credential."""

    token: str
    device_id: str
    book_id: str
    desk: str
    issue_round: int
    recipient: str
    cost: int
    at: int
    sequence: int


#: Stable failure codes.  They intentionally say nothing about *which* other
#: credentials were nearly matched.
REASON_RESOLVE_AMBIGUOUS = "ambiguous"
REASON_RESOLVE_INVALID = "invalid_transcription"
REASON_NOT_IN_BOOK = "not_in_book"
REASON_EXPIRED = "expired"
REASON_WRONG_DESK = "wrong_desk"
REASON_WRONG_ROUND = "wrong_round"
REASON_WRONG_RECIPIENT = "wrong_recipient"
REASON_ALREADY_REDEEMED = "already_redeemed"


@dataclass(frozen=True, slots=True)
class RedemptionExit:
    """Failure result.  No identity/code/device/candidate fields by design."""

    ok: bool
    reason: str
    at: int

    @property
    def status(self) -> str:
        return self.reason


@dataclass(frozen=True, slots=True)
class ImportCodebook:
    book_id: str
    credentials: tuple[Credential, ...]
    at: int


class Ledger:
    """Append-only, thread-safe redemption log keyed by credential token."""

    __slots__ = ("_lock", "_records", "_by_token")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[LedgerRecord] = []
        self._by_token: dict[str, LedgerRecord] = {}

    def is_redeemed(self, token: str) -> bool:
        with self._lock:
            return token in self._by_token

    def record_for(self, token: str) -> LedgerRecord | None:
        with self._lock:
            return self._by_token.get(token)

    def _append(
        self,
        credential: Credential,
        cost: int,
        at: int,
        book_id: str,
    ) -> LedgerRecord | None:
        """Record a redemption atomically.  Returns None if already used.

        Takes the ledger's own lock, so it is safe even if a caller does not
        hold one.  The store additionally holds its own lock across resolve +
        append, which is what makes the whole redeem step atomic.
        """

        with self._lock:
            if credential.token in self._by_token:
                return None
            record = LedgerRecord(
                sequence=len(self._records),
                token=credential.token,
                book_id=book_id,
                desk=credential.desk,
                issue_round=credential.issue_round,
                recipient=credential.recipient,
                cost=cost,
                at=at,
            )
            self._records.append(record)
            self._by_token[credential.token] = record
            return record

    def records(self) -> tuple[LedgerRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def redeemed_tokens(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._by_token)

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)


class PairingStore:
    """Holds the currently searched codebook plus the durable ledger."""

    __slots__ = ("_clock", "_lock", "_book", "_ledger", "_imports", "_resolve_hook")

    def __init__(self, clock: LogicalClock) -> None:
        if not isinstance(clock, LogicalClock):
            raise TypeError("clock must be a LogicalClock")
        self._clock = clock
        self._lock = threading.Lock()
        self._book: Codebook | None = None
        self._ledger = Ledger()
        self._imports: list[ImportCodebook] = []
        # Optional test hook to widen the window between resolve and commit;
        # it lets a parallel-redemption test prove the lock is what serialises.
        self._resolve_hook: Callable[[], None] | None = None

    # -- book management -------------------------------------------------
    @property
    def clock(self) -> LogicalClock:
        return self._clock

    @property
    def ledger(self) -> Ledger:
        return self._ledger

    @property
    def book(self) -> Codebook | None:
        return self._book

    def imports(self) -> tuple[ImportCodebook, ...]:
        return tuple(self._imports)

    def import_codebook(
        self, book_id: str, credentials: Iterable[Credential]
    ) -> Codebook:
        """Replace the searchable book; never touches the ledger."""

        book = Codebook(book_id, credentials)
        with self._lock:
            self._book = book
            self._imports.append(
                ImportCodebook(book_id, book.credentials, self._clock.now())
            )
        return book

    def set_resolve_hook(self, hook: Callable[[], None] | None) -> None:
        self._resolve_hook = hook

    # -- redemption ------------------------------------------------------
    def redeem(
        self,
        observed: str,
        *,
        desk: str,
        issue_round: int,
        recipient: str,
    ) -> Redemption | RedemptionExit:
        """Resolve and atomically consume exactly one credential.

        Resolution, liveness check and ledger write happen under one lock.  The
        result on failure is a coarse :class:`RedemptionExit` that never names
        another candidate.
        """

        if not isinstance(observed, str):
            raise TypeError("observed must be str")

        with self._lock:
            at = self._clock.now()
            book = self._book
            if book is None:
                return RedemptionExit(False, REASON_NOT_IN_BOOK, at)

            if self._resolve_hook is not None:
                self._resolve_hook()

            result = book.resolve(
                observed,
                desk=desk,
                issue_round=issue_round,
                recipient=recipient,
                now=at,
            )
            exit_ = self._terminal_exit(result, at)
            if exit_ is not None:
                return exit_

            assert isinstance(result, SolveOk)
            cred = result.credential

            # Defence in depth: the resolver already applied scope/validity,
            # but the decisive checks live here, next to the ledger write.
            if not cred.active_at(at):
                return RedemptionExit(False, REASON_EXPIRED, at)
            if cred.desk != desk:
                return RedemptionExit(False, REASON_WRONG_DESK, at)
            if cred.issue_round != issue_round:
                return RedemptionExit(False, REASON_WRONG_ROUND, at)
            if cred.recipient != recipient:
                return RedemptionExit(False, REASON_WRONG_RECIPIENT, at)

            record = self._ledger._append(cred, result.cost, at, book.codebook_id)
            if record is None:
                return RedemptionExit(False, REASON_ALREADY_REDEEMED, at)
            return Redemption(
                token=cred.token,
                device_id=cred.device_id,
                book_id=book.codebook_id,
                desk=cred.desk,
                issue_round=cred.issue_round,
                recipient=cred.recipient,
                cost=result.cost,
                at=at,
                sequence=record.sequence,
            )

    def _terminal_exit(
        self, result: SolveResult, at: int
    ) -> RedemptionExit | None:
        if isinstance(result, SolveOk):
            return None
        if isinstance(result, SolveAmbiguous):
            return RedemptionExit(False, REASON_RESOLVE_AMBIGUOUS, at)
        if isinstance(result, SolveInvalid):
            return RedemptionExit(False, REASON_RESOLVE_INVALID, at)
        assert isinstance(result, SolveNotFound)
        return RedemptionExit(False, REASON_NOT_IN_BOOK, at)
