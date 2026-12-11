"""
Sentinel — Statistical Detection Functions.

Pure-function statistical primitives used by the detection rule engine.
Each function is deterministic given its inputs and carries no side effects.
"""

from __future__ import annotations

import logging
import math
from typing import Dict, List

import numpy as np

_OTHER = "__other__"  # the bucket observability.metrics folds rare categories into

logger = logging.getLogger(__name__)

# Floor for empty categories in PSI (the usual 1e-4): a tiny epsilon makes a
# brand-new rare category alone look like massive drift.
_EPS = 1e-4

# Sigma floor for (near-)constant histories: 1% of the baseline level, or an
# absolute 1e-3 for rates near zero — so a constant series does not turn every
# tiny change into an "infinite" z-score.
_REL_SIGMA_FLOOR = 0.01
_ABS_SIGMA_FLOOR = 1e-3


def compute_zscore(current: float, history: List[float]) -> float:
    """Compute a rolling z-score of *current* against *history*.

    Parameters
    ----------
    current : float
        The latest observed value.
    history : list[float]
        Past observed values (at least 2 are needed for a meaningful
        standard deviation).

    Returns
    -------
    float
        The z-score.  Returns ``0.0`` when *history* is too short or
        *current* equals the baseline mean.  sigma is floored at
        ``max(1% of |mean|, 1e-3)`` so a (near-)constant history yields a
        large-but-proportionate score instead of an infinite one.
    """
    if len(history) < 2:
        return 0.0
    arr = np.array(history, dtype=np.float64)
    mu = float(np.mean(arr))
    sigma = float(np.std(arr, ddof=1))
    if math.isclose(current, mu):
        return 0.0
    sigma = max(sigma, _REL_SIGMA_FLOOR * abs(mu), _ABS_SIGMA_FLOOR)
    return (current - mu) / sigma


def align_profiles(profiles: List[Dict[str, float]]) -> List[Dict[str, float]]:
    """Give truncated profiles (top categories + "other") the same categories.

    A category a profile doesn't list is hiding in its "other" bucket at no more than
    the profile's smallest listed share. It is estimated at the share the other profiles
    list for it, capped by that bound; together the estimates share out what is in "other".
    A category crossing the top-N cut-off then isn't mistaken for drift, while a large
    category that appears, vanishes or is renamed can't hide: it is far above the bound.
    """
    if not any(_OTHER in p for p in profiles):
        return profiles
    seen: Dict[str, List[float]] = {}
    for p in profiles:
        for k, v in p.items():
            if k != _OTHER:
                seen.setdefault(k, []).append(v)
    typical = {k: sum(v) / len(v) for k, v in seen.items()}
    out = []
    for p in profiles:
        q = {k: v for k, v in p.items() if k != _OTHER}
        if _OTHER in p:  # an untruncated profile lists everything it has: missing means 0
            left = p[_OTHER]
            bound = min(q.values(), default=left)
            est = {k: min(t, bound) for k, t in typical.items() if k not in q}
            total = sum(est.values())
            # Share "other" across all missing categories in proportion, not first-come:
            # several categories crossing the cut-off together must not leave some at zero.
            scale = min(1.0, left / total) if total > 0 else 1.0
            q.update({k: v * scale for k, v in est.items()})
            q[_OTHER] = left - total * scale
        out.append(q)
    return out


def compute_psi(
    current_dist: Dict[str, float],
    baseline_dist: Dict[str, float],
    bins: int = 10,
) -> float:
    """Compute the Population Stability Index (PSI) between two
    categorical distributions.

    Both *current_dist* and *baseline_dist* map category names to
    relative frequencies (should each sum to ≈ 1.0).

    PSI = Σ (p_i − q_i) × ln(p_i / q_i)

    Parameters
    ----------
    current_dist : dict[str, float]
        Current (observed) distribution.
    baseline_dist : dict[str, float]
        Expected / baseline distribution.
    bins : int
        Unused for categorical PSI but kept in the signature for API
        symmetry with histogram-based PSI.

    Returns
    -------
    float
        PSI value.  Typical thresholds:
        - < 0.10  → no significant shift
        - 0.10–0.25 → moderate shift
        - > 0.25  → significant shift
    """
    if _OTHER in current_dist or _OTHER in baseline_dist:
        current_dist, baseline_dist = align_profiles([current_dist, baseline_dist])

    all_keys = set(current_dist.keys()) | set(baseline_dist.keys())
    if not all_keys:
        return 0.0

    psi = 0.0
    for key in all_keys:
        p = current_dist.get(key, 0.0) + _EPS  # current
        q = baseline_dist.get(key, 0.0) + _EPS  # baseline
        psi += (p - q) * np.log(p / q)

    return float(psi)
