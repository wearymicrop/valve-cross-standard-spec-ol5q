"""Service facade for overpressure blocking, logit calibration, and OOD guard."""

from __future__ import annotations

from typing import Sequence

from valve_spec_query.core.wal_vault import ValvePolicy
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService, infer_standard_system

from .contracts import CalibrationAssessment, SafetyEvaluation
from .safety_calibrator import (
    assess_calibration_and_ood,
    evaluate_overpressure_guard,
    expected_calibration_error,
    fit_temperature_grid,
    stable_logsumexp,
    stable_softmax,
)


class OverpressureBlockerService:
    """Service enforcing pressure-temperature safety and calibrated confidence gates."""

    def __init__(self, dict_hub: PressureDictHubService, policy: ValvePolicy | None = None) -> None:
        self._dict_hub = dict_hub
        self._policy = policy or ValvePolicy()

    def calibrate_logits(self, logits: Sequence[float], temperature: float | None = None) -> CalibrationAssessment:
        """Compute calibrated probabilities and OOD rejection using stable LogSumExp."""
        temp = temperature if temperature is not None else self._policy.calibration_temperature
        return assess_calibration_and_ood(
            logits=logits,
            temperature=temp,
            ood_energy_threshold=self._policy.ood_energy_threshold,
            min_confidence=self._policy.min_confidence_threshold,
        )

    def evaluate_candidate(
        self,
        edition_id: str,
        candidate_spec: str,
        pressure_class: str,
        material_grade: str,
        operating_temp_c: float,
        operating_pressure_mpa: float,
        logits: Sequence[float],
        standard_system: str = "",
        source_standard_system: str = "",
        derating_ratio: float | None = None,
    ) -> SafetyEvaluation:
        """Evaluate pressure-temperature safety and calibrated OOD confidence.

        ``standard_system`` selects the rating curve system to look up. The lookup is
        isolated to (system, class, material); a missing triple yields
        ``UNKNOWN_PRESSURE_RATING`` rather than borrowing another system's curve.
        """
        calibration = self.calibrate_logits(logits)
        resolved_system = standard_system or infer_standard_system(pressure_class)
        allowable = self._dict_hub.lookup_allowable_mpa(
            edition_id=edition_id,
            pressure_class=pressure_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            standard_code=resolved_system,
        )
        ticket = evaluate_overpressure_guard(
            candidate_spec=candidate_spec,
            pressure_class=pressure_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
            allowable_mpa=allowable,
            min_margin_ratio=self._policy.safety_margin_min_ratio,
            standard_system=resolved_system,
            source_standard_system=source_standard_system,
            derating_ratio=derating_ratio,
        )
        if ticket is not None:
            return SafetyEvaluation(
                allowed=False,
                candidate_spec=candidate_spec,
                ticket=ticket,
                calibration=calibration,
                reason_code=ticket.reason_code,
                standard_system=resolved_system,
                source_standard_system=source_standard_system,
                allowable_mpa=allowable,
                detail=(
                    f"No isolated rating curve for ({resolved_system or '?'}, {pressure_class}, {material_grade})"
                    if ticket.reason_code == "UNKNOWN_PRESSURE_RATING"
                    else ""
                ),
            )
        if calibration.is_ood or calibration.reason_code != "CALIBRATED_ACCEPT":
            return SafetyEvaluation(
                allowed=False,
                candidate_spec=candidate_spec,
                ticket=None,
                calibration=calibration,
                reason_code=calibration.reason_code,
                standard_system=resolved_system,
                source_standard_system=source_standard_system,
                allowable_mpa=allowable,
                detail="Calibration gate rejected branch (OOD/low-confidence)",
            )
        return SafetyEvaluation(
            allowed=True,
            candidate_spec=candidate_spec,
            ticket=None,
            calibration=calibration,
            reason_code="PASS",
            standard_system=resolved_system,
            source_standard_system=source_standard_system,
            allowable_mpa=allowable,
        )

    def benchmark_calibration(
        self,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
    ) -> dict[str, float]:
        """Compare uncalibrated (T=1) ECE against fitted temperature-scaled ECE."""
        uncal_confs = [max(stable_softmax(row, temperature=1.0)) for row in logits_batch]
        preds = [max(range(len(row)), key=lambda i: row[i]) for row in logits_batch]
        correct = [1 if p == y else 0 for p, y in zip(preds, labels)]
        ece_before = expected_calibration_error(uncal_confs, correct)
        best_t = fit_temperature_grid(logits_batch, labels)
        cal_confs = [max(stable_softmax(row, temperature=best_t)) for row in logits_batch]
        ece_after = expected_calibration_error(cal_confs, correct)
        return {
            "fitted_temperature": best_t,
            "ece_before": ece_before,
            "ece_after": ece_after,
            "logsumexp_sample": round(stable_logsumexp(logits_batch[0]), 6) if logits_batch else 0.0,
        }
