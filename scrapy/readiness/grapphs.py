"""Minimal directed-graph port used by the readiness framework.

This is an intentionally narrow Python port of the ``grapphs`` directed-graph
subset needed by :mod:`scrapy.readiness`. It only supports request-scoped
readiness DAGs:

* adjacency-list storage
* root-node discovery
* outgoing-edge traversal and reverse dependency lookup
* cycle detection
* breadth-first traversal of dependents

Anything beyond that is deliberately out of scope.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterable, Iterator
from typing import Generic, Optional, TypeVar

TVertex = TypeVar("TVertex")
TEdge = TypeVar("TEdge")
TIndex = TypeVar("TIndex")

__all__ = [
    "Graph",
    "AdjacencyList",
    "AdjacencyNode",
    "breadth_first_dependents",
    "has_cycle",
]


class Graph(ABC, Generic[TVertex, TEdge, TIndex]):
    """Typed directed-graph interface.

    Only the operations required by the readiness evaluator are exposed.
    """

    @abstractmethod
    def add_vertex(self, index: TIndex, vertex: TVertex) -> TIndex:
        """Store ``vertex`` under ``index`` and return ``index``."""

    @abstractmethod
    def vertex(self, index: TIndex) -> Optional[TVertex]:
        """Return the vertex stored under ``index``, or ``None``."""

    @abstractmethod
    def connect(self, from_idx: TIndex, to_idx: TIndex, edge: TEdge) -> None:
        """Create a directed edge ``from_idx -> to_idx`` carrying ``edge``."""

    @abstractmethod
    def edges_from(self, index: TIndex) -> Iterable[tuple[TIndex, TEdge]]:
        """Yield ``(neighbor, edge)`` pairs for outgoing edges of ``index``."""

    @abstractmethod
    def incoming(self, index: TIndex) -> Iterable[tuple[TIndex, TEdge]]:
        """Yield ``(source, edge)`` pairs for incoming edges of ``index``."""

    @abstractmethod
    def indices(self) -> Iterable[TIndex]:
        """Yield every vertex index stored in the graph."""

    @abstractmethod
    def roots(self) -> Iterable[TIndex]:
        """Yield indices that have no incoming edges."""

    @abstractmethod
    def has_cycle(self) -> bool:
        """Return ``True`` if the graph contains a directed cycle."""


class AdjacencyNode(Generic[TVertex, TEdge, TIndex]):
    """A single vertex plus its outgoing/incoming adjacency maps."""

    __slots__ = ("data", "outgoing", "incoming")

    def __init__(self, data: TVertex) -> None:
        self.data = data
        self.outgoing: dict[TIndex, TEdge] = {}
        self.incoming: dict[TIndex, TEdge] = {}


class AdjacencyList(Graph[TVertex, TEdge, TIndex]):
    """Dictionary-backed adjacency-list graph.

    Readiness DAGs are small, sparse, and frequently keyed by string ids, so
    sparse dict storage is the natural fit.
    """

    def __init__(self) -> None:
        self._nodes: dict[TIndex, AdjacencyNode[TVertex, TEdge, TIndex]] = {}

    def __contains__(self, index: object) -> bool:
        return index in self._nodes

    def __len__(self) -> int:
        return len(self._nodes)

    def __iter__(self) -> Iterator[TIndex]:
        return iter(self._nodes)

    def add_vertex(self, index: TIndex, vertex: TVertex) -> TIndex:
        if index in self._nodes:
            raise ValueError(f"duplicate vertex index: {index!r}")
        self._nodes[index] = AdjacencyNode(vertex)
        return index

    def vertex(self, index: TIndex) -> Optional[TVertex]:
        node = self._nodes.get(index)
        return node.data if node is not None else None

    def connect(self, from_idx: TIndex, to_idx: TIndex, edge: TEdge) -> None:
        if from_idx not in self._nodes:
            raise KeyError(f"unknown source vertex: {from_idx!r}")
        if to_idx not in self._nodes:
            raise KeyError(f"unknown target vertex: {to_idx!r}")
        self._nodes[from_idx].outgoing[to_idx] = edge
        self._nodes[to_idx].incoming[from_idx] = edge

    def edges_from(self, index: TIndex) -> Iterable[tuple[TIndex, TEdge]]:
        node = self._nodes.get(index)
        if node is None:
            return []
        return list(node.outgoing.items())

    def incoming(self, index: TIndex) -> Iterable[tuple[TIndex, TEdge]]:
        node = self._nodes.get(index)
        if node is None:
            return []
        return list(node.incoming.items())

    def indices(self) -> Iterable[TIndex]:
        return list(self._nodes.keys())

    def roots(self) -> Iterable[TIndex]:
        return [index for index, node in self._nodes.items() if not node.incoming]

    def has_cycle(self) -> bool:
        return has_cycle(self)


def breadth_first_dependents(
    graph: Graph[TVertex, TEdge, TIndex], start_point: TIndex
) -> Iterator[tuple[TIndex, TIndex, TEdge]]:
    """Yield ``(current, neighbor, edge)`` triples reachable from ``start_point``.

    Traversal follows outgoing edges breadth-first. Each edge is yielded once.
    """
    visited = {start_point}
    queue: deque[TIndex] = deque([start_point])

    while queue:
        current = queue.popleft()
        for neighbor, edge in graph.edges_from(current):
            yield current, neighbor, edge
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)


def has_cycle(graph: Graph[TVertex, TEdge, TIndex]) -> bool:
    """Detect a directed cycle via Kahn-style indegree reduction.

    Sufficient for readiness DAG compilation: if every vertex can be removed
    by repeatedly stripping zero-indegree vertices, the graph is acyclic.
    """
    indegree: dict[TIndex, int] = {}
    for index in graph.indices():
        indegree[index] = sum(1 for _ in graph.incoming(index))

    queue: deque[TIndex] = deque(idx for idx, deg in indegree.items() if deg == 0)
    resolved = 0

    while queue:
        current = queue.popleft()
        resolved += 1
        for neighbor, _edge in graph.edges_from(current):
            indegree[neighbor] -= 1
            if indegree[neighbor] == 0:
                queue.append(neighbor)

    return resolved != len(indegree)
