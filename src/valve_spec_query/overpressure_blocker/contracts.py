"""Contracts for overpressure substitution intercept tickets and OOD calibration."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class OverpressureBlockTicket:
    """Intercept ticket issued when a candidate spec fails pressure-temperature safety.

    ``standard_system`` is the rating system the candidate is evaluated under,
    ``source_standard_system`` is the system the query requirement originated from, and
    ``derating_ratio`` (when set) records the cross-standard allowable-pressure ratio.
    These fields keep rewrite, interception, and replay sharing one system attribution.
    """

    candidate_spec: str
    pressure_class: str
    material_grade: str
    operating_temp_c: float
    operating_pressure_mpa: float
    allowable_mpa: float
    margin_ratio: float
    reason_code: str
    standard_system: str = ""
    source_standard_system: str = ""
    derating_ratio: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize intercept ticket to dictionary."""
        data = asdict(self)
        if self.derating_ratio is not None:
            data["derating_ratio"] = round(self.derating_ratio, 6)
        return data


@dataclass(frozen=True)
class BranchRejection:
    """Explicit record for a rewrite branch rejected by calibration or safety gates.

    Ensures no candidate branch is silently dropped: OOD/confidence/unknown-rating
    rejections still carry candidate text, reason code, and standard-system attribution.
    """

    candidate_spec: str
    reason_code: str
    standard_system: str = ""
    source_standard_system: str = ""
    pressure_class: str = ""
    material_grade: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize branch rejection to dictionary."""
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
    standard_system: str = ""
    source_standard_system: str = ""
    allowable_mpa: float | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize safety evaluation into JSON-ready dict."""
        return {
            "allowed": self.allowed,
            "candidate_spec": self.candidate_spec,
            "ticket": self.ticket.to_dict() if self.ticket is not None else None,
            "calibration": self.calibration.to_dict(),
            "reason_code": self.reason_code,
            "standard_system": self.standard_system,
            "source_standard_system": self.source_standard_system,
            "allowable_mpa": self.allowable_mpa,
            "detail": self.detail,
        }
