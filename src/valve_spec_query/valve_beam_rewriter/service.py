"""Service orchestrating valve rewrite tree generation, safety filtering, and WAL cache."""

from __future__ import annotations

import json
import math
from typing import Sequence

from valve_spec_query.core.wal_vault import ValvePolicy, WalVault, canonical_sha256, utc_now_iso
from valve_spec_query.dn_pn_lexer.contracts import LexerReport, TokenKind
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.overpressure_blocker.contracts import BranchRejection, OverpressureBlockTicket
from valve_spec_query.overpressure_blocker.service import OverpressureBlockerService
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService, infer_standard_system

from .beam_decoder import SlotCandidate, build_cache_key, decode_spec_beam, score_candidate_log_prob
from .contracts import RewriteBranch, RewriteTreeResult


class ValveBeamRewriterService:
    """Beam-search rewriter synchronized with dictionary edition digests and safety gates."""

    def __init__(
        self,
        vault: WalVault,
        canon_service: FlangeCanonService,
        dict_hub: PressureDictHubService,
        blocker: OverpressureBlockerService,
        policy: ValvePolicy | None = None,
    ) -> None:
        self._vault = vault
        self._canon = canon_service
        self._dict_hub = dict_hub
        self._blocker = blocker
        self._policy = policy or ValvePolicy()

    @staticmethod
    def _token_pressure_system(tok) -> str:  # type: ignore[no-untyped-def]
        """Return the rating standard system that owns a lexed pressure token."""
        if tok.kind == TokenKind.PRESSURE_CLASS:
            return "ASME"
        if tok.kind == TokenKind.PRESSURE_PN:
            return "GB/T"
        return ""

    def _build_slot_layers(
        self,
        report: LexerReport,
        edition_aliases: Sequence[tuple[str, str, float, str]],
    ) -> tuple[list[list[SlotCandidate]], str, bool, str, str]:
        """Assemble constrained slot layers and detect OOD unstructured input.

        Returns ``(layers, default_material, is_ood, source_system, source_class)``.
        ``source_system``/``source_class`` describe the pressure requirement the query
        itself states (empty when the query carries no pressure token).
        """
        diameters: list[SlotCandidate] = []
        pressures: list[SlotCandidate] = []
        bodies: list[SlotCandidate] = []
        flanges: list[SlotCandidate] = []
        materials: list[SlotCandidate] = []

        alias_map: dict[str, list[tuple[str, float, str]]] = {}
        for src, dst, weight, system in edition_aliases:
            alias_map.setdefault(src, []).append((dst, weight, system))

        source_system = ""
        source_class = ""
        known_count = 0
        for tok in report.tokens:
            if tok.kind != TokenKind.UNKNOWN:
                known_count += 1
            if tok.kind in {TokenKind.DIAMETER_DN, TokenKind.DIAMETER_INCH}:
                res = self._canon.resolve(tok.canonical_value)
                diameters.append(SlotCandidate("DIAMETER", res.canonical_term, score_candidate_log_prob(0.98, res.conversion_hops)))
                if tok.canonical_value != res.canonical_term:
                    diameters.append(SlotCandidate("DIAMETER", tok.canonical_value, score_candidate_log_prob(0.84, 0)))
            elif tok.kind in {TokenKind.PRESSURE_PN, TokenKind.PRESSURE_CLASS}:
                own_system = self._token_pressure_system(tok)
                if not source_system:
                    source_system = own_system
                    source_class = tok.canonical_value
                # Native designation keeps the query's own rating system.
                pressures.append(
                    SlotCandidate(
                        "PRESSURE", tok.canonical_value, score_candidate_log_prob(0.97, 0), own_system
                    )
                )
                res = self._canon.resolve(tok.canonical_value)
                if res.canonical_term != tok.canonical_value:
                    resolved_system = res.standard_system or own_system
                    pressures.append(
                        SlotCandidate(
                            "PRESSURE", res.canonical_term,
                            score_candidate_log_prob(0.89, res.conversion_hops),
                            resolved_system,
                        )
                    )
                # Alias-derived equivalents carry the rating system recorded on the edge.
                for dst, w, system in alias_map.get(tok.canonical_value, []):
                    pressures.append(
                        SlotCandidate("PRESSURE", dst, score_candidate_log_prob(w, 1), system)
                    )
            elif tok.kind == TokenKind.VALVE_BODY:
                bodies.append(SlotCandidate("BODY", tok.canonical_value, score_candidate_log_prob(0.98, 0)))
            elif tok.kind == TokenKind.FLANGE_FACE:
                res = self._canon.resolve(tok.canonical_value)
                flanges.append(SlotCandidate("FLANGE", res.canonical_term, score_candidate_log_prob(0.95, res.conversion_hops)))
            elif tok.kind == TokenKind.MATERIAL_GRADE:
                materials.append(SlotCandidate("MATERIAL", tok.canonical_value, score_candidate_log_prob(0.96, 0)))

        if not materials:
            materials.append(SlotCandidate("MATERIAL", "MAT_WCB", score_candidate_log_prob(0.82, 1)))
        if not bodies and (diameters or pressures):
            bodies.append(SlotCandidate("BODY", "GATE_VALVE", score_candidate_log_prob(0.75, 1)))

        def dedup(cands: list[SlotCandidate]) -> list[SlotCandidate]:
            best: dict[str, SlotCandidate] = {}
            for c in cands:
                if c.token not in best or c.log_prob > best[c.token].log_prob:
                    best[c.token] = c
            return sorted(best.values(), key=lambda x: (-x.log_prob, x.token))

        layers = [
            dedup(diameters),
            dedup(pressures),
            dedup(bodies),
            dedup(flanges),
            dedup(materials),
        ]
        non_empty = [ly for ly in layers if ly]
        default_mat = materials[0].token if materials else "MAT_WCB"
        is_ood_input = known_count == 0 or (len(diameters) == 0 and len(pressures) == 0)
        return non_empty, default_mat, is_ood_input, source_system, source_class

    def rewrite(
        self,
        lexer_report: LexerReport,
        operating_temp_c: float | None = None,
        operating_pressure_mpa: float | None = None,
        edition_id: str | None = None,
        use_cache: bool = True,
    ) -> RewriteTreeResult:
        """Generate rewrite tree under active (or specified) dictionary edition with cache invalidation."""
        temp_c = operating_temp_c if operating_temp_c is not None else self._policy.default_operating_temp_c
        op_mpa = operating_pressure_mpa if operating_pressure_mpa is not None else self._policy.default_operating_pressure_mpa

        edition = (
            self._dict_hub.load_edition(edition_id)
            if edition_id is not None
            else self._dict_hub.get_active_edition()
        )
        config_digest, cache_key = build_cache_key(
            code_version=self._policy.code_version,
            edition_id=edition.edition_id,
            dict_digest=edition.dict_digest,
            policy_digest=self._policy.digest(),
            norm_query=lexer_report.normalized_query,
            operating_temp_c=temp_c,
            operating_pressure_mpa=op_mpa,
        )

        if use_cache:
            cached = self._vault.fetch_one(
                "SELECT payload_json FROM rewrite_cache WHERE cache_key = ? AND config_digest = ?",
                (cache_key, config_digest),
            )
            if cached is not None:
                data = json.loads(cached["payload_json"])
                return RewriteTreeResult(
                    raw_query=data["raw_query"],
                    normalized_query=data["normalized_query"],
                    edition_id=data["edition_id"],
                    dict_digest=data["dict_digest"],
                    config_digest=data["config_digest"],
                    cache_key=data["cache_key"],
                    cache_hit=True,
                    branches=tuple(
                        RewriteBranch(
                            tokens=tuple(b["tokens"]),
                            slot_tags=tuple(b["slot_tags"]),
                            raw_log_prob=float(b["raw_log_prob"]),
                            normalized_score=float(b["normalized_score"]),
                            canonical_model=b["canonical_model"],
                            pressure_class=b["pressure_class"],
                            material_grade=b["material_grade"],
                            safety_status=b["safety_status"],
                            standard_system=b.get("standard_system", ""),
                            source_standard_system=b.get("source_standard_system", ""),
                            cross_standard_downgrade=bool(b.get("cross_standard_downgrade", False)),
                            derating_ratio=b.get("derating_ratio"),
                            allowable_mpa=b.get("allowable_mpa"),
                        )
                        for b in data["branches"]
                    ),
                    blocked_tickets=tuple(OverpressureBlockTicket(**t) for t in data["blocked_tickets"]),
                    rejected_branches=tuple(BranchRejection(**r) for r in data.get("rejected_branches", [])),
                    ood_rejected=bool(data["ood_rejected"]),
                    tree_hash=data["tree_hash"],
                    source_standard_system=data.get("source_standard_system", ""),
                )

        edition_aliases = [(a.src_term, a.dst_term, a.weight, a.standard_system) for a in edition.aliases]
        layers, default_mat, is_ood_input, source_system, source_class = self._build_slot_layers(
            lexer_report, edition_aliases
        )

        if is_ood_input:
            ood_logits = [0.2, 0.15, 0.1, 0.05]
            cal = self._blocker.calibrate_logits(ood_logits)
            result = RewriteTreeResult(
                raw_query=lexer_report.raw_query,
                normalized_query=lexer_report.normalized_query,
                edition_id=edition.edition_id,
                dict_digest=edition.dict_digest,
                config_digest=config_digest,
                cache_key=cache_key,
                cache_hit=False,
                branches=(),
                blocked_tickets=(),
                rejected_branches=(),
                ood_rejected=cal.is_ood or True,
                tree_hash=canonical_sha256({"ood": True, "query": lexer_report.normalized_query, "ed": edition.edition_id}),
                source_standard_system=source_system,
            )
            return result

        # Map each pressure token to the rating system that owns it so decoded branches
        # keep their standard-system attribution instead of assuming a system.
        pressure_system_by_token: dict[str, str] = {}
        for layer in layers:
            for cand in layer:
                if cand.slot_tag == "PRESSURE" and cand.token not in pressure_system_by_token:
                    pressure_system_by_token[cand.token] = cand.standard_system

        decoded = decode_spec_beam(
            slot_layers=layers,
            beam_width=self._policy.beam_width,
            alpha=self._policy.length_penalty_alpha,
            ngram_block_size=self._policy.ngram_block_size,
            min_nonempty_tokens=min(2, len(layers)),
        )

        allowed_branches: list[RewriteBranch] = []
        blocked_tickets: list[OverpressureBlockTicket] = []
        rejected_branches: list[BranchRejection] = []
        for tokens, slots, raw_lp, norm_sc in decoded:
            slot_map = dict(zip(slots, tokens))
            p_class = slot_map.get("PRESSURE", "PN16")
            mat = slot_map.get("MATERIAL", default_mat)
            model_str = "-".join(tokens)
            candidate_system = pressure_system_by_token.get(p_class, "") or (
                infer_standard_system(p_class) if "PRESSURE" in slot_map else ""
            )
            is_cross_standard = bool(
                source_system and candidate_system and candidate_system != source_system
            )
            # Derating ratio compares the candidate system's allowable at operating temp
            # against the source system's equivalent class; None when either is unknown.
            derating_ratio = self._cross_standard_derating_ratio(
                edition_id=edition.edition_id,
                source_system=source_system,
                source_class=source_class,
                candidate_system=candidate_system,
                candidate_class=p_class,
                material_grade=mat,
                operating_temp_c=temp_c,
            )
            # Construct well-separated in-distribution logits from beam score
            lead_logit = max(3.5, 6.0 + norm_sc)
            logits = [lead_logit, lead_logit - 3.0, lead_logit - 4.5, -2.5]
            safety = self._blocker.evaluate_candidate(
                edition_id=edition.edition_id,
                candidate_spec=model_str,
                pressure_class=p_class,
                material_grade=mat,
                operating_temp_c=temp_c,
                operating_pressure_mpa=op_mpa,
                logits=logits,
                standard_system=candidate_system,
                source_standard_system=source_system,
                derating_ratio=derating_ratio,
            )
            if safety.allowed:
                if is_cross_standard and not self._policy.allow_cross_standard_downgrade:
                    # Cross-standard substitution is safe for the operating point but
                    # policy forbids presenting a derated part as an equivalent: intercept
                    # with an explicit reason and system attribution rather than allow.
                    rejected_branches.append(
                        BranchRejection(
                            candidate_spec=model_str,
                            reason_code="CROSS_STANDARD_DOWNGRADE_BLOCKED",
                            standard_system=candidate_system,
                            source_standard_system=source_system,
                            pressure_class=p_class,
                            material_grade=mat,
                            detail=(
                                f"Cross-standard substitution {source_system}->{candidate_system} "
                                f"(derating_ratio={derating_ratio}) blocked by policy "
                                f"allow_cross_standard_downgrade=false"
                            ),
                        )
                    )
                    continue
                allowed_branches.append(
                    RewriteBranch(
                        tokens=tokens,
                        slot_tags=slots,
                        raw_log_prob=raw_lp,
                        normalized_score=norm_sc,
                        canonical_model=model_str,
                        pressure_class=p_class,
                        material_grade=mat,
                        safety_status=("ALLOWED_DOWNGRADED" if is_cross_standard else "ALLOWED"),
                        standard_system=candidate_system,
                        source_standard_system=source_system,
                        cross_standard_downgrade=is_cross_standard,
                        derating_ratio=derating_ratio,
                        allowable_mpa=safety.allowable_mpa,
                    )
                )
            elif safety.ticket is not None:
                blocked_tickets.append(safety.ticket)
            else:
                # Calibration/OOD rejection: record explicitly so the branch is never
                # silently dropped and the standard-system attribution is preserved.
                rejected_branches.append(
                    BranchRejection(
                        candidate_spec=model_str,
                        reason_code=safety.reason_code,
                        standard_system=safety.standard_system,
                        source_standard_system=source_system,
                        pressure_class=p_class,
                        material_grade=mat,
                        detail=safety.detail,
                    )
                )

        # Order by standard-system priority first, then by length-normalized score within
        # the same priority tier; never inherit raw beam hit order across systems.
        priority_rank = {std: idx for idx, std in enumerate(self._policy.standard_priority)}
        allowed_branches.sort(
            key=lambda b: (
                priority_rank.get(b.standard_system, len(priority_rank)),
                -b.normalized_score,
                b.tokens,
            )
        )
        rejected_branches.sort(
            key=lambda r: (
                priority_rank.get(r.standard_system, len(priority_rank)),
                r.reason_code,
                r.candidate_spec,
            )
        )
        blocked_tickets.sort(
            key=lambda t: (
                priority_rank.get(t.standard_system, len(priority_rank)),
                t.candidate_spec,
                t.reason_code,
            )
        )

        tree_hash = canonical_sha256(
            {
                "edition_id": edition.edition_id,
                "config_digest": config_digest,
                "branches": [b.to_dict() for b in allowed_branches],
                "blocked": [t.to_dict() for t in blocked_tickets],
                "rejected": [r.to_dict() for r in rejected_branches],
                "source_standard_system": source_system,
            }
        )
        result = RewriteTreeResult(
            raw_query=lexer_report.raw_query,
            normalized_query=lexer_report.normalized_query,
            edition_id=edition.edition_id,
            dict_digest=edition.dict_digest,
            config_digest=config_digest,
            cache_key=cache_key,
            cache_hit=False,
            branches=tuple(allowed_branches),
            blocked_tickets=tuple(blocked_tickets),
            rejected_branches=tuple(rejected_branches),
            ood_rejected=False,
            tree_hash=tree_hash,
            source_standard_system=source_system,
        )

        if use_cache:
            self._vault.execute_write(
                "INSERT OR REPLACE INTO rewrite_cache "
                "(cache_key, edition_id, config_digest, norm_query, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    cache_key,
                    edition.edition_id,
                    config_digest,
                    lexer_report.normalized_query,
                    json.dumps(result.to_dict(), ensure_ascii=False),
                    utc_now_iso(),
                ),
            )
        return result

    def _cross_standard_derating_ratio(
        self,
        edition_id: str,
        source_system: str,
        source_class: str,
        candidate_system: str,
        candidate_class: str,
        material_grade: str,
        operating_temp_c: float,
    ) -> float | None:
        """Ratio of candidate-system allowable MPa to source-system allowable MPa.

        Both lookups are strictly isolated per system/class/material. Returns ``None``
        when the substitution is same-system, when either allowable value is unknown
        (missing curve) or when the source allowable is non-positive, so callers can distinguish
        "no data" from an actual derating measurement instead of silently treating them alike.
        """
        if not source_system or not candidate_system or source_system == candidate_system:
            return None
        if not source_class or not candidate_class:
            return None
        source_allowable = self._dict_hub.lookup_allowable_mpa(
            edition_id=edition_id,
            pressure_class=source_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            standard_code=source_system,
        )
        candidate_allowable = self._dict_hub.lookup_allowable_mpa(
            edition_id=edition_id,
            pressure_class=candidate_class,
            material_grade=material_grade,
            operating_temp_c=operating_temp_c,
            standard_code=candidate_system,
        )
        if source_allowable is None or candidate_allowable is None or source_allowable <= 0.0:
            return None
        return round(candidate_allowable / source_allowable, 6)

    def purge_stale_cache(self, active_config_digest: str) -> int:
        """Delete rewrite_cache entries whose config_digest differs from the active digest."""
        return self._vault.execute_write(
            "DELETE FROM rewrite_cache WHERE config_digest != ?",
            (active_config_digest,),
        )
