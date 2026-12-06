"""Tarjan SCC cycle detection and canonical equivalence graph solver."""

from __future__ import annotations

from collections import defaultdict, deque

from .contracts import AliasEdge, CanonResolution, CycleDiagnostic

DEFAULT_SPEC_EDGES: tuple[AliasEdge, ...] = (
    AliasEdge('0.5"', "DN15", "DIAMETER", "GB/T", 1.0),
    AliasEdge('0.75"', "DN20", "DIAMETER", "GB/T", 1.0),
    AliasEdge('1"', "DN25", "DIAMETER", "GB/T", 1.0),
    AliasEdge('1.5"', "DN40", "DIAMETER", "GB/T", 1.0),
    AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),
    AliasEdge('2.5"', "DN65", "DIAMETER", "GB/T", 1.0),
    AliasEdge('3"', "DN80", "DIAMETER", "GB/T", 1.0),
    AliasEdge('4"', "DN100", "DIAMETER", "GB/T", 1.0),
    AliasEdge('6"', "DN150", "DIAMETER", "GB/T", 1.0),
    AliasEdge('8"', "DN200", "DIAMETER", "GB/T", 1.0),
    AliasEdge('10"', "DN250", "DIAMETER", "GB/T", 1.0),
    AliasEdge('12"', "DN300", "DIAMETER", "GB/T", 1.0),
    AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),
    AliasEdge("Class300", "PN50", "PRESSURE", "ASME", 0.96),
    AliasEdge("Class600", "PN110", "PRESSURE", "ASME", 0.96),
    AliasEdge("Class900", "PN150", "PRESSURE", "ASME", 0.96),
    AliasEdge("PN16", "PN16", "PRESSURE", "GB/T", 1.0),
    AliasEdge("PN25", "PN25", "PRESSURE", "GB/T", 1.0),
    AliasEdge("PN40", "PN40", "PRESSURE", "GB/T", 1.0),
    AliasEdge("突面", "FLANGE_RF", "FLANGE", "HG/T", 1.0),
    AliasEdge("全平面", "FLANGE_FF", "FLANGE", "HG/T", 1.0),
    AliasEdge("环连接", "FLANGE_RTJ", "FLANGE", "HG/T", 1.0),
    AliasEdge("凹凸面", "FLANGE_FM", "FLANGE", "HG/T", 1.0),
)


def find_sccs(adjacency: dict[str, list[str]]) -> list[list[str]]:
    """Run Tarjan strongly connected components algorithm on a directed graph."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    all_nodes = sorted(set(adjacency.keys()) | {dst for dsts in adjacency.values() for dst in dsts})

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for neighbor in sorted(adjacency.get(node, [])):
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])

        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            sccs.append(sorted(component))

    for root in all_nodes:
        if root not in indices:
            strongconnect(root)
    return sccs


class AliasEquivalenceGraph:
    """Directed alias graph solver with deterministic cycle breaking and BFS resolution."""

    def __init__(self, edges: tuple[AliasEdge, ...] | list[AliasEdge] | None = None) -> None:
        raw_edges = list(edges) if edges is not None else list(DEFAULT_SPEC_EDGES)
        self.edges = sorted(raw_edges, key=lambda e: (e.src_term, e.dst_term, e.standard_system))
        self.adj: dict[str, list[AliasEdge]] = defaultdict(list)
        self.cycles: list[CycleDiagnostic] = []
        self._build_acyclic_graph()

    def _build_acyclic_graph(self) -> None:
        raw_adj: dict[str, list[str]] = defaultdict(list)
        edge_lookup: dict[tuple[str, str], AliasEdge] = {}
        for edge in self.edges:
            if edge.src_term == edge.dst_term:
                if edge.weight < 1.0 or edge.bidirectional:
                    self.cycles.append(
                        CycleDiagnostic(
                            cycle_nodes=(edge.src_term,),
                            broken_edge=(edge.src_term, edge.dst_term),
                            reason_code="SELF_ALIAS_CYCLE",
                        )
                    )
                continue
            raw_adj[edge.src_term].append(edge.dst_term)
            edge_lookup[(edge.src_term, edge.dst_term)] = edge

        sccs = find_sccs(raw_adj)
        broken_pairs: set[tuple[str, str]] = set()
        for comp in sccs:
            if len(comp) <= 1:
                continue
            comp_set = set(comp)
            comp_edges = [
                edge_lookup[(u, v)]
                for u in comp
                for v in raw_adj.get(u, [])
                if v in comp_set and (u, v) in edge_lookup
            ]
            if not comp_edges:
                continue
            # Break the lowest-weight edge (tie-break deterministically by reverse lex pair)
            weakest = min(comp_edges, key=lambda e: (e.weight, -ord(e.src_term[0]), e.src_term, e.dst_term))
            broken_pairs.add((weakest.src_term, weakest.dst_term))
            self.cycles.append(
                CycleDiagnostic(
                    cycle_nodes=tuple(comp),
                    broken_edge=(weakest.src_term, weakest.dst_term),
                    reason_code="ALIAS_DEPENDENCY_CYCLE",
                )
            )

        for edge in self.edges:
            if edge.src_term == edge.dst_term:
                continue
            if (edge.src_term, edge.dst_term) in broken_pairs:
                continue
            self.adj[edge.src_term].append(edge)

    def has_cycles(self) -> bool:
        """Return True if any non-trivial alias cycle or self-loop was detected."""
        return len(self.cycles) > 0

    def resolve_term(self, term: str, standard_priority: tuple[str, ...] = ("GB/T", "HG/T", "ASME", "API", "DIN")) -> CanonResolution:
        """Resolve a valve term to its canonical target and reachable equivalents."""
        prio_rank = {std: idx for idx, std in enumerate(standard_priority)}
        visited: dict[str, int] = {term: 0}
        queue: deque[tuple[str, int]] = deque([(term, 0)])
        best_std = "GB/T"
        best_target = term
        max_hops = 0

        while queue:
            curr, hops = queue.popleft()
            max_hops = max(max_hops, hops)
            for edge in self.adj.get(curr, []):
                if edge.dst_term not in visited:
                    visited[edge.dst_term] = hops + 1
                    queue.append((edge.dst_term, hops + 1))
                    curr_rank = prio_rank.get(edge.standard_system, 99)
                    best_rank = prio_rank.get(best_std, 99)
                    if hops + 1 >= max_hops or curr_rank < best_rank:
                        best_target = edge.dst_term
                        best_std = edge.standard_system

        # If terminal sink exists in visited with max distance, prefer deterministic sink
        sinks = [node for node in visited if not self.adj.get(node)]
        if sinks:
            best_target = sorted(sinks, key=lambda n: (-visited[n], n))[0]
        equivalents = tuple(sorted(visited.keys()))
        return CanonResolution(
            query_term=term,
            canonical_term=best_target,
            standard_system=best_std,
            equivalents=equivalents,
            conversion_hops=visited.get(best_target, 0),
            cycles_detected=tuple(self.cycles),
        )
