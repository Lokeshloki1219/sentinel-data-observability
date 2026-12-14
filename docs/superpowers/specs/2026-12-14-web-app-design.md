# Design: Sentinel's web app (React + FastAPI, run by each team)

Status: draft for approval. Date: 2026-12-14. Base: `main` at `cf3e43f`.

## Intent and why

Sentinel's dashboard is a Streamlit app: good for looking, clumsy for the step-by-step work of
handling an incident, and without real accounts (one shared password and a name typed into a box).
The user wants a more professional dashboard and workflow, built with React and FastAPI.

It must not become a service we host: storing every team's pipeline data and keys would make us
responsible for keeping it safe, cost money per user, and keep out every company whose rules forbid
sending pipeline data outside. So each team runs the app themselves, on a laptop or on one internal
server, against their own Sentinel store, with their own AI keys or a local model. Nothing is
stored or sent anywhere by us.

## Goals

1. `pip install "sentinel-observability[web]"` then `sentinel web` opens the app in the browser.
   No Node, no build step, no second program for the user. Works offline, and in one Docker container.
2. Everything today's dashboard does, done better (list below), so the Streamlit dashboard can be
   removed once the new app has all of it.
3. Sign-in on servers: on the user's own computer no password; anywhere else, personal accounts,
   and every decision is logged with the signed-in person's name.
4. A small "AI settings" page: which AI service or local model is in use, and a connection test.
5. A professional look and flow, designed with the design skills the user named (below).

## Non-goals

- Hosting the app for anyone; any data leaving the team's machine through the app.
- Company sign-in (Google, Microsoft) and roles such as "can approve" / "can only view": later,
  when a real team asks. In the first version every account can do everything.
- Editing contracts, or entering AI keys, in the app. Contracts stay YAML files; keys stay
  environment variables.
- A mobile layout beyond "usable on a tablet".
- Live push updates (websockets): screens ask for changes every few seconds.

## Anti-goals (a failure even if it "works")

- An API key, password or password hash shown on a screen, returned by the API, or written to a log.
- The server trusting the screen: any rule the current dashboard applies before a decision (the
  confirmation phrase, a preview with zero rows, a target that isn't a stage of the run, a missing
  operator) can be skipped by calling the API directly.
- The app holding Sentinel's DuckDB file so that a pipeline's run can't record (DuckDB allows one
  writer at a time).
- Someone on the office network approving a fix without signing in.
- Two copies of the decision rules (one in Streamlit, one in the API) that drift apart.
- A look that reads as a generic template (purple gradients, emoji labels, glows).

## Constraints

- The store is DuckDB or Postgres (`SENTINEL_DB_URL`). With DuckDB the app opens the store only for
  each request and closes it, and answers "busy, try again" when a run holds the file
  (`StoreBusy`, as the Streamlit dashboard does today).
- Decisions go through Sentinel's own functions: `process_resolution`, `execute_approved_action`,
  `undo_action`, `preview_action`, `confirmation_phrase` / `confirmation_ok`, `verify_audit_chain`.
- `Resolution.decided_by` and the audit log's actor already record who decided; the app fills them
  from the signed-in account (or, on the user's own computer, the computer's user name).
- Python 3.11+, the package's existing tooling (pytest, ruff, the CI jobs), and the no-new-core-
  dependency rule: FastAPI and uvicorn live only in the `web` extra.
- The release work (rename of the import package to `sentinel_observability`) is planned; the
  web code must follow whatever import name is current when it is built.

## Approaches considered

- **A React app built ahead of time and served by FastAPI, one program on one port. Chosen.**
  The React screens are compiled when we make a release and shipped as files inside the Python
  package; `sentinel web` starts FastAPI, which serves the screens and answers their requests on
  the same address. Users need only Python.
- **Next.js.** Needs a Node server beside Python on every install: two programs, two ports, and
  Node for every user. Breaks "pip install and run".
- **FastAPI with server-made pages (htmx), no React.** Simplest to ship, but the user chose React
  for a more interactive, professional app.

