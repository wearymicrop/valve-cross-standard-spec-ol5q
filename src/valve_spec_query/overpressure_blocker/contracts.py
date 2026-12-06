"""Contracts for overpressure substitution intercept tickets and OOD calibration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class OverpressureBlockTicket:
    """Intercept ticket issued when a candidate spec fails pressure-temperature safety."""

    candidate_spec: str
    pressure_class: str
    material_grade: str
    operating_temp_c: float
    operating_pressure_mpa: float
    allowable_mpa: float
    margin_ratio: float
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize intercept ticket to dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class CalibrationAssessment:
    """Temperature-scaled probability distribution and free-energy OOD judgment."""

    probabilities: tuple[float, ...]
    max_confidence: float
    energy_score: float
    is_ood: bool
    temperature: float
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize calibration assessment to dictionary."""
        return {
            "probabilities": [round(p, 6) for p in self.probabilities],
            "max_confidence": round(self.max_confidence, 6),
            "energy_score": round(self.energy_score, 6),
            "is_ood": self.is_ood,
            "temperature": self.temperature,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class SafetyEvaluation:
    """Combined overpressure & confidence/OOD gate decision for a candidate rewrite."""

    allowed: bool
    candidate_spec: str
    ticket: OverpressureBlockTicket | None
    calibration: CalibrationAssessment
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize safety evaluation into JSON-ready dict."""
        return {
            "allowed": self.allowed,
            "candidate_spec": self.candidate_spec,
            "ticket": self.ticket.to_dict() if self.ticket is not None else None,
            "calibration": self.calibration.to_dict(),
            "reason_code": self.reason_code,
        }
