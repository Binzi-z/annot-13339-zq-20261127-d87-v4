"""Offline registration-desk pairing-code resolver (pure local simulation).

Everything in this package is fictional test data. No network access, no real
device identifiers, and the only clock is an injectable :class:`LogicalClock`.
"""

from .rules import (
    CONFLUSABLE_GROUPS,
    DEFAULT_CONFUSION_COST,
    DEFAULT_OMISSION_COST,
    DEFAULT_RULES,
    DEFAULT_TRANSPOSITION_COST,
    STRICT_RULES,
    EditRules,
    Rule,
)
from .codebook import (
    Codebook,
    Credential,
    PairingResolver,
    SearchStats,
    SolveAmbiguous,
    SolveInvalid,
    SolveNotFound,
    SolveOk,
    SolveResult,
    resolve,
    valuation_cost,
)
from .store import (
    ImportCodebook,
    Ledger,
    LedgerRecord,
    LogicalClock,
    PairingStore,
    Redemption,
    RedemptionExit,
)
from .trie import CompactTrie

__all__ = [
    "CONFLUSABLE_GROUPS",
    "DEFAULT_CONFUSION_COST",
    "DEFAULT_OMISSION_COST",
    "DEFAULT_RULES",
    "DEFAULT_TRANSPOSITION_COST",
    "STRICT_RULES",
    "EditRules",
    "Rule",
    "Credential",
    "Codebook",
    "PairingResolver",
    "SearchStats",
    "SolveAmbiguous",
    "SolveInvalid",
    "SolveNotFound",
    "SolveOk",
    "SolveResult",
    "resolve",
    "valuation_cost",
    "CompactTrie",
    "ImportCodebook",
    "Ledger",
    "LedgerRecord",
    "LogicalClock",
    "PairingStore",
    "Redemption",
    "RedemptionExit",
]
