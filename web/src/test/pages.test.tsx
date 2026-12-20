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

const HEALTH = {
  stages: ["load", "clean"], stage: "load", tz: null,
  metrics: [
    { run_id: "r1", at: at(1), row_count: 100, freshness_minutes: 5, null_rate: { amount: 0.01, id: 0 }, incident_severity: null, flagged_metrics: [] },
    { run_id: "r2", at: at(2), row_count: 20, freshness_minutes: 6, null_rate: { amount: 0.02, id: 0 }, incident_severity: "high", flagged_metrics: ["row_count"] },
  ],
  jobs: [
    { run_id: "r1", period_end: at(1), attempt: 1, job: "load", status: "success", duration_seconds: 30 },
    { run_id: "r2", period_end: at(2), attempt: 1, job: "load", status: "failed", duration_seconds: 90 },
  ],
  tests: [{ test: "not_null_id", model: "orders", pass: 3, warn: 0, fail: 1, error: 0, last_failure: "1 null id" },
    { test: "unique_id", model: "orders", pass: 4, warn: 0, fail: 0, error: 0, last_failure: "" }],
  test_runs: 4,
};

describe("Health page", () => {
  it("draws a chart per metric, one for job durations and the external checks strip", async () => {
    go("/health?dataset=orders", { "/api/health": [200, HEALTH] });
    expect(await screen.findByRole("heading", { level: 1, name: "Health" })).toBeInTheDocument();
    for (const m of ["Row count", "Freshness (minutes)", "Null rate · amount", "Null rate · id"]) {
      expect(await screen.findByText(m, { selector: "strong" })).toBeInTheDocument();
    }
    expect(screen.getByText("Duration of load (seconds)", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getAllByRole("figure")).toHaveLength(5);
    // only the metric that was flagged gets the anomaly mark, and no label shows an object or an infinity
    const figures = screen.getAllByRole("figure");
    expect(figures.filter((f) => f.querySelector("[data-anomaly]")).map((f) => f.querySelector("strong")!.textContent)).toEqual(["Row count"]);
    expect(document.body.textContent).not.toMatch(/object Object|Infinity/);
    const strip = screen.getByRole("region", { name: "External checks" });
    expect(within(strip).getByText(/7 passed/)).toBeInTheDocument();
    expect(within(strip).getByText(/1 failed/)).toBeInTheDocument();
    expect(within(strip).getByText("not_null_id")).toBeInTheDocument();
    expect(within(strip).getByText("1 null id")).toBeInTheDocument();
  });

  it("says what is missing instead of drawing nothing", async () => {
    go("/health?dataset=orders", { "/api/health": [200, { ...HEALTH, stages: [], stage: null, metrics: [], jobs: [], tests: [], test_runs: 0 }] });
    expect(await screen.findByText(/No runs of orders recorded yet/)).toBeInTheDocument();
  });

  it("shows the server's sentence when the read fails", async () => {
    go("/health?dataset=orders", { "/api/health": [503, { error: "store busy", busy: true }] });
    expect(await screen.findByRole("alert")).toHaveTextContent("store busy");
  });
});

const FLOW = {
  run_id: "r2", dataset: "orders",
  stages: [
    { id: "load", label: "Load", status: "healthy", badges: [], correlated_from: null },
    { id: "clean", label: "Clean", status: "pipeline_error", badges: ["job failed"], correlated_from: null },
    { id: "publish", label: "Publish", status: "data_error", badges: ["volume: row_count"], correlated_from: "clean" },
  ],
  incidents: [{ id: "abcd1234-0000", short_id: "abcd1234", dataset: "orders", severity: "high", stage: "clean", status: "open",
    needs_attention: true, headline: "Clean failed", created_at: at(2), detected_at: at(2), last_decision: null }],
};
const FAULT_LIST = [{ key: "none", label: "None (clean run)" }, { key: "row_drop", label: "row_drop (data: volume)" }];
const RUNS = [{ run_id: "r2", period_end: at(2), attempt: 1, superseded: false }, { run_id: "r1", period_end: at(1), attempt: 1, superseded: false }];

describe("Flow page", () => {
  it("shows the graph with status as icon and text, and the same stages as a list", async () => {
    go("/flow?dataset=orders", { "/api/runs": [200, RUNS], "/api/flow": [200, FLOW] });
    const graph = await screen.findByRole("list", { name: "Stages in run order" });
    const items = within(graph).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveTextContent("Pipeline error");
    expect(items[1].querySelector("svg")).not.toBeNull();
    expect(items[2]).toHaveTextContent("Data error");
    expect(items[2]).toHaveTextContent("Caused by Clean");
    await userEvent.click(screen.getByRole("button", { name: "Show as list" }));
    const table = screen.getByRole("table", { name: "Stages" });
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    expect(within(table).getByText("Publish")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Clean failed/ })).toHaveAttribute("href", "/incidents/abcd1234-0000?dataset=orders");
  });

  it("has no fault controls for a dataset that is not the built-in demo", async () => {
    go("/flow?dataset=orders", { "/api/runs": [200, RUNS], "/api/flow": [200, FLOW] });
    await screen.findByRole("list", { name: "Stages in run order" });
    expect(screen.queryByRole("button", { name: "Run a batch" })).toBeNull();
  });

  it("runs a demo batch with the chosen fault and then looks again", async () => {
    let runs = 0;
    const post = vi.fn(() => [200, { run_id: "r9", fault: "row_drop", label: "row_drop (data: volume)", incidents: 2 }] as [number, unknown]);
    const f = go("/flow?dataset=transactions", {
      "/api/runs": () => { runs++; return [200, RUNS]; }, "/api/flow": [200, FLOW], "POST /api/demo/run": post, "/api/demo/faults": [200, FAULT_LIST],
    });
    await screen.findByRole("list", { name: "Stages in run order" });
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
    await screen.findByRole("list", { name: "Stages in run order" });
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
    await screen.findByRole("list", { name: "Stages in run order" });
    await userEvent.click(screen.getByRole("button", { name: "Run a batch" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A demo run is already going.");
  });

  it("says how to start when there are no runs", async () => {
    go("/flow?dataset=orders", { "/api/runs": [200, []] });
    expect(await screen.findByText(/No runs of orders recorded yet/)).toBeInTheDocument();
  });
});

const ROWS = [
  { at: at(2), incident_id: "abcd1234-0000", short_id: "abcd1234", event: "decision_made", actor: "operator", by: "ana", detail: { decision: "approved" } },
  { at: at(1), incident_id: null, short_id: "", event: "incident_created", actor: "system", by: "system", detail: {} },
];
const VERIFY = { intact: true, broken_at: null, latest_hash: "deadbeef1234", unchained: 0 };

describe("Audit page", () => {
  it("lists entries and asks the server for the chosen event and actor", async () => {
    const f = go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: ["decision_made", "incident_created"] }] });
    expect(await screen.findByText("decision_made", { selector: "td" })).toBeInTheDocument();
    await screen.findByRole("option", { name: "decision_made" });
    await userEvent.selectOptions(screen.getByLabelText("Event"), "decision_made");
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("event=decision_made"))).toBe(true));
    await screen.findByRole("option", { name: "operator" });
    await userEvent.selectOptions(screen.getByLabelText("Actor"), "operator");
    await waitFor(() => expect(f.mock.calls.some((c) => String(c[0]).includes("actor=operator"))).toBe(true));
  });

  it("labels each Show summary with its event and time, and scrolls the table inside a region", async () => {
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }] });
    expect(await screen.findByRole("region", { name: "Audit entries" })).toHaveAttribute("tabindex", "0");
    expect(screen.getAllByText("Show").every((el) => /^Show detail for \S+ at /.test(el.getAttribute("aria-label")!))).toBe(true);
    const first = screen.getAllByText("Show")[0];
    await userEvent.click(first);
    await waitFor(() => expect(first).toHaveTextContent("Hide"));
    expect(first.getAttribute("aria-label")).toMatch(/^Hide detail for /);
  });

  it("verifies the chain and shows the result in words", async () => {
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }], "/api/audit/verify": [200, VERIFY] });
    await userEvent.click(await screen.findByRole("button", { name: "Verify the chain" }));
    expect(await status()).toHaveTextContent("Chain intact");
  });

  it("says where the chain is broken", async () => {
    go("/audit", { "/api/audit": [200, { rows: ROWS, fetched: 2, events: [] }], "/api/audit/verify": [200, { ...VERIFY, intact: false, broken_at: 7 }] });
    await userEvent.click(await screen.findByRole("button", { name: "Verify the chain" }));
    expect(await status()).toHaveTextContent("Chain broken at entry 7");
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
    expect(await screen.findByText("No audit entries yet.")).toBeInTheDocument();
  });
});

const AI = { provider: "claude", model: "m1", base_url: "", key_set: true };

describe("AI settings page", () => {
  it("shows whether a key is set and never a key, and says the settings belong to this machine", async () => {
    go("/settings/ai", { "/api/settings/ai": [200, AI] });
    expect(await screen.findByText("Key set: yes")).toBeInTheDocument();
    expect(screen.getByText("claude")).toBeInTheDocument();
    expect(screen.getByText(/belong to this machine/)).toBeInTheDocument();
    expect(screen.getByText(/environment or config/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("shows no as well", async () => {
    go("/settings/ai", { "/api/settings/ai": [200, { ...AI, key_set: false }] });
    expect(await screen.findByText("Key set: no")).toBeInTheDocument();
    expect(document.querySelector(".mark-warn")).not.toBeNull(); // missing is a warning, not critical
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
