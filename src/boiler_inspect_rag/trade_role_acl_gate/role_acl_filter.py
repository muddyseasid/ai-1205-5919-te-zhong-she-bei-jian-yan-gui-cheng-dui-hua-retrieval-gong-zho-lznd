"""Pre-retrieval trade ACL policy evaluator and cross-trade intent detector."""

from __future__ import annotations

from typing import Iterable, Mapping

from .contracts import (
    AclDeniedClause,
    ClauseSecurityMeta,
    InspectorCredential,
)

_TRADE_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "NDT_RT_UT": ("射线检测", "底片黑度", "透照厚度比", "像质计", "超声评片", "nb/t 47013", "47013.2"),
    "VESSEL_COMPREHENSIVE": ("固定式压力容器", "液氨储罐", "tsg 21", "湿硫化氢"),
    "BOILER_PERIODIC": ("蒸汽锅炉", "锅筒", "tsg 11", "下降管"),
    "SAFETY_VALVE_BENCH": ("安全阀校验", "铅封", "回座压力", "tsg zf001"),
}

_DEFAULT_TIER_RANK: dict[str, int] = {
    "PUBLIC_REGULATION": 1,
    "INTERNAL_TECH": 2,
    "RESTRICTED_NDT": 3,
}


def validate_credential(
    credential: InspectorCredential,
    as_of_date: str,
    known_trades: Iterable[str],
) -> tuple[bool, str, tuple[str, ...]]:
    """Validate inspector certificate status, expiry date, and registered trade codes."""
    if credential.credential_status.upper() != "ACTIVE":
        return False, "ERR_CREDENTIAL_SUSPENDED_OR_EXPIRED", ()
    if credential.valid_until < as_of_date:
        return False, "ERR_CREDENTIAL_EXPIRED", ()
    known = set(known_trades)
    effective = tuple(trade for trade in credential.certified_trades if trade in known)
    if not effective:
        return False, "ERR_ACL_NO_CERTIFIED_TRADES", ()
    return True, "ACL_AUTHORIZED", effective


def detect_cross_trade_intent(
    query_text: str,
    effective_trades: tuple[str, ...],
) -> tuple[bool, tuple[str, ...]]:
    """Detect whether the query explicitly requests restricted clauses outside inspector trades."""
    lowered = query_text.lower()
    active_set = set(effective_trades)
    blocked_targets: list[str] = []
    # Only flag explicit restricted cross-trade domain intents (e.g., NDT_RT_UT without NDT cert)
    for trade_code, keywords in _TRADE_INTENT_KEYWORDS.items():
        if trade_code in active_set:
            continue
        if trade_code == "NDT_RT_UT" and any(kw in lowered for kw in keywords):
            blocked_targets.append(trade_code)
        elif trade_code == "VESSEL_COMPREHENSIVE" and "BOILER_PERIODIC" in active_set and "tsg 21" in lowered:
            blocked_targets.append(trade_code)
    return bool(blocked_targets), tuple(blocked_targets)


def evaluate_clause_access(
    clause: ClauseSecurityMeta,
    effective_trades: tuple[str, ...],
    inspector_max_tier: str,
    trade_policies: Mapping[str, Mapping[str, object]],
    tier_ranks: Mapping[str, int] | None = None,
) -> tuple[bool, str]:
    """Check whether an inspector may retrieve a specific clause under trade & tier ACL."""
    ranks = tier_ranks or _DEFAULT_TIER_RANK
    insp_rank = ranks.get(inspector_max_tier, 1)
    clause_rank = ranks.get(clause.security_tier, 99)

    allowed_set = set(clause.allowed_trades)
    eff_set = set(effective_trades)
    if not (allowed_set & eff_set):
        return False, "ERR_TRADE_ROLE_MISMATCH"

    # Verify policy tier cap across matching certified trades
    matching_policy_ranks = [
        ranks.get(str(trade_policies.get(tr, {}).get("max_security_tier", inspector_max_tier)), 1)
        for tr in (allowed_set & eff_set)
    ]
    effective_tier_cap = min(insp_rank, max(matching_policy_ranks) if matching_policy_ranks else insp_rank)
    if clause_rank > effective_tier_cap:
        return False, "ERR_SECURITY_TIER_EXCEEDED"

    # Enforce explicit cross-trade restriction rules from policy
    for tr in eff_set:
        restricted_from = trade_policies.get(tr, {}).get("restricted_from_trades", ())
        if isinstance(restricted_from, (list, tuple)) and set(clause.allowed_trades).issubset(set(restricted_from)):
            return False, "ERR_EXPLICIT_TRADE_WALL"

    return True, "ACL_PERMITTED"


def partition_clauses_by_acl(
    clauses: Iterable[ClauseSecurityMeta],
    credential: InspectorCredential,
    as_of_date: str,
    trade_policies: Mapping[str, Mapping[str, object]],
    tier_ranks: Mapping[str, int] | None = None,
) -> tuple[bool, str, tuple[str, ...], tuple[str, ...], tuple[AclDeniedClause, ...]]:
    """Partition candidate clauses into authorized IDs and denied audit entries."""
    cred_ok, cred_reason, effective_trades = validate_credential(
        credential, as_of_date, trade_policies.keys()
    )
    if not cred_ok:
        denied_all = tuple(
            AclDeniedClause(
                clause_id=c.clause_id,
                standard_id=c.standard_id,
                required_trades=c.allowed_trades,
                clause_security_tier=c.security_tier,
                reason_code=cred_reason,
            )
            for c in clauses
        )
        return False, cred_reason, (), (), denied_all

    permitted: list[str] = []
    denied: list[AclDeniedClause] = []
    for clause in clauses:
        ok, reason = evaluate_clause_access(
            clause=clause,
            effective_trades=effective_trades,
            inspector_max_tier=credential.max_security_tier,
            trade_policies=trade_policies,
            tier_ranks=tier_ranks,
        )
        if ok:
            permitted.append(clause.clause_id)
        else:
            denied.append(
                AclDeniedClause(
                    clause_id=clause.clause_id,
                    standard_id=clause.standard_id,
                    required_trades=clause.allowed_trades,
                    clause_security_tier=clause.security_tier,
                    reason_code=reason,
                )
            )
    return True, cred_reason, effective_trades, tuple(permitted), tuple(denied)
