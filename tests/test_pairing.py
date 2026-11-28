"""Counterexample-driven tests for the offline pairing resolver.

Every scenario is fictional.  The cases mirror the failure modes named in the
task brief:

* zero-cost confusable glyphs pointing at a *different desk*;
* an identical transcription evaluated exactly on a validity boundary;
* a candidate expiring, after which a rival uniquely re-competes;
* parallel redemption racing on the same transcription;
* unique readings consumed atomically exactly once;
* importing a new codebook without losing an earlier redemption;
* ambiguity that must *not* be resolved by lexicographic order;
* failure output that never leaks another device's candidate.
"""

from __future__ import annotations

import dataclasses
import threading
import time
import unittest

from pairing.codebook import (
    Codebook,
    Credential,
    PairingResolver,
    SolveAmbiguous,
    SolveOk,
)
from pairing.rules import EditRules
from pairing.store import (
    REASON_ALREADY_REDEEMED,
    REASON_NOT_IN_BOOK,
    LogicalClock,
    PairingStore,
    Redemption,
    RedemptionExit,
)

ZERO_COST = EditRules(confusion_cost=0, omission_cost=2, transposition_cost=2)


def cred(
    token: str,
    code: str,
    *,
    desk: str = "desk-a",
    issue_round: int = 1,
    recipient: str = "tech-07",
    valid_from: int = 0,
    valid_until: int = 1000,
    device_id: str | None = None,
) -> Credential:
    return Credential(
        token=token,
        device_id=device_id or f"DEV-{token}",
        code=code,
        desk=desk,
        issue_round=issue_round,
        recipient=recipient,
        valid_from=valid_from,
        valid_until=valid_until,
    )


class ZeroCostCrossDesk(unittest.TestCase):
    """A zero-cost confusion must not let one desk read another desk's code."""

    def setUp(self) -> None:
        # ``0`` and ``O`` are a zero-cost confusion pair.  The two credentials
        # are one glyph apart *and* bound to different desks.
        self.a = cred("a", "A0B", desk="desk-a")
        self.b = cred("b", "AOB", desk="desk-b")
        self.codebook = Codebook("cross", [self.a, self.b])

    def test_desk_a_reads_its_own_code(self) -> None:
        result = self.codebook.resolve(
            "AOB", desk="desk-a", issue_round=1, recipient="tech-07", now=5
        )
        self.assertIsInstance(result, SolveOk)
        self.assertEqual(result.credential.token, "a")
        # The reading is a zero-cost confusion on desk-a's own code.
        self.assertEqual(result.cost, 0)

    def test_desk_b_reads_its_own_code(self) -> None:
        result = self.codebook.resolve(
            "A0B", desk="desk-b", issue_round=1, recipient="tech-07", now=5
        )
        self.assertIsInstance(result, SolveOk)
        self.assertEqual(result.credential.token, "b")

    def test_other_desk_code_is_never_accepted(self) -> None:
        # Only desk-b's code matches; desk-a must not be offered it at all.
        result = self.codebook.resolve(
            "AOB", desk="desk-a", issue_round=1, recipient="tech-07", now=5
        )
        self.assertIsInstance(result, SolveOk)
        self.assertNotEqual(result.credential.desk, "desk-b")

    def test_both_on_one_desk_is_ambiguous_not_lexicographic(self) -> None:
        both = Codebook(
            "same-desk",
            [
                cred("z", "AOB", desk="desk-a"),
                cred("a", "A0B", desk="desk-a"),
            ],
        )
        result = both.resolve(
            "A0B", desk="desk-a", issue_round=1, recipient="tech-07", now=5
        )
        # Both codes cost 0 for the observed "A0B"; neither may win by order.
        self.assertIsInstance(result, SolveAmbiguous)
        self.assertEqual(result.count, 2)
        self.assertEqual(result.cost, 0)


