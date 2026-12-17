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

  return (
    <div className="page" data-state={problem ? "error" : data ? "ready" : "loading"}>
      <h1>AI settings</h1>
      <p>These settings belong to this machine. They are changed in its environment or config, not on this page.</p>
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!data && !problem && <p className="hint">Loading the settings…</p>}
      {data && (
        <dl className="figures settings">
          <div><dt>Provider</dt><dd>{data.provider}</dd></div>
          <div><dt>Model</dt><dd>{data.model || "Not set"}</dd></div>
          <div><dt>Address</dt><dd>{data.base_url || "The provider's own"}</dd></div>
          <div><dt>Key</dt><dd><Mark kind={data.key_set ? "ok" : "warn"}>{`Key set: ${data.key_set ? "yes" : "no"}`}</Mark></dd></div>
        </dl>
      )}
      <p><button type="button" className="button" disabled={testing || !data} onClick={test}>{testing ? "Testing…" : "Test connection"}</button></p>
      <p role="status">{said && <Mark kind={said[0]}>{said[1]}</Mark>}</p>
      {failed && <p className="problem" role="alert">{failed}</p>}
    </div>
  );
}
