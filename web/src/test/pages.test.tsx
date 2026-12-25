import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { fakeFetch } from "./fake";

const at = (d: number) => `2026-12-${String(d).padStart(2, "0")}T06:00:00+00:00`;
const base = {
  "/api/me": [200, { name: "ana", mode: "accounts" }],
  "/api/datasets": [200, [{ dataset: "orders", last_run_id: "r2", last_run_at: at(2), needs_attention: 0 },
    { dataset: "transactions", last_run_id: "t1", last_run_at: at(2), needs_attention: 0 }]],
  "/api/changes": [200, { token: "t", changed: false }],
  "/api/audit/verify": [200, { intact: true, broken_at: null, latest_hash: "deadbeef1234", unchained: 0 }],
} as Record<string, [number, unknown]>;

function go(path: string, routes: Record<string, [number, unknown] | (() => [number, unknown] | Promise<[number, unknown]>)>) {
  const f = fakeFetch({ ...base, ...routes });
  vi.stubGlobal("fetch", f);
  render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);
  return f;
}
afterEach(() => vi.restoreAllMocks());
// the shell has its own status line: these are the page's
const status = () => within(screen.getByRole("main")).findByRole("status");

const pts = (values: (number | null)[]) => values.map((value, i) => ({ run_id: `r${i + 1}`, at: at(i + 1), value, in_baseline: true }));
const HEALTH = {
  stage: "load", stages: ["load"], tz: null,
  steps: [{ id: "load", kind: "table", severity: "critical", handled: false, incident_id: "abcd1234-0000" }, { id: "clean", kind: "table", severity: null, handled: false, incident_id: null }],
  measures: [
    { metric: "row_count", value: 6204, state: "outside", severity: "critical", incident_id: "abcd1234-0000", points: pts([12000, 12100, 6204]),
      band: { low: 11900, high: 12850 }, anomaly: { run_id: "r3", value: 6204 }, forming: null },
    { metric: "null_rate.amount", value: 0.003, state: "ok", severity: null, incident_id: null, points: pts([0.002, 0.003, 0.003]),
      band: { low: null, high: 0.02 }, anomaly: null, forming: null },
    { metric: "retries", value: 0, state: "none", severity: null, incident_id: null, points: pts([0, 0, 0]), band: null, anomaly: null, forming: null },
  ],
  tests: [{ test: "not_null_id", model: "orders", pass: 3, warn: 0, fail: 1, error: 0, last_failure: "1 null id" }], test_runs: 4,
};
const CONTRACT = { missing: false, owner: "sales-data", consumers: ["finance", "ml"], criticality: "critical", expected_schedule_cron: "0 6 * * *", schedule_tz: null, freshness_sla_minutes: 60, unique_key: [],
  accepted_null_pct: { amount: 0.02, id: 0 }, max_duration_seconds: 180, max_retries: 0, expected_volume: { min_rows: 100, max_rows: 9000 } };
const data = (health: unknown = HEALTH, contract: unknown = CONTRACT) => ({ "/api/health": [200, health], "/api/contract": [200, contract] }) as Record<string, [number, unknown]>;

const OVERVIEW = [
  { dataset: "orders", last_run_at: at(2), steps: 6, broke_at: "raw_orders", severity: "critical", outside: 3, needs_attention: 1, incident_id: "abcd1234-0000", owner: "sales-data", learning: null },
  { dataset: "returns", last_run_at: at(2), steps: 2, broke_at: null, severity: null, outside: 0, needs_attention: 0, incident_id: null, owner: null, learning: { have: 3, need: 5 } },
];

