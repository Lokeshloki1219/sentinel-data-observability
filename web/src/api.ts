/** The one way screens talk to the server. */

export class ApiError extends Error {
  status: number;
  error: string;
  stale?: boolean;
  busy?: boolean;
  needName?: boolean;
  partial?: boolean;

  constructor(status: number, body: { error?: unknown; stale?: unknown; busy?: unknown; need_name?: unknown; partial?: unknown }) {
    const error = typeof body.error === "string" ? body.error : `Sentinel sent an unexpected reply (${status}).`;
    super(error);
    this.status = status;
    this.error = error;
    if (body.stale === true) this.stale = true;
    if (body.busy === true) this.busy = true;
    if (body.need_name === true) this.needName = true;
    if (body.partial === true) this.partial = true;
  }
}

export async function api<T>(path: string, init: { method?: "GET" | "POST"; body?: unknown } = {}): Promise<T> {
  const headers: Record<string, string> = { "X-Sentinel": "1" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(path, {
      method: init.method ?? "GET",
      credentials: "same-origin",
      headers,
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    });
  } catch {
    throw new ApiError(0, { error: "Could not reach Sentinel. Check that it is running, then try again." });
  }
  // a failed sign-in is a 401 too: that one is the form's error, and the sign-in page never redirects to itself
  if (res.status === 401 && path !== "/api/sign-in" && location.pathname !== "/sign-in") {
    location.assign(`/sign-in?next=${encodeURIComponent(location.pathname + location.search)}`);
    return new Promise<T>(() => {}); // the page is going away
  }
  const body = await res.json().catch(() => null);
  if (!res.ok || body === null) throw new ApiError(res.status, body ?? {});
  return body as T;
}
