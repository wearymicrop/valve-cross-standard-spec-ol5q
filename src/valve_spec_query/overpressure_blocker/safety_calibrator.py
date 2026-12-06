"""Max-shifted LogSumExp/Softmax, temperature ECE calibration, and OOD energy gate."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import CalibrationAssessment, OverpressureBlockTicket


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) safely under extreme logits (e.g. +-500)."""
    if not logits:
        raise ValueError("logits must not be empty")
    peak = max(logits)
    if math.isinf(peak) and peak < 0:
        return float("-inf")
    if math.isinf(peak) and peak > 0:
        return float("inf")
    acc = 0.0
    for val in logits:
        acc += math.exp(val - peak)
    return peak + math.log(acc)


def stable_softmax(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
    """Compute numerically stable temperature-scaled softmax probabilities."""
    if not logits:
        raise ValueError("logits must not be empty")
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [val / temperature for val in logits]
    lse = stable_logsumexp(scaled)
    probs = tuple(math.exp(val - lse) for val in scaled)
    total = sum(probs)
    if total <= 0.0 or math.isnan(total):
        uniform = 1.0 / len(logits)
        return tuple(uniform for _ in logits)
    return tuple(p / total for p in probs)


def energy_ood_score(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free-energy OOD score E(x) = -T * logsumexp(z / T).

    Higher energy (closer to 0 or positive) indicates out-of-distribution input,
    whereas strong in-distribution logits produce strongly negative energy.
    """
    if temperature <= 0.0:
        raise ValueError("temperature must be strictly positive")
    scaled = [val / temperature for val in logits]
    return -temperature * stable_logsumexp(scaled)


def expected_calibration_error(
    confidences: Sequence[float],
    correct_flags: Sequence[int],
    num_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error (ECE) across uniform confidence bins."""
    if len(confidences) != len(correct_flags):
        raise ValueError("confidences and correct_flags length mismatch")
    total = len(confidences)
    if total == 0:
        return 0.0
    bin_counts = [0] * num_bins
    bin_conf = [0.0] * num_bins
    bin_acc = [0.0] * num_bins
    for conf, corr in zip(confidences, correct_flags):
        clamped = min(max(conf, 0.0), 1.0)
        idx = min(num_bins - 1, int(clamped * num_bins))
        bin_counts[idx] += 1
        bin_conf[idx] += clamped
        bin_acc[idx] += float(corr)
    ece = 0.0
    for idx in range(num_bins):
        if bin_counts[idx] > 0:
            avg_c = bin_conf[idx] / bin_counts[idx]
            avg_a = bin_acc[idx] / bin_counts[idx]
            ece += (bin_counts[idx] / total) * abs(avg_a - avg_c)
    return round(ece, 8)


def fit_temperature_grid(
    logits_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    grid: Sequence[float] | None = None,
) -> float:
    """Select temperature T > 0 minimizing NLL on validation logits."""
    candidates = list(grid) if grid is not None else [0.5, 0.75, 1.0, 1.25, 1.5, 1.8, 2.2, 2.8]
    best_t = 1.0
    best_nll = float("inf")
    for temp in candidates:
        nll = 0.0
        for row, label in zip(logits_batch, labels):
            probs = stable_softmax(row, temperature=temp)
            prob = max(probs[label], 1e-12)
            nll -= math.log(prob)
        if nll < best_nll:
            best_nll = nll
            best_t = temp
    return best_t


def assess_calibration_and_ood(
    logits: Sequence[float],
    temperature: float,
    ood_energy_threshold: float,
    min_confidence: float,
) -> CalibrationAssessment:
    """Calibrate logits and emit OOD or low-confidence rejection status."""
    probs = stable_softmax(logits, temperature=temperature)
    max_conf = max(probs)
    energy = energy_ood_score(logits, temperature=temperature)
    is_ood = energy > ood_energy_threshold
    if is_ood:
        reason = "OOD_SPEC_REJECTED"
    elif max_conf < min_confidence:
        reason = "LOW_CONFIDENCE_REJECTED"
    else:
        reason = "CALIBRATED_ACCEPT"
    return CalibrationAssessment(
        probabilities=probs,
        max_confidence=max_conf,
        energy_score=energy,
        is_ood=is_ood,
        temperature=temperature,
        reason_code=reason,
    )


def evaluate_overpressure_guard(
    candidate_spec: str,
    pressure_class: str,
    material_grade: str,
    operating_temp_c: float,
    operating_pressure_mpa: float,
    allowable_mpa: float | None,
    min_margin_ratio: float = 1.0,
    standard_system: str = "",
    source_standard_system: str = "",
    derating_ratio: float | None = None,
) -> OverpressureBlockTicket | None:
    """Return an OverpressureBlockTicket when the allowable MPa is missing or below operating MPa."""
    if allowable_mpa is None or allowable_mpa <= 0.0:
        return OverpressureBlockTicket(
            candidate_spec=candidate_spec,
            pressure_class=pressure_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
            allowable_mpa=0.0,
            margin_ratio=0.0,
            reason_code="UNKNOWN_PRESSURE_RATING",
            standard_system=standard_system,
            source_standard_system=source_standard_system,
            derating_ratio=derating_ratio,
        )
    if operating_pressure_mpa <= 0.0:
        return None
    margin = round(allowable_mpa / operating_pressure_mpa, 4)
    if margin < min_margin_ratio:
        return OverpressureBlockTicket(
            candidate_spec=candidate_spec,
            pressure_class=pressure_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
            allowable_mpa=allowable_mpa,
            margin_ratio=margin,
            reason_code="OVERPRESSURE_BLOCK",
            standard_system=standard_system,
            source_standard_system=source_standard_system,
            derating_ratio=derating_ratio,
        )
    return None
