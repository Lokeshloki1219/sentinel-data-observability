"""
Sentinel — Evaluation: Experiment Runner (§15).

End-to-end evaluation harness driven by the real control-loop
:func:`sentinel.orchestrator.process_run`.  Generates clean and faulted runs, then
measures detection precision/recall/F1, root-cause attribution, report
quality, the memory-ablation effect, the false-positive trend, and clean-run
robustness.

Phases
------
1. **Clean baseline** — builds the rolling baseline and measures the
   false-positive rate on healthy runs.
2. **Memory bootstrap** — replays *different* fault instances
   (``BOOTSTRAP_SCENARIOS``: other magnitudes / columns / stages / seeds) on a
   throwaway store and writes them to memory, labelled by whether the LLM's
   diagnosis matched ground truth — so retrieval is never handed the answer
   to the exact case being measured.
3. **Measured faults** — injects each ``FAULT_SCENARIOS`` fault on the clean
   baseline store.  Detection latency is measured by re-injecting a fault on
   consecutive runs (up to 3) until it escalates.  Each scenario's incidents
   are triaged (closed) before the next, as an on-call operator would.
4. **LLM arms (``--use-llm``)** — the with-memory and without-memory arms use
   the *identical* procedure on the identical context (only
   ``similar_incidents`` differs), ``LLM_SAMPLES`` samples each (``--samples``); accuracies
   are reported with n and a Wilson 95% CI, rubric scores as mean ± std.

The rubric (``report_rubric``) is a keyword/heuristic scorer, not a human
judgement; treat its absolute numbers as indicative.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Ensure project root is on path
_root = str(Path(__file__).resolve().parent.parent)
if _root not in sys.path:
    sys.path.insert(0, _root)

from evaluation.attribution import evaluate_attribution
from evaluation.detection_metrics import (
    DetectionResult,
    compute_detection_latency,
    compute_fp_trend,
    evaluate_detection,
)
from evaluation.llm_cache import CachedReporter
from evaluation.report_rubric import evaluate_report_quality
from sentinel.config import config
from sentinel.intent.parser import load_intent
from sentinel.memory.embed import build_summary_text
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.orchestrator import process_run
from sentinel.pipeline.faults import FaultSpec
from sentinel.pipeline.flows import run_pipeline
from sentinel.reasoning.reporter import Reporter, make_reporter
from sentinel.schemas import Incident, MemoryRecord, Outcome, ResolutionMethod

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
logger = logging.getLogger("evaluation")


# ── Fault scenarios with expected caused_by ──────────────────────────────

FAULT_SCENARIOS: List[Tuple[FaultSpec, str]] = [
    (FaultSpec(fault_type="row_drop", target="", params={"drop_pct": 0.5}, seed=1), "data_source"),
    (FaultSpec(fault_type="column_null", target="amount", params={"null_pct": 0.3}, seed=2), "data_source"),
    (FaultSpec(fault_type="schema_change", target="oldbalanceOrg", params={"action": "drop"}, seed=3), "schema_change"),
    # a ×10 unit bug introduced by the cleaning step (raw input is fine)
    (FaultSpec(fault_type="distribution_shift", target="amount",
               params={"factor": 10.0, "at_stage": "cleaned_typed"}, seed=4), "pipeline_logic"),
    (FaultSpec(fault_type="stale_data", target="", params={"stale_days": 7}, seed=5), "data_source"),
    (FaultSpec(
        fault_type="operational_cause",
        target="enriched",
        params={
            "job_status": "failed",
            "downstream_fault_type": "row_drop",
            "downstream_target": "rows",
            "downstream_params": {"drop_pct": 0.85},  # failed upstream → heavy data loss
        },
        seed=6,
    ), "upstream_job"),
    # ── extended coverage ──
    (FaultSpec(fault_type="duplicate_rows", target="",
               params={"dup_pct": 0.3, "at_stage": "enriched"}, seed=7), "pipeline_logic"),
    (FaultSpec(fault_type="out_of_range", target="amount", params={"pct": 0.1, "value": -1.0}, seed=8), "data_source"),
    (FaultSpec(fault_type="oom", target="enriched", params={}, seed=9), "infrastructure"),
    (FaultSpec(fault_type="timeout", target="enriched", params={}, seed=10), "infrastructure"),
    (FaultSpec(fault_type="retry_storm", target="cleaned_typed", params={"retries": 5}, seed=11), "infrastructure"),
]

# Memory corpus: the same fault *families*, but never the measured instance.
BOOTSTRAP_SCENARIOS: List[Tuple[FaultSpec, str]] = [
    (FaultSpec("row_drop", "", {"drop_pct": 0.35}, seed=101), "data_source"),
    (FaultSpec("column_null", "oldbalanceOrg", {"null_pct": 0.2}, seed=102), "data_source"),
    (FaultSpec("schema_change", "newbalanceOrig", {"action": "drop"}, seed=103), "schema_change"),
    (FaultSpec("distribution_shift", "oldbalanceOrg", {"factor": 5.0, "at_stage": "enriched"}, seed=104),
     "pipeline_logic"),
    (FaultSpec("stale_data", "", {"stale_days": 3}, seed=105), "data_source"),
    (FaultSpec("operational_cause", "cleaned_typed", {
        "job_status": "failed", "downstream_fault_type": "row_drop",
        "downstream_target": "rows", "downstream_params": {"drop_pct": 0.7}}, seed=106), "upstream_job"),
    (FaultSpec("duplicate_rows", "", {"dup_pct": 0.2, "at_stage": "cleaned_typed"}, seed=107), "pipeline_logic"),
    (FaultSpec("out_of_range", "amount", {"pct": 0.05, "value": -5.0}, seed=108), "data_source"),
    (FaultSpec("oom", "cleaned_typed", {}, seed=109), "infrastructure"),
    (FaultSpec("timeout", "cleaned_typed", {}, seed=110), "infrastructure"),
    (FaultSpec("retry_storm", "enriched", {"retries": 6}, seed=111), "infrastructure"),
]

# Held out: written after the cause taxonomy was added to the prompt and never
# used to tune it. Other magnitudes, columns, stages and a schema *rename*.
HELDOUT_SCENARIOS: List[Tuple[FaultSpec, str]] = [
    (FaultSpec("row_drop", "", {"drop_pct": 0.7}, seed=201), "data_source"),
    (FaultSpec("column_null", "newbalanceOrig", {"null_pct": 0.4}, seed=202), "data_source"),
    (FaultSpec("schema_change", "amount", {"action": "rename"}, seed=203), "schema_change"),
    (FaultSpec("distribution_shift", "newbalanceOrig", {"factor": 100.0, "at_stage": "enriched"}, seed=204),
     "pipeline_logic"),
    # the same faults arriving from the source: only lineage tells them apart
    (FaultSpec("distribution_shift", "newbalanceOrig", {"factor": 100.0}, seed=212), "data_source"),
    (FaultSpec("stale_data", "", {"stale_days": 14}, seed=205), "data_source"),
    (FaultSpec("operational_cause", "cleaned_typed", {
        "job_status": "failed", "downstream_fault_type": "row_drop",
        "downstream_target": "rows", "downstream_params": {"drop_pct": 0.95}}, seed=206), "upstream_job"),
    (FaultSpec("duplicate_rows", "", {"dup_pct": 0.5, "at_stage": "cleaned_typed"}, seed=207), "pipeline_logic"),
    (FaultSpec("duplicate_rows", "", {"dup_pct": 0.5}, seed=213), "data_source"),
    (FaultSpec("out_of_range", "amount", {"pct": 0.2, "value": -100.0}, seed=208), "data_source"),
    (FaultSpec("oom", "fraud_scoring_features", {}, seed=209), "infrastructure"),
    (FaultSpec("timeout", "raw_transactions", {}, seed=210), "infrastructure"),
    (FaultSpec("retry_storm", "fraud_scoring_features", {"retries": 8}, seed=211), "infrastructure"),
]

LLM_SAMPLES = 3          # reports per arm per scenario
MAX_LATENCY_RUNS = 3     # re-inject a fault on up to this many consecutive runs


def wilson_ci(k: int, n: int, z: float = 1.96) -> Tuple[Optional[float], Optional[float]]:
    """Wilson score 95% interval for k successes out of n."""
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def _mean_std(xs: List[float]) -> Dict[str, Optional[float]]:
    if not xs:
        return {"mean": None, "std": None, "n": 0}
    m = sum(xs) / len(xs)
    sd = (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5 if len(xs) > 1 else 0.0
    return {"mean": round(m, 4), "std": round(sd, 4), "n": len(xs)}


def _triage(store: SentinelStore, incidents: List[Incident]) -> None:
    """Close a scenario's incidents so the next scenario starts clean.

    Without this, incident dedup would (correctly) attach the next scenario's
    matching symptoms to a still-open incident and it would never be measured.
    """
    from sentinel.schemas import IncidentStatus
    for inc in incidents:
        inc.status = IncidentStatus.resolved
        store.update_incident(inc)


def _fresh_paths(tag: str = "") -> Tuple[str, str]:
    """Return isolated (db_path, chroma_dir) for a reproducible eval run."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = config.DATA_DIR / f"eval{tag}.duckdb"
    chroma = config.DATA_DIR / f"eval{tag}_chroma"
    for p in (db,):
        if p.exists():
            p.unlink()
    if chroma.exists():
        import shutil

        shutil.rmtree(chroma, ignore_errors=True)
    return str(db), str(chroma)


