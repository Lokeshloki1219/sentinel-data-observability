"""
Sentinel — Suppression Rule Management (Spec §7.11, §12).

A ``not_a_problem`` resolution creates one rule per anomaly of the incident.
Rules are deliberately narrow so one click can never blind a check:

* scoped to the anomaly's **stage** and exact metric/check type,
* **expire** after ``SUPPRESSION_TTL_DAYS``,
* ``raise_threshold`` with a **signed** limit: only deviations in the same
  direction and no larger than ``SUPPRESSION_MARGIN`` × the dismissed one are
  dropped — dismissing a +25% surge never hides a -90% drop.

Schema anomalies get no rule: accepting them re-admits the run to the baseline
(the new schema becomes the reference) instead.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from config import config
from schemas import (
    Anomaly,
    CheckType,
    Incident,
    SuppressionEffect,
    SuppressionMatch,
    SuppressionRule,
)


def create_suppression_from_incident(incident: Incident, store) -> List[SuppressionRule]:
    """Create and persist one narrow rule per (non-schema) anomaly of *incident*."""
    if not incident.anomalies:
        raise ValueError(
            f"Cannot create suppression rule from incident '{incident.incident_id}': no anomalies attached."
        )
    now = datetime.now(timezone.utc)
    rules: List[SuppressionRule] = []
    for a in incident.anomalies:
        if a.check_type == CheckType.schema:
            continue
        rule = SuppressionRule(
            rule_id=str(uuid.uuid4()),
            dataset=incident.dataset,
            match=SuppressionMatch(metric=a.metric, check_type=a.check_type.value, condition="same_sign"),
            effect=SuppressionEffect.raise_threshold,
            param=float(a.deviation) * config.SUPPRESSION_MARGIN,
            created_from_incident=incident.incident_id,
            created_at=now,
            stage=a.stage,
            expires_at=now + timedelta(days=config.SUPPRESSION_TTL_DAYS),
        )
        store.save_suppression_rule(rule)
        rules.append(rule)
    return rules


def rule_suppresses(rule: SuppressionRule, anomaly: Anomaly, now: Optional[datetime] = None) -> bool:
    """Whether *rule* drops *anomaly* (expiry, scope, then effect)."""
    now = now or datetime.now(timezone.utc)
    if rule.expires_at is not None:
        exp = rule.expires_at if rule.expires_at.tzinfo else rule.expires_at.replace(tzinfo=timezone.utc)
        if now >= exp:
            return False
    if rule.dataset != anomaly.dataset:
        return False
    if rule.stage is not None and rule.stage != anomaly.stage:
        return False
    if rule.match.metric not in ("*", anomaly.metric):
        return False
    if rule.match.check_type not in ("*", anomaly.check_type.value):
        return False

    if rule.effect == SuppressionEffect.suppress:
        return True  # legacy blanket rule (explicit human decision)
    if rule.effect == SuppressionEffect.raise_threshold and rule.param is not None:
        dev = float(anomaly.deviation)
        if rule.match.condition == "same_sign" and rule.param != 0 and dev != 0:
            if math.copysign(1, dev) != math.copysign(1, rule.param):
                return False
        return abs(dev) <= abs(rule.param)
    return False
