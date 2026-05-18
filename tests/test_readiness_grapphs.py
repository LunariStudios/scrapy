"""Unit tests for the minimal grapphs directed-graph port."""

import pytest

from scrapy.readiness.grapphs import (
    AdjacencyList,
    breadth_first_dependents,
    has_cycle,
)


def _diamond():
    """a -> b, a -> c, b -> d, c -> d."""
    g = AdjacencyList()
    for name in ("a", "b", "c", "d"):
        g.add_vertex(name, {"name": name})
    g.connect("a", "b", "ab")
    g.connect("a", "c", "ac")
    g.connect("b", "d", "bd")
    g.connect("c", "d", "cd")
    return g


def test_stores_vertices_and_edges():
    g = _diamond()
    assert len(g) == 4
    assert g.vertex("a") == {"name": "a"}
    assert g.vertex("missing") is None
    assert dict(g.edges_from("a")) == {"b": "ab", "c": "ac"}
    assert dict(g.incoming("d")) == {"b": "bd", "c": "cd"}


def test_add_duplicate_vertex_rejected():
    g = AdjacencyList()
    g.add_vertex("x", 1)
    with pytest.raises(ValueError):
        g.add_vertex("x", 2)


def test_connect_unknown_vertex_rejected():
    g = AdjacencyList()
    g.add_vertex("x", 1)
    with pytest.raises(KeyError):
        g.connect("x", "y", None)


def test_roots_are_vertices_without_incoming_edges():
    g = _diamond()
    assert list(g.roots()) == ["a"]


def test_breadth_first_dependents_visits_each_edge_once():
    g = _diamond()
    edges = [(c, n, e) for c, n, e in breadth_first_dependents(g, "a")]
    assert ("a", "b", "ab") in edges
    assert ("a", "c", "ac") in edges
    assert ("b", "d", "bd") in edges
    assert ("c", "d", "cd") in edges
    assert len(edges) == 4


def test_acyclic_graph_has_no_cycle():
    assert has_cycle(_diamond()) is False
    assert _diamond().has_cycle() is False


def test_cycle_is_detected():
    g = AdjacencyList()
    for name in ("a", "b", "c"):
        g.add_vertex(name, name)
    g.connect("a", "b", None)
    g.connect("b", "c", None)
    g.connect("c", "a", None)
    assert g.has_cycle() is True


def test_self_loop_is_a_cycle():
    g = AdjacencyList()
    g.add_vertex("a", "a")
    g.connect("a", "a", None)
    assert g.has_cycle() is True


def test_empty_graph_is_acyclic():
    assert AdjacencyList().has_cycle() is False
