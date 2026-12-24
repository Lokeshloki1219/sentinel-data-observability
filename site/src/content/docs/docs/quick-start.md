---
title: Quick start
description: Install Sentinel, run it on a public sample, then point it at your own contract.
---

Sentinel needs Python 3.11 or newer.

Install it from PyPI:

```bash
pip install "sentinel-observability[all]"
```

The `all` extra adds incident memory, Claude reports and the web app. The core alone runs the whole loop with rules. See [AI providers](/sentinel-data-observability/docs/guides/ai-providers/) for the `gemini` and `openai` extras.

## Try it on a public sample

`sentinel try` runs Sentinel on real NYC 311 data, one run per complete day. It needs internet access to reach NYC Open Data and no API key.

```bash
sentinel try nyc311 --from 2026-11-01 --to 2026-11-14
sentinel web
```

Sentinel keeps its database in `data/` in the current folder. See [the command line](/sentinel-data-observability/docs/reference/cli/) for the other options, such as `wiki_rc` and `--fault`.

## Your own contract

Write one data contract per dataset and send Sentinel each run. The [plain Python guide](/sentinel-data-observability/docs/guides/plain-python/) shows how. [dbt](/sentinel-data-observability/docs/guides/dbt/) and [Airflow](/sentinel-data-observability/docs/guides/airflow/) have their own guides.

## From a clone

To work on Sentinel itself, or to see the web app on seeded demo data:

```bash
# 1. Create the environment and install (Python 3.11 or newer)
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"     # add ",viz" to regenerate the charts

# 2. (optional) configure — only needed for LLM reports / Slack
copy .env.example .env      # macOS/Linux: cp; set ANTHROPIC_API_KEY and/or SLACK_WEBHOOK_URL

# 3. Build the web app's screens (Node 22 or newer; a pip install from PyPI has them already)
cd web
npm ci
npm run build
cd ..

# 4. Seed the live DB (no API key needed)
python scripts/seed_demo.py --fresh

# 5. Launch the web app
sentinel web
```

## Tried it?

After a week on a real dataset, [Try it on your pipeline](/sentinel-data-observability/docs/try-on-your-pipeline/) says what to send back.
