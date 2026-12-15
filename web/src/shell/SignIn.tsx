import { type FormEvent, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { useTitle } from "./Shell";

/** Where to go after signing in: a path on this site, never another site (an open redirect), never sign-in. */
export function safeNext(next: string | null): string {
  if (!next || !next.startsWith("/")) return "/";
  try {
    // parse first: "/\t/host", "/.//host" and "/a/..//host" only show their "//" once normalised
    const url = new URL(next, location.origin);
    const out = url.pathname + url.search + url.hash;
    const signIn = url.pathname.replace(/\/+$/, "").toLowerCase() === "/sign-in";
    return url.origin === location.origin && !out.startsWith("//") && !signIn ? out : "/";
  } catch {
    return "/";
  }
}

export function SignIn() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  useTitle("Sign in");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setPending(true);
    setError("");
    try {
      await api("/api/sign-in", { method: "POST", body: { name, password } });
      navigate(safeNext(params.get("next")), { replace: true });
    } catch (err) {
      setError(err instanceof ApiError ? err.error : "Sign-in failed. Try again.");
    } finally {
      setPending(false);
    }
  }

  return (
    <main id="main" className="sign-in">
      <p className="wordmark">Sentinel</p>
      <div className="panel">
        <h1>Sign in</h1>
        <form onSubmit={submit} className="stack">
          <div className="field">
            <label htmlFor="sign-in-name">Name</label>
            <input id="sign-in-name" className="input" name="username" autoComplete="username"
              autoCapitalize="none" spellCheck={false} required value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="sign-in-password">Password</label>
            <input id="sign-in-password" className="input" name="password" type="password" autoComplete="current-password"
              required value={password} onChange={(e) => setPassword(e.target.value)} />
          </div>
          <div>
            <button type="submit" className="button button-primary" disabled={pending}>Sign in</button>
          </div>
        </form>
        <p className="form-error" aria-live="polite">{error}</p>
      </div>
      <p className="hint">Opened Sentinel from a private link before? Open that link again instead.</p>
    </main>
  );
}
