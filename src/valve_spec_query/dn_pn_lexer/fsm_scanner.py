"""Explicit FSM token scanner preserving original Unicode [start, end) spans."""

from __future__ import annotations

import re
import unicodedata

from .contracts import LexedToken, LexerReport, LexerState, TokenKind

_VALVE_BODY_ALIASES: dict[str, str] = {
    "闸阀": "GATE_VALVE",
    "Z41H": "GATE_VALVE",
    "Z41W": "GATE_VALVE",
    "截止阀": "GLOBE_VALVE",
    "J41H": "GLOBE_VALVE",
    "球阀": "BALL_VALVE",
    "Q41F": "BALL_VALVE",
    "蝶阀": "BUTTERFLY_VALVE",
    "D341X": "BUTTERFLY_VALVE",
    "止回阀": "CHECK_VALVE",
    "H44H": "CHECK_VALVE",
    "调节阀": "CONTROL_VALVE",
    "安全阀": "SAFETY_VALVE",
}

_FLANGE_ALIASES: dict[str, str] = {
    "RF": "FLANGE_RF",
    "突面": "FLANGE_RF",
    "突面法兰": "FLANGE_RF",
    "FF": "FLANGE_FF",
    "全平面": "FLANGE_FF",
    "RTJ": "FLANGE_RTJ",
    "环连接": "FLANGE_RTJ",
    "环连接面": "FLANGE_RTJ",
    "FM": "FLANGE_FM",
    "凹凸面": "FLANGE_FM",
    "WN": "FLANGE_WN",
    "对焊": "FLANGE_WN",
    "SW": "FLANGE_SW",
}

_MATERIAL_ALIASES: dict[str, str] = {
    "WCB": "MAT_WCB",
    "碳钢": "MAT_WCB",
    "A105": "MAT_A105",
    "CF8": "MAT_CF8",
    "304": "MAT_CF8",
    "CF8M": "MAT_CF8M",
    "316": "MAT_CF8M",
    "316L": "MAT_CF8M",
    "LCB": "MAT_LCB",
    "低温钢": "MAT_LCB",
    "WC6": "MAT_WC6",
}

_INCH_FRACTIONS: dict[str, str] = {
    "1/2": '0.5"',
    "3/4": '0.75"',
    "1": '1"',
    "1-1/2": '1.5"',
    "1.5": '1.5"',
    "2": '2"',
    "2-1/2": '2.5"',
    "2.5": '2.5"',
    "3": '3"',
    "4": '4"',
    "6": '6"',
    "8": '8"',
    "10": '10"',
    "12": '12"',
}

