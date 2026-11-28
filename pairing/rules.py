"""Finite, costed transcription-error rules.

The repair desk receives a *transcription* (what a technician wrote down) and
must correct it back to a canonical pairing code.  Only three error types are
legal, each with an explicit cost:

``confusion``
    A glyph was written as one of its confusable neighbours (``0``/``O`` ...).
    Cost is configurable and may legitimately be zero for "near-identical"
    glyphs.

``omission`` (漏写)
    A canonical character was never written.  Recovering it costs
    :attr:`EditRules.omission_cost`.

``transposition`` (相邻换位)
    Two *adjacent* canonical characters were written in the wrong order.
    Cost is :attr:`EditRules.transposition_cost`.

Anything else (inserting a character that was never in the canonical code,
non-confusable substitutions) is not a legal reading.  The rule set is
therefore finite, and every legal correction has a non-negative integer cost.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

#: Fictional, deliberately generic glyph groups.  Each string is a group whose
#: members may be confused with one another.
CONFLUSABLE_GROUPS: tuple[tuple[str, ...], ...] = (
    ("0", "O"),
    ("1", "I"),
    ("2", "Z"),
    ("5", "S"),
    ("6", "G"),
    ("8", "B"),
    ("9", "q"),
)

DEFAULT_CONFUSION_COST = 0
DEFAULT_OMISSION_COST = 2
DEFAULT_TRANSPOSITION_COST = 2

KIND_CONFUSION = "confusion"
KIND_OMISSION = "omission"
KIND_TRANSPOSITION = "transposition"


@dataclass(frozen=True, slots=True)
class Rule:
    """One finite correction rule; ``left``/``right`` are unset for unary rules."""

    kind: str
    cost: int
    left: str | None = None
    right: str | None = None


def _check_cost(value: int, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be an int")
    if value < 0:
        raise ValueError(f"{name} must be >= 0")
    return value


def _check_glyph(value: str, name: str) -> str:
    if not isinstance(value, str) or len(value) != 1:
        raise ValueError(f"{name} must be a single character")
    if ord(value) > 0x7F:
        raise ValueError(f"{name} must be ASCII (got {value!r})")
    return value


class EditRules:
    """Immutable collection of confusion/omission/transposition rules.

    ``groups_with_cost`` optionally assigns an individual cost per confusable
    group; ``confusion_cost`` is the fallback for groups without an override.
    A zero cost is allowed on purpose: "near-identical" glyphs are a real
    source of same-cost ambiguity.
    """

    __slots__ = (
        "_confusion",
        "_rules",
        "_neighbours",
        "omission_cost",
        "transposition_cost",
    )

    def __init__(
        self,
        groups: Iterable[Sequence[str]] = CONFLUSABLE_GROUPS,
        *,
        confusion_cost: int = DEFAULT_CONFUSION_COST,
        omission_cost: int = DEFAULT_OMISSION_COST,
        transposition_cost: int = DEFAULT_TRANSPOSITION_COST,
        groups_with_cost: Mapping[tuple[str, ...], int] | None = None,
    ) -> None:
        base = _check_cost(confusion_cost, "confusion_cost")
        overrides = {
            tuple(group): _check_cost(cost, f"cost[{group!r}]")
            for group, cost in (groups_with_cost or {}).items()
        }
        self.omission_cost = _check_cost(omission_cost, "omission_cost")
        self.transposition_cost = _check_cost(
            transposition_cost, "transposition_cost"
        )

        table: dict[tuple[str, str], int] = {}
        seen_members: dict[str, int] = {}
        rules: list[Rule] = []
        known_groups: set[tuple[str, ...]] = set()

        for raw_group in groups:
            group = tuple(_check_glyph(g, "group member") for g in raw_group)
            if len(set(group)) != len(group):
                raise ValueError(f"duplicate glyph in group {group!r}")
            known_groups.add(group)
            for glyph in group:
                if glyph in seen_members:
                    raise ValueError(
                        f"glyph {glyph!r} appears in more than one confusion group"
                    )
                seen_members[glyph] = id(group)
            cost = overrides.get(group, base)
            members = sorted(group)
            for idx, left in enumerate(members):
                for right in members[idx + 1 :]:
                    table[(left, right)] = cost
                    table[(right, left)] = cost
                    rules.append(Rule(KIND_CONFUSION, cost, left, right))

        for group in overrides:
            if group not in known_groups:
                raise ValueError(f"override for unknown group {group!r}")

        rules.append(Rule(KIND_OMISSION, self.omission_cost))
        rules.append(Rule(KIND_TRANSPOSITION, self.transposition_cost))

        self._confusion: dict[tuple[str, str], int] = table
        self._rules = tuple(rules)

        neighbours: dict[str, list[tuple[str, int]]] = {}
        for (observed, canonical), cost in table.items():
            neighbours.setdefault(observed, []).append((canonical, cost))
        for glyph in neighbours:
            neighbours[glyph].sort(key=lambda item: (item[1], item[0]))
        self._neighbours = {glyph: tuple(items) for glyph, items in neighbours.items()}

    def sub_cost(self, observed: str, canonical: str) -> int | None:
        """Cost of writing ``canonical`` as ``observed``; ``None`` is illegal."""

        if observed == canonical:
            return 0
        return self._confusion.get((observed, canonical))

    #: Alias used by the reference dynamic-programming cost function.
    substitution_cost = sub_cost

    def rules(self) -> tuple[Rule, ...]:
        return self._rules

    def confusion_cost(self, observed: str, canonical: str) -> int | None:
        if observed == canonical:
            return 0
        return self._confusion.get((observed, canonical))

    def neighbours(self, observed: str) -> tuple[tuple[str, int], ...]:
        """Confusable canonical glyphs for ``observed``, cheapest first.

        Does not include ``observed`` itself; callers add the exact match.
        """

        return self._neighbours.get(observed, ())

    def __repr__(self) -> str:  # deterministic, no private table dump
        return (
            f"EditRules(confusion_pairs={len(self._confusion) // 2}, "
            f"omission={self.omission_cost}, "
            f"transposition={self.transposition_cost})"
        )


DEFAULT_RULES = EditRules()
STRICT_RULES = EditRules(confusion_cost=1)
