import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";

const ID = "abcd1234-5678-90ab-cdef-000000000000";
const REPORT = {
  severity: "high", likely_root_cause: "The upstream export dropped a partition.", caused_by: "data_source",
  differential: [], evidence: ["row_count fell 80%", "no job failed"], confidence: 0.82,
  suggested_action: { type: "rerun_job", target: "load", rationale: "" },
};
const detail = (o: Record<string, unknown> = {}) => ({
  incident_id: ID, short_id: ID.slice(0, 8), sentence: "Row count on load is outside its normal range", report_due_at: null, dataset: "orders", stage: "load", status: "open", severity: "high",
  report: REPORT, report_state: "present", created_at: "2026-12-04T06:00:00+00:00", snoozed_until: null,
  anomalies: [{ anomaly_id: "a", metric: "row_count", check_type: "volume", observed: 20, expected: 100, stage: "load",
    metric_series: { points: [{ run_id: "r1", at: "2026-12-03T06:00:00+00:00", value: 100, in_baseline: true },
      { run_id: "r2", at: "2026-12-04T06:00:00+00:00", value: 20, in_baseline: false }],
      band: { low: 90, high: 110 }, anomaly: { run_id: "r2", value: 20 }, forming: null } }],
  related: [], no_later_metric: [], outcome: null,
  decidable: true, can_undo: false, options: [], targets: [], terms: { clean_runs: 3, snooze_hours: 24, mute_days: 30, mute_margin: 1.5 },
  timeline: [{ at: "2026-12-04T06:01:00+00:00", event: "incident_created", by: "system" },
    { at: "2026-12-04T07:00:00+00:00", event: "decision_made", by: "ann" }],
  ...o,
});

let current: unknown | ((id: string) => unknown);
let fetches = 0;
function renderAt(d: unknown) {
  current = d; fetches = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const path = input.split("?")[0];
    if (path.startsWith("/api/incidents/")) fetches++;
    const reply: unknown = path === "/api/me" ? { name: "ana", mode: "accounts" }
      : path === "/api/datasets" ? []
      : path === "/api/changes" ? { token: "t", changed: true }
      : path === "/api/incidents" ? { rows: [], header: { needs_attention: 0, critical: 0, confirming: 0, runs: 1, audit_intact: true }, elsewhere: 0, truncated: false }
      : path.startsWith("/api/incidents/") ? ((typeof current === "function" ? current(decodeURIComponent(path.slice(15))) : current) ?? { error: "No such incident." }) : null;
    return new Response(JSON.stringify(reply), { status: current === null && path.startsWith("/api/incidents/") ? 404 : 200, headers: { "Content-Type": "application/json" } });
  }));
  render(<MemoryRouter initialEntries={[`/incidents/${ID}`]}><App /></MemoryRouter>);
}
const pane = () => screen.getByRole("region", { name: "Incident" });
const poll = () => document.dispatchEvent(new Event("visibilitychange"));

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn(async () => {}) }, configurable: true });
});

