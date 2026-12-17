import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";

const EVERY_MS = 10_000;

/** Asks /api/changes every 10 s while the tab is visible; calls onChange when the store moved. */
export function usePoll(onChange: () => void): { updatedAt: Date | null; busy: boolean } {
  const [state, setState] = useState<{ updatedAt: Date | null; busy: boolean }>({ updatedAt: null, busy: false });
  const latest = useRef(onChange);
  latest.current = onChange;

  useEffect(() => {
    let token: string | undefined;
    let timer: ReturnType<typeof setInterval> | undefined;
    let live = true;

    const check = async () => {
      try {
        const r = await api<{ token: string; changed: boolean }>(
          "/api/changes" + (token === undefined ? "" : `?since=${encodeURIComponent(token)}`),
        );
        if (!live) return;
        const moved = token !== undefined && r.changed;
        token = r.token;
        setState({ updatedAt: new Date(), busy: false });
        if (moved) latest.current();
      } catch (e) {
        // anything else (offline, a crash) leaves the last "updated" time showing how old the page is
        if (live && e instanceof ApiError && e.busy) setState((s) => ({ ...s, busy: true }));
      }
    };
    const sync = () => {
      clearInterval(timer);
      timer = undefined;
      if (document.visibilityState === "visible") {
        void check();
        timer = setInterval(check, EVERY_MS);
      }
    };

    sync();
    document.addEventListener("visibilitychange", sync);
    return () => {
      live = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", sync);
    };
  }, []);

  return state;
}
