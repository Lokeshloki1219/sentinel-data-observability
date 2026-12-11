# Sentinel — Architecture

> These diagrams use [Mermaid](https://mermaid.js.org/), which GitHub renders natively.
> The `architecture.png` named in the spec is [docs/architecture.png](architecture.png), with the
> animated loop in [docs/operating-loop.gif](operating-loop.gif). Both are drawn in Figma.

## Six-layer reference architecture + data flow

```mermaid
flowchart TD
    INTENT["(1) INTENT — per-dataset SLAs, owners, expectations<br/>intent/datasets/*.yaml"]

    subgraph PIPE["DATA PIPELINE — pipeline/"]
        ING["ingest.py — synthetic PaySim batch"]
        FAULTS["faults.py — fault-injection harness<br/>(labelled ground truth)"]
        TX["transform/ — raw → cleaned → enriched → fraud_features"]
        ING --> FAULTS --> TX
    end

    subgraph OBS["(2) OBSERVABILITY — observability/"]
        METRICS["metrics.py — RunMetrics (data stream)"]
        OPS["operational.py / flows.py — OperationalSignals (ops stream)"]
        DET["detection/ — freshness · volume · null · schema · drift<br/>+ debounce + suppression"]
        METRICS --> DET
        OPS --> DET
    end

    REASON["(3) REASONING — reasoning/<br/>Claude → ReasoningOutput JSON<br/>{root_cause, caused_by, severity, action}"]
    MEMORY["(5) MEMORY — memory/<br/>ChromaDB: incidents, outcomes, negatives"]
    GOV["(6) GOVERNANCE — governance/<br/>risk-tier gate · suppression · audit · auto-resolve"]
    ACTION["(4) ACTION — action/<br/>rerun_job · quarantine_batch (reversible, sandboxed)"]
    OUT["sentinel/routing/slack.py + sentinel/dashboard/app.py<br/>(approve / reject / modify + preview)"]

    INTENT --> OBS
    TX --> METRICS
    DET -->|"escalated Anomaly(s)"| REASON
    MEMORY <-->|"retrieve top-k / write outcome"| REASON
    REASON -->|"Incident + report"| GOV
    GOV -->|"approved ✓"| ACTION
    GOV -->|"rejected ✗ (reason-coded)"| MEMORY
    ACTION -->|"Outcome"| GOV
    GOV --> OUT
    GOV -->|"watch next runs → auto-resolve"| MEMORY

    classDef full fill:#1e3a8a,stroke:#3b82f6,color:#fff;
    classDef light fill:#374151,stroke:#9ca3af,color:#fff;
    classDef constrained fill:#7c2d12,stroke:#f97316,color:#fff;
    class OBS,REASON,MEMORY full;
    class INTENT,GOV light;
    class ACTION constrained;
```

`sentinel/orchestrator.py::process_run` is the glue that runs this whole cycle for one completed
pipeline run (Spec §10): detect-before-persist (anomalous runs are stored with
`baseline_ok = false` so they never become baseline; contract-only breaches — freshness,
validity, uniqueness — don't skew volume/null/distribution stats and stay in) → group into **one incident per run**
(most upstream stage first; a symptom already tracked by an open incident is attached to it
instead) → retrieve → reason → create incident → audit → gate → route → auto-resolve.

Trust boundaries: LLM output is untrusted (action targets must be a pipeline stage, enforced
in the orchestrator and again in the executor and store); every human decision carries an
operator name; the audit log is hash-chained.

## The operating loop

```mermaid
flowchart LR
    O["Observe<br/>(2 signal streams + debounce)"] --> R["Reason<br/>(LLM + memory + ops context)"]
    R --> P["Propose<br/>(incident report + suggested action)"]
    P --> A{"Resolve?<br/>(human, gated by risk tier)"}
    A -->|"approve / modify<br/>(+ typed confirmation)"| ACT["Act → status acted<br/>(quarantine: undoable · rerun)"]
    A -->|"reject (reason-coded)"| MEM["Remember<br/>(suppression / manual note / negative signal)"]
    ACT --> MEM
    MEM --> W["Watch next runs"]
    W -->|"every anomaly clears<br/>(same detection rules)"| AUTO["Auto-resolve<br/>(Outcome + MemoryRecord)"]
    AUTO --> O
    W --> O
```

## Pipeline data architecture (the live flow animation)

The dashboard's **🔀 Pipeline Flow** tab animates this architecture: dense particles stream
through the pipes, each stage glows by health, the two observability streams fan into the
Detection engine, and an operational failure draws a dashed **caused‑by** link to the data
error it produced.

```mermaid
flowchart LR
    SRC["PaySim<br/>source"] -->|batch| RAW[raw_transactions] --> CLN[cleaned_typed] --> ENR[enriched] --> FRD[fraud_scoring_features] --> DW["DuckDB<br/>warehouse"]

    subgraph OBS["Observability taps"]
      direction LR
      DM["data metrics<br/>(rows · nulls · schema · dist · range · dupes · freshness)"]
      OPS["operational signals<br/>(status · duration · retries · exit code)"]
    end

    RAW -. profile .-> DM
    CLN -. profile .-> DM
    ENR -. profile .-> DM
    FRD -. profile .-> DM
    RAW -. job .-> OPS
    CLN -. job .-> OPS
    ENR -. job .-> OPS
    FRD -. job .-> OPS
    DM --> DET{{DETECTION<br/>+ debounce + suppression}}
    OPS --> DET
    ENR == "caused-by ➜" ==> FRD

    classDef ok fill:#16341f,stroke:#22c55e,color:#d1fae5;
    classDef data fill:#3a2a07,stroke:#f59e0b,color:#fde68a;
    classDef ops fill:#3a0f12,stroke:#ef4444,color:#fecaca;
    class SRC,RAW,CLN,DW ok;
    class FRD data;
    class ENR ops;
```

**Colour key:** 🟢 healthy · 🟠 data error (amber: a data check fired) · 🔴 pipeline error
(red: the job failed/slowed/retried — OOM, timeout, compute, 429). The example shows the
flagship case: `enriched` fails (🔴) → `fraud_scoring_features` data collapses (🟠), linked by
the **caused‑by** arc. Drive it live with `python scripts/seed_demo.py` then
`streamlit run sentinel/dashboard/app.py`.

## Fidelity at a glance

| # | Layer | Fidelity | Module |
|---|-------|----------|--------|
| 1 | Intent | Light (config) | `intent/` |
| 2 | Observability | **Full (core)** | `observability/` |
| 3 | Reasoning | **Full (core)** | `reasoning/` |
| 4 | Action | Constrained (2 reversible, gated) | `action/` |
| 5 | Memory | **Full (differentiator)** | `memory/` |
| 6 | Governance | Light–medium | `governance/` |
