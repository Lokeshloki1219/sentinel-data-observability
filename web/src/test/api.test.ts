import { describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../api";
import { fakeFetch } from "./fake";

describe("api", () => {
  it("sends X-Sentinel: 1 and same-origin credentials", async () => {
    const fetch = fakeFetch({ "/api/me": [200, { name: "ana", mode: "accounts" }] });
    vi.stubGlobal("fetch", fetch);
    await expect(api("/api/me")).resolves.toEqual({ name: "ana", mode: "accounts" });
    const [path, init] = fetch.mock.calls[0];
    expect(path).toBe("/api/me");
    expect(init?.credentials).toBe("same-origin");
    expect(new Headers(init?.headers).get("X-Sentinel")).toBe("1");
  });

  it("posts the body as JSON", async () => {
    const fetch = fakeFetch({ "POST /api/me/name": [200, { name: "ana" }] });
    vi.stubGlobal("fetch", fetch);
    await api("/api/me/name", { method: "POST", body: { name: "ana" } });
    const init = fetch.mock.calls[0][1];
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ name: "ana" });
    expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");
    expect(new Headers(init?.headers).get("X-Sentinel")).toBe("1");
  });

  it("sends a 401 to sign-in with the current page as next", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "/api/incidents/abc": [401, { error: "Sign in first." }] }));
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/incidents/abc", search: "", assign });
    void api("/api/incidents/abc");
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/sign-in?next=%2Fincidents%2Fabc"));
  });

  it("keeps the query string in next", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "/api/health": [401, { error: "Sign in first." }] }));
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/health", search: "?dataset=orders", assign });
    void api("/api/health?dataset=orders");
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/sign-in?next=%2Fhealth%3Fdataset%3Dorders"));
  });

  it("does not redirect a failed sign-in: its sentence is the error", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "POST /api/sign-in": [401, { error: "Wrong name or password." }] }));
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/sign-in", search: "", assign });
    await expect(api("/api/sign-in", { method: "POST", body: {} })).rejects.toMatchObject({
      status: 401, error: "Wrong name or password.",
    });
    expect(assign).not.toHaveBeenCalled();
  });

  it("does not send the sign-in page to sign-in again", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "/api/me": [401, { error: "Sign in first." }] }));
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/sign-in", search: "?next=%2F", assign });
    await expect(api("/api/me")).rejects.toMatchObject({ status: 401, error: "Sign in first." });
    expect(assign).not.toHaveBeenCalled();
  });

  it("turns a 409 with stale into ApiError.stale", async () => {
    vi.stubGlobal("fetch", fakeFetch({
      "POST /api/decide": [409, { error: "This incident changed. Reload it.", stale: true }],
    }));
    const err = await api("/api/decide", { method: "POST", body: {} }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 409, error: "This incident changed. Reload it.", stale: true });
  });

  it("marks busy and need_name", async () => {
    vi.stubGlobal("fetch", fakeFetch({
      "/api/changes": [503, { error: "store busy", busy: true }],
      "POST /api/decide": [409, { error: "Enter your name first.", need_name: true }],
    }));
    await expect(api("/api/changes")).rejects.toMatchObject({ status: 503, busy: true });
    await expect(api("/api/decide", { method: "POST" })).rejects.toMatchObject({ needName: true });
  });

  it("gives a plain error when the reply is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>bad gateway</html>", { status: 502 })));
    await expect(api("/api/me")).rejects.toMatchObject({ status: 502, error: "Sentinel sent an unexpected reply (502)." });
  });

  it("gives a plain error when Sentinel cannot be reached", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    await expect(api("/api/me")).rejects.toMatchObject({
      status: 0, error: "Could not reach Sentinel. Check that it is running, then try again.",
    });
  });

  it("gives up on a request that never settles, with a plain sentence", async () => {
    vi.useFakeTimers();
    try {
      vi.stubGlobal("fetch", vi.fn((_: string, init?: RequestInit) => new Promise((_, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      })));
      const result = api("/api/me", { method: "POST", body: {} }).catch((e: ApiError) => e);
      await vi.advanceTimersByTimeAsync(20_000);
      expect(await result).toMatchObject({ status: 0, error: "Sentinel took too long to answer." });
    } finally {
      vi.useRealTimers();
    }
  });
});