class ClockBoundary(unittest.TestCase):
    """Validity is half-open: active at ``valid_until - 1``, gone at ``valid_until``."""

    def setUp(self) -> None:
        # Same canonical code, so the transcription is identical for both; only
        # the validity window separates them.
        self.early = cred("early", "Q7Q", valid_from=0, valid_until=100)
        self.late = cred("late", "Q7Q", valid_from=100, valid_until=200)
        self.codebook = Codebook("boundary", [self.early, self.late])

    def test_just_before_handover_is_unique(self) -> None:
        result = self.codebook.resolve(
            "Q7Q", desk="desk-a", issue_round=1, recipient="tech-07", now=99
        )
        self.assertIsInstance(result, SolveOk)
        self.assertEqual(result.credential.token, "early")

    def test_exact_handover_tick_selects_the_late_one(self) -> None:
        # At tick 100 the early credential has expired and the late one begins
        # exactly then; the identical transcription must resolve uniquely.
        result = self.codebook.resolve(
            "Q7Q", desk="desk-a", issue_round=1, recipient="tech-07", now=100
        )
        self.assertIsInstance(result, SolveOk)
        self.assertEqual(result.credential.token, "late")

    def test_exact_overlap_tick_is_ambiguous(self) -> None:
        overlap = Codebook(
            "overlap",
            [
                cred("x", "Q7Q", valid_from=0, valid_until=100),
                cred("y", "Q7Q", valid_from=0, valid_until=100),
            ],
        )
        result = overlap.resolve(
            "Q7Q", desk="desk-a", issue_round=1, recipient="tech-07", now=100
        )
        # Both expired at 100; nothing is active at the boundary.
        self.assertEqual(result.status, "not_found")
        result = overlap.resolve(
            "Q7Q", desk="desk-a", issue_round=1, recipient="tech-07", now=99
        )
        self.assertIsInstance(result, SolveAmbiguous)


