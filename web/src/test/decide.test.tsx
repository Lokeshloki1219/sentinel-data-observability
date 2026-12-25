import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import App from "../App";
import { type Machine, reduce, start } from "../decide/machine";
import { formatTime } from "../time";

const ID = "abcd1234-5678-90ab-cdef-000000000000";
const QUARANTINE = {
  action: "quarantine_batch", target: "cleaned", suggested: true, gate: "typed_confirmation", needs_phrase: true,
  phrase: "abcd1234", contract_readable: false,
  preview: { description: "Set this run's rows in cleaned aside.", estimated_effect: "Later stages stop reading them.",
    reversible: true, risk_tier: "medium", rows_affected: 1204, later_stages: ["enriched"] },
};
const RERUN = {
  action: "rerun_job", target: "load", suggested: false, gate: "one_click", needs_phrase: false, phrase: null,
  contract_readable: true,
  preview: { description: "Run the pipeline again from load.", estimated_effect: "A new run replaces this one.",
    reversible: false, risk_tier: "safe", rows_affected: null },
};
const BACKFILL = { action: "backfill", target: "load", suggested: false, refused: "Backfill is not allowed on `this` stage." };
const detail = (o: Record<string, unknown> = {}) => ({
  incident_id: ID, short_id: ID.slice(0, 8), sentence: "Row count on load is outside its normal range", report_due_at: null,
  dataset: "orders", stage: "load", status: "open", severity: "high", report: null, report_state: "failed",
  created_at: "2026-12-04T06:00:00+00:00", snoozed_until: null,
  anomalies: [{ anomaly_id: "a", metric: "row_count", check_type: "volume", stage: "load", observed: 20, metric_series: null },
    { anomaly_id: "b", metric: "columns", check_type: "schema", stage: "load", observed: 3, metric_series: null }],
  related: [], no_later_metric: [], outcome: null,
  timeline: [{ at: "2026-12-04T06:01:00+00:00", event: "incident_created", by: "system" }],
  decidable: true, decisions: 2, can_undo: false, executed_action: null, options: [QUARANTINE, RERUN, BACKFILL], targets: ["cleaned", "load"],
  terms: { clean_runs: 3, snooze_hours: 24, mute_days: 30, mute_margin: 1.5 },
  ...o,
});
const summary = (status: string) => ({ id: ID, short_id: ID.slice(0, 8), status });

type Reply = [number, unknown];
let current: unknown;
let posts: { path: string; body: Record<string, unknown> }[];
let replies: Record<string, () => Reply | Promise<Reply>>;
function renderAt(d: unknown, r: typeof replies = {}, me: { name: string | null; mode: string } = { name: "ana", mode: "accounts" }) {
  current = d; posts = []; replies = r;
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = input.split("?")[0];
    let reply: Reply;
    if (init?.method === "POST") {
      posts.push({ path, body: JSON.parse(String(init.body)) });
      const kind = path.split("/").pop()!;
      const hung = new Promise<Reply>((_, reject) => init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
      reply = await Promise.race([hung, replies[kind]?.() ?? [200, kind === "name" ? { name: "ana" } : { ...summary("open"), result: { success: true } }]]);
    } else {
      const d = path.endsWith("/options") ? replies[`options ${new URLSearchParams(input.split("?")[1]).get("target")}`]()
        : path.startsWith("/api/incidents/") ? await (typeof current === "function" ? current(decodeURIComponent(path.slice(15))) : current) : null;
      reply = [200, path === "/api/me" ? me
        : path === "/api/datasets" ? []
        : path === "/api/changes" ? { token: "t", changed: true }
        : path === "/api/incidents" ? { rows: [], header: { needs_attention: 0, critical: 0, confirming: 0, runs: 1, audit_intact: true }, elsewhere: 0, truncated: false }
        : d];
    }
    return new Response(JSON.stringify(reply[1]), { status: reply[0], headers: { "Content-Type": "application/json" } });
  }));
  render(<MemoryRouter initialEntries={[`/incidents/${ID}`]}><App /></MemoryRouter>);
}
const strip = () => screen.findByRole("region", { name: "Decision" });
const poll = () => document.dispatchEvent(new Event("visibilitychange"));
const approves = () => posts.filter((p) => p.path.endsWith("/approve"));

