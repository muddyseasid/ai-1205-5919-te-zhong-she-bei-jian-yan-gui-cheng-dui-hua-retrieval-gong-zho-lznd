"""Service facade for M2 pre-retrieval inspector trade-role ACL gating."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from boiler_inspect_rag.core import AclViolationError, load_acl_policies

from .contracts import AclGateDecision, ClauseSecurityMeta, InspectorCredential
from .role_acl_filter import detect_cross_trade_intent, partition_clauses_by_acl


class TradeRoleAclGateService:
    """Block unauthorized cross-trade clauses and expired credentials before retrieval."""

    def __init__(self, policy_config: Mapping[str, Any] | None = None) -> None:
        cfg = dict(policy_config) if policy_config is not None else load_acl_policies()
        self._trade_policies: dict[str, dict[str, Any]] = dict(cfg.get("trades", {}))
        self._tier_ranks: dict[str, int] = dict(
            cfg.get(
                "security_tier_rank",
                {"PUBLIC_REGULATION": 1, "INTERNAL_TECH": 2, "RESTRICTED_NDT": 3},
            )
        )

    @property
    def registered_trades(self) -> tuple[str, ...]:
        return tuple(sorted(self._trade_policies.keys()))

    def filter_authorized_clauses(
        self,
        credential: InspectorCredential,
        clauses: Iterable[ClauseSecurityMeta],
        query_text: str = "",
        as_of_date: str = "2026-12-01",
    ) -> AclGateDecision:
        """Evaluate credential validity, cross-trade query intent, and clause-level access."""
        cred_ok, reason_code, eff_trades, permitted, denied = partition_clauses_by_acl(
            clauses=clauses,
            credential=credential,
            as_of_date=as_of_date,
            trade_policies=self._trade_policies,
            tier_ranks=self._tier_ranks,
        )
        cross_blocked, blocked_targets = detect_cross_trade_intent(query_text, eff_trades)
        if cred_ok and cross_blocked:
            final_reason = "ERR_CROSS_TRADE_QUERY_BLOCKED"
        elif cred_ok and not permitted:
            final_reason = "ERR_ACL_EMPTY_AUTHORIZED_SET"
        else:
            final_reason = reason_code

        return AclGateDecision(
            credential_valid=cred_ok,
            reason_code=final_reason,
            effective_trades=eff_trades,
            authorized_clause_ids=permitted,
            denied_clauses=denied,
            cross_trade_intent_blocked=cross_blocked,
            blocked_intent_trades=blocked_targets,
        )

    def assert_clause_authorized(
        self,
        credential: InspectorCredential,
        clause: ClauseSecurityMeta,
        as_of_date: str = "2026-12-01",
    ) -> None:
        """Raise AclViolationError if a single clause is outside the inspector's trade scope."""
        decision = self.filter_authorized_clauses(
            credential=credential,
            clauses=[clause],
            as_of_date=as_of_date,
        )
        if clause.clause_id not in decision.authorized_clause_ids:
            detail = decision.denied_clauses[0].to_dict() if decision.denied_clauses else {}
            raise AclViolationError(
                code=decision.reason_code,
                message=f"Inspector {credential.inspector_id} is not authorized for clause {clause.clause_id}",
                details=detail,
            )
