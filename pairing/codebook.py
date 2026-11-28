"""Fictional credential book and the global minimum-cost reading search.

A :class:`Credential` is one *authorisation*: a canonical pairing code plus the
registration desk, issue round, recipient and validity window it is bound to.
A :class:`Codebook` is an immutable set of those authorisations, compiled into a
:class:`CompactTrie` so that :class:`PairingResolver` can search prefixes
instead of scanning every code.

The search returns the globally cheapest legal reading under :class:`EditRules`.
If two *different* active, in-scope credentials tie at the minimum cost the
result is :class:`SolveAmbiguous`; it deliberately carries no credential
identity, code or device number, so a failed lookup cannot leak another
device's candidate.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .rules import EditRules, DEFAULT_RULES
from .trie import CompactTrie

INF = float("inf")

STATUS_OK = "ok"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_NOT_FOUND = "not_found"
STATUS_INVALID = "invalid"


def _require_ascii(value: str, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    for ch in value:
        if ord(ch) > 0x7F:
            raise ValueError(f"{name} must be ASCII (found {ch!r})")
    return value


@dataclass(frozen=True, slots=True)
class Credential:
    """One fictional authorisation entry.

    ``token`` is the stable identity of the authorisation.  Re-importing a
    codebook that still contains the same authorisation keeps the same token,
    which is what lets redemption history survive imports.
    """

    token: str
    device_id: str
    code: str
    desk: str
    issue_round: int
    recipient: str
    valid_from: int
    valid_until: int
    book_id: str = ""

    def __post_init__(self) -> None:
        _require_ascii(self.code, "code")
        if not self.code:
            raise ValueError("code must be non-empty")
        if not self.token:
            raise ValueError("token must be non-empty")
        if not self.desk:
            raise ValueError("desk must be non-empty")
        if not self.recipient:
            raise ValueError("recipient must be non-empty")
        if isinstance(self.issue_round, bool) or not isinstance(
            self.issue_round, int
        ):
            raise TypeError("issue_round must be int")
        if not isinstance(self.valid_from, int) or not isinstance(
            self.valid_until, int
        ):
            raise TypeError("validity bounds must be int")
        if self.valid_until < self.valid_from:
            raise ValueError("valid_until must be >= valid_from")

    def active_at(self, now: int) -> bool:
        # Half-open window: valid from the start tick, invalid at the end tick.
        return self.valid_from <= now < self.valid_until

    def in_scope(self, desk: str, issue_round: int, recipient: str) -> bool:
        return (
            self.desk == desk
            and self.issue_round == issue_round
            and self.recipient == recipient
        )


@dataclass(frozen=True, slots=True)
class SearchStats:
    """Deterministic counters for one search (also used by acceptance runs)."""

    observed_length: int = 0
    states_pushed: int = 0
    states_popped: int = 0
    trie_nodes_visited: int = 0
    trie_nodes_total: int = 0
    best_cost: int | None = None
    accepted_credentials: int = 0
    pruned_states: int = 0

    @property
    def node_visit_ratio(self) -> float:
        if self.trie_nodes_total == 0:
            return 0.0
        return self.trie_nodes_visited / self.trie_nodes_total


@dataclass(frozen=True, slots=True)
class SolveOk:
    status: str
    credential: Credential
    cost: int
    stats: SearchStats

    @property
    def ok(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class SolveAmbiguous:
    # No identity, code, device or token field on purpose.
    status: str
    cost: int
    count: int
    stats: SearchStats

    @property
    def ok(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class SolveNotFound:
    status: str = STATUS_NOT_FOUND
    stats: SearchStats = field(default_factory=SearchStats)

    @property
    def ok(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class SolveInvalid:
    status: str
    reason: str
    stats: SearchStats = field(default_factory=SearchStats)

    @property
    def ok(self) -> bool:
        return False


SolveResult = SolveOk | SolveAmbiguous | SolveNotFound | SolveInvalid


def valuation_cost(
    observed: str, canonical: str, rules: EditRules = DEFAULT_RULES
) -> int | None:
    """Reference weighted edit distance for one candidate code.

    Mirrors the search exactly: confusion substitutions, omissions of canonical
    glyphs, and adjacent transpositions.  Insertions are not a legal rule, so
    an observed string longer than its canonical form can never be a reading.
    """

    n = len(observed)
    m = len(canonical)
    if n > m:
        return None
    sub = rules.substitution_cost
    om = rules.omission_cost
    tr = rules.transposition_cost

    # dp[i][j]: cost of reading observed[:i] from canonical[:j]
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for j in range(m):
        dp[0][j + 1] = dp[0][j] + om
    for i in range(n):
        row = dp[i]
        nxt = dp[i + 1]
        obs_i = observed[i]
        for j in range(m):
            base = row[j]
            if base == INF:
                continue
            cost = sub(obs_i, canonical[j])
            if cost is not None and base + cost < nxt[j + 1]:
                nxt[j + 1] = base + cost
            if base + om < row[j + 1]:
                row[j + 1] = base + om
            if (
                i + 1 < n
                and j + 1 < m
                and obs_i == canonical[j + 1]
                and observed[i + 1] == canonical[j]
            ):
                cand = base + tr
                if cand < dp[i + 2][j + 2]:
                    dp[i + 2][j + 2] = cand
    # The observed string may run out before the canonical one, so omissions
    # must also propagate along the final row.
    last = dp[n]
    for j in range(m):
        if last[j] + om < last[j + 1]:
            last[j + 1] = last[j] + om
    value = dp[n][m]
    return None if value == INF else int(value)


class PairingResolver:
    """Trie-guided Dijkstra over ``(observed position, trie node)`` states."""

    __slots__ = ("_credentials", "_trie", "_rules")

    def __init__(
        self, credentials: Sequence[Credential], rules: EditRules = DEFAULT_RULES
    ) -> None:
        self._credentials = tuple(credentials)
        self._rules = rules
        trie = CompactTrie()
        trie.add_many((cred.code, idx) for idx, cred in enumerate(self._credentials))
        self._trie = trie

    @property
    def trie(self) -> CompactTrie:
        return self._trie

    def resolve(
        self,
        observed: str,
        *,
        desk: str,
        issue_round: int,
        recipient: str,
        now: int,
        max_cost: int | None = None,
    ) -> SolveResult:
        if not isinstance(observed, str):
            raise TypeError("observed must be str")
        if max_cost is not None:
            if isinstance(max_cost, bool) or not isinstance(max_cost, int):
                raise TypeError("max_cost must be int or None")
            if max_cost < 0:
                raise ValueError("max_cost must be >= 0")
        for ch in observed:
            if ord(ch) > 0x7F:
                return SolveInvalid(STATUS_INVALID, "observed contains non-ASCII")

        rules = self._rules
        trie = self._trie
        creds = self._credentials
        n = len(observed)
        sub = rules.substitution_cost
        om = rules.omission_cost
        tr = rules.transposition_cost
        terminals = trie.terminal_indices
        head = trie.head
        eto = trie.edge_to
        enext = trie.edge_next
        echar = trie.edge_char
        max_depth = trie.max_depth
        trie_nodes_total = trie.node_count
        budget = INF if max_cost is None else max_cost

        dist: dict[tuple[int, int], int] = {(0, 0): 0}
        heap: list[tuple[int, int, int]] = [(0, 0, 0)]
        pushed = 1
        popped = 0
        best = INF
        pruned = 0
        # Ambiguity is counted over distinct *credentials* (tokens), never over
        # raw trie entries: the same credential reachable twice is not a tie.
        accepted: dict[str, Credential] = {}
        visited_nodes: set[int] = set()

        def relax(i: int, node: int, cost: int) -> None:
            nonlocal pushed, pruned
            if cost > budget:
                pruned += 1
                return
            # Feasibility prune: the remaining observed suffix can only be
            # consumed by matching/confusing against the deepest path below
            # this node; if it cannot fit, no legal reading exists here.
            if n - i > max_depth[node]:
                pruned += 1
                return
            key = (i, node)
            if cost < dist.get(key, INF):
                dist[key] = cost
                heapq.heappush(heap, (cost, i, node))
                pushed += 1

        while heap:
            cost, i, node = heapq.heappop(heap)
            if cost > best:
                break
            key = (i, node)
            if cost > dist.get(key, INF):
                continue
            popped += 1
            visited_nodes.add(node)

            if i == n:
                for idx in terminals(node):
                    cred = creds[idx]
                    if not (
                        cred.active_at(now)
                        and cred.in_scope(desk, issue_round, recipient)
                    ):
                        continue
                    if cost < best:
                        best = cost
                        accepted = {cred.token: cred}
                    elif cost == best:
                        accepted.setdefault(cred.token, cred)
                # After the observed string is fully consumed only omissions
                # remain possible: keep walking down the trie.
                edge = head[node]
                while edge != -1:
                    relax(n, eto[edge], cost + om)
                    edge = enext[edge]
                continue

            x = observed[i]
            nxt = i + 1
            trans_ok = nxt < n
            a = x
            b = observed[nxt] if trans_ok else ""
            edge = head[node]
            while edge != -1:
                child = eto[edge]
                ch = chr(echar[edge])
                sc = sub(x, ch)
                if sc is not None:
                    relax(nxt, child, cost + sc)
                relax(i, child, cost + om)
                if trans_ok and ch == b:
                    sub_edge = head[child]
                    while sub_edge != -1:
                        if echar[sub_edge] == ord(a):
                            relax(i + 2, eto[sub_edge], cost + tr)
                        sub_edge = enext[sub_edge]
                edge = enext[edge]

        stats = SearchStats(
            observed_length=n,
            states_pushed=pushed,
            states_popped=popped,
            trie_nodes_visited=len(visited_nodes),
            trie_nodes_total=trie_nodes_total,
            best_cost=None if best == INF else int(best),
            accepted_credentials=len(accepted),
            pruned_states=pruned,
        )
        if best == INF:
            return SolveNotFound(stats=stats)
        if len(accepted) > 1:
            return SolveAmbiguous(STATUS_AMBIGUOUS, int(best), len(accepted), stats)
        (cred,) = accepted.values()
        return SolveOk(STATUS_OK, cred, int(best), stats)


class Codebook:
    """Immutable, validated set of credentials compiled for searching."""

    __slots__ = ("codebook_id", "_credentials", "_resolver")

    def __init__(self, codebook_id: str, credentials: Iterable[Credential]) -> None:
        if not isinstance(codebook_id, str) or not codebook_id:
            raise ValueError("codebook_id must be a non-empty str")
        rows = tuple(credentials)
        seen: set[str] = set()
        for cred in rows:
            if not isinstance(cred, Credential):
                raise TypeError("codebook rows must be Credential instances")
            if cred.token in seen:
                raise ValueError(f"duplicate token {cred.token!r} in codebook")
            seen.add(cred.token)
        self.codebook_id = codebook_id
        self._credentials = rows
        self._resolver = PairingResolver(rows)

    @property
    def credentials(self) -> tuple[Credential, ...]:
        return self._credentials

    @property
    def resolver(self) -> PairingResolver:
        return self._resolver

    def resolve(self, observed: str, **context: object) -> SolveResult:
        return self._resolver.resolve(observed, **context)  # type: ignore[arg-type]

    def __len__(self) -> int:
        return len(self._credentials)


def resolve(
    codebook: Codebook,
    observed: str,
    *,
    desk: str,
    issue_round: int,
    recipient: str,
    now: int,
) -> SolveResult:
    """Module-level convenience wrapper around :meth:`Codebook.resolve`."""

    return codebook.resolve(
        observed,
        desk=desk,
        issue_round=issue_round,
        recipient=recipient,
        now=now,
    )
