import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import App from "../App";
import { fakeFetch } from "./fake";

const DATASETS = [
  { dataset: "orders", last_run_id: "r1", last_run_at: "2026-12-14T20:40:00+00:00", needs_attention: 2 },
  { dataset: "sales/eu daily", last_run_id: "r2", last_run_at: "2026-12-14T19:00:00+00:00", needs_attention: 0 },
];

function Where() {
  const { pathname, search } = useLocation();
  return <output data-testid="where">{pathname + search}</output>;
}

function renderAt(url: string, changes: [number, unknown] = [200, { token: "t1", changed: true }]) {
  vi.stubGlobal("fetch", fakeFetch({
    "/api/me": [200, { name: "ana", mode: "accounts" }],
    "/api/datasets": [200, DATASETS],
    "/api/changes": changes,
    "POST /api/sign-out": [200, { ok: true }],
  }));
  render(<MemoryRouter initialEntries={[url]}><App /><Where /></MemoryRouter>);
}

describe("Shell", () => {
  it("has a skip link, banner, navigation and main", async () => {
    renderAt("/");
    await screen.findByText("ana");
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main");
    expect(screen.getByRole("banner")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
    expect(screen.getByRole("main")).toHaveAttribute("id", "main");
  });

  it("keeps ?dataset= on every nav link and marks the current page", async () => {
    renderAt("/health?dataset=sales%2Feu%20daily");
    const nav = screen.getByRole("navigation", { name: "Main" });
    const href = (name: string) => within(nav).getByRole("link", { name }).getAttribute("href");
    expect(href("Incidents")).toBe("/?dataset=sales%2Feu+daily");
    expect(href("Audit")).toBe("/audit?dataset=sales%2Feu+daily");
    expect(href("AI settings")).toBe("/settings/ai?dataset=sales%2Feu+daily");
    expect(within(nav).getByRole("link", { name: "Health" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Incidents" })).not.toHaveAttribute("aria-current");
  });

  it("marks Incidents current on an incident page", () => {
    renderAt("/incidents/abc");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Incidents" })).toHaveAttribute("aria-current", "page");
  });

  it("fills the dataset picker from /api/datasets and keeps the page when it changes", async () => {
    renderAt("/audit");
    const picker = screen.getByLabelText("Dataset");
    await screen.findByRole("option", { name: "orders" });
    await userEvent.setup().selectOptions(picker, "sales/eu daily");
    expect(screen.getByTestId("where")).toHaveTextContent("/audit?dataset=sales%2Feu+daily");
    await userEvent.setup().selectOptions(picker, "");
    expect(screen.getByTestId("where")).toHaveTextContent(/^\/audit$/);
  });

  it("has a Menu button that opens and closes the bar's contents, and closes it on navigation", async () => {
    renderAt("/");
    const user = userEvent.setup();
    const menu = screen.getByRole("button", { name: "Menu" });
    expect(menu).toHaveAttribute("aria-expanded", "false");
    expect(menu).toHaveAttribute("aria-controls", "bar-menu");
    await user.click(menu);
    expect(menu).toHaveAttribute("aria-expanded", "true");
    expect(document.getElementById("bar-menu")).toHaveAttribute("data-open");
    await user.click(within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: "Audit" }));
    expect(menu).toHaveAttribute("aria-expanded", "false");
  });

  it("toggles the theme with a pressed button and remembers it", async () => {
    document.documentElement.dataset.theme = "light";
    renderAt("/");
    await userEvent.setup().click(screen.getByRole("button", { name: /^Account/ }));
    const toggle = screen.getByRole("button", { name: "Dark theme" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.setup().click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem("sentinel-theme")).toBe("dark");
  });

  it("shows when it last checked for changes", async () => {
    renderAt("/");
    expect(await screen.findByText(/^Updated \S+$/)).toBeInTheDocument(); // digits depend on the machine's locale
  });

  it("says the store is busy instead of showing an error page", async () => {
    renderAt("/", [503, { error: "store busy", busy: true }]);
    expect(await screen.findByText("Store busy, trying again shortly")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
  });

  it("signs out and goes to sign-in", async () => {
    renderAt("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /^Account/ }));
    await user.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByTestId("where")).toHaveTextContent(/^\/sign-in$/);
  });

  it("frames the inbox split: list and incident regions, and a way back on small screens", async () => {
    renderAt("/incidents/abc?dataset=orders");
    expect(screen.getByRole("region", { name: "Incidents" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Incident" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to incidents" })).toHaveAttribute("href", "/?dataset=orders");
  });

  it("renders a titled placeholder for each later page", () => {
    renderAt("/flow?run=r1");
    expect(screen.getByRole("heading", { level: 1, name: "Flow" })).toBeInTheDocument();
    expect(document.title).toBe("Flow · Sentinel");
  });

  it("titles the inbox and gives it one h1 at any width", () => {
    renderAt("/");
    expect(document.title).toBe("Incidents · Sentinel");
    expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual(["Incidents"]);
  });

  it("makes the incident the h1 when one is chosen, so the narrow layout still has one", () => {
    renderAt("/incidents/abc");
    expect(document.title).toBe("Incident abc · Sentinel");
    expect(screen.getAllByRole("heading", { level: 1 }).map((h) => h.textContent)).toEqual(["Incident abc"]);
    const list = screen.getByRole("region", { name: "Incidents" });
    expect(within(list).getByRole("heading", { level: 2, name: "Incidents" })).toBeInTheDocument();
  });
});
