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
- The server trusting the screen: any rule the current dashboard applies before a decision can be
  skipped by calling the API directly, or the name on a decision can be chosen by the browser.
- An irreversible fix (an Airflow clear) run twice by a double click or two people at once.
- An empty incident list that looks the same as "nothing ran".
- The app holding Sentinel's DuckDB file so that a pipeline's run can't record (DuckDB allows one
  writer at a time).
- Someone on the office network approving a fix without signing in.
- Two copies of the decision rules (one in Streamlit, one in the API) that drift apart.
- A look that reads as a generic template (purple gradients, emoji labels, glows, identical rounded
  cards, all-caps labels over headings).

## Constraints

- The store is DuckDB or Postgres (`SENTINEL_DB_URL`). With DuckDB the app opens the store only for
  each request and closes it, and shows "busy" when a run holds the file (`StoreBusy`, as the
  Streamlit dashboard does today). The tidy-up PR (writing the AI report after the save) shortens
  how long runs hold it.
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
sentinel web --host 0.0.0.0 --public-url https://sentinel.corp   # a team server behind HTTPS
sentinel web add-user priya                   # asks for a password twice
sentinel web remove-user priya
sentinel web reset-password priya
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

**Two modes, read from the accounts file on every request:**

- **No accounts (own computer, Docker on a laptop): a private link, as Jupyter does.**
  - `sentinel web` makes a long random key at start and prints the link
    `http://<host>:<port>/?key=<key>` (opening it when it can; in Docker the link is in the log).
  - `/?key=` checks the key in constant time (`hmac.compare_digest`) and answers with a redirect to
    `/` that sets the session cookie: no page is ever shown with the key in its address, so it
    stays out of history and `Referer`. Every response sends `Referrer-Policy: no-referrer`.
  - The server's access log is off or logs paths without query strings, so the key never reaches a
    log (the printed start line is the only place it appears).
  - `sentinel web --new-key` (and every restart) replaces the key and ends the sessions made with
    the old one. Docs say the link changes at each start, so bookmarks of it break.
  - The name on decisions: `--name` if given, otherwise the screen asks once per session for a name
    (as today's dashboard does), never guessed from the system user (in Docker that is the same
    `airflow` user for everyone, or fails for an unknown uid).
- **Accounts exist (a team server):** the private link no longer signs anyone in; everyone signs in
  with their own account, and decisions are recorded with that name.
- **Switching:** adding the first account switches to accounts at once. Going back to the private
  link needs removing every account *and* restarting with `--no-accounts`; it never happens quietly.
- Every session records the mode it was made in and is refused when the mode differs (a link
  session dies when the first account is added). `remove-user` and `reset-password` end that
  user's sessions at once.
- Every page and API call needs a signed-in session in both modes.

**Accounts and sessions** live in a small SQLite file of their own, `web-users.sqlite` in
`SENTINEL_HOME/data` (whatever the store URL is), created readable by its owner only: not in Sentinel's store, because a pipeline run
holds a DuckDB store for its whole observe step (and a Postgres store's write lock for its
transaction), so sign-in would fail or queue during every run. SQLite comes with Python.
`copy-store` doesn't copy it.

- Commands: `add-user NAME` (asks twice), `add-user NAME --password-stdin` (scripts, CI, Docker),
  `remove-user NAME`, `reset-password NAME`, `list-users`. Names match `[a-z0-9._-]{1,64}`;
  passwords at least 12 characters.
- Passwords: `hashlib.scrypt` with a random salt, at least n=2^14, r=8, p=1, run in a thread pool
  with a cap on how many run at once.
- Sign-in: an unknown name is checked against a dummy hash and gets the same message at about the
  same speed, so names can't be discovered. Wrong passwords slow down per account *and* client
  address, with a global cap, so one person can't lock another out.