describe("All datasets", () => {
  it.each([["/health", "Data", /3 measures/], ["/flow", "Pipeline", /broke at raw_orders/]])("%s lists every dataset until one is chosen", async (path, title, says) => {
    go(path, { "/api/overview": [200, OVERVIEW] });
    expect(await screen.findByRole("heading", { level: 1, name: title })).toBeInTheDocument();
    const rows = within(await screen.findByRole("table", { name: "Datasets" })).getAllByRole("row");
    expect(rows[1]).toHaveTextContent(says);
    expect(within(rows[1]).getByRole("link", { name: "orders" })).toHaveAttribute("href", `${path}?dataset=orders`);
    expect(within(rows[1]).getByRole("link", { name: "1 incident" })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
    expect(rows[2]).toHaveTextContent("Learning, 3 of 5 runs");
  });

  it("goes straight to the only dataset", async () => {
    go("/health", { ...data(), "/api/overview": [200, OVERVIEW.slice(0, 1)] });
    expect(await screen.findByRole("heading", { level: 1, name: "Data in orders" })).toBeInTheDocument();
  });

  it("says how to connect the first pipeline", async () => {
    go("/flow", { "/api/overview": [200, []] });
    expect(await screen.findByText(/has not seen a run yet/)).toBeInTheDocument();
  });
});

describe("Data page", () => {
  it("shows what is outside its range first, with a way to its incident", async () => {
    go("/health?dataset=orders", data());
    expect(await screen.findByRole("heading", { level: 1, name: "Data in orders" })).toBeInTheDocument();
    const bad = await screen.findByRole("region", { name: "Row count, outside its range" });
    expect(bad).toHaveTextContent("Critical");
    expect(bad).toHaveTextContent(`${(6204).toLocaleString()}, expected ${(11900).toLocaleString()} to ${(12850).toLocaleString()}`);
    expect(within(bad).getByRole("link", { name: "Open incident" })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
    expect(screen.getAllByRole("figure")).toHaveLength(1); // the rest stay closed
    expect(screen.queryByRole("region", { name: "Another problem at this step" })).toBeNull(); // same incident
  });

  it("lists the other measures with their limit, and opens one to its chart", async () => {
    go("/health?dataset=orders", data());
    const table = await screen.findByRole("table", { name: "Everything else" });
    const rows = within(table).getAllByRole("row");
    expect(rows[1]).toHaveTextContent(/Null rate, amount.*0\.3%.*up to 2%.*OK/);
    expect(rows[2]).toHaveTextContent(/Retries.*No limit.*Not checked/);
    const open = within(table).getByRole("button", { name: "Null rate, amount" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(open);
    expect(open).toHaveAttribute("aria-expanded", "true");
    expect(screen.getAllByRole("figure")).toHaveLength(2);
  });

  it("links a problem that has no number to chart, such as a changed column", async () => {
    go("/health?dataset=orders", data({ ...HEALTH, measures: HEALTH.measures.slice(1) }));
    const other = await screen.findByRole("region", { name: "Another problem at this step" });
    expect(other).toHaveTextContent(/Critical.*This step has a problem/);
    expect(within(other).getByRole("link", { name: "Open incident" })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
  });

  it("asks for the step in the address, and links each step", async () => {
    const f = go("/health?dataset=orders&step=clean", data({ ...HEALTH, stage: "clean" }));
    const steps = await screen.findByRole("navigation", { name: "Steps" });
    expect(within(steps).getByRole("link", { name: "clean" })).toHaveAttribute("aria-current", "page");
    expect(f.mock.calls.some((c) => String(c[0]).includes("stage=clean"))).toBe(true);
    await userEvent.click(within(steps).getByRole("link", { name: /load/ }));
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("stage=load"))).toBe(true));
  });

  it("shows the team's own tests and the contract in words", async () => {
    go("/health?dataset=orders", data());
    expect(await screen.findByRole("table", { name: "Your own tests" })).toHaveTextContent(/not_null_id.*1 null id/);
    const contract = await screen.findByRole("complementary", { name: "What the contract expects" });
    for (const words of ["sales-data", "finance, ml", "0 6 * * *, UTC", "1 h", "amount up to 2%", "id none", "3 min", "up to 0"]) expect(await within(contract).findByText(words)).toBeInTheDocument();
    expect(within(contract).queryByText("Unique")).toBeNull(); // empty: left out
    expect(contract.textContent).not.toMatch(/object Object|undefined|: null/);
  });

  it("says so when the contract cannot be read, or nothing was recorded", async () => {
    go("/health?dataset=orders", data({ ...HEALTH, stage: null, stages: [], steps: [], measures: [], tests: [], test_runs: 0 }, { missing: true }));
    expect(await screen.findByText(/No runs of orders recorded yet/)).toBeInTheDocument();
  });

  it("asks for confirmation words when there is no contract", async () => {
    go("/health?dataset=orders", data(HEALTH, { missing: true }));
    expect(await screen.findByText(/No readable contract/)).toBeInTheDocument();
  });

  it("shows the server's sentence when the read fails", async () => {
    go("/health?dataset=orders", { "/api/health": [503, { error: "store busy", busy: true }], "/api/contract": [200, CONTRACT] });
    expect(await screen.findByRole("alert")).toHaveTextContent("store busy");
  });
});

const flowStep = (id: string, feeds_from: string[], o: Record<string, unknown> = {}) => ({ id, kind: "table", feeds_from, status: "success", severity: null, handled: false, incident_id: null, rows: 100, duration_seconds: 108, ...o });
const FLOW = {
  run_id: "r2", dataset: "orders", links_recorded: true,
  stages: [flowStep("check", [], { kind: "job", rows: null }), flowStep("load", ["check"], { severity: "critical", incident_id: "abcd1234-0000", rows: 6204 }),
    flowStep("publish", ["load"])],
  incidents: [{ id: "abcd1234-0000", short_id: "abcd1234", dataset: "orders", severity: "critical", stage: "load", status: "open",
    needs_attention: true, headline: "Load", sentence: "Row count on load is outside its normal range", created_at: at(2), detected_at: at(2), last_decision: null }],
};
const FAULT_LIST = [{ key: "none", label: "None (clean run)" }, { key: "row_drop", label: "row_drop (data: volume)" }];
const RUNS = [
  { run_id: "r2", period_end: at(2), attempt: 1, superseded: false, duration_seconds: 274, severity: "critical", broke_at: "load", incident_id: "abcd1234-0000", sentence: "Row count on load is outside its normal range" },
  { run_id: "r1", period_end: at(1), attempt: 2, superseded: false, duration_seconds: null, severity: null, broke_at: null, incident_id: null, sentence: null }];
const pipeline = (flow: unknown = FLOW, runs: unknown = RUNS) => ({ "/api/runs": [200, runs], "/api/flow": [200, flow] }) as Record<string, [number, unknown]>;
const box = (map: HTMLElement, name: RegExp) => within(map).getByRole("button", { name });

describe("Pipeline page", () => {
  it("draws every step with its state in words, and says where it broke", async () => {
    go("/flow?dataset=orders", pipeline());
    const map = await screen.findByRole("group", { name: "Pipeline map" });
    expect(box(map, /^check/)).toHaveTextContent(/OK.*Job, 1 min 48 s/);
    expect(box(map, /^load/)).toHaveTextContent(new RegExp(`Critical.*Started here, ${(6204).toLocaleString()} rows`));
    expect(box(map, /^publish/)).toHaveTextContent("Fed by a broken step");
    expect(map.querySelectorAll(".edge")).toHaveLength(2);
    expect(map.querySelectorAll(".edge-hot")).toHaveLength(1);
    expect(screen.getByText(/1 later step is built from it/)).toBeInTheDocument();
  });

  it("does not call a job that never ran OK", async () => {
    go("/flow?dataset=orders", pipeline({ ...FLOW, stages: [flowStep("sync", [], { status: "skipped" }), flowStep("mail", ["sync"], { status: "upstream_failed" })] }));
    const map = await screen.findByRole("group", { name: "Pipeline map" });
    expect(box(map, /^sync/)).toHaveTextContent("Skipped");
    expect(box(map, /^mail/)).toHaveTextContent("Did not run");
    expect(map).not.toHaveTextContent("OK");
  });

  it("opens a step to what feeds it, its data and its incident", async () => {
    go("/flow?dataset=orders", pipeline());
    const map = await screen.findByRole("group", { name: "Pipeline map" });
    await userEvent.click(box(map, /^load/));
    const panel = screen.getByRole("region", { name: "load" });
    expect(box(map, /^load/)).toHaveAttribute("aria-pressed", "true");
    expect(within(panel).getByRole("button", { name: "check" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "publish" })).toBeInTheDocument();
    expect(panel).toHaveTextContent("Row count on load is outside its normal range");
    expect(within(panel).getByRole("link", { name: "Check this step's data" })).toHaveAttribute("href", "/health?dataset=orders&step=load");
    expect(within(panel).getByRole("link", { name: "Open incident" })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
    await userEvent.click(within(panel).getByRole("button", { name: "publish" }));
    expect(screen.getByRole("region", { name: "publish" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByText(/Choose a step/)).toBeInTheDocument();
  });

  it("has the same steps as a list, and moves to the step chosen there", async () => {
    go("/flow?dataset=orders", pipeline());
    const list = await screen.findByRole("table", { name: "Steps" });
    expect(within(list).getAllByRole("row")[2]).toHaveTextContent(/load.*Critical.*check.*publish/);
    await userEvent.click(within(list).getByRole("button", { name: "publish" }));
    expect(screen.getByRole("region", { name: "publish" })).toHaveFocus();
  });

  it("says when a run recorded no links, and draws none", async () => {
    go("/flow?dataset=orders", pipeline({ ...FLOW, links_recorded: false, stages: FLOW.stages.map((s) => ({ ...s, feeds_from: [] })) }));
    expect(await screen.findByText(/doesn't say which step feeds which/)).toBeInTheDocument();
    expect(document.querySelectorAll(".edge")).toHaveLength(0);
    expect(screen.queryByText(/later step/)).toBeNull();
  });

  it("lists the runs with what each raised, and shows the one chosen", async () => {
    const f = go("/flow?dataset=orders", pipeline());
    const table = await screen.findByRole("table", { name: "Runs" });
    const [, newest, before] = within(table).getAllByRole("row");
    expect(newest).toHaveTextContent(/latest.*Critical.*load.*4 min 34 s/);
    expect(within(newest).getByRole("link", { name: /Row count on load/ })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
    expect(before).toHaveTextContent(/attempt 2.*OK.*Not recorded.*None/);
    await userEvent.click(within(before).getByRole("button"));
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("run_id=r1"))).toBe(true));
  });

  it("has no demo controls for a dataset that is not the built-in demo", async () => {
    go("/flow?dataset=orders", pipeline());
    await screen.findByRole("group", { name: "Pipeline map" });
    expect(screen.queryByText("Run a demo batch")).toBeNull();
  });

  it("runs a demo batch with the chosen fault and then looks again", async () => {
    let runs = 0;
    const post = vi.fn(() => [200, { run_id: "r9", fault: "row_drop", label: "row_drop (data: volume)", incidents: 2 }] as [number, unknown]);
    const f = go("/flow?dataset=transactions", {
      "/api/runs": () => { runs++; return [200, RUNS]; }, "/api/flow": [200, FLOW], "POST /api/demo/run": post, "/api/demo/faults": [200, FAULT_LIST],
    });
    await screen.findByRole("group", { name: "Pipeline map" });
    await userEvent.selectOptions(screen.getByLabelText("Inject fault"), "row_drop");
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }));
    expect(await screen.findByText(/Ran a batch with row_drop.*2 incidents/)).toBeInTheDocument();
    const call = f.mock.calls.find((c) => c[0] === "/api/demo/run")!;
    expect(JSON.parse(call[1]!.body as string)).toEqual({ fault: "row_drop", report: false });
    await waitFor(() => expect(runs).toBe(2));
  });

  it("offers an AI report only as an unchecked box, and sends it when ticked", async () => {
    const post = vi.fn(() => [200, { run_id: "r9", fault: "none", label: "None (clean run)", incidents: 0 }] as [number, unknown]);
    const f = go("/flow?dataset=transactions", { "/api/runs": [200, RUNS], "/api/flow": [200, FLOW], "/api/demo/faults": [200, FAULT_LIST], "POST /api/demo/run": post });
    const box = await screen.findByRole("checkbox", { name: "Write an AI report (uses your AI provider, may cost money)" });
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }));
    await waitFor(() => expect(f.mock.calls.some((c) => c[0] === "/api/demo/run")).toBe(true));
    expect(JSON.parse(f.mock.calls.find((c) => c[0] === "/api/demo/run")![1]!.body as string)).toEqual({ fault: "none", report: true });
  });

  it("takes the fault choices from the server", async () => {
    go("/flow?dataset=transactions", { "/api/runs": [200, RUNS], "/api/flow": [200, FLOW], "/api/demo/faults": [200, FAULT_LIST] });
    const select = await screen.findByLabelText("Inject fault");
    await waitFor(() => expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["None (clean run)", "row_drop (data: volume)"]));
  });

  it("warns that other pages may be busy during a batch, and the shell shows its banner, not an error", async () => {
    let release: (v: [number, unknown]) => void = () => {};
    let busy = false;
    go("/flow?dataset=transactions", {
      "/api/runs": [200, RUNS], "/api/flow": [200, FLOW], "/api/demo/faults": [200, FAULT_LIST],
      "/api/changes": () => (busy ? [503, { error: "store busy", busy: true }] : [200, { token: "t", changed: false }]),
      "POST /api/demo/run": () => new Promise((r) => { release = r; }),
    });
    await screen.findByRole("group", { name: "Pipeline map" });
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }));
    expect(await screen.findByText("Running a batch. Other pages may say the store is busy until it finishes.")).toBeInTheDocument();
    busy = true;
    document.dispatchEvent(new Event("visibilitychange"));
    expect(await screen.findByText("Store busy, trying again shortly")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    release([200, { run_id: "r9", fault: "none", label: "None (clean run)", incidents: 0 }]);
    expect(await screen.findByText(/Ran a batch with None/)).toBeInTheDocument();
  });

  it("shows the server's sentence when a batch is refused", async () => {
    go("/flow?dataset=transactions", { "/api/runs": [200, RUNS], "/api/flow": [200, FLOW], "/api/demo/faults": [200, FAULT_LIST], "POST /api/demo/run": [409, { error: "A demo run is already going." }] });
    await screen.findByRole("group", { name: "Pipeline map" });
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A demo run is already going.");
  });

  it("says how to start when there are no runs", async () => {
    go("/flow?dataset=orders", { "/api/runs": [200, []] });
    expect(await screen.findByText(/No runs of orders recorded yet/)).toBeInTheDocument();
  });
});

