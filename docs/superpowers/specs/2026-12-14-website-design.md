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
4. Built and published by CI to GitHub Pages when a release is tagged (and by hand), so the site
   always describes the version people can install.

## Non-goals

- Anything with a server or a database: no sign-up, no accounts, no analytics that track visitors.
- A blog, a forum, or a hosted demo of the web app.
- Translations.
- A custom domain (GitHub Pages' address first; a domain can be added later).

## Anti-goals

- A template look: purple gradients, glows, floating blobs, emoji labels, the stock SaaS page
  (a three-step trio, a grid of identical rounded icon cards, all-caps labels over headings,
  monospace micro-labels, arrows on every link), cream with terracotta, near-black with one acid
  accent.
- Animation that only decorates, or that ignores the system's "reduce motion" setting.
- A front page whose text waits on JavaScript or animation to load.
- Motion longer than five seconds that can't be paused (WCAG 2.2.2).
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
  "what it catches" section where each item is a tiny real example (a column going blank, a day
  arriving half-empty, a renamed column), not an icon card; install tabs (pip / Docker / Airflow)
  with copy buttons; links to the quick start and GitHub.
- **Docs** (from the README, split into pages and kept in sync):
  - Quick start (`sentinel try`, then your own contract);
  - Guides: plain Python, dbt (DuckDB, Postgres, Snowflake, BigQuery), Airflow, Postgres store,
    AI providers and local models (Ollama, vLLM); the web app's guide is added in the release that
    ships the web app;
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

About ten seconds, then it rests on the final frame. It has a pause/play control from the start,
plays only while on screen, and stops when the tab is hidden; "replay" at the end. The base markup
is the five steps as a plain ordered list with their text; the animation is drawn on top of it, so
visitors without JavaScript, with "reduce motion" on, or using a screen reader get the same story
as still steps. Built from SVG and CSS (or a small React piece where steps need state), no video.

Also: the metric chart draws itself when scrolled into view (line, normal band, one anomaly that
pulses once, marked by shape and label as well as colour). The clickable incident card is a
stand-alone React piece in `site/` with sample data, labelled "sample data", so visitors can try
approve / snooze / not a problem and see what each does. It follows `DESIGN.md`; it does not import
the web app's code (the website ships before the web app), and can switch to shared components later.

### Rules for motion and interaction

- Every animation explains something; no decoration.
- `prefers-reduced-motion` respected everywhere.
- Text and layout load first; animations start after, and never shift the page while reading.
- Everything clickable works by keyboard, with visible focus and text for screen readers.
- Targets: the front page scores 90+ on Lighthouse performance and accessibility on a mobile profile;
  WCAG 2.2 AA everywhere.
- JavaScript budget: at most 60 KB (gzipped) for the front page's interactive pieces together,
  loaded only when scrolled into view.
- Starlight's docs pages use the `DESIGN.md` colours and type, not the theme's defaults.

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
- A GitHub Actions workflow builds it and publishes to GitHub Pages
  (`https://lokeshloki1219.github.io/sentinel-data-observability/`) when a release is tagged, and by
  hand; pull requests that touch `site/` only build it, to catch errors. Astro's `base` is set to
  `/sentinel-data-observability` so links work on that address. Actions pinned to commit SHAs, as
  the release work requires.
- **Needs the user once:** turn on GitHub Pages for the repository with "GitHub Actions" as the
  source.
- Install lines and settings on the site are checked against the package (my call): a test in the
  normal test run (`tests.yml`, so a pull request that adds a setting in the package is checked)
  finds every `SENTINEL_*` environment variable the package reads and every command `sentinel`
  accepts, and fails if the reference page is missing one.

## Left to the builder

- Animation details and libraries (CSS, SVG, a small motion library for the React pieces).
- Page split and sidebar order within the list above.
- How the incident card's sample data is shaped.

## Verification

- The site builds in CI and is published; every page opens on GitHub Pages.
- Lighthouse mobile: performance and accessibility 90+ on the front page.
- With JavaScript off, every docs page and the front page's text are readable.
- With "reduce motion" on, nothing moves and the loop shows as still steps; the pause control
  works by keyboard; the front page's interactive JavaScript stays within 60 KB gzipped.
- Keyboard only: every link, tab, copy button and the incident card can be used.
- The settings/CLI reference check passes, and fails when a setting is added without its docs line.
