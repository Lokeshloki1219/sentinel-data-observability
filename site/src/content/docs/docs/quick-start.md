---
title: Quick start
description: Install Sentinel, run it on a public sample, then point it at your own contract.
---

Sentinel needs Python 3.11 or 3.12.

```bash
pip install "sentinel-observability[all]"
```

The `all` extra adds incident memory, Claude reports and the dashboard. The core alone runs the whole loop with rules. See [AI providers](/sentinel-data-observability/docs/guides/ai-providers/) for the `gemini` and `openai` extras.

Until v0.1 is on PyPI, install the current `main` from this repository instead:

```bash
pip install "sentinel-observability[all] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"
```

## Try it on a public sample

`sentinel try` runs Sentinel on real NYC 311 data, one run per complete day. It needs internet access to reach NYC Open Data and no API key.

```bash
sentinel try nyc311 --from 2026-11-01 --to 2026-11-14
sentinel dashboard
```

Sentinel keeps its database in `data/` in the current folder. See [the command line](/sentinel-data-observability/docs/reference/cli/) for the other options, such as `wiki_rc` and `--fault`.

## Your own contract

Write one data contract per dataset and send Sentinel each run. The [plain Python guide](/sentinel-data-observability/docs/guides/plain-python/) shows how. [dbt](/sentinel-data-observability/docs/guides/dbt/) and [Airflow](/sentinel-data-observability/docs/guides/airflow/) have their own guides.

## From a clone

To work on Sentinel itself, or to see the dashboard on seeded demo data:

```bash
# 1. Create the environment and install (Python 3.11 or 3.12)
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"     # add ",viz" to regenerate the charts

# 2. (optional) configure — only needed for LLM reports / Slack
copy .env.example .env      # macOS/Linux: cp; set ANTHROPIC_API_KEY and/or SLACK_WEBHOOK_URL

# 3. Seed the live dashboard DB (no API key needed)
python scripts/seed_demo.py --fresh

# 4. Launch the dashboard
sentinel dashboard
```
