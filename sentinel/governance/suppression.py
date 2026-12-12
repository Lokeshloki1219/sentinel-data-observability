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

from sentinel.config import config
from sentinel.schemas import (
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
            observed_limit=_observed_limit(a),
        )
        store.save_suppression_rule(rule)
        rules.append(rule)
    return rules


def _num(x) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _obs(a: Anomaly) -> Optional[float]:
    """The observed value; for an observed {min, max} range, the end that crossed its bound further."""
    if not isinstance(a.observed, dict):
        return _num(a.observed)
    if not isinstance(a.expected, dict):
        return None
    lo, hi = _num(a.observed.get("min")), _num(a.observed.get("max"))
    elo, ehi = _num(a.expected.get("min")), _num(a.expected.get("max"))
    if None in (lo, hi, elo, ehi):
        return None
    return hi if hi - ehi >= elo - lo else lo


def _both_bounds_crossed(a: Anomaly) -> bool:
    obs, exp = a.observed, a.expected
    if not (isinstance(obs, dict) and isinstance(exp, dict)):
        return False
    lo, hi = _num(obs.get("min")), _num(obs.get("max"))
    elo, ehi = _num(exp.get("min")), _num(exp.get("max"))
    return None not in (lo, hi, elo, ehi) and lo < elo and hi > ehi


def _crossed_max(a: Anomaly) -> Optional[bool]:
    """For a min/max-bounded check: did *observed* cross the upper bound? (None if not bounded.)

    Taken from the value, not the deviation's sign: mean_range reports a positive
    deviation on either side of its range.
    """
    obs = _obs(a)
    if not isinstance(a.expected, dict) or obs is None:
        return None
    hi = _num(a.expected.get("max"))
    return hi is not None and obs > hi


def _observed_limit(a: Anomaly) -> Optional[float]:
    """``expected + margin × (observed − expected)`` in the metric's own units, or None."""
    obs, exp = _obs(a), a.expected
    if isinstance(exp, dict):  # explicit bounds: measure from the bound that was crossed
        exp = exp.get("max") if _crossed_max(a) else exp.get("min")
    exp = _num(exp)
    if obs is None or exp is None or obs == exp:
        return None
    return exp + config.SUPPRESSION_MARGIN * (obs - exp)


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
        obs = _obs(anomaly)
        if rule.observed_limit is not None and obs is not None:
            if _both_bounds_crossed(anomaly):  # a rule covers one side of the range only
                return False
            high = _crossed_max(anomaly)
            if high is None:  # unbounded metric: the deviation's sign gives the direction
                return obs <= rule.observed_limit if rule.param > 0 else obs >= rule.observed_limit
            hi = _num(anomaly.expected.get("max"))
            if high != (hi is not None and rule.observed_limit >= hi):  # dismissed the other bound
                return False
            return obs <= rule.observed_limit if high else obs >= rule.observed_limit
        return abs(dev) <= abs(rule.param)
    return False