async function previewQuarantine() {
  const s = await strip();
  fireEvent.click(within(s).getByRole("button", { name: "Preview fix" }));
  return s;
}
it("says when Sentinel could not keep the step's rows", async () => {
  renderAt(detail({ rows_lost: true }));
  expect(within(await strip()).getByText(/could not keep this step's rows/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Fix another step of this run"), { target: { value: "cleaned" } }); // another step's rows may be there
  expect(screen.queryByText(/could not keep/)).toBeNull();
  cleanup();
  renderAt(detail({ rows_lost: false }));
  expect(within(await strip()).queryByText(/could not keep/)).toBeNull();
});
it("names the fix on the button when only one can be approved", async () => {
  renderAt(detail({ options: [RERUN, BACKFILL] }));
  const s = await strip();
  expect(within(s).queryByLabelText("Fix")).toBeNull();
  fireEvent.click(within(s).getByRole("button", { name: /^Preview: Rerun.*load/i }));
  expect(within(s).getByText(/Run the pipeline again from load/)).toBeInTheDocument();
});

async function previewRerun() {
  const s = await strip();
  fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "rerun_job|load" } });
  return s;
}

describe("reduce", () => {
  const at = (phase: Machine["phase"], o: Partial<Machine> = {}): Machine => ({ ...start, phase, ...o });
  const choose = { type: "choose", fix: RERUN, expected: "open" } as const;

  it.each(["idle", "preview", "ready", "confirm", "done", "failed"] as const)(
    "changing the fix from %s returns to preview and clears typed", (phase) => {
      const m = reduce(at(phase, { fix: QUARANTINE, phrase: "abcd1234", typed: "abcd1234", pending: phase === "confirm" ? "snooze" : null }), choose);
      expect(m).toMatchObject({ phase: "preview", fix: RERUN, phrase: null, expected: "open", typed: "", pending: null, error: "" });
    });

  it("ignores every input while executing", () => {
    const busy = at("executing", { fix: RERUN, expected: "open", running: "approve" });
    for (const e of [choose, { type: "type", text: "x" }, { type: "pick", choice: "snooze", expected: "open" }, { type: "cancel" },
      { type: "reset" }, { type: "submit" }, { type: "undo", expected: "acted" }, { type: "note", text: "x" }, { type: "named" }] as const) {
      expect(reduce(busy, e)).toBe(busy);
    }
  });

  it("is ready only when the typed phrase matches exactly", () => {
    let m = reduce(start, { type: "choose", fix: QUARANTINE, expected: "open" });
    expect(reduce(m, { type: "submit" })).toBe(m);
    m = reduce(m, { type: "type", text: "ABCD1234" });
    expect(m.phase).toBe("preview");
    m = reduce(m, { type: "type", text: "abcd1234 " });
    expect(m.phase).toBe("preview");
    m = reduce(m, { type: "type", text: "abcd1234" });
    expect(m.phase).toBe("ready");
    expect(reduce(m, { type: "submit" })).toMatchObject({ phase: "executing", running: "approve" });
  });

  it("approves a one-click fix straight from preview, and a decision from confirm", () => {
    expect(reduce(reduce(start, choose), { type: "submit" })).toMatchObject({ phase: "executing", running: "approve" });
    const c = reduce(start, { type: "pick", choice: "not_a_problem", expected: "awaiting_approval" });
    expect(c).toMatchObject({ phase: "confirm", pending: "not_a_problem", fix: null, expected: "awaiting_approval" });
    expect(reduce(c, { type: "submit" })).toMatchObject({ phase: "executing", running: "not_a_problem" });
  });

  it("takes a result only while executing, and a retry keeps the snapshot it was chosen with", () => {
    expect(reduce(start, { type: "succeeded", message: "x" })).toBe(start);
    const busy = reduce(reduce(start, choose), { type: "submit" });
    const retry = reduce(busy, { type: "failed", error: "e", final: false });
    expect(retry).toMatchObject({ phase: "failed", fix: RERUN, expected: "open" });
    expect(reduce(retry, { type: "submit" })).toMatchObject({ phase: "executing", fix: RERUN, expected: "open" });
    expect(reduce(busy, { type: "succeeded", message: "ok" })).toMatchObject({ phase: "done", message: "ok", fix: null, did: "approve" });
  });

  it("a final failure takes only reset or cancel: no choosing, picking, typing or pressing again", () => {
    const failed = reduce(reduce(reduce(start, choose), { type: "submit" }), { type: "failed", error: "e", final: true });
    expect(failed).toMatchObject({ phase: "failed", final: true, fix: RERUN });
    for (const e of [{ type: "submit" }, choose, { type: "choose", fix: QUARANTINE, expected: "open" },
      { type: "pick", choice: "snooze", expected: "open" }, { type: "type", text: "abcd1234" }, { type: "note", text: "x" },
      { type: "undo", expected: "acted" }, { type: "named" }] as const) {
      expect(reduce(failed, e)).toBe(failed);
    }
    expect(reduce(failed, { type: "reset" })).toBe(start);
    expect(reduce(failed, { type: "cancel" })).toBe(start);
  });

  it("undoes from done, or after a failure that can be retried, with the status it saw", () => {
    expect(reduce(start, { type: "undo", expected: "acted" })).toMatchObject({ phase: "executing", running: "undo", expected: "acted" });
    const previewing = reduce(start, choose);
    expect(reduce(previewing, { type: "undo", expected: "acted" })).toBe(previewing);
    expect(reduce(at("done"), { type: "undo", expected: "acted" })).toMatchObject({ phase: "executing", running: "undo", expected: "acted" });
    expect(reduce(at("failed"), { type: "undo", expected: "acted" })).toMatchObject({ phase: "executing", running: "undo" });
  });
});

