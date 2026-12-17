import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import App from "../App";
import { fakeFetch } from "./fake";

function renderApp(me: unknown, extra = {}) {
  const fetch = fakeFetch({
    "/api/me": [200, me],
    "/api/datasets": [200, []],
    "/api/changes": [200, { token: "t1", changed: true }],
    ...extra,
  });
  vi.stubGlobal("fetch", fetch);
  render(<MemoryRouter initialEntries={["/"]}><App /></MemoryRouter>);
  return fetch;
}

describe("NamePrompt", () => {
  it("asks for a name on a private link with no name, and says why", async () => {
    renderApp({ name: null, mode: "link" });
    expect(await screen.findByRole("heading", { name: "Enter your name" })).toBeInTheDocument();
    expect(screen.getByText(/decisions you make here are recorded under it/i)).toBeInTheDocument();
  });

  it("saves the name and then shows it", async () => {
    const fetch = renderApp({ name: null, mode: "link" }, { "POST /api/me/name": [200, { name: "ana" }] });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Your name"), "ana");
    await user.click(screen.getByRole("button", { name: "Save name" }));
    expect(await screen.findByText("ana")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Enter your name" })).toBeNull();
    const post = fetch.mock.calls.find(([, init]) => init?.method === "POST");
    expect(post?.[0]).toBe("/api/me/name");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ name: "ana" });
  });

  it("shows the server's sentence when the name is refused", async () => {
    renderApp({ name: null, mode: "link" }, {
      "POST /api/me/name": [422, { error: "Use 1-64 lowercase letters, digits, dot, dash or underscore." }],
    });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Your name"), "Ana Smith");
    await user.click(screen.getByRole("button", { name: "Save name" }));
    const message = await screen.findByText("Use 1-64 lowercase letters, digits, dot, dash or underscore.");
    expect(message.closest("[aria-live]")).not.toBeNull();
  });

  it("is not shown when the session has a name", async () => {
    renderApp({ name: "ana", mode: "accounts" });
    expect(await screen.findByText("ana")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Enter your name" })).toBeNull();
  });
});
