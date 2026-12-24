import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { lastSeen } from "../lastSeen";

const HEADER = { needs_attention: 3, critical: 1, confirming: 2, runs: 14, audit_intact: true, unchained: 0 };
const row = (id: string, o: Record<string, unknown> = {}) => ({
  id, short_id: id.slice(0, 8), dataset: "orders", severity: "high", stage: "load", status: "open",
  needs_attention: true, headline: `row_count · ${id}`, created_at: new Date(Date.now() - 3 * 3_600_000).toISOString(), detected_at: new Date(Date.now() - 3 * 3_600_000).toISOString(),
  last_decision: null, ...o,
});
const DATASETS = [
  { dataset: "orders", last_run_id: "r1", last_run_at: new Date(Date.now() - 4 * 60_000).toISOString(), needs_attention: 1 },
  { dataset: "sales/eu daily", last_run_id: "r2", last_run_at: "2026-12-10T19:00:00+00:00", needs_attention: 0 },
];

type Reply = [number, unknown];
let incidents: (params: URLSearchParams) => unknown;
let datasets: unknown = DATASETS;
let contract: Reply | ((dataset: string) => Reply) = [200, { missing: true }];
let calls: string[] = [];

function Where() {
  const { pathname, search } = useLocation();
  return <output data-testid="where">{pathname + search}</output>;
}

function renderAt(url: string) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    calls.push(input);
    const [path, query = ""] = input.split("?");
    const reply: Reply = path === "/api/me" ? [200, { name: "ana", mode: "accounts" }]
      : path === "/api/datasets" ? [200, datasets]
      : path === "/api/changes" ? [200, { token: "t", changed: true }]
      : path === "/api/contract" ? (typeof contract === "function" ? contract(new URLSearchParams(query).get("dataset")!) : contract)
      : path === "/api/incidents" ? [200, incidents(new URLSearchParams(query))]
      : [404, { error: "none" }];
    return new Response(JSON.stringify(reply[1]), { status: reply[0], headers: { "Content-Type": "application/json" } });
  }));
  render(<MemoryRouter initialEntries={[url]}><App /><Where /></MemoryRouter>);
}

const reply = (rows: unknown[], extra: Record<string, unknown> = {}) => ({
  rows, header: HEADER, elsewhere: 0, truncated: false, ...extra,
});
const poll = () => document.dispatchEvent(new Event("visibilitychange")); // an immediate /api/changes check
const list = () => screen.getByRole("region", { name: "Incidents" });

beforeEach(() => {
  datasets = DATASETS;
  contract = [200, { missing: true }];
  incidents = () => reply([row("aaaa1111"), row("bbbb2222", { severity: "critical" })]);
});