def _bootstrap_memory(
    memory_store: MemoryStore,
    intent,
    reporter: Optional[Reporter],
    start_day: int,
) -> int:
    """Seed memory from ``BOOTSTRAP_SCENARIOS`` on a throwaway store.

    The throwaway store gets its own clean baseline first (statistical checks
    need history).  Each record's outcome says whether the LLM's diagnosis
    matched ground truth: wrong ones are stored as negatives, as a
    ``wrong_diagnosis`` resolution would.
    """
    throwaway = SentinelStore(":memory:")
    for d in range(config.MIN_BASELINE + 1):
        process_run(run_pipeline(start_day + d), throwaway, intent, auto_resolve=False)
    written = 0
    day = start_day + config.MIN_BASELINE + 1
    for fault_spec, cause in BOOTSTRAP_SCENARIOS:
        incidents = process_run(
            run_pipeline(day, fault_spec=fault_spec), throwaway, intent,
            memory_store=None, reporter=reporter, auto_resolve=False,
        )
        day += 1
        for inc in incidents:
            correct = bool(inc.report and inc.report.caused_by.value == cause)
            inc.outcome = Outcome(
                incident_id=inc.incident_id, resolved=True,
                resolved_at=datetime.now(timezone.utc), time_to_resolution_minutes=None,
                resolution_method=ResolutionMethod.auto, fix_worked=correct,
            )
            memory_store.add_record(MemoryRecord(
                incident_id=inc.incident_id, dataset=inc.dataset,
                check_type=inc.anomalies[0].check_type.value if inc.anomalies else "unknown",
                summary_text=build_summary_text(inc), report=inc.report, outcome=inc.outcome,
            ), is_negative=not correct)
            written += 1
        _triage(throwaway, incidents)
    logger.info("Memory bootstrap complete: %d records written.", written)
    return written


