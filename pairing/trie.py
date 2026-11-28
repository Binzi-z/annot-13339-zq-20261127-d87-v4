"""Memory-compact prefix trie over canonical pairing codes.

Codes are ASCII strings.  The trie is stored as flat integer arrays (a
forward-star adjacency list) rather than nested dicts, so a 200k-code synthetic
book stays comfortably in memory.  Children of a node are linked in arbitrary
order; the resolver never depends on sibling order.
"""

from __future__ import annotations

from array import array
from typing import Iterator


class CompactTrie:
    __slots__ = (
        "_head",
        "_eto",
        "_enext",
        "_echar",
        "_terminals",
        "_size",
        "_max_depth",
    )

    def __init__(self) -> None:
        # head[node] = index of first outgoing edge, or -1
        self._head: array = array("i", [-1])
        self._eto: array = array("i")      # edge -> child node
        self._enext: array = array("i")    # edge -> next sibling edge
        self._echar: array = array("B")    # edge -> ASCII byte
        # node -> credential index, or list of indices for a shared code
        self._terminals: dict[int, int | list[int]] = {}
        self._size = 1
        self._max_depth: array | None = None

    # -- construction ---------------------------------------------------
    def add(self, code: str, payload: int) -> None:
        if not code:
            raise ValueError("codes must be non-empty")
        self._max_depth = None
        node = 0
        for ch in code:
            b = ord(ch)
            if b > 0x7F:
                raise ValueError(f"code must be ASCII, got {ch!r}")
            child = self._find(node, b)
            if child < 0:
                child = self._size
                self._size += 1
                self._head.append(-1)
                edge = len(self._eto)
                self._eto.append(child)
                self._enext.append(self._head[node])
                self._echar.append(b)
                self._head[node] = edge
            node = child
        self._attach(node, payload)

    def add_many(self, items: Iterable[tuple[str, int]]) -> None:
        """Bulk-load ``(code, payload)`` pairs in one shared-prefix pass.

        Sorting by code makes consecutive entries share long prefixes; tracking
        the current path lets the builder reuse that prefix instead of re-scanning
        each node's child list.  Linear in total code length.
        """

        ordered = sorted(items, key=lambda item: item[0])
        if not ordered:
            return
        self._max_depth = None
        for code, _ in ordered:
            if not code:
                raise ValueError("codes must be non-empty")
            for ch in code:
                if ord(ch) > 0x7F:
                    raise ValueError(f"code must be ASCII, got {ch!r}")

        # path[d] = node reached after d characters of the previous code.
        path: list[int] = [0]
        prev = ""
        head = self._head
        eto = self._eto
        enext = self._enext
        echar = self._echar
        for code, payload in ordered:
            common = 0
            limit = min(len(prev), len(code))
            while common < limit and code[common] == prev[common]:
                common += 1
            del path[common + 1 :]
            node = path[-1]
            for pos in range(common, len(code)):
                child = self._size
                self._size += 1
                head.append(-1)
                edge = len(eto)
                eto.append(child)
                enext.append(head[node])
                echar.append(ord(code[pos]))
                head[node] = edge
                path.append(child)
                node = child
            self._attach(node, payload)
            prev = code

    def _attach(self, node: int, payload: int) -> None:
        existing = self._terminals.get(node)
        if existing is None:
            self._terminals[node] = payload
        elif isinstance(existing, list):
            existing.append(payload)
        else:
            self._terminals[node] = [existing, payload]

    def finalize(self) -> None:
        """Compute each node's subtree max depth (longest canonical suffix).

        Enables a cheap feasibility prune during search: an observed remainder
        longer than the deepest available suffix can never be read without an
        insertion, which is not a legal rule.
        """

        n = self._size
        max_depth = array("i", [0]) * n
        head = self._head
        eto = self._eto
        enext = self._enext
        # Process nodes in reverse creation order: every child was created
        # after its parent, so children are already resolved.
        for node in range(n - 1, -1, -1):
            edge = head[node]
            best = 0
            while edge != -1:
                candidate = max_depth[eto[edge]] + 1
                if candidate > best:
                    best = candidate
                edge = enext[edge]
            max_depth[node] = best
        self._max_depth = max_depth

    @property
    def max_depth(self) -> array:
        if self._max_depth is None:
            self.finalize()
        assert self._max_depth is not None
        return self._max_depth

    def _find(self, node: int, byte: int) -> int:
        edge = self._head[node]
        eto = self._eto
        enext = self._enext
        echar = self._echar
        while edge != -1:
            if echar[edge] == byte:
                return eto[edge]
            edge = enext[edge]
        return -1

    # -- read-only access used by the searcher --------------------------
    @property
    def node_count(self) -> int:
        return self._size

    @property
    def edge_count(self) -> int:
        return len(self._eto)

    @property
    def head(self) -> array:
        return self._head

    @property
    def edge_to(self) -> array:
        return self._eto

    @property
    def edge_next(self) -> array:
        return self._enext

    @property
    def edge_char(self) -> array:
        return self._echar

    def terminal_indices(self, node: int) -> tuple[int, ...]:
        value = self._terminals.get(node)
        if value is None:
            return ()
        if isinstance(value, list):
            return tuple(value)
        return (value,)

    def is_terminal(self, node: int) -> bool:
        return node in self._terminals

    def children(self, node: int) -> Iterator[tuple[str, int]]:
        edge = self._head[node]
        eto = self._eto
        enext = self._enext
        echar = self._echar
        while edge != -1:
            yield chr(echar[edge]), eto[edge]
            edge = enext[edge]

    def __len__(self) -> int:
        return self._size

    def __repr__(self) -> str:
        return (
            f"CompactTrie(nodes={self._size}, edges={len(self._eto)}, "
            f"terminals={len(self._terminals)})"
        )
