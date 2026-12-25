---
title: AI providers
description: Use Claude, Gemini or any OpenAI-style API for incident reports.
---

Sentinel asks an LLM to turn an incident's symptoms into a report. Claude is the default, and every published number comes from Claude.

## Turn reports on

Reports are off until you ask for them. A key alone doesn't turn them on.

First, install the Claude package (the `all` extra already has it):

```bash
pip install "sentinel-observability[llm]"
```

Then put your key in a `.env` file in the folder you run Sentinel from:

```bash
SENTINEL_LLM_API_KEY=your-key
```

Last, ask for reports where you run Sentinel:

| How you run it | What to add |
|---|---|
| `sentinel try` or `sentinel observe-dbt` | `--llm` |
| `observe_run` in Python | `reporter=make_reporter()` |
| `observe` in an Airflow task | `reporter=make_reporter()` |

```python
from sentinel.reasoning.reporter import make_reporter

observe_run(..., reporter=make_reporter())
```

Each new incident usually costs one AI call. Without a reporter, Sentinel still finds, rates and routes incidents by rules. To test the key, open **AI settings** in `sentinel web` and choose **Test connection**.

## What the AI gets

The AI gets an incident's symptoms, column summaries (such as medians, empty shares and the most common values), job results, your contract and similar past incidents. It never gets your tables' rows, but some single values from them can be in what it gets:

- the most common values of a watched text column
- the lowest and highest value of a watched number column
- a failed job's `error_message` (dbt's own message for a dbt model; the error in the log for an Airflow task)
- the message of a failed check

An `error_message` is cut to 500 characters, and passwords written in the usual ways are hidden in it. If your errors can hold secrets, leave it out of your own signals; for Airflow, use a user that can't read task logs.

## Other LLM providers

Any OpenAI-style API works through one adapter. Set three things in `.env` and run `pip install "sentinel-observability[openai]"`.

```bash
SENTINEL_LLM_PROVIDER=groq          # openai, azure, groq, openrouter, ollama or vllm
SENTINEL_LLM_MODEL=llama-3.3-70b-versatile
SENTINEL_LLM_API_KEY=gsk_...        # not needed for ollama and vllm
```

Each provider has its usual address (Ollama `http://localhost:11434/v1`, vLLM `http://localhost:8000/v1`). `SENTINEL_LLM_BASE_URL` sets another one, and Azure needs it (`https://<resource>.openai.azure.com/openai/v1/`).

Reports ask for JSON that matches the report schema. A server or model that can't do that is asked again with the prompt's own JSON instructions.

`SENTINEL_LLM_MODEL` and `SENTINEL_LLM_API_KEY` also work for Claude and Gemini. An evaluation score from another provider's model doesn't predict Claude's.

## Developing without spending Claude credit

Set `SENTINEL_LLM_PROVIDER=gemini` and `GEMINI_API_KEY` (a free key from Google AI Studio), and run `pip install "sentinel-observability[gemini]"`. LLM reports, the web app and `run_experiments --use-llm` then use Gemini. Its answers are cached separately and its results record the model.

Gemini scores are for development only. They don't predict Claude's.

Free-tier quotas are small and per model (`gemini-3.5-flash` allowed only 20 requests a day), so the default is `gemini-3.5-flash-lite`. `--samples 1` makes a dev eval about 33 calls instead of 77. Switch back with `SENTINEL_LLM_PROVIDER=claude`.

On the free tier Google may use prompts to improve its models, so send only synthetic or non-sensitive data through it.