def run_experiments(
    num_clean_runs: int = 10,
    use_llm: bool = False,
    output_path: Optional[str] = None,
    scenario_set: str = "measured",
    samples: int = LLM_SAMPLES,
) -> Dict:
    """Run the full evaluation protocol via the real orchestrator."""
    scenarios = HELDOUT_SCENARIOS if scenario_set == "heldout" else FAULT_SCENARIOS
    db_path, chroma_dir = _fresh_paths("" if scenario_set == "measured" else f"_{scenario_set}")
    store = SentinelStore(db_path)
    memory_store = MemoryStore(chroma_dir)
    intent = load_intent("transactions")
    reporter = CachedReporter(make_reporter()) if use_llm else None

    results: Dict = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "config": {
            "num_clean_runs": num_clean_runs,
            "use_llm": use_llm,
            "scenario_set": scenario_set,
            "fault_scenarios": len(scenarios),
            "bootstrap_scenarios": len(BOOTSTRAP_SCENARIOS),
            "llm_samples_per_arm": samples if use_llm else 0,
            "model": reporter.model if use_llm else None,
            "provider": config.LLM_PROVIDER if use_llm else None,
        },
    }

    # ── Phase 1: Clean baseline ─────────────────────────────────────────
    logger.info("=== Phase 1: Clean baseline runs (%d) ===", num_clean_runs)
    clean_fp_counts: List[int] = []
    clean_runs_detected: List[List[str]] = []
    for day in range(num_clean_runs):
        manifest = run_pipeline(day)
        incidents = process_run(
            manifest, store, intent, memory_store=memory_store, reporter=None,
            auto_resolve=False,
        )
        fp_metrics = [a.metric for inc in incidents for a in inc.anomalies]
        clean_fp_counts.append(len(fp_metrics))
        clean_runs_detected.append(fp_metrics)
    logger.info("Clean runs complete. FP counts per run: %s", clean_fp_counts)

    # ── Phase 2: Memory bootstrap ───────────────────────────────────────
    if use_llm:
        logger.info("=== Phase 2: Memory bootstrap ===")
        _bootstrap_memory(memory_store, intent, reporter, start_day=1000)

    # ── Phase 3: Measured fault injection ───────────────────────────────
    logger.info("=== Phase 3: Fault injection (%d scenarios) ===", len(scenarios))
    detection_results: List[DetectionResult] = []
    ground_truths: List[dict] = []
    latencies: List[Tuple[str, int]] = []
    contexts: List[Optional[object]] = []
    day = num_clean_runs

    for i, (fault_spec, expected_cause) in enumerate(scenarios):
        logger.info("--- Scenario %d: %s ---", i + 1, fault_spec.fault_type)
        incidents: List[Incident] = []
        manifest = None
        for k in range(MAX_LATENCY_RUNS):          # real detection latency
            manifest = run_pipeline(day, fault_spec=fault_spec)
            day += 1
            # rules-only here; the LLM arms below share one procedure
            incidents = process_run(manifest, store, intent, memory_store=memory_store,
                                    reporter=None, auto_resolve=False)
            if incidents:
                latencies.append((fault_spec.fault_type, k))
                break

        gt_label = dict(manifest.get("fault_label") or {
            "fault_type": fault_spec.fault_type, "target": fault_spec.target,
            "params": fault_spec.params, "caused_by": "infrastructure",
        })
        # one source of truth: the injector's label must agree with the table
        assert gt_label["caused_by"] == expected_cause, (fault_spec.fault_type, gt_label["caused_by"])
        gt_label["run_id"] = manifest["run_id"]
        ground_truths.append(gt_label)

        detected_metrics = [a.metric for inc in incidents for a in inc.anomalies]
        detected_checks = [a.check_type.value for inc in incidents for a in inc.anomalies]
        detection_results.append(DetectionResult(
            run_id=manifest["run_id"],
            injected_fault_type=fault_spec.fault_type,
            injected_target=fault_spec.target,
            detected_anomalies=detected_metrics,
            detected_checks=detected_checks,
            was_detected=len(detected_metrics) > 0,
        ))
        contexts.append(incidents[0].context_used if incidents else None)
        _triage(store, incidents)

    # ── Phase 3b: LLM arms — identical procedure, only memory differs ───
    samples_with: List[List[Optional[dict]]] = [[] for _ in range(samples)]
    samples_without: List[List[Optional[dict]]] = [[] for _ in range(samples)]
    if reporter is not None:
        for ctx in contexts:
            for s_i in range(samples):
                reporter.sample = s_i
                for arm, ctx_arm in ((samples_with, ctx),
                                     (samples_without,
                                      ctx.model_copy(update={"similar_incidents": []}) if ctx else None)):
                    rep = reporter.generate_report(ctx_arm)[0] if ctx_arm is not None else None
                    arm[s_i].append(rep.model_dump(mode="json") if rep else None)

    # ── Phase 4: Metrics ────────────────────────────────────────────────
    logger.info("=== Phase 4: Computing evaluation metrics ===")
    det = evaluate_detection(detection_results, clean_runs_detected)
    results["detection"] = {
        "precision": round(det.precision, 4),
        "recall": round(det.recall, 4),
        "f1": round(det.f1, 4),
        "true_positives": det.true_positives,
        "false_positives": det.false_positives,
        "false_negatives": det.false_negatives,
        "per_scenario": [
            {"fault": r.injected_fault_type, "matched": r.matched,
             "any_anomaly": r.was_detected, "checks": sorted(set(r.detected_checks))}
            for r in detection_results
        ],
    }

    # Detection latency (Spec §15): extra consecutive faulty runs needed
    # before escalation (0 = same run).  Faults never escalated within
    # MAX_LATENCY_RUNS are excluded and counted as misses.
    latency_by_fault = compute_detection_latency(latencies)
    results["detection"]["latency_by_fault_runs"] = latency_by_fault
    results["detection"]["mean_latency_runs"] = (
        round(sum(latency_by_fault.values()) / len(latency_by_fault), 3)
        if latency_by_fault else None
    )

    results["detection"]["recall_ci95"] = wilson_ci(det.true_positives,
                                                    det.true_positives + det.false_negatives)

    if use_llm:
        pooled = [(gt, rep) for arm in samples_with for gt, rep in zip(ground_truths, arm)]
        attr = evaluate_attribution([g for g, _ in pooled], [r for _, r in pooled])
        op_n = attr["operational_cause_cases"]
        op_k = round(attr["operational_cause_accuracy"] * op_n)
        results["attribution"] = {
            "n_reports": attr["total_cases"],
            "samples_per_scenario": samples,
            "overall_accuracy": round(attr["overall_accuracy"], 4),
            "overall_ci95": wilson_ci(attr["correct_cases"], attr["total_cases"]),
            "operational_cause_accuracy": round(attr["operational_cause_accuracy"], 4),
            "operational_cause_n": op_n,
            "operational_cause_ci95": wilson_ci(op_k, op_n),
            "per_cause": attr["per_cause_accuracy"],
            # None = no usable report (API error, refusal or invalid output) — scored as
            # wrong above. A run with any is not comparable; check the log before using it.
            "missing_reports": sum(r is None for arm in samples_with + samples_without for r in arm),
            # what the model said, per scenario (with-memory arm, one entry per sample)
            "predictions": [
                {"fault": gt["fault_type"], "expected": gt["caused_by"],
                 "predicted": [(arm[j] or {}).get("caused_by") for arm in samples_with]}
                for j, gt in enumerate(ground_truths)
            ],
        }
        if results["attribution"]["missing_reports"]:
            logger.warning("%d LLM reports missing — results are NOT comparable (see API errors above).",
                           results["attribution"]["missing_reports"])
        q_with = [evaluate_report_quality(arm, ground_truths) for arm in samples_with]
        q_without = [evaluate_report_quality(arm, ground_truths) for arm in samples_without]
        keys = ["avg_total_score", "root_cause_accuracy", "action_appropriateness",
                "severity_reasonableness", "avg_evidence_quality", "confidence_calibration"]
        results["report_quality"] = {k: _mean_std([q[k] for q in q_with]) for k in keys}
        delta = [w["avg_total_score"] - wo["avg_total_score"] for w, wo in zip(q_with, q_without)]
        results["memory_ablation"] = {
            "with_memory": {k: _mean_std([q[k] for q in q_with]) for k in keys},
            "without_memory": {k: _mean_std([q[k] for q in q_without]) for k in keys},
            "delta_avg_total_score": _mean_std(delta),
            "note": "paired by sample; memory corpus built from BOOTSTRAP_SCENARIOS only",
        }
    else:
        results["attribution"] = "skipped (run with --use-llm)"
        results["memory_ablation"] = "skipped (run with --use-llm)"

    results["fp_trend"] = compute_fp_trend(clean_fp_counts)
    total_clean = max(len(clean_fp_counts), 1)
    fp_runs = sum(1 for c in clean_fp_counts if c > 0)
    results["robustness"] = {
        "clean_run_fp_rate": round(fp_runs / total_clean, 4),
        "total_clean_runs": total_clean,
    }

    # ── Phase 5: graduated degradation + real suppression loop (no LLM) ──
    # The credible picture: same detector, faults across magnitudes on a
    # baseline with realistic variance, plus the reject->suppression->FP-drop
    # loop actually exercised.
    logger.info("=== Phase 5: Graduated degradation + suppression loop ===")
    from evaluation.graduated import run_graduated, run_suppression_demo
    grad = run_graduated(output_path="data/graduated_eval.json", verbose=False)
    supp = run_suppression_demo(output_path="data/suppression_demo.json", verbose=False)
    results["graduated"] = {
        "threshold_sweep": grad["threshold_sweep"],
        "per_severity_recall": grad["per_severity_recall"],
        "best_f1": grad["best_f1"],
        "volume_detection": grad["graduated_detection"]["volume"],
    }
    results["suppression_loop"] = supp

    # ── Output ──────────────────────────────────────────────────────────
    logger.info("=== Results ===\n%s", json.dumps(results, indent=2, default=str))
    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w") as f:
            json.dump(results, f, indent=2, default=str)
        logger.info("Results saved to %s", output_path)

    return results


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Sentinel Evaluation Runner")
    parser.add_argument("--clean-runs", type=int, default=10)
    parser.add_argument("--use-llm", action="store_true")
    parser.add_argument("--output", type=str, default="data/eval_results.json")
    parser.add_argument("--scenarios", choices=["measured", "heldout"], default="measured")
    parser.add_argument("--samples", type=int, default=LLM_SAMPLES,
                        help="LLM reports per arm per scenario (1 = quick dev run; published numbers use 3)")
    args = parser.parse_args()

    run_experiments(
        num_clean_runs=args.clean_runs,
        use_llm=args.use_llm,
        output_path=args.output,
        scenario_set=args.scenarios,
        samples=args.samples,
    )