const ROWS = [
  { at: at(2), incident_id: "abcd1234-0000", short_id: "abcd1234", event: "resolution_recorded", actor: "operator", by: "ana", detail: { decision: "approved" } },
  { at: at(1), incident_id: null, short_id: "", event: "incident_created", actor: "system", by: "system", detail: {} },
];
const VERIFY = { intact: true, broken_at: null, latest_hash: "deadbeef1234", unchained: 0 };

describe("Audit page", () => {
  it("lists entries and asks the server for the chosen event and actor", async () => {
    const f = go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: ["resolution_recorded", "incident_created"] }] });
    expect(await screen.findByRole("rowheader", { name: "Fix approved" })).toBeInTheDocument();
    expect(screen.getAllByRole("rowheader", { name: "Incident opened" })).toHaveLength(1);
    await screen.findByRole("option", { name: "Decision made" });
    await userEvent.selectOptions(screen.getByLabelText("What happened"), "resolution_recorded");
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("event=resolution_recorded"))).toBe(true));
    await screen.findByRole("option", { name: "operator" });
    await userEvent.selectOptions(screen.getByLabelText("By"), "operator");
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("actor=operator"))).toBe(true));
  });

  it("groups entries by day and labels each Show summary with its event and time", async () => {
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }] });
    const table = await screen.findByRole("table", { name: "Audit entries" });
    expect(table.querySelectorAll("tr.day")).toHaveLength(2);
    expect(table).toHaveTextContent("Sentinel"); // who did it, not "system"
    expect(screen.getAllByText("Show").every((el) => /^Show detail for .+ at /.test(el.getAttribute("aria-label")!))).toBe(true);
    const first = screen.getAllByText("Show")[0];
    await userEvent.click(first);
    await waitFor(() => expect(first).toHaveTextContent("Hide"));
    expect(first.getAttribute("aria-label")).toMatch(/^Hide detail for /);
  });

  it("verifies the chain by itself, and again when asked", async () => {
    let asked = 0;
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }], "/api/audit/verify": () => { asked++; return [200, VERIFY]; } });
    await waitFor(async () => expect(await status()).toHaveTextContent(/Chain intact.*Checked at/));
    const before = asked;
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(asked).toBe(before + 1));
  });

  it("says where the chain is broken", async () => {
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }], "/api/audit/verify": [200, { ...VERIFY, intact: false, broken_at: 7 }] });
    await waitFor(async () => expect(await status()).toHaveTextContent("Chain broken at entry 7"));
  });

  it("downloads the latest hash as a text file and lets go of the address", async () => {
    let blob: Blob | undefined;
    const create = vi.fn((b: Blob) => { blob = b; return "blob:x"; });
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }], "/api/audit/verify": [200, VERIFY] });
    await userEvent.click(await screen.findByRole("button", { name: "Download latest hash" }));
    await waitFor(() => expect(revoke).toHaveBeenCalledWith("blob:x"));
    expect(click).toHaveBeenCalled();
    expect(blob!.type).toMatch(/^text\/plain/);
    expect(await blob!.text()).toContain("latest_hash: deadbeef1234");
  });

  it("says so when there is nothing to show", async () => {
    go("/audit", { "/api/audit": [200, { rows: [], fetched: 0, events: [] }] });
    expect(await screen.findByText(/^No entries yet/)).toBeInTheDocument();
  });
});

