"""Unit tests for overpressure_blocker stability, calibration, and OOD guard."""

from __future__ import annotations

import math
import tempfile
import unittest
from decimal import Decimal, getcontext
from pathlib import Path

from valve_spec_query.core.wal_vault import ValvePolicy, WalVault
from valve_spec_query.overpressure_blocker.safety_calibrator import (
    stable_logsumexp,
    stable_softmax,
)
from valve_spec_query.overpressure_blocker.service import OverpressureBlockerService
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService


class TestOverpressureBlocker(unittest.TestCase):
    """Verify extreme-logit stability, ECE temperature calibration, OOD rejection, and safety blocks."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = WalVault(Path(self.tmp.name) / "safety.sqlite3")
        self.hub = PressureDictHubService(self.vault)
        self.seed = self.hub.ensure_seed_edition()
        self.policy = ValvePolicy(calibration_temperature=1.4, ood_energy_threshold=-2.2)
        self.blocker = OverpressureBlockerService(self.hub, self.policy)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extreme_logits_logsumexp_and_softmax_precision(self) -> None:
        """Logits at +-500 avoid NaN/Inf and match high-precision Decimal reference (<1e-6)."""
        logits = [500.0, 498.5, -500.0, 496.0]
        lse = stable_logsumexp(logits)
        probs = stable_softmax(logits, temperature=1.0)
        self.assertFalse(math.isnan(lse) or math.isinf(lse))
        self.assertTrue(all(not math.isnan(p) and not math.isinf(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

        # High-precision shifted Decimal oracle
        getcontext().prec = 50
        peak = Decimal("500")
        exps = [((Decimal(str(x)) - peak).exp()) for x in logits]
        oracle_lse = float(peak + sum(exps).ln())
        oracle_probs = [float(e / sum(exps)) for e in exps]
        self.assertLess(abs(lse - oracle_lse), 1e-6)
        for p, op in zip(probs, oracle_probs):
            self.assertLess(abs(p - op), 1e-6)

    def test_temperature_calibration_reduces_ece_and_rejects_ood(self) -> None:
        """Temperature scaling reduces overconfident ECE and energy threshold rejects OOD."""
        # Overconfident miscalibrated batch
        logits_batch = [
            [4.5, 0.2, 0.1],
            [4.8, 0.3, 0.1],
            [0.2, 4.4, 0.1],
            [4.2, 0.5, 0.2],
            [0.1, 0.3, 4.6],
            [4.6, 0.4, 0.1],
        ]
        # Labels contain deliberate misclassified confident cases so T > 1 lowers ECE
        labels = [0, 1, 1, 2, 2, 0]
        bench = self.blocker.benchmark_calibration(logits_batch, labels)
        self.assertLess(bench["ece_after"], bench["ece_before"])

        # Flat near-zero logits simulate OOD query outside distribution
        ood_cal = self.blocker.calibrate_logits([0.1, 0.05, -0.05, 0.0], temperature=1.35)
        self.assertTrue(ood_cal.is_ood)
        self.assertEqual(ood_cal.reason_code, "OOD_SPEC_REJECTED")

    def test_overpressure_block_issued_when_operating_exceeds_allowable(self) -> None:
        """Verify high operating pressure at 350C on PN16 WCB emits OVERPRESSURE_BLOCK."""
        ev = self.blocker.evaluate_candidate(
            edition_id=self.seed.edition_id,
            candidate_spec="DN50-PN16-GATE_VALVE-MAT_WCB",
            pressure_class="PN16",
            material_grade="MAT_WCB",
            operating_temp_c=350.0,
            operating_pressure_mpa=2.2,
            logits=[5.5, 1.0, 0.2, -1.0],
        )
        self.assertFalse(ev.allowed)
        self.assertEqual(ev.reason_code, "OVERPRESSURE_BLOCK")
        self.assertIsNotNone(ev.ticket)
        self.assertLess(ev.ticket.margin_ratio, 1.0)  # type: ignore[union-attr]

    def test_safe_operating_condition_passes(self) -> None:
        """Verify PN40 WCB at 200C and 2.5 MPa passes both pressure and calibration gates."""
        ev = self.blocker.evaluate_candidate(
            edition_id=self.seed.edition_id,
            candidate_spec="DN50-PN40-GATE_VALVE-MAT_WCB",
            pressure_class="PN40",
            material_grade="MAT_WCB",
            operating_temp_c=200.0,
            operating_pressure_mpa=2.5,
            logits=[6.2, 1.5, 0.3, -2.0],
        )
        self.assertTrue(ev.allowed)
        self.assertEqual(ev.reason_code, "PASS")
        self.assertIsNone(ev.ticket)

    def test_unknown_pressure_class_blocked_explicitly(self) -> None:
        """Verify unknown pressure class generates UNKNOWN_PRESSURE_RATING block ticket."""
        ev = self.blocker.evaluate_candidate(
            edition_id=self.seed.edition_id,
            candidate_spec="DN50-PN999-GATE_VALVE",
            pressure_class="PN999",
            material_grade="MAT_WCB",
            operating_temp_c=100.0,
            operating_pressure_mpa=1.0,
            logits=[5.0, 1.0, 0.0],
        )
        self.assertFalse(ev.allowed)
        self.assertEqual(ev.reason_code, "UNKNOWN_PRESSURE_RATING")

    def test_negative_extreme_logits_underflow_protection(self) -> None:
        """Strongly negative logits [-500, -502, -510] produce finite normalized softmax."""
        probs = stable_softmax([-500.0, -502.0, -510.0], temperature=1.0)
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertGreater(probs[1], probs[2])


if __name__ == "__main__":
    unittest.main()