_DN_RE = re.compile(r"^(?:DN|通径|公称通径)\s*[-:]?\s*(\d{1,4})$", re.IGNORECASE)
_NPS_RE = re.compile(r"^(?:NPS)\s*[-:]?\s*(\d+(?:-\d+/\d+|\.\d+|/\d+)?)$", re.IGNORECASE)
_INCH_RE = re.compile(r'^(\d+(?:-\d+/\d+|\.\d+|/\d+)?)\s*(?:"|″|”|寸|INCH)$', re.IGNORECASE)
_PN_RE = re.compile(r"^(?:PN)\s*[-:]?\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
_MPA_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*MPA$", re.IGNORECASE)
_CLASS_RE = re.compile(r"^(?:CL|CLASS|LB)\s*[-:]?\s*(\d{2,4})$", re.IGNORECASE)
_TEMP_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*(?:°?C|℃)$", re.IGNORECASE)


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (0x4E00 <= code <= 0x9FFF) or (0x3400 <= code <= 0x4DBF)


def _is_combining(ch: str) -> bool:
    return unicodedata.category(ch) in {"Mn", "Mc", "Me"}


def _nfkc_with_map(raw_segment: str) -> str:
    """Normalize fullwidth/compatibility glyphs while stripping combining noise."""
    normalized = unicodedata.normalize("NFKC", raw_segment)
    cleaned_chars = [ch for ch in normalized if unicodedata.category(ch) not in {"Cf", "Cc"}]
    return "".join(cleaned_chars).strip()


class TokenScannerFSM:
    """Deterministic character FSM that builds raw character spans before classification."""

    def __init__(self) -> None:
        self.state = LexerState.START

    def _char_class(self, ch: str) -> str:
        if ch == "℃":
            return "UNIT_C"
        if ch.isspace():
            return "SPACE"
        nfkc = unicodedata.normalize("NFKC", ch)
        if _is_combining(ch):
            return "COMB"
        if _is_cjk_char(ch):
            return "CJK"
        if nfkc.isalpha():
            return "ALPHA"
        if nfkc.isdigit():
            return "DIGIT"
        if ch in {'"', "″"}:
            return "QUOTE"
        if nfkc in {"-", "/", "."}:
            return "NUM_JOIN"
        return "OTHER"

    def segment_spans(self, raw_query: str) -> list[tuple[int, int, str]]:
        """Split raw query into contiguous [start, end) character spans via FSM."""
        self.state = LexerState.START
        spans: list[tuple[int, int, str]] = []
        buf_start = -1
        length = len(raw_query)

        def flush(end_idx: int) -> None:
            nonlocal buf_start
            if buf_start >= 0 and end_idx > buf_start:
                spans.append((buf_start, end_idx, raw_query[buf_start:end_idx]))
            buf_start = -1

        idx = 0
        while idx < length:
            ch = raw_query[idx]
            cls = self._char_class(ch)

            if cls == "SPACE":
                flush(idx)
                self.state = LexerState.START
                idx += 1
                continue

            if cls == "COMB":
                # Combining diacritic attaches to current token span without breaking UTF-8 offsets
                if buf_start < 0:
                    buf_start = idx
                idx += 1
                continue

            if cls == "ALPHA":
                if self.state in {LexerState.START, LexerState.IN_PUNCT}:
                    flush(idx)
                    buf_start = idx
                    self.state = LexerState.IN_ALPHA
                elif self.state == LexerState.IN_CJK:
                    flush(idx)
                    buf_start = idx
                    self.state = LexerState.IN_ALPHA
                elif self.state == LexerState.IN_NUMBER:
                    # Keep alphanumeric units attached (e.g., 16MPa, 150C, 316L)
                    self.state = LexerState.IN_ALPHA
                idx += 1
                continue

            if cls == "DIGIT":
                if self.state in {LexerState.START, LexerState.IN_PUNCT}:
                    flush(idx)
                    buf_start = idx
                    self.state = LexerState.IN_NUMBER
                elif self.state == LexerState.IN_CJK:
                    flush(idx)
                    buf_start = idx
                    self.state = LexerState.IN_NUMBER
                elif self.state == LexerState.IN_ALPHA:
                    # Keep DN50 / PN16 / Class150 / Z41H together
                    self.state = LexerState.IN_NUMBER
                idx += 1
                continue

            if cls == "NUM_JOIN":
                if self.state == LexerState.IN_NUMBER:
                    idx += 1
                    continue
                if self.state == LexerState.IN_ALPHA and ch == "-":
                    idx += 1
                    continue
                flush(idx)
                self.state = LexerState.IN_PUNCT
                spans.append((idx, idx + 1, ch))
                idx += 1
                continue

            if cls in {"QUOTE", "UNIT_C"}:
                if self.state in {LexerState.IN_NUMBER, LexerState.IN_ALPHA}:
                    # Attach inch quote or Celsius marker to preceding token
                    end = idx + 1
                    spans.append((buf_start, end, raw_query[buf_start:end]))
                    buf_start = -1
                    self.state = LexerState.START
                else:
                    flush(idx)
                    spans.append((idx, idx + 1, ch))
                    self.state = LexerState.START
                idx += 1
                continue

            if cls == "CJK":
                if ch == "寸" and self.state == LexerState.IN_NUMBER:
                    end = idx + 1
                    spans.append((buf_start, end, raw_query[buf_start:end]))
                    buf_start = -1
                    self.state = LexerState.START
                    idx += 1
                    continue
                if self.state != LexerState.IN_CJK:
                    flush(idx)
                    buf_start = idx
                    self.state = LexerState.IN_CJK
                idx += 1
                continue

            # Emoji, punctuation, and other symbols
            flush(idx)
            self.state = LexerState.IN_PUNCT
            spans.append((idx, idx + 1, ch))
            idx += 1

        flush(length)
        return spans

    def _classify_span(self, start: int, end: int, raw_text: str) -> LexedToken:
        norm = _nfkc_with_map(raw_text)
        upper = norm.upper()

        dn_match = _DN_RE.match(norm)
        if dn_match:
            val = f"DN{int(dn_match.group(1))}"
            return LexedToken(TokenKind.DIAMETER_DN, raw_text, norm, start, end, val, 0.99)

        nps_match = _NPS_RE.match(norm)
        if nps_match:
            canon = _INCH_FRACTIONS.get(nps_match.group(1), f'{nps_match.group(1)}"')
            return LexedToken(TokenKind.DIAMETER_INCH, raw_text, norm, start, end, canon, 0.98)

        inch_match = _INCH_RE.match(norm)
        if inch_match:
            canon = _INCH_FRACTIONS.get(inch_match.group(1), f'{inch_match.group(1)}"')
            return LexedToken(TokenKind.DIAMETER_INCH, raw_text, norm, start, end, canon, 0.97)

        pn_match = _PN_RE.match(norm)
        if pn_match:
            num = pn_match.group(1).rstrip("0").rstrip(".") if "." in pn_match.group(1) else pn_match.group(1)
            return LexedToken(TokenKind.PRESSURE_PN, raw_text, norm, start, end, f"PN{num}", 0.99)

        mpa_match = _MPA_RE.match(norm)
        if mpa_match:
            mpa_val = float(mpa_match.group(1))
            pn_num = int(round(mpa_val * 10.0))
            return LexedToken(TokenKind.PRESSURE_PN, raw_text, norm, start, end, f"PN{pn_num}", 0.92)

        cls_match = _CLASS_RE.match(norm)
        if cls_match:
            return LexedToken(TokenKind.PRESSURE_CLASS, raw_text, norm, start, end, f"Class{int(cls_match.group(1))}", 0.98)

        temp_match = _TEMP_RE.match(norm)
        if temp_match:
            return LexedToken(TokenKind.OPERATING_COND, raw_text, norm, start, end, f"{float(temp_match.group(1)):g}C", 0.95)

        if norm in _VALVE_BODY_ALIASES or upper in _VALVE_BODY_ALIASES:
            canon = _VALVE_BODY_ALIASES.get(norm) or _VALVE_BODY_ALIASES[upper]
            return LexedToken(TokenKind.VALVE_BODY, raw_text, norm, start, end, canon, 0.98)

        if norm in _FLANGE_ALIASES or upper in _FLANGE_ALIASES:
            canon = _FLANGE_ALIASES.get(norm) or _FLANGE_ALIASES[upper]
            return LexedToken(TokenKind.FLANGE_FACE, raw_text, norm, start, end, canon, 0.96)

        if norm in _MATERIAL_ALIASES or upper in _MATERIAL_ALIASES:
            canon = _MATERIAL_ALIASES.get(norm) or _MATERIAL_ALIASES[upper]
            return LexedToken(TokenKind.MATERIAL_GRADE, raw_text, norm, start, end, canon, 0.95)

        # Check compound CJK runs containing valve body + flange keywords (e.g. 突面闸阀)
        for key, canon in _VALVE_BODY_ALIASES.items():
            if key in norm:
                return LexedToken(TokenKind.VALVE_BODY, raw_text, norm, start, end, canon, 0.85)

        return LexedToken(TokenKind.UNKNOWN, raw_text, norm, start, end, norm or raw_text, 0.25)

    def scan(self, raw_query: str) -> LexerReport:
        """Scan raw_query and emit exact character-aligned tokens and normalized query."""
        spans = self.segment_spans(raw_query)
        tokens: list[LexedToken] = []
        unrecognized: list[tuple[int, int, str]] = []
        norm_parts: list[str] = []

        for start, end, raw_text in spans:
            assert raw_query[start:end] == raw_text
            tok = self._classify_span(start, end, raw_text)
            if tok.kind == TokenKind.UNKNOWN:
                unrecognized.append((start, end, raw_text))
                if tok.norm_text and any(ch.isalnum() or _is_cjk_char(ch) for ch in tok.norm_text):
                    tokens.append(tok)
                    norm_parts.append(tok.norm_text)
            else:
                tokens.append(tok)
                norm_parts.append(tok.canonical_value)

        has_multibyte = any(ord(ch) > 127 for ch in raw_query)
        return LexerReport(
            raw_query=raw_query,
            normalized_query=" ".join(norm_parts),
            tokens=tuple(tokens),
            unrecognized_spans=tuple(unrecognized),
            char_count=len(raw_query),
            has_multibyte=has_multibyte,
        )
