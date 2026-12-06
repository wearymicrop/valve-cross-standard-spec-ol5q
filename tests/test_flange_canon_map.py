"""Unit tests for flange_canon_map Tarjan SCC cycle detection and alias resolution."""

from __future__ import annotations

import unittest

from valve_spec_query.core.wal_vault import ValveSpecError
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService


class TestFlangeCanonMap(unittest.TestCase):
    """Verify Tarjan SCC cycle detection, deterministic cycle breaking, and resolution."""

    def setUp(self) -> None:
        self.svc = FlangeCanonService()

    def test_tarjan_detects_three_node_alias_cycle(self) -> None:
        """Detect A -> B -> C -> A alias cycle and raise explicit ValveSpecError."""
        cyclic_edges = (
            AliasEdge("PN20", "Class150", "PRESSURE", "ASME", 0.9),
            AliasEdge("Class150", "150LB", "PRESSURE", "ASME", 0.8),
            AliasEdge("150LB", "PN20", "PRESSURE", "ASME", 0.5),
        )
        diags = self.svc.inspect_cycles(cyclic_edges)
        self.assertEqual(len(diags), 1)
        self.assertEqual(set(diags[0].cycle_nodes), {"150LB", "Class150", "PN20"})
        self.assertEqual(diags[0].broken_edge, ("150LB", "PN20"))
        with self.assertRaises(ValveSpecError) as ctx:
            self.svc.assert_acyclic(cyclic_edges)
        self.assertEqual(ctx.exception.code, "ALIAS_DEPENDENCY_CYCLE")

    def test_tarjan_detects_self_loop_cycle(self) -> None:
        """Self-referential bidirectional/weighted edge triggers SELF_ALIAS_CYCLE."""
        edges = (AliasEdge("RF", "RF", "FLANGE", "HG/T", 0.8, bidirectional=True),)
        diags = self.svc.inspect_cycles(edges)
        self.assertEqual(len(diags), 1)
        self.assertEqual(diags[0].reason_code, "SELF_ALIAS_CYCLE")

    def test_acyclic_default_graph_passes_and_resolves_diameter(self) -> None:
        """Verify default GB/T + ASME alias graph is cycle-free and maps 2 inch to DN50."""
        self.assertEqual(self.svc.inspect_cycles(), [])
        res = self.svc.resolve('2"')
        self.assertEqual(res.canonical_term, "DN50")
        self.assertEqual(res.conversion_hops, 1)
        self.assertIn("DN50", res.equivalents)

    def test_class_to_pn_and_flange_cjk_resolution(self) -> None:
        """Verify Class150 -> PN20 and CJK flange terms resolve canonically."""
        p_res = self.svc.resolve("Class150")
        f_res = self.svc.resolve("突面")
        self.assertEqual(p_res.canonical_term, "PN20")
        self.assertEqual(f_res.canonical_term, "FLANGE_RF")

    def test_order_invariance_under_shuffled_edges(self) -> None:
        """Verify edge insertion order does not alter Tarjan cycle breaking or resolution."""
        edges_a = [
            AliasEdge("A", "B", "PRESSURE", "GB/T", 0.9),
            AliasEdge("B", "C", "PRESSURE", "ASME", 0.8),
            AliasEdge("C", "A", "PRESSURE", "DIN", 0.4),
        ]
        edges_b = list(reversed(edges_a))
        svc_a = FlangeCanonService(edges_a)
        svc_b = FlangeCanonService(edges_b)
        self.assertEqual(svc_a.inspect_cycles(), svc_b.inspect_cycles())
        self.assertEqual(svc_a.resolve("A").canonical_term, svc_b.resolve("A").canonical_term)

    def test_batch_resolution_and_scc_partition(self) -> None:
        """Verify resolve_batch and verify_scc_partition return consistent results."""
        batch = self.svc.resolve_batch(['4"', "Class300", "环连接"])
        self.assertEqual([r.canonical_term for r in batch], ["DN100", "PN50", "FLANGE_RTJ"])
        sccs = self.svc.verify_scc_partition(
            [
                AliasEdge("X", "Y", "DIAMETER", "GB/T", 1.0),
                AliasEdge("Y", "X", "DIAMETER", "GB/T", 0.7),
                AliasEdge("Z", "W", "DIAMETER", "GB/T", 1.0),
            ]
        )
        self.assertIn(["X", "Y"], sccs)


if __name__ == "__main__":
    unittest.main()
