import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { usePoll } from "../poll";
import { fakeFetch } from "./fake";

let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });

function show(state: DocumentVisibilityState) {
  visibility = state;
  document.dispatchEvent(new Event("visibilitychange"));
}

const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

describe("usePoll", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    visibility = "visible";
  });

  it("checks /api/changes at once and then every 10 s", async () => {
    const fetch = fakeFetch({ "/api/changes": [200, { token: "t1", changed: true }] });
    vi.stubGlobal("fetch", fetch);
    const { result } = renderHook(() => usePoll(() => {}));
    await tick(0);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(result.current.updatedAt).toBeInstanceOf(Date);
    await tick(9_999);
    expect(fetch).toHaveBeenCalledTimes(1);
    await tick(1);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][0]).toBe("/api/changes?since=t1");
  });

  it("calls onChange only when the token moves", async () => {
    let token = "t1";
    vi.stubGlobal("fetch", fakeFetch({ "/api/changes": () => [200, { token, changed: true }] }));
    const onChange = vi.fn();
    renderHook(() => usePoll(onChange));
    await tick(0);
    expect(onChange).not.toHaveBeenCalled(); // the first answer only sets the baseline
    token = "t2";
    await tick(10_000);
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("does not poll while hidden and resumes when shown", async () => {
    const fetch = fakeFetch({ "/api/changes": [200, { token: "t1", changed: false }] });
    vi.stubGlobal("fetch", fetch);
    visibility = "hidden";
    renderHook(() => usePoll(() => {}));
    await tick(30_000);
    expect(fetch).not.toHaveBeenCalled();
    await act(async () => show("visible"));
    await tick(0);
    expect(fetch).toHaveBeenCalledTimes(1);
    await tick(10_000);
    expect(fetch).toHaveBeenCalledTimes(2);
    await act(async () => show("hidden"));
    await tick(30_000);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("reports a busy store without throwing, and clears it on the next answer", async () => {
    let reply: [number, unknown] = [503, { error: "store busy", busy: true }];
    vi.stubGlobal("fetch", fakeFetch({ "/api/changes": () => reply }));
    const { result } = renderHook(() => usePoll(() => {}));
    await tick(0);
    expect(result.current.busy).toBe(true);
    reply = [200, { token: "t1", changed: true }];
    await tick(10_000);
    expect(result.current.busy).toBe(false);
  });

  it("after a sign-out in another tab, the next poll goes to sign-in and back to this page", async () => {
    vi.stubGlobal("fetch", fakeFetch({ "/api/changes": [401, { error: "Sign in first." }] }));
    const assign = vi.fn();
    vi.stubGlobal("location", { pathname: "/health", search: "?dataset=orders", assign });
    renderHook(() => usePoll(() => {}));
    await tick(0);
    expect(assign).toHaveBeenCalledWith("/sign-in?next=%2Fhealth%3Fdataset%3Dorders");
  });

  it("stops when unmounted", async () => {
    const fetch = fakeFetch({ "/api/changes": [200, { token: "t1", changed: false }] });
    vi.stubGlobal("fetch", fetch);
    const { unmount } = renderHook(() => usePoll(() => {}));
    await tick(0);
    unmount();
    await tick(30_000);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
