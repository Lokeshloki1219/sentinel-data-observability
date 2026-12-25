import { useState } from "react";
import { api, ApiError } from "../api";
import { useTitle } from "../shell/Shell";
import { Mark } from "./marks";
import { useRead } from "./useRead";

type Settings = { provider: string; model: string; base_url: string; key_set: boolean };

const WORDS: Record<string, [kind: "ok" | "bad", text: string]> = {
  works: ["ok", "The provider answered. Reports can be written."],
  key_refused: ["bad", "The provider refused the key, or no key is set."],
  unreachable: ["bad", "Sentinel could not reach the provider."],
  model_not_found: ["bad", "The provider has no model by that name."],
  timeout: ["bad", "The provider took too long to answer."],
  error: ["bad", "The test failed. Check the provider and its settings."],
};

/** A key alone writes nothing: each run has to ask for its reports. */
const ASK = (
  <p>Then ask for reports where you run Sentinel: add <code>--llm</code> to <code>sentinel try</code> or <code>sentinel observe-dbt</code>, or pass <code>reporter=make_reporter()</code> to <code>observe_run</code> or Airflow's <code>observe</code>.</p>
);

export function AiSettings() {
  const { data, problem } = useRead<Settings>("/api/settings/ai", 0);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [failed, setFailed] = useState("");
  useTitle("AI settings");

  async function test() {
    setTesting(true); setResult(null); setFailed("");
    try {
      setResult((await api<{ result: string }>("/api/settings/ai/test", { method: "POST" })).result);
    } catch (e) {
      setFailed((e as ApiError).error);
    } finally {
      setTesting(false);
    }
  }
  const said = result === null ? null : WORDS[result] ?? WORDS.error;

  const button = <button type="button" className="button" disabled={testing || !data} onClick={test}>{testing ? "Testing…" : "Test connection"}</button>;
  return (
    <div className="page" data-state={problem ? "error" : data ? "ready" : "loading"}>
      <h1>AI settings</h1>
      <p className="hint">These settings belong to this machine. They are changed in its environment or config, not on this page.</p>
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!data && !problem && <p className="hint">Loading the settings…</p>}
      {data && (
        <div className="settings-cols">
        <dl className="settings">
          <div><dt>Provider</dt><dd>{data.provider}</dd></div>
          <div><dt>Model</dt><dd>{data.model || "Not set"}</dd></div>
          <div><dt>Address</dt><dd>{data.base_url || "The provider's own"}</dd></div>
          <div><dt>API key</dt><dd><Mark kind={data.key_set ? "ok" : "warn"}>{data.key_set ? "Set" : "Not set"}</Mark></dd></div>
        </dl>
        <section aria-labelledby="ai-h">
          {data.key_set ? (
            <>
              <h2 id="ai-h">How reports are written</h2>
              <p>For each incident, the provider gets the problem's numbers and each job's signals, and writes the likely cause, the evidence and what to check. It never approves anything.</p>
              <p>To change the provider or the key, edit the <code>.env</code> file in Sentinel's folder and restart <code>sentinel web</code>.</p>
              {ASK}
            </>
          ) : (
            <>
              <h2 id="ai-h">Turn on written reports</h2>
              <p>Put this line in the <code>.env</code> file in Sentinel's folder, then restart <code>sentinel web</code>.</p>
              <pre className="snippet"><code>SENTINEL_LLM_API_KEY=your-key</code></pre>
              {ASK}
              <p>Without a key, Sentinel still finds incidents, asks for your decision and keeps the audit log.</p>
            </>
          )}
          {button}
          <p role="status">{said && <Mark kind={said[0]}>{said[1]}</Mark>}</p>
          {failed && <p className="problem" role="alert">{failed}</p>}
        </section>
        </div>
      )}
    </div>
  );
}
