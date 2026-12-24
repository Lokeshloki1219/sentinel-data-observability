import { useEffect, useState } from "react";
import { Link, Outlet, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { usePoll } from "../poll";
import { clock } from "../time";
import { NamePrompt } from "./NamePrompt";

export type Me = { name: string | null; mode: "accounts" | "link" };
export type Dataset = { dataset: string; last_run_id: string; last_run_at: string; needs_attention: number };
/** What every page gets from useOutletContext(): who is signed in, and a count that rises when the store changes,
 *  and refresh() to raise it at once after a change made here. */
export type ShellContext = { me: Me | null; changes: number; refresh: () => void; askName: () => void };

export const THEME_KEY = "sentinel-theme"; // public/theme.js reads the same key before the first paint

/** "<title> · Sentinel" in the tab; null leaves it to another component. */
export function useTitle(title: string | null) {
  useEffect(() => {
    if (title !== null) document.title = `${title} · Sentinel`;
  }, [title]);
}

const PAGES = [
  ["/", "Incidents"],
  ["/health", "Data"],
  ["/flow", "Pipeline"],
  ["/audit", "Audit"],
  ["/settings/ai", "AI settings"],
] as const;

function isCurrent(to: string, pathname: string): boolean {
  return to === "/" ? pathname === "/" || pathname.startsWith("/incidents/") : pathname === to || pathname.startsWith(to + "/");
}

export function Shell() {
  const { pathname } = useLocation();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const dataset = params.get("dataset") ?? "";
  const keep = dataset ? `?${new URLSearchParams({ dataset })}` : "";

  const [me, setMe] = useState<Me | null>(null);
  const [problem, setProblem] = useState("");
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [changes, setChanges] = useState(0);
  const [menu, setMenu] = useState(false); // below 64rem the bar keeps the name and a Menu button; the rest opens under it
  const [account, setAccount] = useState(false); // the theme and sign-out live in the account menu
  const [dark, setDark] = useState(() => document.documentElement.dataset.theme === "dark");
  const refresh = () => setChanges((n) => n + 1);
  const askName = () => setMe({ name: null, mode: "link" }); // only a private link can lack a name
  const { updatedAt, busy } = usePoll(refresh);

  useEffect(() => { setMenu(false); setAccount(false); }, [pathname]);
  useEffect(() => {
    api<Me>("/api/me").then(setMe, (e: ApiError) => setProblem(e.error));
  }, []);
  useEffect(() => {
    // a busy store already shows in the bar; the picker keeps the list it had
    api<Dataset[]>("/api/datasets").then(setDatasets, () => {});
  }, [changes]);

  function chooseDataset(value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set("dataset", value);
    else next.delete("dataset");
    next.delete("run"); // a run and a step belong to the dataset they came from
    next.delete("step");
    setParams(next);
  }

  function toggleTheme() {
    const theme = dark ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // storage blocked: the choice lasts until the page reloads
    }
    setDark(!dark);
  }

  async function signOut() {
    try {
      await api("/api/sign-out", { method: "POST" });
      navigate("/sign-in");
    } catch (e) {
      setProblem((e as ApiError).error);
    }
  }

  const names = datasets.map((d) => d.dataset);
  if (dataset && !names.includes(dataset)) names.unshift(dataset); // a linked dataset before the list arrives

  return (
    <div className="app">
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="bar">
        <Link className="wordmark" to={{ pathname: "/", search: keep }}>Sentinel</Link>
        <div className="bar-status">
          <span role="status">{busy ? "Store busy, trying again shortly" : ""}</span>
          {!busy && updatedAt && (
            <time dateTime={updatedAt.toISOString()} title={updatedAt.toISOString().slice(0, 16).replace("T", " ") + " UTC"}>
              Updated {clock(updatedAt)}
            </time>
          )}
        </div>
        <button type="button" className="button bar-toggle" aria-expanded={menu} aria-controls="bar-menu" onClick={() => setMenu(!menu)}>
          Menu
        </button>
        <div id="bar-menu" className="bar-menu" data-open={menu ? "" : undefined}>
          <div className="bar-picker">
            <label htmlFor="dataset">Dataset</label>
            <select id="dataset" className="input" value={dataset} onChange={(e) => chooseDataset(e.target.value)}>
              <option value="">All datasets</option>
              {names.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </div>
          <nav aria-label="Main">
            <ul>
              {PAGES.map(([to, label]) => (
                <li key={to}>
                  <Link to={{ pathname: to, search: keep }} aria-current={isCurrent(to, pathname) ? "page" : undefined}>
                    {label}
                  </Link>
                </li>
              ))}
            </ul>
          </nav>
          <div className="bar-user bar-end" onKeyDown={(e) => { if (e.key === "Escape") setAccount(false); }}>
            <button type="button" className="bar-account" aria-expanded={account} aria-controls="account-menu" onClick={() => setAccount(!account)}>
              <span className="avatar" aria-hidden="true">{(me?.name ?? "?").charAt(0).toUpperCase()}</span>
              <span><span className="visually-hidden">Account: </span>{me?.name ?? "Account"}</span>
            </button>
            <div id="account-menu" className="account-menu" hidden={!account}>
              <button type="button" className="button" aria-pressed={dark} onClick={toggleTheme}>Dark theme</button>
              <button type="button" className="button" onClick={signOut}>Sign out</button>
            </div>
          </div>
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        {problem && <p className="problem" role="alert">{problem}</p>}
        {me?.name === null && me.mode === "link" && <NamePrompt onSaved={(name) => setMe({ ...me, name })} />}
        <Outlet context={{ me, changes, refresh, askName } satisfies ShellContext} />
      </main>
    </div>
  );
}
