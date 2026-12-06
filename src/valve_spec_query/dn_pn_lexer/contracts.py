"""Data contracts for industrial valve DN/PN lexical scanning and span alignment."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any


class LexerState(str, Enum):
    """Explicit FSM states for scanning mixed CJK/ASCII/symbolic valve queries."""

    START = "START"
    IN_ALPHA = "IN_ALPHA"
    IN_NUMBER = "IN_NUMBER"
    IN_UNIT_QUOTE = "IN_UNIT_QUOTE"
    IN_CJK = "IN_CJK"
    IN_PUNCT = "IN_PUNCT"


class TokenKind(str, Enum):
    """Semantic token categories extracted from valve specification queries."""

    DIAMETER_DN = "DIAMETER_DN"
    DIAMETER_INCH = "DIAMETER_INCH"
    PRESSURE_PN = "PRESSURE_PN"
    PRESSURE_CLASS = "PRESSURE_CLASS"
    VALVE_BODY = "VALVE_BODY"
    FLANGE_FACE = "FLANGE_FACE"
    MATERIAL_GRADE = "MATERIAL_GRADE"
    OPERATING_COND = "OPERATING_COND"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class LexedToken:
    """Token carrying exact original character span [start, end) and normalized form."""

    kind: TokenKind
    raw_text: str
    norm_text: str
    start: int
    end: int
    canonical_value: str
    confidence: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize token fields into a JSON-compatible dictionary."""
        data = asdict(self)
        data["kind"] = self.kind.value
        return data


@dataclass(frozen=True)
class LexerReport:
    """Complete lexical analysis result preserving original query and aligned spans."""

    raw_query: str
    normalized_query: str
    tokens: tuple[LexedToken, ...]
    unrecognized_spans: tuple[tuple[int, int, str], ...]
    char_count: int
    has_multibyte: bool

    def token_summary(self) -> dict[str, list[str]]:
        """Group canonical token values by TokenKind string."""
        grouped: dict[str, list[str]] = {}
        for tok in self.tokens:
            grouped.setdefault(tok.kind.value, []).append(tok.canonical_value)
        return grouped

    def to_dict(self) -> dict[str, Any]:
        """Serialize full lexer report into a dictionary."""
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "unrecognized_spans": [
                {"start": s, "end": e, "text": txt} for s, e, txt in self.unrecognized_spans
            ],
            "char_count": self.char_count,
            "has_multibyte": self.has_multibyte,
        }