class ExpiryRecompetition(unittest.TestCase):
    """When a tied candidate expires, the survivor becomes the unique reading."""

    def test_rival_wins_after_expiry(self) -> None:
        # "OO1" is a zero-cost corruption of both "001" and "0O1".
        first = cred("first", "001", valid_until=50)
        second = cred("second", "0O1", valid_until=500)
        store = PairingStore(LogicalClock(0))
        store.import_codebook("recompete", [first, second])

        clock = store.clock
        clock.set(40)
        tied = store.book.resolve(
            "OO1", desk="desk-a", issue_round=1, recipient="tech-07", now=40
        )
        self.assertIsInstance(tied, SolveAmbiguous)

        clock.set(60)  # first has expired
        survivor = store.book.resolve(
            "OO1", desk="desk-a", issue_round=1, recipient="tech-07", now=60
        )
        self.assertIsInstance(survivor, SolveOk)
        self.assertEqual(survivor.credential.token, "second")

        redeemed = store.redeem(
            "OO1", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(redeemed, Redemption)
        self.assertEqual(redeemed.token, "second")


class AtomicRedemption(unittest.TestCase):
    def test_unique_reading_consumed_exactly_once(self) -> None:
        store = PairingStore(LogicalClock(10))
        store.import_codebook("one", [cred("only", "K4K")])
        first = store.redeem(
            "K4K", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(first, Redemption)
        second = store.redeem(
            "K4K", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(second, RedemptionExit)
        self.assertEqual(second.reason, REASON_ALREADY_REDEEMED)
        self.assertEqual(len(store.ledger), 1)

    def test_parallel_redemption_has_exactly_one_winner(self) -> None:
        store = PairingStore(LogicalClock(10))
        store.import_codebook("one", [cred("only", "K4K")])

        # Widen the window between resolve and the ledger write.  Because the
        # hook runs *inside* the store lock, it also proves that the lock — not
        # timing luck — is what serialises concurrent redeemers.
        def hook() -> None:
            time.sleep(0.02)

        store.set_resolve_hook(hook)

        results: list[object] = []
        results_lock = threading.Lock()

        def worker() -> None:
            outcome = store.redeem(
                "K4K", desk="desk-a", issue_round=1, recipient="tech-07"
            )
            with results_lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        winners = [r for r in results if isinstance(r, Redemption)]
        losers = [r for r in results if isinstance(r, RedemptionExit)]
        self.assertEqual(len(results), 8)
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), 7)
        self.assertTrue(all(x.reason == REASON_ALREADY_REDEEMED for x in losers))
        self.assertEqual(len(store.ledger), 1)


class ImportPreservesHistory(unittest.TestCase):
    def test_new_round_does_not_forget_old_redemption(self) -> None:
        clock = LogicalClock(5)
        store = PairingStore(clock)
        store.import_codebook(
            "round-1", [cred("tok", "P3P", issue_round=1, valid_until=100)]
        )
        first = store.redeem(
            "P3P", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(first, Redemption)

        # Next round: a fresh book still lists the *same authorisation* token.
        store.import_codebook(
            "round-2", [cred("tok", "P3P", issue_round=1, valid_until=1000)]
        )
        again = store.redeem(
            "P3P", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(again, RedemptionExit)
        self.assertEqual(again.reason, REASON_ALREADY_REDEEMED)

        # The ledger record from round 1 survives; the book was replaced.
        self.assertEqual([r.token for r in store.ledger.records()], ["tok"])
        self.assertEqual(store.ledger.records()[0].book_id, "round-1")
        self.assertEqual(store.book.codebook_id, "round-2")

    def test_new_book_may_issue_a_brand_new_code(self) -> None:
        store = PairingStore(LogicalClock(5))
        store.import_codebook("r1", [cred("old", "AAA", valid_until=100)])
        store.redeem("AAA", desk="desk-a", issue_round=1, recipient="tech-07")
        store.import_codebook("r2", [cred("new", "BBB", issue_round=2)])
        result = store.redeem(
            "BBB", desk="desk-a", issue_round=2, recipient="tech-07"
        )
        self.assertIsInstance(result, Redemption)
        self.assertEqual([r.token for r in store.ledger.records()], ["old", "new"])


class AmbiguityIsNotLexicographic(unittest.TestCase):
    def test_insertion_order_does_not_break_ties(self) -> None:
        rows = [
            cred("zeta", "001"),
            cred("alpha", "0O1"),
        ]
        for order in (rows, list(reversed(rows))):
            book = Codebook("tie", order)
            result = book.resolve(
                "OO1", desk="desk-a", issue_round=1, recipient="tech-07", now=1
            )
            self.assertIsInstance(result, SolveAmbiguous)
            self.assertEqual(result.cost, 0)

    def test_ambiguous_result_carries_no_identity(self) -> None:
        book = Codebook("tie", [cred("zeta", "001"), cred("alpha", "0O1")])
        result = book.resolve(
            "OO1", desk="desk-a", issue_round=1, recipient="tech-07", now=1
        )
        self.assertIsInstance(result, SolveAmbiguous)
        self.assertFalse(hasattr(result, "credential"))
        self.assertFalse(hasattr(result, "token"))
        self.assertFalse(hasattr(result, "code"))
        self.assertFalse(hasattr(result, "device_id"))
        fields = {f.name for f in dataclasses.fields(result)}
        self.assertEqual(fields, {"status", "cost", "count", "stats"})


class ErrorDoesNotLeak(unittest.TestCase):
    def test_redemption_exit_has_no_candidate_fields(self) -> None:
        store = PairingStore(LogicalClock(1))
        store.import_codebook("leak", [cred("secret", "M5M")])
        # Requesting the wrong desk must not reveal that "M5M" exists.
        result = store.redeem(
            "M5M", desk="desk-z", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(result, RedemptionExit)
        fields = {f.name for f in dataclasses.fields(result)}
        self.assertEqual(fields, {"ok", "reason", "at"})
        text = repr(result)
        self.assertNotIn("M5M", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("DEV-secret", text)

    def test_wrong_scope_is_indistinguishable_from_absent(self) -> None:
        store = PairingStore(LogicalClock(1))
        store.import_codebook(
            "scope", [cred("secret", "M5M", desk="desk-z")]
        )
        # Right code, wrong desk -> nothing accepted, no hint which field failed.
        wrong_desk = store.redeem(
            "M5M", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        absent = store.redeem(
            "ZZZ", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertEqual(wrong_desk.reason, REASON_NOT_IN_BOOK)
        self.assertEqual(absent.reason, REASON_NOT_IN_BOOK)
        self.assertEqual(wrong_desk, absent)

    def test_expired_and_absent_do_not_divulge_other_credential(self) -> None:
        store = PairingStore(LogicalClock(200))
        store.import_codebook(
            "expiry", [cred("spent", "N2N", valid_until=100)]
        )
        result = store.redeem(
            "N2N", desk="desk-a", issue_round=1, recipient="tech-07"
        )
        self.assertIsInstance(result, RedemptionExit)
        # The expired code is not even a candidate, so this reads as absent.
        self.assertEqual(result.reason, REASON_NOT_IN_BOOK)


if __name__ == "__main__":
    unittest.main()
