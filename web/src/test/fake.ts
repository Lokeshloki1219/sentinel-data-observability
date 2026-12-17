import { vi } from "vitest";

type Reply = [status: number, body: unknown];

/** A fetch stand-in: "GET /api/me" or "/api/me" (any method) -> [status, body]. Query strings are ignored. */
export function fakeFetch(routes: Record<string, Reply | (() => Reply | Promise<Reply>)>) {
  return vi.fn(async (input: string, init?: RequestInit) => {
    const path = input.split("?")[0];
    const found = routes[`${init?.method ?? "GET"} ${path}`] ?? routes[path];
    if (!found) throw new Error(`no fake reply for ${init?.method ?? "GET"} ${input}`);
    const [status, body] = typeof found === "function" ? await found() : found;
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  });
}
