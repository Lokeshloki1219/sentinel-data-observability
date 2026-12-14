# Design: Sentinel's public website (Astro + Starlight)

Status: draft for approval. Date: 2026-12-14. Base: `main` at `cf3e43f`. Part of the release work.

## Intent and why

A newcomer today meets Sentinel through the PyPI page and a long README. The website is where they
land: it shows in seconds what Sentinel does, how to install it, and how to set it up for their own
pipeline. It is public and static, holds no data, and costs nothing to host. It is separate from the
web app, which runs inside each team and shows their private incidents; both share one design
system so they read as one product.

## Goals

1. A front page that tells Sentinel's story (detect → diagnose → decide) with animation and a
   clickable incident card, and gets a visitor to a two-line install.
2. Docs in Markdown with search, sidebar and dark mode: quick start, one guide per setup, settings
   reference, security, limitations.
3. Fast on a phone, readable without JavaScript, usable by keyboard and screen reader.
4. Built and published by CI to GitHub Pages whenever the docs change on `main`.

## Non-goals

- Anything with a server or a database: no sign-up, no accounts, no analytics that track visitors.
- A blog, a forum, or a hosted demo of the web app.
- Translations.
- A custom domain (GitHub Pages' address first; a domain can be added later).

## Anti-goals

- A template look (purple gradients, glows, floating blobs, emoji labels).
- Animation that only decorates, or that ignores the system's "reduce motion" setting.
- A front page whose text waits on JavaScript or animation to load.
- Docs that drift from the package: an install line or setting on the site that no longer works.

## Approaches considered

- **Astro with the Starlight docs theme. Chosen.** Builds plain HTML pages and sends JavaScript only
  to the pieces that move or respond to clicks; full design freedom for the front page; React
  components can be placed where they help; docs stay Markdown.
- **MkDocs Material.** The usual Python choice and simplest for docs, but a distinctive, animated
  front page is hard to build inside it.
- **Docusaurus (React).** Flexible, but ships a React bundle to every page, heavier for pages that
  are text.
- **README and PyPI page only.** No front page, search or per-setup guides.
- React with FastAPI was considered and kept for the web app: a public website has no data to fetch,
  so a server would only add cost and something to secure.

## Design

### Pages

- **Front page:** headline and one-line pitch; the animated loop; the clickable incident card; a
  "what it catches" section (schema, volume, nulls, drift, freshness, failed jobs, the client's own
  rules); install tabs (pip / Docker / Airflow) with copy buttons; links to the quick start and
  GitHub.
- **Docs** (from the README, split into pages and kept in sync):
  - Quick start (`sentinel try`, then your own contract);
  - Guides: plain Python, dbt (DuckDB, Postgres, Snowflake, BigQuery), Airflow, Postgres store,
    AI providers and local models (Ollama, vLLM), the web app;
  - Concepts: the six layers, what it detects, contracts, actions and approval gates, the audit log;
  - Reference: settings (environment variables), CLI commands, contract fields;
  - Security and operations, Limitations, Changelog.
- The README becomes shorter and links to the site for details (my call); PyPI shows the README.

### The front page's animated story

1. A three-stage pipeline (raw → cleaned → enriched) runs; rows flow along it.
2. A fault appears (a column goes blank) and the stage turns red.
3. Sentinel's incident card slides in with the AI's diagnosis and confidence.
4. "Preview fix" shows the rows that would move; "Approve" asks for the confirmation phrase.
5. The stage turns green and the audit log gains an entry.

About ten seconds, then it rests on the final frame with a "replay" button. Built from SVG and CSS
(or a small React piece where steps need state), no video file. With "reduce motion" on, the five
steps show as a still sequence with their text.

Also: the metric chart draws itself when scrolled into view (line, normal band, one anomaly that
pulses once); the clickable incident card is a React piece built from the web app's components with
sample data, so visitors can try approve / snooze / not a problem and see what each does.

### Rules for motion and interaction

- Every animation explains something; no decoration.
- `prefers-reduced-motion` respected everywhere.
- Text and layout load first; animations start after, and never shift the page while reading.
- Everything clickable works by keyboard, with visible focus and text for screen readers.
- Targets: the front page scores 90+ on Lighthouse performance and accessibility on a mobile profile.

### Design and checking (skills and tools)

- `impeccable` + `frontend-design`: the shared `DESIGN.md` (colours, type, spacing, components),
  written once for both the website and the web app, before either is built.
- `ux-copy`: headline, pitch, section text, button labels.
- `dataviz`: the drawing metric chart and the severity colours.
- `interaction-design`: the clickable incident card and the loop's replay and states.
- `impeccable`'s motion reviewer: timing, smoothness and reduce-motion behaviour.
- `unslop`: a last pass over every page.
- The in-app browser: built pages are opened and checked (desktop and phone sizes, light and dark),
  not just their code.
- Figma: not used unless the user wants to edit mockups by hand.

### Where it lives and how it ships

- `site/` at the top of the repository (Astro + Starlight, TypeScript).
- A GitHub Actions workflow builds it on every push to `main` that touches `site/` or the docs, and
  publishes to GitHub Pages (`https://lokeshloki1219.github.io/sentinel-data-observability/`).
  Actions pinned to commit SHAs, as the release work requires.
- **Needs the user once:** turn on GitHub Pages for the repository with "GitHub Actions" as the
  source.
- Install lines and settings on the site are checked in CI against the package (my call): a test
  reads the settings table and CLI commands from the code and fails if the reference page is
  missing one.

## Left to the builder

- Animation details and libraries (CSS, SVG, a small motion library for the React pieces).
- Page split and sidebar order within the list above.
- How the incident card's sample data is shaped.

## Verification

- The site builds in CI and is published; every page opens on GitHub Pages.
- Lighthouse mobile: performance and accessibility 90+ on the front page.
- With JavaScript off, every docs page and the front page's text are readable.
- With "reduce motion" on, nothing moves and the loop shows as still steps.
- Keyboard only: every link, tab, copy button and the incident card can be used.
- The settings/CLI reference check passes, and fails when a setting is added without its docs line.