describe("Incident page", () => {
  it("heads the page with the short id, one h1 holding focus, and the status", async () => {
    renderAt(detail());
    const h1 = await within(pane()).findByRole("heading", { level: 1 });
    await waitFor(() => expect(h1).toHaveFocus());
    expect(within(pane()).getByText("abcd1234")).toBeInTheDocument();
    expect(h1).toHaveTextContent("Row count on load is outside its normal range");
    expect(within(pane()).getByText("Open")).toBeInTheDocument();
    expect(within(pane()).getByText("High")).toBeInTheDocument(); // the severity: a shape and a word
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("puts the decision strip above the chart", async () => {
    renderAt(detail());
    const slot = await waitFor(() => { const s = pane().querySelector("[data-slot='decision']"); expect(s).not.toBeNull(); return s!; });
    expect(within(slot as HTMLElement).getByRole("region", { name: "Decision" })).toBeInTheDocument();
    expect(slot.nextElementSibling).toBe(pane().querySelector(".chart-block"));
  });

  it("reads in the order an on-call person needs: cause, decision, evidence, checks, timeline", async () => {
    renderAt(detail({ report: { ...REPORT, differential: [{ cause: "A filter drops rows", likelihood: "medium", signal: "raw kept its count", fix: "" }] } }));
    await screen.findByRole("heading", { name: "Likely cause" });
    const heads = [...pane().querySelectorAll("h2")].map((h) => h.textContent);
    expect(heads.slice(0, 5)).toEqual(["Likely cause", "Decision", "Evidence", "What to check", "Timeline"]);
  });

  it("shows the cause, confidence and evidence when the report is present", async () => {
    renderAt(detail());
    expect(await screen.findByText("The upstream export dropped a partition.")).toBeInTheDocument();
    expect(screen.getByText(/82%/)).toBeInTheDocument();
    expect(screen.getByText("row_count fell 80%")).toBeInTheDocument();
  });

  it("shows the kind of cause, the possible causes and why the action is suggested", async () => {
    renderAt(detail({ report: { ...REPORT,
      differential: [{ cause: "A filter in the transform drops rows", likelihood: "medium", signal: "raw kept its count", fix: "Fix the filter" }],
      suggested_action: { type: "rerun_job", target: "load", rationale: "The export finished late" } } }));
    expect(await screen.findByText("Data source")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "What to check" })).toBeInTheDocument();
    expect(screen.getByText("A filter in the transform drops rows")).toBeInTheDocument();
    expect(screen.getByText(/raw kept its count/)).toBeInTheDocument();
    expect(screen.getByText(/Fix the filter/)).toBeInTheDocument();
    expect(screen.getByText(/The export finished late/)).toBeInTheDocument();
  });

  it("shows AI text as plain text, never as a live link or image", async () => {
    const bad = "fine\n\n[click](http://evil.example) ![x](http://evil.example/p.png) <img src=x> <a href='http://evil.example'>a</a>";
    renderAt(detail({ report: { ...REPORT, likely_root_cause: bad, evidence: [bad],
      differential: [{ cause: bad, likelihood: "high", signal: bad, fix: bad }],
      suggested_action: { type: "rerun_job", target: "load", rationale: bad } } }));
    await within(pane()).findByRole("heading", { name: "What to check" });
    expect(pane().textContent!.split("[click](http://evil.example)")).toHaveLength(7); // all six places show it as written
    expect(pane().querySelectorAll("a[href*='evil'], img")).toHaveLength(0);
  });

  it("lists every signal with what was observed and expected, also those with no chart", async () => {
    renderAt(detail({ anomalies: [
      { anomaly_id: "a", metric: "columns", check_type: "schema", stage: "load", observed: ["id", "qty"], expected: ["id"], deviation: 1, severity_hint: "high", detected_at: "2026-12-04T06:01:00+00:00", metric_series: null },
      { anomaly_id: "b", metric: "row_count", check_type: "volume", stage: "clean", observed: 1234, expected: { min: 5000, max: null }, deviation: 0.123456, severity_hint: "low", detected_at: "2026-12-04T06:01:00+00:00", metric_series: null },
    ] }));
    const [, first, second] = within(await screen.findByRole("region", { name: "Problems in this incident" })).getAllByRole("row");
    expect(first).toHaveTextContent(/Columns.*load.*id, qty.*id.*1.*High/);
    expect(second).toHaveTextContent(/Row count.*clean.*1,234.*from 5,000.*0\.1235.*Low/);
  });

  it("does not repeat a single problem that the facts and the chart already show", async () => {
    renderAt(detail({ anomalies: detail().anomalies.slice(0, 1) }));
    await screen.findByRole("list", { name: "Timeline" });
    expect(screen.queryByRole("region", { name: "Problems in this incident" })).toBeNull();
  });

  it("shows the three largest shares of a long list of categories, not all of them", async () => {
    const shares = { Parking: 0.14, Heating: 0.257, __other__: 0.07, Plumbing: 0.02, Sewer: 0.01 };
    renderAt(detail({ anomalies: [{ anomaly_id: "a", metric: "distribution.complaint_type", check_type: "distribution", stage: "load", observed: shares, expected: 0.2, metric_series: null }] }));
    const said = await within(pane()).findAllByText(/Heating/);
    for (const el of said) expect(el).toHaveTextContent("Heating 25.7%, Parking 14%, all others 7% (+2 more)");
    expect(pane()).not.toHaveTextContent("Plumbing");
  });

  it("shows the run: period, attempt, Airflow links, jobs and the tests that did not pass", async () => {
    renderAt(detail({ run: {
      period_end: "2026-12-04T05:00:00+00:00", attempt: 2, superseded: true, source: "airflow", dbt_invocation_id: "inv-1",
      links: [{ label: "Open DAG run in Airflow", url: "http://localhost:8080/dags/d/runs/a%3Ab" }],
      jobs: [{ job: "dbt_build", status: "upstream_failed", started_at: "2026-12-04T05:01:00+00:00", duration_seconds: null, retries: 1, error: "" },
        { job: "fetch", status: "failed", started_at: "2026-12-04T05:00:00+00:00", duration_seconds: 2, retries: 0, error: "FileNotFoundError: the export is not there" }],
      checks_total: 5, checks_not_passing: [{ test: "unique_id", model: "orders", status: "fail", message: "3 rows" }],
    } }));
    const run = (await within(pane()).findByRole("heading", { name: "Run" })).closest("section")!;
    expect(run).toHaveTextContent(/Attempt 2, replaced by a later one\. Recorded from Airflow\. dbt build inv-1\./);
    expect(within(run).getByRole("link", { name: /Open DAG run in Airflow/ })).toHaveAttribute("href", "http://localhost:8080/dags/d/runs/a%3Ab");
    expect(within(run).getByRole("row", { name: /dbt_build/ })).toHaveTextContent(/Upstream failed.*1$/);
    expect(within(run).getByRole("row", { name: /fetch/ })).toHaveTextContent("FileNotFoundError: the export is not there");
    expect(within(run).getByRole("heading", { name: "Tests not passing (1 of 5)" })).toBeInTheDocument();
    expect(within(run).getByRole("row", { name: /unique_id/ })).toHaveTextContent("orders");
  });

  it("shows the note written with a fix by hand in the timeline", async () => {
    renderAt(detail({ timeline: [{ at: "2026-12-04T07:00:00+00:00", event: "resolution_recorded", by: "ann", note: "Patching the export job" }] }));
    expect(await screen.findByText(/Patching the export job/)).toBeInTheDocument();
  });

  it.each([
    ["not_configured", /No AI provider is set up/],
    ["failed", /No report was written/],
  ])("explains a %s report", async (state, text) => {
    renderAt(detail({ report: null, report_state: state }));
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  it("fills in the report when a poll finds it written", async () => {
    renderAt(detail({ report: null, report_state: "writing" }));
    expect(await screen.findByText(/being written/)).toBeInTheDocument();
    current = detail();
    act(() => poll());
    expect(await screen.findByText("The upstream export dropped a partition.")).toBeInTheDocument();
    expect(screen.queryByText(/being written/)).toBeNull();
  });

  it("does not refetch on polls once the report is present", async () => {
    renderAt(detail());
    await screen.findByText("The upstream export dropped a partition.");
    const before = fetches;
    act(() => poll());
    await new Promise((r) => setTimeout(r, 50));
    expect(fetches).toBe(before);
  });

  it("lists the timeline with event names and times", async () => {
    renderAt(detail());
    const tl = await screen.findByRole("list", { name: "Timeline" });
    const items = within(tl).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[1]).toHaveTextContent("Decision made");
    expect(items[1]).toHaveTextContent("ann");
    expect(items[1].querySelector("time")).toHaveAttribute("title", "2026-12-04 07:00 UTC");
  });

  it("shows a came-back event as 'Came back'", async () => {
    renderAt(detail({ timeline: [{ at: "2026-12-05T06:00:00+00:00", event: "resurfaced", by: "system" }] }));
    const item = (await screen.findByText("Came back after the snooze ended")).closest("li")!;
    expect(item).not.toHaveTextContent("by system");
  });

  it("copies the link and a Markdown summary, and says so politely", async () => {
    renderAt(detail());
    fireEvent.click(await screen.findByRole("button", { name: "Copy link" })); // user-event would swap in its own clipboard
    const write = navigator.clipboard.writeText as ReturnType<typeof vi.fn>;
    expect(write).toHaveBeenCalledWith(`${location.origin}/incidents/${ID}`);
    await waitFor(() => expect(within(pane()).getByRole("status")).toHaveTextContent("Link copied."));
    fireEvent.click(screen.getByRole("button", { name: "Copy summary" }));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    const md = write.mock.calls[1][0] as string;
    expect(md).toContain("High");
    expect(md).toContain("load");
    expect(md).toContain("The upstream export dropped a partition.");
    expect(md).toContain(`${location.origin}/incidents/${ID}`);
    await waitFor(() => expect(within(pane()).getByRole("status")).toHaveTextContent("Summary copied."));
  });

  it("says plainly when the clipboard is unavailable", async () => {
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    renderAt(detail());
    fireEvent.click(await screen.findByRole("button", { name: "Copy link" }));
    await waitFor(() => expect(within(pane()).getByRole("status")).toHaveTextContent(/can't copy/i));
  });

  it("warns when no later run reported the metric", async () => {
    renderAt(detail({ no_later_metric: ["job load"] }));
    expect(await screen.findByText(/No later run reported/)).toHaveTextContent("job load");
  });

  it("shows the outcome of a closed incident", async () => {
    renderAt(detail({ status: "resolved", outcome: { resolved: true, resolved_at: "2026-12-05T06:00:00+00:00",
      time_to_resolution_minutes: 90, resolution_method: "auto", fix_worked: true } }));
    const outcome = await screen.findByRole("region", { name: "Outcome" });
    expect(outcome).toHaveTextContent("Resolved");
    expect(outcome).toHaveTextContent("90 min");
  });

  it("lists related incidents", async () => {
    renderAt(detail({ related: [{ incident_id: "zzzz9999-x", summary: "Same partition drop in October", outcome: "resolved" }] }));
    const link = await screen.findByRole("link", { name: /zzzz9999/ });
    expect(link).toHaveAttribute("href", "/incidents/zzzz9999-x");
    expect(screen.getByText(/Same partition drop in October/)).toBeInTheDocument();
  });

  it("charts the anomaly's metric", async () => {
    renderAt(detail());
    expect(await screen.findByRole("img", { name: /Row count/ })).toBeInTheDocument();
  });

  it("says Open, came back for an expired snooze", async () => {
    renderAt(detail({ status: "snoozed", needs_attention: true }));
    expect(await within(pane()).findByText("Open, came back")).toBeInTheDocument();
    expect(within(pane()).queryByText("Snoozed")).toBeNull();
  });

  it("refetches when the report's wait runs out, so 'being written' cannot stick", async () => {
    renderAt(detail({ report: null, report_state: "writing", report_due_at: new Date(Date.now() + 300).toISOString() }));
    await screen.findByText(/being written/);
    const before = fetches;
    current = detail({ report: null, report_state: "failed" });
    expect(await screen.findByText(/No report was written/)).toBeInTheDocument();
    expect(fetches).toBeGreaterThan(before);
  });

  it("never shows the old incident under the new id, and focuses the new headline", async () => {
    const B = "bbbb2222-0000";
    renderAt((id: string) => (id === B ? detail({ incident_id: B, short_id: "bbbb2222", sentence: "Job load had a problem: OOM" })
      : detail({ related: [{ incident_id: B, summary: "Other", outcome: null }] })));
    fireEvent.click(await screen.findByRole("link", { name: /bbbb2222/ }));
    expect(screen.queryByText("The upstream export dropped a partition.")).toBeNull();
    const h1 = await within(pane()).findByRole("heading", { level: 1, name: "Job load had a problem: OOM" });
    await waitFor(() => expect(h1).toHaveFocus());
  });

  it("escapes Markdown and keeps the copied summary to single lines", async () => {
    renderAt(detail({ report: { ...REPORT, likely_root_cause: "Bad load\n\n**now**" } }));
    fireEvent.click(await screen.findByRole("button", { name: "Copy summary" }));
    const write = navigator.clipboard.writeText as ReturnType<typeof vi.fn>;
    await waitFor(() => expect(write).toHaveBeenCalled());
    const md = write.mock.calls[0][0] as string;
    expect(md).toContain("- Diagnosis: Bad load \\*\\*now\\*\\*");
    expect(md.split("\n").filter((l) => l.startsWith("- ")).length).toBe(4);
  });

  it("encodes the id in the copied link", async () => {
    renderAt(detail());
    fireEvent.click(await screen.findByRole("button", { name: "Copy link" }));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(`${location.origin}/incidents/${encodeURIComponent(ID)}`);
  });

  it("announces a repeated copy again", async () => {
    renderAt(detail());
    const button = await screen.findByRole("button", { name: "Copy link" });
    fireEvent.click(button);
    await waitFor(() => expect(within(pane()).getByRole("status")).toHaveTextContent("Link copied."));
    fireEvent.click(button);
    await waitFor(() => expect(within(pane()).getByRole("status")).toBeEmptyDOMElement()); // cleared first, so the next text is read out
    await waitFor(() => expect(within(pane()).getByRole("status")).toHaveTextContent("Link copied."));
  });

  it("says when a missing incident is missing", async () => {
    renderAt(null);
    expect(await screen.findByText("No such incident.")).toBeInTheDocument();
  });
});
