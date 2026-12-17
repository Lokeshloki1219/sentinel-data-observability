import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { safeNext, SignIn } from "../shell/SignIn";
import { fakeFetch } from "./fake";

function renderAt(url: string) {
  render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/sign-in" element={<SignIn />} />
        <Route path="/incidents/:id" element={<p>incident page</p>} />
        <Route path="/" element={<p>home page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

async function signIn() {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("Name"), "ana");
  await user.type(screen.getByLabelText("Password"), "correct horse battery");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("SignIn", () => {
  it("labels its fields for password managers", () => {
    renderAt("/sign-in");
    expect(screen.getByLabelText("Name")).toHaveAttribute("autocomplete", "username");
    expect(screen.getByLabelText("Password")).toHaveAttribute("autocomplete", "current-password");
    expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  });

  it("signs in and goes to next", async () => {
    const fetch = fakeFetch({ "POST /api/sign-in": [200, { name: "ana" }] });
    vi.stubGlobal("fetch", fetch);
    renderAt("/sign-in?next=%2Fincidents%2Fabc");
    await signIn();
    expect(await screen.findByText("incident page")).toBeInTheDocument();
    const init = fetch.mock.calls[0][1];
    expect(JSON.parse(String(init?.body))).toEqual({ name: "ana", password: "correct horse battery" });
  });

  it.each(["//evil.example/x", "/.//evil.com", "/a/..//evil.com", "/sign-in", "https://evil.example/x", "/\\evil.example", "javascript:alert(1)", "incidents/abc"])(
    "goes home instead of next=%s",
    async (next) => {
      vi.stubGlobal("fetch", fakeFetch({ "POST /api/sign-in": [200, { name: "ana" }] }));
      renderAt(`/sign-in?next=${encodeURIComponent(next)}`);
      await signIn();
      expect(await screen.findByText("home page")).toBeInTheDocument();
    },
  );

  it("is titled", () => {
    renderAt("/sign-in");
    expect(document.title).toBe("Sign in · Sentinel");
  });

  it("shows the server's sentence as-is in a live region", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "POST /api/sign-in": [401, { error: "Wrong name or password." }] }));
    renderAt("/sign-in");
    await signIn();
    const message = await screen.findByText("Wrong name or password.");
    expect(message.closest("[aria-live]")).not.toBeNull();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });

  it("disables the button while the request is pending", async () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
    renderAt("/sign-in");
    await signIn();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
  });
});

describe("safeNext", () => {
  it.each([
    [null, "/"],
    ["", "/"],
    ["/incidents/abc?dataset=a%2Fb", "/incidents/abc?dataset=a%2Fb"],
    ["/health#top", "/health#top"],
    ["//evil.example", "/"],
    ["/\\evil.example", "/"],
    ["https://evil.example/", "/"],
    ["/\t/evil.example", "/"],
    ["/.//evil.com", "/"],
    ["/..//evil.com", "/"],
    ["/a/..//evil.com", "/"],
    ["/./\\evil.com", "/"],
    ["/sign-in", "/"],
    ["/sign-in?next=%2Fhealth", "/"],
    ["/Sign-In/", "/"],
  ])("%s -> %s", (next, want) => {
    expect(safeNext(next)).toBe(want);
  });
});
