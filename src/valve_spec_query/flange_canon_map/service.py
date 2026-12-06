"""Service facade for GB/ASME flange & nominal diameter canonical mapping."""

from __future__ import annotations

from typing import Sequence

from valve_spec_query.core.wal_vault import ValveSpecError

from .contracts import AliasEdge, CanonResolution, CycleDiagnostic
from .tarjan_equiv import AliasEquivalenceGraph, DEFAULT_SPEC_EDGES, find_sccs


class FlangeCanonService:
    """Service resolving DN/inch/PN/Class aliases with cycle verification."""

    def __init__(self, edges: Sequence[AliasEdge] | None = None) -> None:
        self._graph = AliasEquivalenceGraph(tuple(edges) if edges is not None else DEFAULT_SPEC_EDGES)

    def inspect_cycles(self, edges: Sequence[AliasEdge] | None = None) -> list[CycleDiagnostic]:
        """Detect strongly connected alias cycles without crashing on cyclic inputs."""
        target = AliasEquivalenceGraph(tuple(edges)) if edges is not None else self._graph
        return list(target.cycles)

    def assert_acyclic(self, edges: Sequence[AliasEdge]) -> None:
        """Raise ValveSpecError(ALIAS_DEPENDENCY_CYCLE) when an alias rule set contains a cycle."""
        graph = AliasEquivalenceGraph(tuple(edges))
        if graph.has_cycles():
            first = graph.cycles[0]
            raise ValveSpecError(
                first.reason_code,
                f"Detected circular alias dependency: {' -> '.join(first.cycle_nodes)}",
                detail={"cycles": [c.to_dict() for c in graph.cycles]},
            )

    def resolve(self, term: str) -> CanonResolution:
        """Resolve a single term into its canonical valve specification form."""
        return self._graph.resolve_term(term)

    def resolve_batch(self, terms: Sequence[str]) -> list[CanonResolution]:
        """Resolve a sequence of specification terms deterministically."""
        return [self._graph.resolve_term(t) for t in terms]

    def verify_scc_partition(self, edges: Sequence[AliasEdge]) -> list[list[str]]:
        """Expose raw Tarjan SCC components for external inspection or testing."""
        adj: dict[str, list[str]] = {}
        for edge in edges:
            adj.setdefault(edge.src_term, []).append(edge.dst_term)
        return find_sccs(adj)
