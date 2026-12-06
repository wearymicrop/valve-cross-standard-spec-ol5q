"""Public service facade for DN/PN lexical scanning and span verification."""

from __future__ import annotations

from .contracts import LexedToken, LexerReport, TokenKind
from .fsm_scanner import TokenScannerFSM


class DnPnLexerService:
    """Service orchestrating FSM tokenization and original-text span alignment checks."""

    def __init__(self) -> None:
        self._scanner = TokenScannerFSM()

    def parse_query(self, raw_query: str) -> LexerReport:
        """Tokenize raw valve query while guaranteeing exact [start, end) slices."""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")
        return self._scanner.scan(raw_query)

    def extract_spans(self, raw_query: str) -> list[dict[str, object]]:
        """Return token dictionaries verifying raw_query[start:end] == raw_text."""
        report = self.parse_query(raw_query)
        verified: list[dict[str, object]] = []
        for tok in report.tokens:
            sliced = raw_query[tok.start:tok.end]
            item = tok.to_dict()
            item["slice_exact_match"] = sliced == tok.raw_text
            verified.append(item)
        return verified

    def summarize_dimensions(self, report: LexerReport) -> dict[str, list[str]]:
        """Summarize parsed diameters, pressure ratings, materials, and body types."""
        summary: dict[str, list[str]] = {
            "diameters": [],
            "pressures": [],
            "bodies": [],
            "flanges": [],
            "materials": [],
        }
        for tok in report.tokens:
            if tok.kind in {TokenKind.DIAMETER_DN, TokenKind.DIAMETER_INCH}:
                summary["diameters"].append(tok.canonical_value)
            elif tok.kind in {TokenKind.PRESSURE_PN, TokenKind.PRESSURE_CLASS}:
                summary["pressures"].append(tok.canonical_value)
            elif tok.kind == TokenKind.VALVE_BODY:
                summary["bodies"].append(tok.canonical_value)
            elif tok.kind == TokenKind.FLANGE_FACE:
                summary["flanges"].append(tok.canonical_value)
            elif tok.kind == TokenKind.MATERIAL_GRADE:
                summary["materials"].append(tok.canonical_value)
        return summary

    def verify_span_alignment(self, raw_query: str, token: LexedToken) -> bool:
        """Verify that a LexedToken's [start, end) offsets match raw_query verbatim."""
        if token.start < 0 or token.end > len(raw_query) or token.start >= token.end:
            return False
        return raw_query[token.start:token.end] == token.raw_text
