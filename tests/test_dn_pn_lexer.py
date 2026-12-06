"""Unit tests for dn_pn_lexer FSM scanner and character span alignment."""

from __future__ import annotations

import unittest

from valve_spec_query.dn_pn_lexer.contracts import TokenKind
from valve_spec_query.dn_pn_lexer.service import DnPnLexerService


class TestDnPnLexer(unittest.TestCase):
    """Verify FSM scanning, NFKC normalization, and exact Unicode span offsets."""

    def setUp(self) -> None:
        self.svc = DnPnLexerService()

    def test_multibyte_emoji_and_combining_span_alignment(self) -> None:
        """Ensure Emoji, fullwidth digits, and combining marks preserve exact [start, end) slices."""
        raw = '🔧 ＂ＤＮ５０＂ 突面\u0301 闸阀 1.6MPa'
        report = self.svc.parse_query(raw)
        self.assertTrue(report.has_multibyte)
        for tok in report.tokens:
            self.assertTrue(
                self.svc.verify_span_alignment(raw, tok),
                f"Span mismatch for token {tok}",
            )
            self.assertEqual(raw[tok.start:tok.end], tok.raw_text)
        kinds = {tok.kind: tok.canonical_value for tok in report.tokens}
        self.assertEqual(kinds[TokenKind.DIAMETER_DN], "DN50")
        self.assertEqual(kinds[TokenKind.VALVE_BODY], "GATE_VALVE")
        self.assertEqual(kinds[TokenKind.PRESSURE_PN], "PN16")

    def test_inch_quote_and_nps_parsing(self) -> None:
        """Verify inch symbols, fractions, and NPS tokens normalize consistently."""
        raw = '2" 球阀 Class150 RF CF8M'
        report = self.svc.parse_query(raw)
        summary = self.svc.summarize_dimensions(report)
        self.assertEqual(summary["diameters"], ['2"'])
        self.assertEqual(summary["pressures"], ["Class150"])
        self.assertEqual(summary["bodies"], ["BALL_VALVE"])
        self.assertEqual(summary["flanges"], ["FLANGE_RF"])
        self.assertEqual(summary["materials"], ["MAT_CF8M"])

    def test_fractional_nps_and_celsius_token(self) -> None:
        """Verify fractional NPS diameter and temperature operating condition tokens."""
        raw = "NPS1-1/2 截止阀 PN40 250℃ A105"
        report = self.svc.parse_query(raw)
        summary = report.token_summary()
        self.assertEqual(summary[TokenKind.DIAMETER_INCH.value], ['1.5"'])
        self.assertEqual(summary[TokenKind.PRESSURE_PN.value], ["PN40"])
        self.assertEqual(summary[TokenKind.OPERATING_COND.value], ["250C"])
        self.assertEqual(summary[TokenKind.MATERIAL_GRADE.value], ["MAT_A105"])

    def test_extract_spans_reports_all_exact_matches(self) -> None:
        """Verify extract_spans helper marks every token slice_exact_match=True."""
        raw = "DN100 蝶阀 PN25 全平面 WCB"
        extracted = self.svc.extract_spans(raw)
        self.assertGreaterEqual(len(extracted), 4)
        self.assertTrue(all(item["slice_exact_match"] for item in extracted))

    def test_unknown_tokens_recorded_with_spans(self) -> None:
        """Verify unrecognized noise tokens are isolated in unrecognized_spans."""
        raw = "UNKNOWN_XYZ ### 9999"
        report = self.svc.parse_query(raw)
        self.assertGreaterEqual(len(report.unrecognized_spans), 2)
        for s, e, txt in report.unrecognized_spans:
            self.assertEqual(raw[s:e], txt)

    def test_rejects_non_string_query(self) -> None:
        """Verify TypeError is raised for non-string query inputs."""
        with self.assertRaises(TypeError):
            self.svc.parse_query(12345)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