const AI = { provider: "claude", model: "m1", base_url: "", key_set: true };

describe("AI settings page", () => {
  it("shows whether a key is set and never a key, and says the settings belong to this machine", async () => {
    go("/settings/ai", { "/api/settings/ai": [200, AI] });
    expect(await screen.findByText("Set")).toBeInTheDocument();
    expect(screen.getByText("claude")).toBeInTheDocument();
    expect(screen.getByText(/belong to this machine/)).toBeInTheDocument();
    expect(screen.getByText(/environment or config/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("shows no as well", async () => {
    go("/settings/ai", { "/api/settings/ai": [200, { ...AI, key_set: false }] });
    expect(await screen.findByText("Not set")).toBeInTheDocument();
    expect(screen.getByText(/SENTINEL_LLM_API_KEY/)).toBeInTheDocument();
    expect(document.querySelector(".mark-warn")).not.toBeNull(); // missing is a warning, not critical
    expect(screen.getByText("reporter=make_reporter()")).toBeInTheDocument(); // a key alone writes no report
  });

  it.each([
    ["works", "The provider answered. Reports can be written."],
    ["key_refused", "The provider refused the key, or no key is set."],
    ["unreachable", "Sentinel could not reach the provider."],
    ["model_not_found", "The provider has no model by that name."],
    ["timeout", "The provider took too long to answer."],
    ["error", "The test failed. Check the provider and its settings."],
  ])("explains %s in plain words", async (result, words) => {
    go("/settings/ai", { "/api/settings/ai": [200, AI], "POST /api/settings/ai/test": [200, { result, status: null }] });
    await userEvent.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await status()).toHaveTextContent(words);
  });

  it("tells a second test within the minute to wait", async () => {
    go("/settings/ai", { "/api/settings/ai": [200, AI], "POST /api/settings/ai/test": [429, { error: "Try again in a minute." }] });
    await userEvent.click(await screen.findByRole("button", { name: "Test connection" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a minute.");
  });

  it("disables the button while a test is going", async () => {
    let release: (v: [number, unknown]) => void = () => {};
    go("/settings/ai", { "/api/settings/ai": [200, AI], "POST /api/settings/ai/test": () => new Promise((r) => { release = r; }) });
    const button = await screen.findByRole("button", { name: "Test connection" });
    await userEvent.click(button);
    expect(await screen.findByRole("button", { name: "Testing…" })).toBeDisabled();
    release([200, { result: "works", status: 200 }]);
    expect(await status()).toHaveTextContent("The provider answered");
  });
});
