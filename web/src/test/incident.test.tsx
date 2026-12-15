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
  incident_id: ID, short_id: ID.slice(0, 8), dataset: "orders", stage: "load", status: "open", severity: "high",
  report: REPORT, report_state: "present", created_at: "2026-12-04T06:00:00+00:00", snoozed_until: null,
  anomalies: [{ anomaly_id: "a", metric: "row_count", check_type: "volume", observed: 20, expected: 100, stage: "load",
    metric_series: { points: [{ run_id: "r1", at: "2026-12-03T06:00:00+00:00", value: 100, in_baseline: true },
      { run_id: "r2", at: "2026-12-04T06:00:00+00:00", value: 20, in_baseline: false }],
      band: { low: 90, high: 110 }, anomaly: { run_id: "r2", value: 20 }, forming: null } }],
  related: [], no_later_metric: [], outcome: null,
  timeline: [{ at: "2026-12-04T06:01:00+00:00", event: "incident_created", by: "system" },
    { at: "2026-12-04T07:00:00+00:00", event: "decision_made", by: "ann" }],
  ...o,
});

let current: unknown;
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
      : path.startsWith("/api/incidents/") ? (current ?? { error: "No such incident." }) : null;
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
    expect(within(pane()).getByText("Open")).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("puts an empty decision slot under the chart", async () => {
    renderAt(detail());
    const slot = await waitFor(() => { const s = pane().querySelector("[data-slot='decision']"); expect(s).not.toBeNull(); return s!; });
    expect(slot.childElementCount).toBe(0);
    expect(slot.previousElementSibling).toBe(pane().querySelector(".chart-block"));
  });

  it("shows the cause, confidence and evidence when the report is present", async () => {
    renderAt(detail());
    expect(await screen.findByText("The upstream export dropped a partition.")).toBeInTheDocument();
    expect(screen.getByText(/82%/)).toBeInTheDocument();
    expect(screen.getByText("row_count fell 80%")).toBeInTheDocument();
  });

  it.each([
    ["not_configured", /No AI provider is set up/],
    ["failed", /could not write a report/],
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
    expect(await screen.findByText("Came back")).toBeInTheDocument();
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
    expect(await screen.findByRole("img", { name: /row_count/ })).toBeInTheDocument();
  });

  it("says when a missing incident is missing", async () => {
    renderAt(null);
    expect(await screen.findByText("No such incident.")).toBeInTheDocument();
  });
});
