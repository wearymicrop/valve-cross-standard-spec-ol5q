"""Length-normalized beam search decoder with slot transition mask and n-gram guard."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from valve_spec_query.core.wal_vault import canonical_sha256

ALLOWED_SLOT_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "BOS": ("DIAMETER", "BODY", "PRESSURE"),
    "DIAMETER": ("PRESSURE", "BODY", "FLANGE", "MATERIAL", "EOS"),
    "PRESSURE": ("BODY", "FLANGE", "MATERIAL", "EOS"),
    "BODY": ("DIAMETER", "PRESSURE", "FLANGE", "MATERIAL", "EOS"),
    "FLANGE": ("MATERIAL", "PRESSURE", "EOS"),
    "MATERIAL": ("FLANGE", "EOS"),
}


@dataclass(frozen=True)
class SlotCandidate:
    """Candidate token at a given specification slot with log-probability.

    ``standard_system`` records which rating standard owns the candidate value so that
    cross-standard downgrades can be detected and attributed downstream.
    """

    slot_tag: str
    token: str
    log_prob: float
    standard_system: str = ""


def wu_length_penalty(length: int, alpha: float = 0.65) -> float:
    """Compute Wu et al. length normalization factor ((5 + L) / 6) ** alpha."""
    effective = max(1, length)
    return ((5.0 + float(effective)) / 6.0) ** alpha


def violates_ngram_block(sequence: Sequence[str], next_token: str, ngram_size: int = 2) -> bool:
    """Check whether appending next_token creates a repeated n-gram or consecutive duplicate."""
    if next_token in sequence and len(sequence) >= 1 and sequence[-1] == next_token:
        return True
    if ngram_size <= 1 or len(sequence) + 1 < ngram_size:
        return False
    candidate = list(sequence) + [next_token]
    tail = tuple(candidate[-ngram_size:])
    for idx in range(len(candidate) - ngram_size):
        if tuple(candidate[idx:idx + ngram_size]) == tail:
            return True
    return False


def is_valid_slot_transition(prev_slot: str, next_slot: str) -> bool:
    """Enforce legal grammar transitions between valve specification slots."""
    return next_slot in ALLOWED_SLOT_TRANSITIONS.get(prev_slot, ())


def build_cache_key(
    code_version: str,
    edition_id: str,
    dict_digest: str,
    policy_digest: str,
    norm_query: str,
    operating_temp_c: float,
    operating_pressure_mpa: float,
) -> tuple[str, str]:
    """Compute (config_digest, cache_key) binding upstream edition and policy digests."""
    config_digest = canonical_sha256(
        {
            "code_version": code_version,
            "edition_id": edition_id,
            "dict_digest": dict_digest,
            "policy_digest": policy_digest,
        }
    )
    cache_key = canonical_sha256(
        {
            "config_digest": config_digest,
            "norm_query": norm_query,
            "operating_temp_c": round(operating_temp_c, 3),
            "operating_pressure_mpa": round(operating_pressure_mpa, 4),
        }
    )
    return config_digest, cache_key


@dataclass
class _BeamState:
    tokens: tuple[str, ...]
    slots: tuple[str, ...]
    raw_log_prob: float
    last_slot: str
    finished: bool

    def normalized_score(self, alpha: float) -> float:
        return self.raw_log_prob / wu_length_penalty(len(self.tokens), alpha)


def decode_spec_beam(
    slot_layers: Sequence[Sequence[SlotCandidate]],
    beam_width: int = 6,
    alpha: float = 0.65,
    ngram_block_size: int = 2,
    min_nonempty_tokens: int = 2,
) -> list[tuple[tuple[str, ...], tuple[str, ...], float, float]]:
    """Run constrained beam search over specification slot layers.

    Prevents empty/degenerate hypotheses, n-gram repetition loops, and illegal
    slot transitions (such as consecutive PRESSURE -> PRESSURE duplicates).
    """
    beams: list[_BeamState] = [_BeamState(tokens=(), slots=(), raw_log_prob=0.0, last_slot="BOS", finished=False)]

    for layer in slot_layers:
        if not layer:
            continue
        next_beams: list[_BeamState] = []
        for state in beams:
            if state.finished:
                next_beams.append(state)
                continue
            for cand in layer:
                if not is_valid_slot_transition(state.last_slot, cand.slot_tag):
                    continue
                if cand.slot_tag in state.slots:
                    # Enforce at most one canonical value per slot category in a branch
                    continue
                if violates_ngram_block(state.tokens, cand.token, ngram_size=ngram_block_size):
                    continue
                next_beams.append(
                    _BeamState(
                        tokens=state.tokens + (cand.token,),
                        slots=state.slots + (cand.slot_tag,),
                        raw_log_prob=state.raw_log_prob + cand.log_prob,
                        last_slot=cand.slot_tag,
                        finished=False,
                    )
                )
        if next_beams:
            next_beams.sort(key=lambda b: (-b.normalized_score(alpha), b.tokens))
            beams = next_beams[: max(1, beam_width)]

    completed = [b for b in beams if len(b.tokens) >= min_nonempty_tokens]
    if not completed:
        completed = [b for b in beams if len(b.tokens) >= 1]
    completed.sort(key=lambda b: (-b.normalized_score(alpha), b.tokens))
    return [
        (b.tokens, b.slots, b.raw_log_prob, b.normalized_score(alpha))
        for b in completed[: max(1, beam_width)]
    ]


def score_candidate_log_prob(weight: float, hop_count: int) -> float:
    """Convert alias edge weight and conversion distance into bounded log-probability."""
    clamped = min(max(weight, 0.05), 1.0)
    return round(math.log(clamped) - 0.12 * float(max(0, hop_count)), 6)