- Sessions: a new random id at every sign-in (none supplied by the browser is accepted), only its
  SHA-256 stored, sent in an `HttpOnly`, `SameSite=Strict` cookie, `Secure` and named
  `__Host-sentinel_session` when served over HTTPS; ending after 12 hours or at sign-out. When a
  session ends mid-decision, signing in returns to the same page and nothing was executed.
- Adding, removing and resetting users, mode switches, and successful and failed sign-ins are
  written to the audit log.

**Requests from elsewhere:**
- `--public-url https://sentinel.corp` tells the app its address behind a proxy: it sets the
  allowed host and origin and turns `Secure` cookies on. Without it, the allowed hosts are
  `localhost`, `127.0.0.1` and the `--host` value; `--allowed-host` adds more.
- Every request's `Host` must be allowed; every POST, sign-in included, needs an allowed `Origin`
  and a custom header the screens set. No CORS. No GET changes anything.
- Responses send a basic Content-Security-Policy with `frame-ancestors 'none'`, and
  `Cache-Control: no-store` under `/api`.

**Encryption:** on a non-local address the app refuses to start unless given `--cert/--key` (it
serves HTTPS), `--public-url https://...` (behind an HTTPS proxy), or `--insecure` (stated risk).

**Stated risk (docs and this design):** every account, and anyone holding the private link, can
approve fixes that move or delete warehouse rows and undo them. `add-user` grants that power. Roles
come later.

