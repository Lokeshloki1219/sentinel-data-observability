import { useCallback, useEffect, useRef, useState } from "react";
import { useOutletContext, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import type { Dataset, ShellContext } from "../shell/Shell";

/** GET *path* now, and again whenever the store changes or reload() is called. null waits.
 *  A newer answer is never overwritten by an older one; data belongs to the path it came from. */
export function useRead<T>(path: string | null, changes: number) {
  const [got, setGot] = useState<{ path: string; value: T } | null>(null);
  const [failed, setFailed] = useState<{ path: string; text: string } | null>(null);
  const [tick, setTick] = useState(0);
  const seq = useRef(0);
  useEffect(() => {
    if (path === null) return;
    const mine = ++seq.current;
    api<T>(path).then(
      (value) => { if (mine === seq.current) { setGot({ path, value }); setFailed(null); } },
      (e: ApiError) => { if (mine === seq.current) setFailed({ path, text: e.error }); },
    );
  }, [path, changes, tick]);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  return {
    data: got?.path === path ? got.value : null,
    problem: failed?.path === path ? failed.text : "",
    reload,
  };
}

/** The dataset a page is about: the one in the address, else the newest-run one. */
export function usePageDataset() {
  const [params] = useSearchParams();
  const { changes } = useOutletContext<ShellContext>();
  const chosen = params.get("dataset") ?? "";
  const [first, setFirst] = useState<{ name: string } | null>(null);
  useEffect(() => {
    if (chosen) return;
    api<Dataset[]>("/api/datasets").then((d) => setFirst({ name: d[0]?.dataset ?? "" }), () => setFirst({ name: "" }));
  }, [chosen, changes]);
  const dataset = chosen || first?.name || "";
  return { dataset, chosen: !!chosen, known: !!chosen || first !== null, changes, params };
}