Also decided with the user: a self-hosted app rather than a hosted service or a desktop app
(a desktop app can't be shared by link and Sentinel runs where pipelines run, not on desktops);
no password on your own computer and accounts on a server, done with a private link rather than an
address rule (an address rule fails behind a proxy and in Docker).

## Design

### How people run it

```
pip install "sentinel-observability[web]"
sentinel web                                  # prints and opens a private link: no password
sentinel web --host 0.0.0.0 --port 8600       # a shared server (after add-user: everyone signs in)
sentinel web add-user priya                   # asks for a password twice
sentinel web remove-user priya
sentinel web list-users
```

- `sentinel dashboard` (Streamlit) keeps working until the new app has everything below; then it
  and the `dashboard` extra are removed in a later release, with a note in the changelog.
- Docker: the example's image gets a `sentinel web` service in place of the Streamlit one once the
  app is complete.

### Sign-in (the user's choices: no password on your own computer, accounts on a server)

The address the app listens on does not decide anything: behind an HTTPS proxy the app listens on
the server's local address, and in Docker it listens on every address even on a laptop, so an
address rule would either let a whole network in or demand accounts from one person.

- **No accounts yet (own computer, Docker on a laptop): a private link, as Jupyter does.**
  `sentinel web` makes a long random key at each start, prints the link
  `http://<host>:<port>/?key=<key>` (and opens it when it can; in Docker the link is in the log).
  Opening it signs that browser in with a session cookie and removes the key from the address bar.
  Anyone without the key, including anyone coming through a proxy, gets nothing. Decisions are
  recorded with the computer's user name (`--name` sets another).
- **Accounts exist (a team server):** the private link stops working; everyone signs in with their
  own account, and decisions are recorded with that name. Adding the first account is how a team
  switches the app to accounts; removing the last one switches back, and `sentinel web` says which
  mode it is in at start.
- Every page and API call needs a signed-in session in both modes.

- Accounts and sessions live in a small SQLite file of their own, `web-users.sqlite` in
  `SENTINEL_HOME` (my call, after the builder check): not in Sentinel's store, because a pipeline
  run holds a DuckDB store for its whole observe step (and a Postgres store's write lock for its
  transaction), so sign-in would fail or queue during every run, and every sign-in would make runs
  wait for the app. SQLite comes with Python: no new dependency. `copy-store` doesn't copy it.
  Per account: name, password hash (the standard library's `hashlib.scrypt` with a random salt),
  created, disabled. No passwords in files or environment variables.
- `add-user` asks for the password twice; `add-user NAME --password-stdin` reads it from standard
  input for scripts and CI (my call). `disable-user` and `reset-password` alongside.
- Sessions (my calls): a random session id in an `HttpOnly`, `SameSite=Strict` cookie (`Secure` when
  served over HTTPS), ending after 12 hours or at sign-out; repeated wrong passwords for one account
  slow down (a growing delay), so passwords can't be guessed quickly.
- Every request's `Host` and `Origin` must be the app's own, and API calls carry a custom header the
  screens set (my call): another web page open in the same browser can't send decisions to the app.
- Sign-in on the user's own computer and the "busy" screen depend on runs holding the store as
  briefly as possible; the tidy-up PR (writing the AI report after the save) shortens that a lot.
- Encryption (my call): `sentinel web --cert --key` serves HTTPS directly; otherwise the team puts
  the app behind their own HTTPS proxy. On a non-local host without `--cert`, the app prints a
  warning at start and the docs explain both.
- `SENTINEL_DASHBOARD_PASSWORD` (today's shared password) is not used by the new app.

### What the first version covers

Everything today's dashboard does, rebuilt as pages:

1. **Incidents** (the start page): incidents needing attention first, across datasets, with
   severity, dataset, stage, age and status; filters by dataset, status and severity. A count of
   incidents needing attention in other datasets, as today.
2. **Incident page**: headline, the AI report (cause, confidence, suggested fix) or why there is
   none; the anomalies with their charts (the metric over recent runs, its baseline band and this
   run's value); the run's context (stages, job signals, links to Airflow tasks as today); related
   past incidents from memory.
3. **Deciding**, on the incident page:
   - preview the suggested fix (what it does, risk, reversible or not, rows it would move);
   - approve: typing the confirmation phrase where the gate asks for it, exactly as today;
   - change the fix (another action or stage) and approve that;
   - reject as "not a problem", "wrong diagnosis", or "will fix by hand" with a fix note;
   - snooze; undo an executed fix while it can still be undone.
4. **Health**: for one dataset, each stage's metrics over time (rows, nulls, freshness, numeric
   stats), job durations, and the strip of external checks, as today.
5. **Pipeline flow**: a run's stages and jobs as a graph, coloured by status, with the run picker.
   The built-in demo's fault-injection controls appear only for the demo dataset (my call: they
   matter for the project's demo, not for teams' own pipelines).
6. **Audit log**: every entry, newest first, and "verify the chain" with its result.
7. **AI settings** (of the machine running the app, which the page says plainly: a pipeline in
   another container may use different settings): the provider and model in use (`SENTINEL_LLM_PROVIDER`, model, base URL for local
   models), whether a key is set (yes / no, never the key), and a "test connection" button that
   sends one tiny request and shows success or the error.

Screens ask the server for changes every 10 seconds while open (my call); a decision updates its
page at once.

### The server

- FastAPI app in the package's `web` module: a JSON API under `/api/...`, and the built React files
  served from the same address for everything else.
- **One decision service, shared by both dashboards.** The checks the Streamlit dashboard makes in
  its screen code before a decision (operator present, confirmation phrase, preview with rows,
  target is a stage of the run, the incident hasn't changed meanwhile) move into one function in
  Sentinel's governance code. The Streamlit dashboard and the API both call it, and the API enforces
  it on every request. A changed incident is answered with "this incident changed, reload"
  (`StaleIncident` today).
- Every error the API returns is a short, plain message the screens can show as is; stack traces
  only in the server log.
- API keys are never read into responses; the AI settings test reports success or the provider's
  error message, with any key masked.

### The screens

- React with TypeScript, built with Vite, in a top-level `web/` folder of the repository. The build
  output goes into the Python package (`sentinel/web/static/`, or its renamed path) and ships in the
  wheel; it is not committed to git.
- Design, using the skills the user named:
  - `frontend-design` and `impeccable`: the visual direction and a `DESIGN.md` design system
    (colours, type, spacing, components), decided before screens are built and shared with the
    public website (`2026-12-14-website-design.md`), so both read as one product;
  - `dataviz`: the metric charts, baseline bands, anomaly markers, severity colours, light and dark;
  - `interaction-design`: the approval flow, the confirmation phrase, and the loading, empty and
    error states of every page (including "store busy, retrying");
  - `ux-copy`: incident headlines, button labels, error messages;
  - `unslop`: a last pass over the finished screens.
- Keyboard use and readable contrast on every page; light and dark themes.
- Chart, routing and component libraries are the builder's choice, within the design system.

### Building and shipping

- The `web` extra: `fastapi` and `uvicorn` (versions pinned like the other extras).
- CI: a job builds the React app with Node, then builds the wheel with the files inside, and the
  existing wheel check also starts `sentinel web` from the installed wheel and loads the start page.
- Without the built files (for example, running from a fresh git checkout), `sentinel web` says how
  to build them (`npm ci && npm run build` in `web/`) instead of failing obscurely.

### Place in the roadmap (my call)

After the tidy-up PR and the release work, so the app is written against the renamed package once,
and before the stranger testers (parked), whose rounds can then include it. If the user wants it
sooner, it can start right after the tidy-up; the rename would then also touch the web code.

## Left to the builder

- API routes and response shapes; how the screens are split into components.
- Chart, routing and component libraries, within the design system.
- Table names and column details for accounts and sessions; the exact slow-down after wrong passwords.
- Whether the first version lands as one PR or several (server and sign-in, then screens page by page).

## Verification

- API tests (pytest with FastAPI's test client) on DuckDB and Postgres:
  - every rule of the decision service holds when the API is called directly (no phrase, zero-row
    preview, a target outside the run, a changed incident);
  - without a session every route except sign-in and the private link answers 401, in both modes;
    a wrong or old key gets nothing; once an account exists the private link no longer signs in;
  - a decision records the signed-in name in the resolution and the audit log;
  - no response or log line contains a key, a password or a hash;
  - with DuckDB, a pipeline run can record while the app is open (the app doesn't hold the file).
- Screen tests for the approval flow and the empty, loading and error states; one browser test in
  CI that signs in, opens an incident, previews and approves a fix.
- Clean venv: install the built wheel with `[web]`, run `sentinel web`, load the start page, with no
  Node installed.
- Side by side with the Streamlit dashboard on the same store: every item of "What the first
  version covers" shows the same incidents, numbers and decisions.
