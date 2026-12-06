"""Service facade for M5 checklist construction and zero-violation citation verification."""

from __future__ import annotations

from typing import Mapping, Sequence

from boiler_inspect_rag.core import CitationGroundingError, load_defaults_config
from boiler_inspect_rag.pressure_clause_search import ClauseRecord, SearchResponse
from boiler_inspect_rag.standard_supersede_dag import StandardSupersedeDagService
from boiler_inspect_rag.trade_role_acl_gate import AclGateDecision
from boiler_inspect_rag.vessel_turn_resolver import TurnResolutionResult

from .contracts import ChecklistStep, ChecklistVerificationReport, CitationRejection
from .span_grounder import build_candidate_step, verify_exact_span


class EvidenceSpanVerifierService:
    """Verify every sentence-level checklist item against ACL, active standards, and exact spans."""

    def __init__(self, max_items: int | None = None) -> None:
        cfg = load_defaults_config().get("verification", {})
        self._max_items = int(max_items if max_items is not None else cfg.get("max_checklist_items", 6))

    def build_and_verify(
        self,
        turn_result: TurnResolutionResult,
        acl_decision: AclGateDecision,
        search_response: SearchResponse,
        supersede_service: StandardSupersedeDagService,
        clause_lookup: Mapping[str, ClauseRecord],
        as_of_date: str = "2026-12-01",
    ) -> ChecklistVerificationReport:
        """Build sentence-by-sentence checklist from search hits and enforce zero violations."""
        if not acl_decision.credential_valid:
            return ChecklistVerificationReport(
                status="BLOCKED_ACL",
                reason_code=acl_decision.reason_code,
            )
        if acl_decision.cross_trade_intent_blocked and not search_response.hits:
            return ChecklistVerificationReport(
                status="BLOCKED_ACL",
                reason_code=acl_decision.reason_code,
            )
        if search_response.is_ood_rejected:
            return ChecklistVerificationReport(
                status="OOD_ABSTAIN",
                reason_code=search_response.reason_code,
            )
        if search_response.status == "EMPTY_AUTHORIZED_CORPUS" or not search_response.hits:
            return ChecklistVerificationReport(
                status="EMPTY_CORPUS",
                reason_code=search_response.reason_code,
            )

        raw_steps: list[ChecklistStep] = []
        for idx, hit in enumerate(search_response.hits[: self._max_items], start=1):
            quote, c_start, c_end, b_start, b_end, p_note = build_candidate_step(
                idx, hit, turn_result
            )
            raw_steps.append(
                ChecklistStep(
                    step_no=idx,
                    clause_id=hit.clause.clause_id,
                    standard_id=hit.clause.standard_id,
                    section_code=hit.clause.section_code,
                    inspection_action=hit.clause.inspection_action,
                    acceptance_metric=hit.clause.acceptance_metric,
                    pressure_note=p_note,
                    evidence_quote=quote,
                    span_start=c_start,
                    span_end=c_end,
                    byte_start=b_start,
                    byte_end=b_end,
                    calibrated_prob=hit.calibrated_prob,
                )
            )

        report = self.verify_checklist_steps(
            steps=raw_steps,
            acl_decision=acl_decision,
            supersede_service=supersede_service,
            clause_lookup=clause_lookup,
            as_of_date=as_of_date,
            raise_on_violation=False,
        )
        if acl_decision.cross_trade_intent_blocked and report.status == "VERIFIED":
            return ChecklistVerificationReport(
                status="BLOCKED_ACL",
                reason_code=acl_decision.reason_code,
                steps=(),
                rejections=report.rejections,
                zero_revoked_citations=True,
                zero_unauthorized_citations=True,
                all_spans_grounded=True,
            )
        return report

    def verify_checklist_steps(
        self,
        steps: Sequence[ChecklistStep],
        acl_decision: AclGateDecision,
        supersede_service: StandardSupersedeDagService,
        clause_lookup: Mapping[str, ClauseRecord],
        as_of_date: str = "2026-12-01",
        raise_on_violation: bool = False,
    ) -> ChecklistVerificationReport:
        """Independently audit checklist steps for unauthorized, revoked, or mis-aligned citations."""
        authorized_set = set(acl_decision.authorized_clause_ids)
        verified_steps: list[ChecklistStep] = []
        rejections: list[CitationRejection] = []
        revoked_hits = 0
        unauth_hits = 0
        span_failures = 0

        for step in steps:
            acl_ok = step.clause_id in authorized_set
            if not acl_ok:
                unauth_hits += 1
                rejections.append(
                    CitationRejection(
                        clause_id=step.clause_id,
                        standard_id=step.standard_id,
                        reason_code="ERR_UNAUTHORIZED_CLAUSE_CITATION",
                        detail=f"Clause {step.clause_id} is outside authorized trade scope",
                    )
                )
                continue

            std_res = supersede_service.resolve_standard(step.standard_id, as_of_date=as_of_date)
            std_ok = std_res.is_active
            if not std_ok:
                revoked_hits += 1
                rejections.append(
                    CitationRejection(
                        clause_id=step.clause_id,
                        standard_id=step.standard_id,
                        reason_code="ERR_REVOKED_STANDARD_CITATION",
                        detail=f"Standard {step.standard_id} status is {std_res.status} on {as_of_date}",
                    )
                )
                continue

            clause = clause_lookup.get(step.clause_id)
            span_ok = clause is not None and verify_exact_span(
                clause.text,
                step.evidence_quote,
                step.span_start,
                step.span_end,
                step.byte_start,
                step.byte_end,
            )
            if not span_ok:
                span_failures += 1
                rejections.append(
                    CitationRejection(
                        clause_id=step.clause_id,
                        standard_id=step.standard_id,
                        reason_code="ERR_SPAN_GROUNDING_MISMATCH",
                        detail=f"Evidence quote offsets do not match clause {step.clause_id}",
                    )
                )
                continue

            verified_steps.append(
                ChecklistStep(
                    step_no=len(verified_steps) + 1,
                    clause_id=step.clause_id,
                    standard_id=step.standard_id,
                    section_code=step.section_code,
                    inspection_action=step.inspection_action,
                    acceptance_metric=step.acceptance_metric,
                    pressure_note=step.pressure_note,
                    evidence_quote=step.evidence_quote,
                    span_start=step.span_start,
                    span_end=step.span_end,
                    byte_start=step.byte_start,
                    byte_end=step.byte_end,
                    calibrated_prob=step.calibrated_prob,
                    acl_verified=True,
                    standard_active_verified=True,
                    span_verified=True,
                )
            )

        if raise_on_violation and rejections:
            first = rejections[0]
            raise CitationGroundingError(
                code=first.reason_code,
                message=first.detail,
                details={"rejections": [r.to_dict() for r in rejections]},
            )

        if not verified_steps and rejections:
            status = "VERIFICATION_FAILED"
            reason = rejections[0].reason_code
        elif rejections:
            status = "VERIFIED_WITH_DROPPED_CITATIONS"
            reason = "PARTIAL_REJECTIONS_REMOVED"
        else:
            status = "VERIFIED"
            reason = "CHECKLIST_GROUNDED"

        return ChecklistVerificationReport(
            status=status,
            reason_code=reason,
            steps=tuple(verified_steps),
            rejections=tuple(rejections),
            zero_revoked_citations=(revoked_hits == 0),
            zero_unauthorized_citations=(unauth_hits == 0),
            all_spans_grounded=(span_failures == 0),
        )