`SENTINEL_DASHBOARD_PASSWORD` (today's shared password) is not used by the new app.

### What the first version covers

Everything today's dashboard shows and does (the side-by-side check uses this list):

1. **Incidents** (the start page):
   - incidents for the chosen dataset, needing attention first, then by severity, then newest;
     plus the count needing attention in other datasets, as today;
   - views: needs attention, confirming (fixed, waiting for clean runs), closed; free-text search
     by stage, metric, run or id; filters by status and severity;
   - each row: severity, stage, age, status, the last decision and who made it, a "new" or
     "came back" mark since this browser last looked;
   - the five header figures as today (open, awaiting approval, and so on, including whether the
     audit chain is intact);
   - **each dataset's last observed run and when**, so an empty list can be told apart from "nothing
     ran": "No open incidents. Last run: transactions, 02:10, 4 min ago."
2. **Contract panel**: the dataset's contract as today's sidebar shows it, including "anything not
   written here is not checked".
3. **Incident page**:
   - headline with the short incident id (the first 8 characters, which is also the confirmation
     phrase);
   - the AI report in one of four states: being written (fills in when it arrives), no AI
     configured, failed (the provider's error category, no key), present (cause, confidence,
     candidate causes, evidence, suggested fix);
   - the anomalies with their charts; the run's context (stages, job signals, Airflow links); related
     past incidents from memory; the outcome block for closed incidents;
   - the warning when no later run reported the metric, so the incident can't close on its own;
   - a **timeline**: detected, report written, each decision with name and time, resurfaced;
   - "Copy link" (a stable address per incident) and "Copy summary" (Markdown for a ticket or chat).
     A `SENTINEL_WEB_URL` setting adds the link to Slack posts.
4. **Deciding**, on the incident page, as a defined flow:
   - states: idle → preview → ready → confirm → executing → done or failed;
   - the preview shows when it was taken; changing the action or target clears the preview and the
     typed phrase;
   - the button names what it does ("Quarantine 1,204 rows in cleaned"); irreversible fixes say
     "can't be undone" beside it; the button is disabled from the first click; long reruns show
     progress; no keyboard shortcut ever approves;
   - "done" says what happens next ("closes after 3 clean runs") and offers Undo while possible;
   - rejecting: "not a problem" says beforehand what will be muted and for how long; snooze says
     until when ("until 02:14 tomorrow"); "wrong diagnosis"; "will fix by hand" with a note;
   - change the fix (another action or stage) and approve that;
   - the 10-second refresh never redraws an open decision panel: it shows "this incident changed,
     reload" instead;
   - no bulk approve, ever; bulk snooze and bulk "not a problem" are left for later.
5. **Health**: for one dataset, each stage's metrics over time, job durations, the strip of
   external checks, as today.
6. **Pipeline flow**: a run's stages and jobs as a graph with the run picker; status shown by icon
   and text, not colour alone, with a list view of the same. The built-in demo's fault controls
   appear only for the demo dataset.
7. **Audit log**: newest first, filters by event and actor, "verify the chain" with its result, and
   a downloadable latest hash (the chain's hashes are not keyed, so someone who can write the store
   could rewrite it; keeping the latest hash elsewhere lets a team detect that).
8. **AI settings** (of the machine running the app, as the page says: a pipeline in another
   container may use different settings): provider, model, the base URL without any user, password
   or query string, whether a key is set (yes / no). "Test connection" takes no input, times out
   quickly, runs at most once a minute, and shows only a category (works / key refused /
   unreachable / model not found / timeout) with the HTTP status, never the provider's text.

**Times:** absolute times in the viewer's own time zone with the zone named, UTC in tooltips,
relative ages ("4 min ago") in lists. One rule everywhere.

**Charts** (decided now, details to the builder within `DESIGN.md` and the `dataviz` skill): one
measure per chart; x-axis by run order, as today, with dates on hover; the normal band is the
baseline window the detector used, with runs left out of it as hollow points; anomalies marked by
shape and label, not colour alone; "baseline forming: 3 of 7 runs" when there are too few; a table
view for every chart; palettes checked in light and dark.

**Refreshing:** while open, a page asks one cheap "anything changed since …?" question every 10
seconds and loads more only when something did; hidden tabs stop asking. Rows never move under the
cursor or keyboard focus; the last data stays on screen with "updated 02:14", or a "store busy"
banner during a run. Screen readers hear only count changes, politely. A decision made while the
store is busy fails with "store busy, nothing changed, try again", never queued.

### The server

- FastAPI app in the package's `web` module: a JSON API under `/api/...`, and the built React files
  served from the same address for everything else (never a file outside the built folder).
- It runs as **one process with one worker**, stated in the docs: the locks below are in-process.
- **One decision service, shared by both dashboards**, in Sentinel's governance code:
  - it holds a process-wide lock for the whole decision, as today's `_render_lock` does, so a
    double click or two people at once can't run an irreversible action (an Airflow clear) twice;
  - it applies every check today's approval screen applies: operator present, action not blocked
    and defined, a rerun only where one is possible, the confirmation phrase where the gate asks
    (and always when the contract can't be read), a preview with rows, a target that is a stage of
    the run;
  - staleness: the screen sends the status it saw (`expected_status`) and the service compares the
    stored status with that, not with a freshly loaded copy (which would always match);
  - the name on a decision comes only from the session: request bodies carry no name, operator or
    actor field;
  - the Streamlit dashboard and the API both call it until Streamlit is removed.
- Errors are short plain messages the screens show as is; validation errors name fields only and
  never echo input (a malformed sign-in must not return the password); request bodies are never
  logged; FastAPI runs without debug; stack traces only in the server log.
- **Reading the store:** with DuckDB, each request opens the file read-only (no table setup), reads,
  and closes. Postgres keeps a small pool of open connections. Sentinel's own writers
  (`SentinelStore` opened for writing by `sentinel try`, plain-Python runs, `observe-dbt`) wait a few
  seconds and retry when the file is briefly held, instead of failing at once (my call: a small
  change in the store, so an open browser tab never makes a run fail).

### The screens

- React with TypeScript, built with Vite, in a top-level `web/` folder of the repository. The build
  output goes into the Python package (`sentinel/web/static/`, or its renamed path) and ships in the
  wheel; it is not committed to git.
- Design, using the skills the user named:
  - `frontend-design` and `impeccable`: the visual direction and a `DESIGN.md` design system
    (colours, type, spacing, components), decided before screens are built and shared with the
    public website (`2026-12-14-website-design.md`), so both read as one product;
  - `dataviz`: the charts as decided above, severity and status colours with a non-colour mark;
  - `interaction-design`: the decision flow above, and the loading, empty, error, busy and
    stale states of every page;
  - `ux-copy`: incident headlines, button labels, error messages;
  - `unslop`: a last pass over the finished screens.
- **Accessibility: WCAG 2.2 AA.** Keyboard use everywhere; after a decision, focus moves to the
  result message; the confirmation field has a label; the flow graph has a list alternative; pages
  reflow at 400% zoom; light and dark themes. Today's emoji severity markers and colours don't carry
  over.
- Chart, routing and component libraries are the builder's choice, within the design system.

### Building and shipping

- The `web` extra: `sentinel-observability[memory]` (related incidents and "wrong diagnosis" need
  incident memory, as the `dashboard` extra does today), `fastapi` and `uvicorn`, pinned like the
  other extras; added to the CI job that installs under Airflow's version pins.
- The built files are listed as build artifacts in `pyproject.toml` (hatchling leaves ignored files
  out otherwise). A release workflow builds the React app with Node, then the wheel; the wheel check
  starts `sentinel web` from the installed wheel and loads the start page.
- Installing from a git checkout (`pip install git+...`) builds no screens: `sentinel web` then says
  so and how to build them (`npm ci && npm run build` in `web/`), and the README says the screens
  come with PyPI releases.
- The Docker example gets a Node build stage before its Python stage, so its image has the screens.

### Place in the roadmap (my call)

After the tidy-up PR and the release work, so the app is written against the renamed package once,
and before the stranger testers (parked), whose rounds can then include it. If the user wants it
sooner, it can start right after the tidy-up; the rename would then also touch the web code.

## Left to the builder

- API routes and response shapes; how the screens are split into components.
- Chart, routing and component libraries, within the design system.
- Table and column details in the accounts file; the exact slow-down after wrong passwords.
- Whether the first version lands as one PR or several (decision service and server, sign-in, then
  screens page by page).

## Verification

- API tests (pytest with FastAPI's test client) on DuckDB and Postgres:
  - each check of the decision service holds when the API is called directly: no phrase, zero-row
    preview, a target outside the run, a blocked action, a rerun where none is possible, an
    unreadable contract, a wrong `expected_status`;
  - two approvals of one incident at once run its action once;
  - a request that says `decided_by: "alice"` from Bob's session is recorded as Bob;
  - without a session every route except sign-in and the private link answers 401, in both modes;
    a wrong or old key gets nothing; link sessions are refused once an account exists;
    `--new-key` ends old link sessions; removed users and reset passwords end sessions at once;
  - the key appears in no log line; `/?key=` answers with a redirect and `Referrer-Policy`;
  - a wrong Host, a cross-site Origin or a missing custom header gets 403;
  - the session id changes at sign-in; cookie flags over HTTPS and with `--public-url`;
  - unknown and known names get the same answer at about the same speed; one address's wrong
    passwords don't lock out another;
  - a malformed sign-in's error doesn't contain the password; no response or log line contains a
    key, a password or a hash;
  - "test connection" output contains no part of a key and no credentials from the base URL;
  - the app refuses a non-local address without `--cert`, `--public-url` or `--insecure`;
  - a path with `/../` can't read files outside the built folder;
  - with DuckDB, a plain-Python run records while a browser tab polls the app.
- Screen tests for the decision flow and every page's empty, loading, error, busy and stale states;
  one browser test in CI that signs in, opens an incident, previews and approves a fix, with an
  automatic accessibility check (axe) on each page.
- Clean venv: install the built wheel with `[web]`, run `sentinel web`, load the start page, with no
  Node installed.
- Side by side with the Streamlit dashboard on the same store: every item of "What the first
  version covers" shows the same incidents, numbers and decisions.
