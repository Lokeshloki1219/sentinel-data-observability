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
        # Truncated profiles (top categories + "other") pick their top per run, so a category
        # near the cut-off can switch buckets on a tiny count change. A category listed on one
        # side only is folded into "other" on both sides when it is small enough to be hiding
        # in the other side's "other" (no larger than the smallest category that side lists).
        # A large category that appears, vanishes or is renamed stays explicit and still scores.
        def smallest(d: Dict[str, float]) -> float:
            listed = [v for k, v in d.items() if k != _OTHER]
            return min(listed) if _OTHER in d and listed else -1.0  # no "other": nothing hides

        hidden = ({k for k, v in baseline_dist.items() if k not in current_dist and v <= smallest(current_dist)}
                  | {k for k, v in current_dist.items() if k not in baseline_dist and v <= smallest(baseline_dist)})
        hidden.discard(_OTHER)

        def fold(d: Dict[str, float]) -> Dict[str, float]:
            return {**{k: v for k, v in d.items() if k not in hidden and k != _OTHER},
                    _OTHER: d.get(_OTHER, 0.0) + sum(v for k, v in d.items() if k in hidden)}
        current_dist, baseline_dist = fold(current_dist), fold(baseline_dist)

    all_keys = set(current_dist.keys()) | set(baseline_dist.keys())
    if not all_keys:
        return 0.0

    psi = 0.0
    for key in all_keys:
        p = current_dist.get(key, 0.0) + _EPS  # current
        q = baseline_dist.get(key, 0.0) + _EPS  # baseline
        psi += (p - q) * np.log(p / q)

    return float(psi)
