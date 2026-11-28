"""Local acceptance harness: exhaustive completeness + 200k prefix pruning.

Run from the repository root::

    python -m acceptance.harness

Two independent checks:

1. **Short-word exhaustive completeness.**  For a small hand-built codebook and
   a tiny alphabet, every observed string up to length ``L`` is enumerated.
   The search's (status, min cost) must match brute force over *all* candidate
   codes, for several rule/cost configurations.  This proves the trie search
   does not miss legal readings (including zero-cost confusions) or mislabel a
   tie as a unique match.

2. **200k-code prefix pruning.**  A deterministic synthetic book of 200,000
   twelve-glyph codes is built, then a mixed query set (exact, mutated,
   ambiguous, absent, truncated) is resolved under an explicit cost budget.
   The harness reports per-query visited-node counts, the fraction of trie
   nodes touched, and peak memory (``tracemalloc``), written to
   ``artifacts/acceptance.json`` and printed as a table.

Nothing is uploaded; all data is fictional.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import random
import sys
import time
import tracemalloc
from dataclasses import asdict, dataclass
from pathlib import Path

from pairing.codebook import Credential, PairingResolver, valuation_cost
from pairing.rules import EditRules

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "artifacts"


# ---------------------------------------------------------------------------
# 1. short-word exhaustive completeness
# ---------------------------------------------------------------------------
def brute_cost(observed: str, code: str, rules: EditRules) -> int | None:
    """Exhaustive memoised enumeration of every legal rule sequence."""

    from functools import lru_cache

    n = len(observed)
    m = len(code)
    inf = 10**9

    @lru_cache(maxsize=None)
    def go(i: int, j: int) -> int:
        if i == n and j == m:
            return 0
        best = inf
        if j < m:  # omit canonical[j]
            best = min(best, rules.omission_cost + go(i, j + 1))
        if i < n and j < m:
            sc = rules.sub_cost(observed[i], code[j])
            if sc is not None:
                best = min(best, sc + go(i + 1, j + 1))
        if (
            i + 1 < n
            and j + 1 < m
            and observed[i] == code[j + 1]
            and observed[i + 1] == code[j]
        ):
            best = min(best, rules.transposition_cost + go(i + 2, j + 2))
        return best

    value = go(0, 0)
    return None if value >= inf else value


@dataclass
class ExhaustiveReport:
    alphabet: str
    max_length: int
    rule_set: str
    strings_checked: int
    mismatches: int
    examples: list[str]


def exhaustive_completeness(max_length: int = 5) -> list[ExhaustiveReport]:
    # Codes chosen so that zero-cost confusions, omissions and transpositions
    # all collide across *different* credentials.
    codes = ["0O1", "OO0", "1I", "S5S", "0O1S", "O01", "2Z", "Z2"]
    alphabet = "01OS2Z"
    rule_sets = {
        "default": EditRules(
            confusion_cost=0, omission_cost=2, transposition_cost=2
        ),
        "strict": EditRules(confusion_cost=1, omission_cost=1, transposition_cost=1),
        "free-omission": EditRules(
            confusion_cost=0, omission_cost=0, transposition_cost=3
        ),
    }
    reports: list[ExhaustiveReport] = []
    for name, rules in rule_sets.items():
        creds = [
            Credential(
                token=f"t{i}",
                device_id=f"dev-{i}",
                code=code,
                desk="desk",
                issue_round=1,
                recipient="tech",
                valid_from=0,
                valid_until=10**9,
            )
            for i, code in enumerate(codes)
        ]
        resolver = PairingResolver(creds, rules)
        mismatches = 0
        examples: list[str] = []
        checked = 0
        for length in range(0, max_length + 1):
            for tup in itertools.product(alphabet, repeat=length):
                observed = "".join(tup)
                checked += 1
                costs = [
                    (brute_cost(observed, code, rules), code) for code in codes
                ]
                finite = [(c, code) for c, code in costs if c is not None]
                expected_best = min((c for c, _ in finite), default=None)
                result = resolver.resolve(
                    observed,
                    desk="desk",
                    issue_round=1,
                    recipient="tech",
                    now=0,
                )
                if expected_best is None:
                    ok = result.status == "not_found"
                    actual = result.status
                else:
                    winning_codes = {
                        code for c, code in finite if c == expected_best
                    }
                    if len(winning_codes) > 1:
                        ok = result.status == "ambiguous" and result.cost == expected_best
                        actual = f"{result.status}@{getattr(result, 'cost', None)}"
                    else:
                        (only,) = winning_codes
                        ok = (
                            result.status == "ok"
                            and result.cost == expected_best
                            and result.credential.code == only
                        )
                        actual = f"{result.status}@{getattr(result, 'cost', None)}"
                if not ok:
                    mismatches += 1
                    if len(examples) < 8:
                        examples.append(
                            f"{observed!r}: expected_best={expected_best} "
                            f"got={actual}"
                        )
        reports.append(
            ExhaustiveReport(
                alphabet=alphabet,
                max_length=max_length,
                rule_set=name,
                strings_checked=checked,
                mismatches=mismatches,
                examples=examples,
            )
        )
    return reports


# ---------------------------------------------------------------------------
# 2. 200k synthetic book + prefix pruning
# ---------------------------------------------------------------------------
SYNTHETIC_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRS"
CODE_LENGTH = 12


def make_synthetic_book(count: int, seed: int = 20261129):
    rng = random.Random(seed)
    seen: set[str] = set()
    creds: list[Credential] = []
    while len(creds) < count:
        code = "".join(rng.choice(SYNTHETIC_ALPHABET) for _ in range(CODE_LENGTH))
        if code in seen:
            continue
        seen.add(code)
        idx = len(creds)
        # Mirror a real round: most codes on desk-a round 3, some retired.
        desk = "desk-a"
        issue_round = 3
        recipient = "tech-07"
        valid_from = 0
        valid_until = 10**9
        if idx % 97 == 0:
            desk = "desk-b"
        if idx % 89 == 0:
            issue_round = 2
        if idx % 83 == 0:
            recipient = "tech-11"
        creds.append(
            Credential(
                token=f"syn-{idx:06d}",
                device_id=f"DEV-{idx:06d}",
                code=code,
                desk=desk,
                issue_round=issue_round,
                recipient=recipient,
                valid_from=valid_from,
                valid_until=valid_until,
            )
        )
    return creds


def mutate(code: str, rng: random.Random) -> str:
    """Apply one legal error to a code, to produce a plausible transcription.

    Guarantees the result differs from ``code`` so every mutated query is a
    non-trivial correction (not an exact hit by accident).
    """

    kind = rng.choice(("confuse", "omit", "transpose"))
    if kind == "confuse":
        swap = {"0": "O", "O": "0", "1": "I", "I": "1", "2": "Z", "Z": "2",
                "5": "S", "S": "5", "6": "G", "G": "6", "8": "B", "B": "8",
                "9": "q", "q": "9"}
        positions = [i for i, ch in enumerate(code) if ch in swap]
        if positions:
            pos = rng.choice(positions)
            return code[:pos] + swap[code[pos]] + code[pos + 1 :]
        kind = "omit"
    if kind == "omit":
        pos = rng.randrange(len(code))
        return code[:pos] + code[pos + 1 :]
    candidates = [
        i for i in range(len(code) - 1) if code[i] != code[i + 1]
    ]
    if not candidates:
        pos = rng.randrange(len(code))
        return code[:pos] + code[pos + 1 :]
    pos = rng.choice(candidates)
    return code[:pos] + code[pos + 1] + code[pos] + code[pos + 2 :]


@dataclass
class QueryReport:
    label: str
    query: str
    status: str
    cost: int | None
    visited: int
    total_nodes: int
    coverage: float
    pruned: int
    elapsed_ms: float


@dataclass
class PruningReport:
    book_size: int
    code_length: int
    seed: int
    build_seconds: float
    nodes: int
    edges: int
    peak_memory_mb: float
    budget: int
    queries: list[QueryReport]


def synthetic_pruning(count: int = 200_000, seed: int = 20261129) -> PruningReport:
    # Timing is measured on a clean, untraced build; tracemalloc's per-allocation
    # hooks would otherwise dominate the wall-clock figure.
    t0 = time.perf_counter()
    clean_creds = make_synthetic_book(count, seed)
    clean_resolver = PairingResolver(clean_creds)
    _ = clean_resolver.trie.max_depth
    build_seconds = time.perf_counter() - t0
    del clean_resolver, clean_creds

    # Separate instrumented pass for a trustworthy allocation peak.  The clean
    # book above is released first so its pages are not counted here.
    tracemalloc.start()
    creds = make_synthetic_book(count, seed)
    resolver = PairingResolver(creds)
    _ = resolver.trie.max_depth

    # In-scope credentials for the query context (desk-a / round 3 / tech-07).
    in_scope = [
        c
        for c in creds
        if c.desk == "desk-a" and c.issue_round == 3 and c.recipient == "tech-07"
    ]

    rng = random.Random(seed ^ 0x5EED)
    budget = 8
    specs: list[tuple[str, str]] = [
        ("exact", in_scope[0].code),
        ("exact", in_scope[len(in_scope) // 2].code),
    ]
    for base in (in_scope[1], in_scope[len(in_scope) // 3], in_scope[-1]):
        mutated = mutate(base.code, rng)
        if mutated != base.code:
            specs.append(("mutated", mutated))
    # Truncated: forces the search through a broad prefix of the trie.
    specs.append(("truncated", in_scope[7].code[:6]))
    specs.append(("absent", "ZZZZZZZZZZZZ"))
    specs.append(("empty", ""))

    queries: list[QueryReport] = []
    for label, query in specs:
        t = time.perf_counter()
        result = resolver.resolve(
            query,
            desk="desk-a",
            issue_round=3,
            recipient="tech-07",
            now=500,
            max_cost=budget,
        )
        elapsed = (time.perf_counter() - t) * 1000.0
        stats = result.stats
        coverage = (
            stats.trie_nodes_visited / stats.trie_nodes_total
            if stats.trie_nodes_total
            else 0.0
        )
        queries.append(
            QueryReport(
                label=label,
                query=query,
                status=result.status,
                cost=getattr(result, "cost", None),
                visited=stats.trie_nodes_visited,
                total_nodes=stats.trie_nodes_total,
                coverage=coverage,
                pruned=stats.pruned_states,
                elapsed_ms=elapsed,
            )
        )

    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return PruningReport(
        book_size=count,
        code_length=CODE_LENGTH,
        seed=seed,
        build_seconds=build_seconds,
        nodes=resolver.trie.node_count,
        edges=resolver.trie.edge_count,
        peak_memory_mb=peak / (1024 * 1024),
        budget=budget,
        queries=queries,
    )


# ---------------------------------------------------------------------------
# 3. acceptance input fixture (synthetic, mirrors tests/test_fixture.py)
# ---------------------------------------------------------------------------
@dataclass
class FixtureCheck:
    synthetic: bool
    event_count: int
    unique_ids: int
    all_training: bool
    sha256: str


def check_fixture() -> FixtureCheck:
    raw = (ROOT / "fixture.json").read_bytes()
    value = json.loads(raw.decode("utf-8"))
    events = value["events"]
    ids = [row["id"] for row in events]
    return FixtureCheck(
        synthetic=value["synthetic"] is True,
        event_count=len(events),
        unique_ids=len(set(ids)),
        all_training=all(
            row["kind"] and row["organization"] == "training" for row in events
        ),
        sha256=hashlib.sha256(raw).hexdigest()[:16],
    )


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    no_synthetic = "--no-synthetic" in argv

    print("== fixture ==")
    fixture = check_fixture()
    print(json.dumps(asdict(fixture), ensure_ascii=False, indent=2))

    print("\n== exhaustive completeness (short words) ==")
    exhaustive = exhaustive_completeness(max_length=5)
    table = []
    for report in exhaustive:
        table.append(asdict(report))
        print(
            f"{report.rule_set:14s} strings={report.strings_checked:6d} "
            f"mismatches={report.mismatches}"
        )
        for example in report.examples:
            print(f"    ! {example}")

    pruning = None
    if not no_synthetic:
        print("\n== 200k synthetic book prefix pruning ==")
        pruning = synthetic_pruning()
        print(
            f"build={pruning.build_seconds:.2f}s nodes={pruning.nodes} "
            f"edges={pruning.edges} peak={pruning.peak_memory_mb:.1f}MB "
            f"budget={pruning.budget}"
        )
        header = (
            f"{'label':10s} {'status':10s} {'cost':>4s} "
            f"{'visited':>9s} {'total':>9s} {'cover':>7s} {'pruned':>8s} {'ms':>8s}"
        )
        print(header)
        for q in pruning.queries:
            print(
                f"{q.label:10s} {q.status:10s} {str(q.cost):>4s} "
                f"{q.visited:9d} {q.total_nodes:9d} {q.coverage*100:6.2f}% "
                f"{q.pruned:8d} {q.elapsed_ms:8.2f}"
            )

    ARTIFACTS.mkdir(exist_ok=True)
    payload = {
        "fixture": asdict(fixture),
        "exhaustive": table,
        "pruning": asdict(pruning) if pruning is not None else None,
    }
    out = ARTIFACTS / "acceptance.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {out.relative_to(ROOT)}")

    failed = any(report.mismatches for report in exhaustive)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
