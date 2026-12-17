import { type FormEvent, useState } from "react";
import { api, ApiError } from "../api";

/** A private link starts without a name; decisions need one. */
export function NamePrompt({ onSaved }: { onSaved: (name: string) => void }) {
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setPending(true);
    setError("");
    try {
      onSaved((await api<{ name: string }>("/api/me/name", { method: "POST", body: { name } })).name);
    } catch (err) {
      setError(err instanceof ApiError ? err.error : "Saving failed. Try again.");
      setPending(false);
    }
  }

  return (
    <section className="panel name-prompt" aria-labelledby="name-prompt-title">
      <h2 id="name-prompt-title">Enter your name</h2>
      <p>Decisions you make here are recorded under it, so the team can see who approved or rejected each fix.</p>
      <form onSubmit={submit} className="form-row">
        <div className="field">
          <label htmlFor="your-name">Your name</label>
          <p id="your-name-hint" className="hint">Lowercase letters, digits, dot, dash or underscore.</p>
          <input id="your-name" className="input" name="name" autoComplete="username" autoCapitalize="none"
            spellCheck={false} required aria-describedby="your-name-hint" value={name}
            onChange={(e) => setName(e.target.value)} />
        </div>
        <button type="submit" className="button button-primary" disabled={pending}>Save name</button>
      </form>
      <p className="form-error" aria-live="polite">{error}</p>
    </section>
  );
}