describe("DecisionPanel", () => {
  it("names the action, target and rows on the button; only irreversible fixes say Can't be undone", async () => {
    renderAt(detail());
    const s = await previewQuarantine();
    const button = within(s).getByRole("button", { name: "Quarantine 1,204 rows in cleaned and enriched" });
    expect(button).toBeDisabled();
    expect(within(s).queryByText("Can't be undone")).toBeNull();
    fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "rerun_job|load" } });
    expect(within(s).getByRole("button", { name: "Rerun load" })).toBeEnabled();
    expect(within(s).getByText("Can't be undone")).toBeInTheDocument();
    expect(within(s).getByText(/Backfill is not allowed on/)).toBeInTheDocument();
    expect(within(s).getByText("this", { selector: "code" })).toBeInTheDocument();
    expect(s.textContent).not.toContain("`");
  });

  it("offers another stage's fixes, clears the open preview, and approves on the chosen stage", async () => {
    const other = { ...RERUN, target: "cleaned" };
    renderAt(detail(), { "options cleaned": () => [other] as unknown as Reply });
    const s = await previewRerun();
    expect(within(s).getByRole("button", { name: "Rerun load" })).toBeInTheDocument();
    fireEvent.change(within(s).getByLabelText("Fix another step of this run"), { target: { value: "cleaned" } });
    expect(within(s).queryByRole("button", { name: "Rerun load" })).toBeNull();
    fireEvent.click(await within(s).findByRole("button", { name: "Preview: Rerun cleaned" }));
    fireEvent.click(within(s).getByRole("button", { name: "Rerun cleaned" }));
    await waitFor(() => expect(approves()).toHaveLength(1));
    expect(approves()[0].body).toMatchObject({ action: "rerun_job", target: "cleaned", modified: true, expected_status: "open", expected_decisions: 2 });
  });

  it("folds away what isn't offered, unless it is the fix the report suggested", async () => {
    const no = { ...RERUN, refused: "Not from here" };
    renderAt(detail({ options: [QUARANTINE, no] }));
    expect((await screen.findByText(/Not from here/)).closest("details")).not.toHaveAttribute("open");
    cleanup();
    renderAt(detail({ options: [{ ...no, suggested: true }, { ...QUARANTINE, suggested: false }] }));
    expect((await screen.findByText(/Not from here/)).closest("details")).toHaveAttribute("open");
  });

  it("keeps another step's fixes on screen while the incident refreshes for its report", async () => {
    let asked = 0;
    renderAt(detail({ report_state: "writing" }), { "options cleaned": () => [{ ...RERUN, target: "cleaned" }] as unknown as Reply });
    const s = await strip();
    fireEvent.change(within(s).getByLabelText("Fix another step of this run"), { target: { value: "cleaned" } });
    await within(s).findByRole("button", { name: "Preview: Rerun cleaned" });
    const real = globalThis.fetch;
    vi.stubGlobal("fetch", (u: string, init?: RequestInit) => { // the next answer never comes
      if (!u.includes("/options")) return real(u, init);
      asked++; return new Promise(() => {});
    });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    await waitFor(() => expect(asked).toBeGreaterThan(0));
    expect(within(s).getByRole("button", { name: "Preview: Rerun cleaned" })).toBeInTheDocument();
    expect(within(s).queryByText(/Looking up/)).toBeNull();
  });

  it("labels the confirmation field with the phrase, and enables the button only on an exact match", async () => {
    renderAt(detail());
    const s = await previewQuarantine();
    const field = within(s).getByLabelText("Type abcd1234 to confirm");
    expect(s.querySelector("label[for='decide-typed']")).toHaveTextContent("Type abcd1234 to confirm");
    fireEvent.change(field, { target: { value: "ABCD1234" } });
    expect(within(s).getByRole("button", { name: "Quarantine 1,204 rows in cleaned and enriched" })).toBeDisabled();
    fireEvent.change(field, { target: { value: "abcd1234" } });
    expect(within(s).getByRole("button", { name: "Quarantine 1,204 rows in cleaned and enriched" })).toBeEnabled();
    fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "rerun_job|load" } });
    fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "quarantine_batch|cleaned" } });
    expect(within(s).getByLabelText("Type abcd1234 to confirm")).toHaveValue("");
  });

  it("disables the button from the first click until the answer, so two clicks post once", async () => {
    let answer!: (r: Reply) => void;
    renderAt(detail(), { approve: () => new Promise<Reply>((r) => { answer = r; }) });
    const s = await previewRerun();
    const button = within(s).getByRole("button", { name: "Rerun load" });
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(approves()).toHaveLength(1));
    expect(button).toBeDisabled();
    expect(within(s).getByRole("status")).toHaveTextContent("Applying the fix…");
    expect(approves()[0].body).toEqual({ action: "rerun_job", target: "load", typed: "", modified: true, expected_status: "open", expected_decisions: 2 });
    await act(async () => answer([200, { ...summary("acted"), result: { success: true } }]));
    expect(await within(s).findByText(/Reran load\./)).toBeInTheDocument();
    expect(approves()).toHaveLength(1);
  });

  it("never approves from the keyboard: Enter and Ctrl+Enter post nothing", async () => {
    renderAt(detail());
    const s = await previewQuarantine();
    const field = within(s).getByLabelText("Type abcd1234 to confirm");
    fireEvent.change(field, { target: { value: "abcd1234" } });
    for (const el of [s, field]) {
      fireEvent.keyDown(el, { key: "Enter" });
      fireEvent.keyDown(el, { key: "Enter", ctrlKey: true });
      fireEvent.keyDown(el, { key: "Enter", metaKey: true });
    }
    expect(s.querySelector("form")).toBeNull();
    await act(async () => {});
    expect(posts).toHaveLength(0);
  });

  it("says the incident changed on a poll while open, and does not redraw the panel", async () => {
    renderAt(detail());
    const s = await previewQuarantine();
    fireEvent.change(within(s).getByLabelText("Type abcd1234 to confirm"), { target: { value: "abcd" } });
    current = detail({ status: "acted", decidable: false, options: [],
      timeline: [...detail().timeline, { at: "2026-12-04T08:00:00+00:00", event: "decision_made", by: "bo" }] });
    act(() => poll());
    expect(await within(s).findByText("This incident changed. Reload.")).toBeInTheDocument();
    expect(within(s).getByLabelText("Type abcd1234 to confirm")).toHaveValue("abcd");
    expect(within(s).getByRole("button", { name: "Quarantine 1,204 rows in cleaned and enriched" })).toBeInTheDocument();
    fireEvent.click(within(s).getByRole("button", { name: "Reload" }));
    await waitFor(() => expect(within(s).queryByLabelText("Type abcd1234 to confirm")).toBeNull());
  });

  it("after approving, says what happens next, takes focus, and offers Undo while acted", async () => {
    renderAt(detail(), { approve: () => { current = detail({ status: "acted", decidable: false, decisions: 3, options: [], can_undo: true, executed_action: { type: "quarantine_batch", target: "cleaned" } }); return [200, { ...summary("acted"), result: { success: true } }]; } });
    const s = await previewQuarantine();
    fireEvent.change(within(s).getByLabelText("Type abcd1234 to confirm"), { target: { value: "abcd1234" } });
    fireEvent.click(within(s).getByRole("button", { name: "Quarantine 1,204 rows in cleaned and enriched" }));
    const result = await within(s).findByText("Quarantined 1,204 rows in cleaned and enriched. Sentinel closes the incident after 3 clean runs.");
    await waitFor(() => expect(result).toHaveFocus());
    expect(approves()[0].body).toEqual({ action: "quarantine_batch", target: "cleaned", typed: "abcd1234", modified: false, expected_status: "open", expected_decisions: 2 });
    const undo = await within(s).findByRole("button", { name: "Undo" });
    fireEvent.click(undo);
    await waitFor(() => expect(posts.at(-1)).toEqual({ path: `/api/incidents/${ID}/undo`, body: { expected_status: "acted", expected_decisions: 3 } }));
  });

  it("still says which fix ran and offers Undo when the page is opened again", async () => {
    renderAt(detail({ status: "acted", decidable: false, options: [], can_undo: true, executed_action: { type: "quarantine_batch", target: "cleaned" } }),
      { undo: () => { current = detail({ status: "awaiting_approval" }); return [200, { ...summary("awaiting_approval"), result: { success: true } }]; } });
    const s = await strip();
    expect(within(s).getByText("Quarantined cleaned. Sentinel closes the incident after 3 clean runs.")).toBeInTheDocument();
    fireEvent.click(within(s).getByRole("button", { name: "Undo" }));
    await within(s).findByText("Undone. The incident is waiting for a decision again.");
    expect(posts).toEqual([{ path: `/api/incidents/${ID}/undo`, body: { expected_status: "acted", expected_decisions: 2 } }]);
  });

  it("offers no Undo for a fix that can't be undone, but says that it ran", async () => {
    renderAt(detail({ status: "acted", decidable: false, options: [], executed_action: { type: "rerun_job", target: "load" } }));
    const s = await strip();
    expect(within(s).getByText("Reran load. Sentinel closes the incident after 3 clean runs.")).toBeInTheDocument();
    expect(within(s).queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("says what Not a problem mutes and for how long, and when Snooze comes back, before the click", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-15T10:00:00Z"));
    renderAt(detail());
    const s = await strip();
    fireEvent.click(within(s).getByRole("button", { name: "Not a problem" }));
    expect(within(s).getByText(/Sentinel mutes row_count on load in orders for 30 days\./)).toBeInTheDocument();
    expect(within(s).getByText(/more than 1\.5 times this size still raises an incident/)).toBeInTheDocument();
    fireEvent.click(within(s).getByRole("button", { name: "Snooze" }));
    const back = formatTime("2026-12-16T10:00:00Z").text;
    expect(within(s).getByText(`It comes back at ${back} if nobody decides by then.`)).toBeInTheDocument();
    expect(posts).toHaveLength(0);
    fireEvent.click(within(s).getByRole("button", { name: "Snooze for 24 hours" }));
    await waitFor(() => expect(posts).toEqual([{ path: `/api/incidents/${ID}/snooze`, body: { expected_status: "open", expected_decisions: 2 } }]));
  });

  it("posts reject with the reason, and a note only for fixing by hand", async () => {
    renderAt(detail());
    const s = await strip();
    fireEvent.click(within(s).getByRole("button", { name: "Fix by hand" }));
    fireEvent.change(within(s).getByLabelText("What you will do (optional)"), { target: { value: "patch the export" } });
    fireEvent.click(within(s).getByRole("button", { name: "Record fix by hand" }));
    await waitFor(() => expect(posts[0]).toEqual({ path: `/api/incidents/${ID}/reject`,
      body: { reason: "will_fix_manually", note: "patch the export", expected_status: "open", expected_decisions: 2 } }));
  });

  it.each([
    [[409, { error: "This incident changed since you opened it.", stale: true }], "This incident changed. Reload."],
    [[409, { error: "Type abcd1234 to confirm." }], "Type abcd1234 to confirm."],
    [[503, { error: "store busy, nothing changed, try again", busy: true }], "Store busy, nothing changed, try again."],
    [[422, { error: "Invalid fields: target" }], "Invalid fields: target"],
  ] as [Reply, string][])("shows a %j answer as plain text", async (reply, text) => {
    renderAt(detail(), { approve: () => reply });
    const s = await previewRerun();
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    const shown = await within(s).findByText(text);
    await waitFor(() => expect(shown).toHaveFocus());
  });

  it("never says nothing changed for a partial answer, and offers Reload", async () => {
    const said = "The store got busy partway. Your decision was saved, but the fix may not have finished. Reload the incident.";
    renderAt(detail(), { approve: () => [503, { error: said, busy: true, partial: true }] });
    const s = await previewRerun();
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    expect(await within(s).findByText(said)).toBeInTheDocument();
    expect(within(s).queryByText(/nothing changed/)).toBeNull();
    expect(within(s).getByRole("button", { name: "Reload" })).toBeInTheDocument();
    expect(within(s).getByRole("button", { name: "Rerun load" })).toBeDisabled();
  });

  it("a decision that never gets an answer ends as an unknown outcome with Reload, never 'nothing changed'", async () => {
    renderAt(detail(), { approve: () => new Promise<Reply>(() => {}) });
    const s = await previewRerun();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
      expect(await within(s).findByText("Applying the fix…")).toBeInTheDocument();
      await act(() => vi.advanceTimersByTimeAsync(20_000));
    } finally {
      vi.useRealTimers();
    }
    expect(await within(s).findByText("Sentinel took too long to answer. Reload the incident to see where it stands.")).toBeInTheDocument();
    expect(within(s).queryByText(/nothing changed/i)).toBeNull();
    expect(within(s).getByRole("button", { name: "Reload" })).toBeInTheDocument();
    expect(within(s).getByRole("button", { name: "Rerun load" })).toBeDisabled();
  });

  // null: the page asked from the start. "ana": the page knew a name the server has since forgotten.
  it.each([null, "ana"])("asks for a name once, in the page's own box, and does not resubmit by itself (%s)", async (name) => {
    renderAt(detail(), { approve: () => [409, { error: "Enter your name first.", need_name: true }] }, { name, mode: "link" });
    const s = await previewRerun();
    expect(screen.queryAllByLabelText("Your name")).toHaveLength(name ? 0 : 1);
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    expect(await within(s).findByText("Enter your name first.")).toBeInTheDocument();
    const box = screen.getByLabelText("Your name"); // throws when there are two
    expect(box).toHaveFocus();
    fireEvent.change(box, { target: { value: "ana" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    const saved = await within(s).findByText("Name saved. Press the button again to record your decision.");
    expect(saved).toHaveFocus(); // back at the decision
    expect(screen.queryByLabelText("Your name")).toBeNull();
    expect(approves()).toHaveLength(1);
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    await waitFor(() => expect(approves()).toHaveLength(2));
  });

  it("a retry after a busy store posts the status the decision was made on, never one re-read by a poll", async () => {
    const writing = { report: null, report_state: "writing", report_due_at: "2099-01-01T00:00:00+00:00" };
    let first = true;
    renderAt(detail(writing), { reject: () => (first ? ((first = false), [503, { error: "store busy, nothing changed, try again", busy: true }]) : [409, { error: "This incident changed since you opened it.", stale: true }]) });
    const s = await strip();
    fireEvent.click(within(s).getByRole("button", { name: "Not a problem" }));
    fireEvent.click(within(s).getByRole("button", { name: "Mark not a problem" }));
    expect(await within(s).findByText("Store busy, nothing changed, try again.")).toBeInTheDocument();
    current = detail({ ...writing, status: "acted", decidable: false, options: [], sentence: "Changed under you" });
    act(() => poll());
    expect(await within(s).findByText("This incident changed. Reload.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).not.toHaveTextContent("Changed under you"); // still held
    fireEvent.click(within(s).getByRole("button", { name: "Mark not a problem" }));
    await waitFor(() => expect(posts).toHaveLength(2));
    expect(posts.map((p) => p.body.expected_status)).toEqual(["open", "open"]);
  });

  it("drops a refresh that was already on its way when a decision opened", async () => {
    const writing = { report: null, report_state: "writing", report_due_at: "2099-01-01T00:00:00+00:00" };
    renderAt(detail(writing));
    const s = await previewQuarantine();
    fireEvent.click(within(s).getByRole("button", { name: "Cancel" })); // idle: polling may refresh
    let land!: () => void;
    const changedDetail = detail({ ...writing, status: "acted", sentence: "Changed under you" });
    current = () => new Promise((r) => { land = () => { current = changedDetail; r(changedDetail); }; }); // a slow reply
    act(() => poll()); // the report is writing, so the page refetches: that request is now out
    await waitFor(() => expect(land).toBeTypeOf("function"));
    fireEvent.click(within(s).getByRole("button", { name: "Preview fix" })); // the decision opens: hold
    await act(async () => land());
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Row count on load is outside its normal range");
    expect(within(s).getByLabelText("Type abcd1234 to confirm")).toBeInTheDocument();
    expect(await within(s).findByText("This incident changed. Reload.")).toBeInTheDocument();
  });

  it("after a final failure, switching the fix away and back can't re-enable the button", async () => {
    renderAt(detail(), { approve: () => [503, { error: "The store got busy partway. Your decision was saved, but the fix may not have finished. Reload the incident.", busy: true, partial: true }] });
    const s = await previewRerun();
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    await within(s).findByText(/Your decision was saved/);
    expect(within(s).getByLabelText("Fix")).toBeDisabled();
    for (const name of ["Not a problem", "Wrong diagnosis", "Fix by hand", "Snooze", "Cancel"]) {
      expect(within(s).getByRole("button", { name })).toBeDisabled();
    }
    fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "quarantine_batch|cleaned" } });
    fireEvent.change(within(s).getByLabelText("Fix"), { target: { value: "rerun_job|load" } });
    const button = within(s).getByRole("button", { name: "Rerun load" });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    await act(async () => {});
    expect(approves()).toHaveLength(1);
    expect(within(s).getByRole("button", { name: "Reload" })).toBeEnabled();
  });

  it("a late answer for an incident left behind does not touch the one now shown", async () => {
    const ID2 = "ffff0000-5678-90ab-cdef-000000000000";
    let answer!: (r: Reply) => void;
    renderAt((id: string) => (id === ID ? detail({ related: [{ incident_id: ID2, summary: "the other one", outcome: null }] })
      : detail({ incident_id: ID2, short_id: ID2.slice(0, 8), sentence: "The other incident" })),
    { approve: () => new Promise<Reply>((r) => { answer = r; }) });
    const s = await previewRerun();
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    await waitFor(() => expect(approves()).toHaveLength(1));
    fireEvent.click(screen.getByRole("link", { name: ID2.slice(0, 8) }));
    expect(await screen.findByRole("heading", { level: 1, name: "The other incident" })).toBeInTheDocument();
    await act(async () => answer([200, { ...summary("acted"), result: { success: true } }]));
    await act(async () => {});
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("The other incident");
    expect(screen.getByRole("region", { name: "Decision" })).toBeInTheDocument();
    expect(screen.queryByText(/Reran load/)).toBeNull();
  });

  it("does not promise a mute for a test run", async () => {
    renderAt(detail({ probe: true }));
    const s = await strip();
    fireEvent.click(within(s).getByRole("button", { name: "Not a problem" }));
    expect(within(s).getByText("This is a test run, so nothing is muted. The incident closes.")).toBeInTheDocument();
    expect(within(s).queryByText(/Sentinel mutes/)).toBeNull();
    fireEvent.click(within(s).getByRole("button", { name: "Mark not a problem" }));
    expect(await within(s).findByText("Marked not a problem.")).toBeInTheDocument();
  });

  it("after snoozing, says the time the server set", async () => {
    const until = "2026-12-16T09:30:00+00:00";
    renderAt(detail(), { snooze: () => { current = detail({ status: "snoozed", snoozed_until: until }); return [200, summary("snoozed")]; } });
    const s = await strip();
    fireEvent.click(within(s).getByRole("button", { name: "Snooze" }));
    fireEvent.click(within(s).getByRole("button", { name: "Snooze for 24 hours" }));
    expect(await within(s).findByText(`Snoozed until ${formatTime(until).text}.`)).toBeInTheDocument();
  });

  it("asks for the list again right after a decision, not at the next poll", async () => {
    renderAt(detail(), { snooze: () => { current = detail({ status: "snoozed" }); return [200, summary("snoozed")]; } });
    const s = await strip();
    const lists = () => vi.mocked(fetch).mock.calls.filter(([url]) => String(url).startsWith("/api/incidents?")).length;
    await waitFor(() => expect(lists()).toBeGreaterThan(0));
    const before = lists();
    fireEvent.click(within(s).getByRole("button", { name: "Snooze" }));
    fireEvent.click(within(s).getByRole("button", { name: "Snooze for 24 hours" }));
    await within(s).findByText("Snoozed.");
    await waitFor(() => expect(lists()).toBe(before + 1));
    const asked = vi.mocked(fetch).mock.calls.map(([url]) => String(url));
    const posted = asked.findIndex((url) => url.endsWith("/snooze"));
    expect(asked[posted + 1]).toBe(`/api/incidents/${ID}`); // the page itself first: store requests take turns
    expect(within(s).queryByText("This incident changed. Reload.")).toBeNull(); // our own change is no surprise
  });

  it("reports a fix that did not finish without claiming it worked", async () => {
    renderAt(detail(), { approve: () => [200, { ...summary("awaiting_approval"), result: { success: false, error: "Traceback boom" } }] });
    const s = await previewRerun();
    fireEvent.click(within(s).getByRole("button", { name: "Rerun load" }));
    expect(await within(s).findByText("Your approval was saved, but the fix did not finish. Reload the incident to see where it stands.")).toBeInTheDocument();
    expect(within(s).queryByText(/Traceback/)).toBeNull();
  });
});
