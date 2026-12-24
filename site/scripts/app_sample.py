"""Serve the web app on sample data for the website's pictures. app-shots.mjs runs: app_sample.py <empty folder>.

The pipeline, its data and the AI's answer are made up (the site says "sample data"). Detection, incidents,
the fix, the audit log and every screen are Sentinel's own.
"""
import os
import random
import sys
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

home = Path(sys.argv[1]).resolve()
os.environ.update(SENTINEL_HOME=str(home), SENTINEL_DB_URL=str(home / "sample.duckdb"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402

from sentinel.observability.store import SentinelStore  # noqa: E402
from sentinel.orchestrator import observe_run  # noqa: E402
from sentinel.schemas import IntentConfig, JobStatus, OperationalSignals, ReasoningOutput  # noqa: E402
from sentinel.web.cli import main  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
REPORT = ReasoningOutput.model_validate({
    "severity": "critical",
    "likely_root_cause": "The source most likely renamed customer_id, so the cleaning step had nothing to copy. "
                         "Row counts and job times are normal; only this column is empty.",
    "caused_by": "schema_change",
    "differential": [
        {"cause": "The source renamed the column", "likelihood": "high",
         "signal": "Every row is empty, from one run to the next", "fix": "Map the new name, then run the job again"},
        {"cause": "A change in the cleaning step", "likelihood": "low",
         "signal": "Compare the last two versions of cleaned_orders", "fix": "Undo the change, then run the job again"},
    ],
    "evidence": ["Null rate of customer_id is 100%; the contract allows 1%",
                 "The job succeeded on its first try, in its usual time",
                 "daily_revenue is built from cleaned_orders"],
    "suggested_action": {"type": "quarantine_batch", "target": "cleaned_orders",
                         "rationale": "Keeps the empty rows away from what is built next"},
    "confidence": 0.82,
})


class SampleReporter:
    def generate_report(self, ctx):
        return REPORT, True


def rows(n, empty=False):
    customers = pd.array([None if empty else i % 900 for i in range(n)], dtype="Int64")
    return pd.DataFrame({"order_id": range(n), "customer_id": customers,
                         "amount": [20 + i % 60 for i in range(n)]})


def run(store, dataset, ago, tables, links, criticality="high", retries=0, broken=(), **kw):
    end = NOW - timedelta(days=ago, minutes=22)
    signals = [OperationalSignals(job_name=job, status=JobStatus.success, started_at=end - timedelta(minutes=9 - 2 * i),
                                  duration_seconds=(took := random.randint(70, 110)),
                                  ended_at=end - timedelta(minutes=9 - 2 * i, seconds=-took), upstream_jobs=up,
                                  retries=retries if i == 0 else 0)
               for i, (job, up) in enumerate(links.items())]
    contract = IntentConfig(dataset=dataset, owner="data-team", consumers=["finance"], criticality=criticality,
                            freshness_sla_minutes=60, accepted_null_pct={"customer_id": 0.01}, max_retries=3)
    stages = {t: rows(int(n * random.uniform(0.985, 1.015)), t in broken) for t, n in tables.items()}
    return observe_run(store, contract, period_end=end, signals=signals, stages=stages, **kw)


class Tee:
    """stdout, also kept in a file, where app-shots.mjs reads the private link."""

    def __init__(self, out):
        self.out, self.file = out, (home / "server.out").open("w", encoding="utf8")

    def write(self, text):
        self.file.write(text)
        self.file.flush()
        return self.out.write(text)

    def __getattr__(self, name):
        return getattr(self.out, name)


if __name__ == "__main__":
    random.seed(4)
    store = SentinelStore(os.environ["SENTINEL_DB_URL"])
    orders = {"cleaned_orders": 12480, "customer_orders": 8210, "daily_revenue": 365}
    links = {"load_orders": [], "cleaned_orders": ["load_orders"], "customer_orders": ["cleaned_orders"],
             "daily_revenue": ["cleaned_orders"], "publish_report": ["customer_orders", "daily_revenue"]}
    for day in range(13, -1, -1):
        last = day == 0
        run(store, "shipments", day, {"raw_shipments": 3480 if last else 4100}, {"raw_shipments": []})
        run(store, "payments", day, {"raw_payments": 9800}, {"raw_payments": []}, "medium", retries=5 if day < 2 else 0)
        run(store, "orders", day, orders, links, "critical", broken=("cleaned_orders",) if last else (),
            keep_rows=last, reporter=SampleReporter() if last else None)
    store.close()
    webbrowser.open = lambda *a, **k: False
    sys.stdout = Tee(sys.stdout)
    sys.exit(main(["--port", "8633", "--name", "ana"]))