describe("Incidents list", () => {
  it("shows severity as a word and a shape, age, headline, stage and status", async () => {
    renderAt("/");
    const item = (await within(list()).findByRole("link", { name: /bbbb2222/ })).closest("li")!;
    expect(within(item).getByText("Critical")).toBeInTheDocument();
    expect(item.querySelector("svg[aria-hidden='true']")).not.toBeNull();
    expect(within(item).getByText("3 hours ago")).toBeInTheDocument();
    expect(within(item).getByText("load")).toBeInTheDocument();
    expect(within(item).getByText("Open")).toBeInTheDocument();
  });

  it("dates a row by when it was detected, not by its run period", async () => {
    incidents = () => ({ rows: [row("cccc3333", { created_at: "2024-01-01T00:00:00+00:00" })], header: HEADER, elsewhere: 0, truncated: false });
    renderAt("/");
    const item = (await within(list()).findByRole("link", { name: /cccc3333/ })).closest("li")!;
    expect(within(item).getByText("3 hours ago")).toBeInTheDocument();
  });

  it("shows the five figures, with the audit chain as a word", async () => {
    renderAt("/");
    const figures = await screen.findByRole("group", { name: "Figures" });
    for (const [label, value] of [["Needs attention", "3"], ["Critical", "1"], ["Confirming", "2"], ["Runs", "14"], ["Audit", "Intact"]]) {
      expect(within(figures).getByText(label).nextElementSibling).toHaveTextContent(value);
    }
  });

  it("says Broken when the audit chain is broken", async () => {
    incidents = () => reply([], { header: { ...HEADER, audit_intact: false } });
    renderAt("/");
    expect(await screen.findByText("Broken")).toBeInTheDocument();
  });

  it("with no open incidents names the last run and how long ago", async () => {
    incidents = () => reply([]);
    renderAt("/");
    expect(await screen.findByText(/^No open incidents\. Last run: orders, .+, 4 min ago\.$/)).toBeInTheDocument();
  });

  it("uses the chosen dataset's last run", async () => {
    incidents = () => reply([]);
    renderAt("/?dataset=sales%2Feu%20daily");
    expect(await screen.findByText(/Last run: sales\/eu daily, .+, \d+ days? ago\./)).toBeInTheDocument();
  });

  it("with no runs at all says so and how to record one", async () => {
    datasets = [];
    incidents = () => reply([], { header: { ...HEADER, runs: 0, needs_attention: 0, critical: 0, confirming: 0 } });
    renderAt("/");
    expect(await screen.findByText("No runs observed yet.")).toBeInTheDocument();
    expect(screen.getByText(/observe_run/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("switches between attention, confirming, snoozed and closed, keeping them in the URL", async () => {
    const user = userEvent.setup();
    incidents = (p) => reply(p.get("view") === "closed" ? [row("cccc3333", { status: "resolved", needs_attention: false })] : [row("aaaa1111")]);
    renderAt("/?dataset=orders");
    await screen.findByRole("link", { name: /aaaa1111/ });
    expect(screen.getByRole("button", { name: "Needs attention" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "Closed" }));
    expect(await screen.findByRole("link", { name: /cccc3333/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /aaaa1111/ })).toBeNull();
    expect(screen.getByTestId("where")).toHaveTextContent("/?dataset=orders&view=closed");
    expect(calls.some((c) => c.includes("view=closed") && c.includes("dataset=orders"))).toBe(true);
    await user.click(screen.getByRole("button", { name: "Confirming" }));
    await waitFor(() => expect(calls.some((c) => c.includes("view=confirming"))).toBe(true));
    await user.click(screen.getByRole("button", { name: "Snoozed" }));
    await waitFor(() => expect(calls.some((c) => c.includes("view=snoozed"))).toBe(true));
    await user.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(calls.some((c) => c.includes("view=all"))).toBe(true));
  });

  it("filters by severity, keeps it in the URL, and says when none match", async () => {
    const user = userEvent.setup();
    incidents = (p) => reply(p.get("severity") === "critical" ? [row("cccc3333", { severity: "critical" })] : p.get("severity") ? [] : [row("aaaa1111")]);
    renderAt("/?view=all");
    await screen.findByRole("link", { name: /aaaa1111/ });
    await user.selectOptions(screen.getByLabelText("Severity"), "Critical");
    expect(await screen.findByRole("link", { name: /cccc3333/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /aaaa1111/ })).toBeNull();
    expect(screen.getByTestId("where")).toHaveTextContent("/?view=all&severity=critical");
    await user.selectOptions(screen.getByLabelText("Severity"), "Low");
    expect(await screen.findByText("No incidents of low severity in this view.")).toBeInTheDocument();
  });

  it("searches and keeps the search in the URL", async () => {
    const user = userEvent.setup();
    incidents = (p) => reply(p.get("q") === "zz" ? [row("zzzz9999")] : [row("aaaa1111"), row("bbbb2222")]);
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    await user.type(screen.getByRole("searchbox", { name: "Search incidents" }), "zz");
    expect(await screen.findByRole("link", { name: /zzzz9999/ })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /aaaa1111/ })).toBeNull();
    expect(screen.getByTestId("where")).toHaveTextContent("/?q=zz");
  });

  it("says when nothing matches the search", async () => {
    incidents = () => reply([]);
    renderAt("/?q=nope");
    expect(await screen.findByText(/Nothing matches/)).toBeInTheDocument();
  });

  it("says the closed view shows only the newest 500", async () => {
    incidents = () => reply([row("cccc3333", { status: "resolved" })], { truncated: true });
    renderAt("/?view=closed");
    expect(await screen.findByText(/newest 500 closed incidents/)).toBeInTheDocument();
  });

  it("counts incidents needing attention in other datasets", async () => {
    incidents = () => reply([], { elsewhere: 2 });
    renderAt("/?dataset=orders");
    expect(await screen.findByText(/2 need attention in other datasets/)).toBeInTheDocument();
  });

  it("marks new and came-back rows since this browser last looked", async () => {
    lastSeen.mark(new Date(Date.now() - 2 * 3_600_000)); // 2 hours ago
    incidents = () => reply([
      row("aaaa1111", { detected_at: new Date(Date.now() - 3_600_000).toISOString() }), // after the mark
      row("bbbb2222", { resurfaced_at: new Date(Date.now() - 60_000).toISOString() }),
      row("cccc3333", { resurfaced_at: new Date(Date.now() - 5 * 3_600_000).toISOString() }),
    ]);
    renderAt("/");
    const at = async (id: RegExp) => (await screen.findByRole("link", { name: id })).closest("li")!;
    expect(within(await at(/aaaa1111/)).getByText("New")).toBeInTheDocument();
    expect(within(await at(/bbbb2222/)).getByText("Came back")).toBeInTheDocument();
    expect(within(await at(/cccc3333/)).queryByText(/New|Came back/)).toBeNull();
    expect(lastSeen.get()!.getTime()).toBeGreaterThan(Date.now() - 5000); // this visit is now the mark
  });

  it("marks nothing the first time a browser looks", async () => {
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    expect(screen.queryByText("New")).toBeNull();
  });

  it("selects with aria-current, a history entry, and keeps the query", async () => {
    const user = userEvent.setup();
    renderAt("/?dataset=orders&view=attention&q=a");
    const link = await screen.findByRole("link", { name: /aaaa1111/ });
    expect(link).not.toHaveAttribute("aria-current");
    await user.click(link);
    expect(screen.getByTestId("where")).toHaveTextContent("/incidents/aaaa1111?dataset=orders&view=attention&q=a");
    expect(screen.getByRole("link", { name: /aaaa1111/ })).toHaveAttribute("aria-current", "true");
    expect(screen.getByRole("link", { name: /bbbb2222/ })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("link", { name: "Back to incidents" })).toHaveAttribute("href", "/?dataset=orders&view=attention&q=a");
  });

  it("returns to the same scroll position when the list comes back", async () => {
    const user = userEvent.setup();
    const scrollTo = vi.fn();
    vi.stubGlobal("scrollTo", scrollTo);
    Object.defineProperty(window, "scrollY", { configurable: true, value: 480 });
    renderAt("/?view=attention");
    await user.click(await screen.findByRole("link", { name: /aaaa1111/ }));
    scrollTo.mockClear();
    await user.click(screen.getByRole("link", { name: "Back to incidents" }));
    await waitFor(() => expect(scrollTo).toHaveBeenCalledWith(0, 480));
    expect(screen.getByTestId("where")).toHaveTextContent("/?view=attention");
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
  });
});

describe("Incidents list polling", () => {
  it("holds new rows under a button and keeps focus and the rows above it still", async () => {
    const user = userEvent.setup();
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    const order = () => within(list()).getAllByRole("link", { name: /^(?!Back)/ }).map((a) => a.textContent!.match(/[a-z]{4}\d{4}/)![0]);
    const initial = order();
    const focused = screen.getByRole("link", { name: /aaaa1111/ });
    await user.click(focused); // keyboard focus and selection on the same incident
    focused.focus();

    incidents = () => reply([row("nnnn0001", { severity: "critical" }), row("nnnn0002", { severity: "critical" }), row("bbbb2222", { severity: "critical" }), row("aaaa1111")]);
    poll();
    const show = await screen.findByRole("button", { name: "2 new: show" });
    expect(order()).toEqual(initial);
    expect(document.activeElement).toBe(screen.getByRole("link", { name: /aaaa1111/ }));

    await user.click(show);
    expect(order().slice(0, 2)).toEqual(["nnnn0001", "nnnn0002"]);
    expect(screen.queryByRole("button", { name: /new: show/ })).toBeNull();
  });

  it("updates a shown row in place without moving it", async () => {
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    incidents = () => reply([row("aaaa1111", { status: "awaiting_approval" }), row("bbbb2222", { severity: "critical" })]);
    poll();
    expect(await screen.findByText("Awaiting approval")).toBeInTheDocument();
  });

  it("shows the selected incident's new status once a decision takes it out of the view", async () => {
    renderAt("/incidents/aaaa1111");
    await within(list()).findByRole("link", { name: /aaaa1111/ });
    incidents = (p) => reply([row("bbbb2222")],
      { kept: p.get("keep") === "aaaa1111" ? row("aaaa1111", { status: "acknowledged_manual" }) : null });
    poll();
    expect(await within(list()).findByText("Fixed by hand")).toBeInTheDocument();
  });

  it("announces only count changes in a polite live region", async () => {
    renderAt("/");
    const live = await screen.findByText("2 incidents shown");
    expect(live).toHaveAttribute("aria-live", "polite");
    incidents = () => reply([row("aaaa1111", { status: "awaiting_approval" }), row("bbbb2222", { severity: "critical" })]);
    poll();
    await screen.findByText("Awaiting approval");
    expect(live).toHaveTextContent("2 incidents shown");
    incidents = () => reply([row("nnnn0001"), row("aaaa1111"), row("bbbb2222", { severity: "critical" })]);
    poll();
    await waitFor(() => expect(live).toHaveTextContent("2 incidents shown, 1 new"));
  });
});

describe("Fix round 1", () => {
  it("moves focus to the first revealed row after show", async () => {
    const user = userEvent.setup();
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    incidents = () => reply([row("nnnn0001", { severity: "critical" }), row("aaaa1111"), row("bbbb2222")]);
    poll();
    await user.click(await screen.findByRole("button", { name: "1 new: show" }));
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("link", { name: /nnnn0001/ })));
  });

  it("clears the old rows and figures while a new filter loads, and shows its error instead", async () => {
    const user = userEvent.setup();
    incidents = (p) => {
      if (p.get("view") === "closed") throw new Error("boom");
      return reply([row("aaaa1111")]);
    };
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    // the fake server answers an unreadable reply with a 500 for the closed view
    vi.stubGlobal("fetch", vi.fn(async (input: string) => new Response(JSON.stringify(
      input.startsWith("/api/incidents") ? { error: "Could not read incidents." } : [],
    ), { status: input.startsWith("/api/incidents") ? 500 : 200, headers: { "Content-Type": "application/json" } })));
    await user.click(screen.getByRole("button", { name: "Closed" }));
    expect(await screen.findByText("Could not read incidents.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /aaaa1111/ })).toBeNull();
    expect(screen.queryByRole("group", { name: "Figures" })).toBeNull();
  });

  it("waits 250 ms after the last key before asking, and announces after that", async () => {
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    vi.useFakeTimers();
    const box = screen.getByRole("searchbox", { name: "Search incidents" });
    fireEvent.change(box, { target: { value: "zz" } });
    expect(box).toHaveValue("zz");
    act(() => { vi.advanceTimersByTime(249); });
    expect(calls.some((c) => c.includes("q=zz"))).toBe(false);
    act(() => { vi.advanceTimersByTime(1); });
    expect(calls.some((c) => c.includes("q=zz"))).toBe(true);
    expect(screen.getByTestId("where")).toHaveTextContent("/?q=zz");
  });
});

describe("Contract panel", () => {
  it("never shows another dataset's contract after a switch", async () => {
    contract = (d) => d === "orders" ? [200, { missing: false, dataset: "orders", owner: "orders-team" }] : [500, { error: "Could not read the contract." }];
    renderAt("/?dataset=orders");
    expect(await screen.findByText("orders-team")).toBeInTheDocument();
    await userEvent.setup().selectOptions(await screen.findByLabelText("Dataset"), "sales/eu daily");
    expect(await screen.findByText("Could not read the contract.")).toBeInTheDocument();
    expect(screen.queryByText("orders-team")).toBeNull();
  });

  it("shows the written contract and that the rest is not checked", async () => {
    contract = [200, { missing: false, dataset: "orders", owner: "data-team", consumers: ["bi", "ml"], criticality: "high", freshness_sla_minutes: 60, expected_volume: { min: 100, max: 900 }, unique_key: [], row_rules: [] }];
    renderAt("/?dataset=orders");
    const panel = (await screen.findByText("Contract for orders")).closest("details")!;
    await userEvent.setup().click(within(panel).getByText("Contract for orders"));
    expect(await within(panel).findByText("data-team")).toBeInTheDocument();
    expect(within(panel).getByText("bi, ml")).toBeInTheDocument();
    expect(within(panel).queryByText("Unique key")).toBeNull(); // empty: left out
    expect(within(panel).getByText("Anything not written here is not checked.")).toBeInTheDocument();
  });

  it("handles a missing contract", async () => {
    renderAt("/?dataset=orders");
    expect(await screen.findByText(/No readable contract/)).toBeInTheDocument();
    expect(screen.queryByText("Anything not written here is not checked.")).toBeNull();
  });

  it("is not offered when no dataset is chosen", async () => {
    renderAt("/");
    await screen.findByRole("link", { name: /aaaa1111/ });
    expect(screen.queryByText(/^Contract for/)).toBeNull();
  });
});
