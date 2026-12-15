---
title: The six layers
description: How Sentinel is built, and the loop each run goes through.
---

Each run goes round one loop: observe, reason, propose, approve, act, remember. After that, Sentinel keeps watching later runs to see whether the problem cleared. It stops at a person before anything changes.

| # | Layer | Module | Fidelity |
|---|-------|--------|----------|
| 1 | Intent | `intent/` | Light config — per-dataset SLAs/expectations |
| 2 | Observability | `observability/` | **Full (core)** — two-stream metrics + detection |
| 3 | Reasoning | `reasoning/` | **Full (core)** — LLM root-cause correlation |
| 4 | Action | `action/` | Constrained — 2 gated actions: quarantine (reversible) and re-run (not) |
| 5 | Memory | `memory/` | **Built, unproven** — RAG over incident history; see [limitations](/sentinel-data-observability/docs/limitations/) |
| 6 | Governance | `governance/` | Light–medium — risk gate, suppression, audit, auto-resolve |

`sentinel/orchestrator.py` wires these into the full control loop.

## In plain words

- **Intent** is your contract: what each dataset should look like. See [contracts](/sentinel-data-observability/docs/concepts/contracts/).
- **Observability** measures every stage and every job, and runs the checks. See [what it detects](/sentinel-data-observability/docs/concepts/what-it-detects/).
- **Reasoning** gives an LLM the symptoms plus the jobs' operational signals, and gets back a structured incident report.
- **Action** is the short list of fixes Sentinel can run. See [actions and approval](/sentinel-data-observability/docs/concepts/actions-and-approval/).
- **Memory** keeps past incidents so later diagnoses can use them.
- **Governance** decides who must approve what, silences repeats, and writes the [audit log](/sentinel-data-observability/docs/concepts/audit-log/).

## Differential diagnosis

The reasoner gets a failure-mode playbook and a signal digest (current against baseline: volume, duration, retries, exit code, schema change). It returns a ranked list of candidate causes. Each cause names the signal that tells it apart and a fix aimed at it, instead of one reflexive remedy.

For an out-of-memory kill (exit 137) with stable input volume, a generic answer is "increase memory". A differential answer lists a memory leak, an oversized broadcast, and only last a container that is genuinely too small. "Increase resources" is a last resort unless the evidence shows real under-provisioning with stable input.
