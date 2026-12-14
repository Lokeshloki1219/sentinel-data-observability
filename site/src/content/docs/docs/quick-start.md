---
title: Quick start
description: Install Sentinel, seed demo data and open the dashboard.
---

Sentinel needs Python 3.11 or 3.12. To add it to a project:

```bash
pip install sentinel-observability
```

To try it on demo data first, run these steps from a clone of the repository.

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

The demo needs no API key.

## Use it in your own project

To use Sentinel from your own project, install it from this repository. The core alone runs the whole loop with rules. The extras add `memory` (similar past incidents), `llm` (Claude reports) and `dashboard`, or all three. `gemini` and `openai` add the other report providers. See [AI providers](/sentinel-data-observability/docs/guides/ai-providers/).

```bash
pip install "sentinel-observability[all] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"
```

Next: [plain Python](/sentinel-data-observability/docs/guides/plain-python/), [dbt](/sentinel-data-observability/docs/guides/dbt/) or [Airflow](/sentinel-data-observability/docs/guides/airflow/).
