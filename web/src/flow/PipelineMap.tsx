import type { ReactNode } from "react";
import { Cell, Mark, StepState } from "../pages/marks";
import { duration, num } from "../format";
import { FOLD_OVER, H, layout, type reach, type Step, W } from "./graph";

type Props = { steps: Step[]; linked: boolean; found: ReturnType<typeof reach>; chosen: string | null; all: boolean; onAll: () => void; onPick: (id: string, focus: boolean) => void };

/** "6,204 rows, 1 min 48 s"; a job that writes no table says so. */
export function work(s: Step): string {
  const what = s.rows === null ? (s.kind === "job" ? "Job" : "Rows not recorded") : `${num(s.rows)} ${s.rows === 1 ? "row" : "rows"}`;
  return s.duration_seconds === null ? what : `${what}, ${duration(s.duration_seconds)}`;
}

export function stateOf(s: Step, affected: Set<string>): ReactNode {
  return affected.has(s.id) ? <span className="hint">Fed by a broken step</span> : <StepState severity={s.severity} handled={s.handled} job={s.status} />;
}

export function PipelineMap({ steps, linked, found, chosen, all, onAll, onPick }: Props) {
  const { boxes, edges, width, height } = layout(steps, linked, steps.length > FOLD_OVER && !all, chosen);
  const { broken, affected, starts, later } = found;
  return (
    <div className="map-view">
      <div className="map-box" role="group" aria-label="Pipeline map" tabIndex={0}>
        <div className="map" style={{ width, height }}>
          <svg width={width} height={height} aria-hidden="true" focusable="false">
            {edges.map((e) => <path key={`${e.from}>${e.to}`} d={e.path} className={e.hot ? "edge edge-hot" : "edge"} />)}
          </svg>
          {boxes.map((b) => {
            const place = { left: b.x, top: b.y, width: W, height: H };
            const s = b.step;
            if (!s) {
              return (
                <button key={b.id} type="button" className="node node-fold" style={place} onClick={onAll}>
                  <Mark kind="ok">{`${b.folded.length} healthy steps`}</Mark>
                  <span className="hint">Show all</span>
                </button>
              );
            }
            const look = broken.has(s.id) ? " node-broken" : affected.has(s.id) ? " node-affected" : "";
            const started = later.size > 0 && starts.includes(s.id);
            return (
              <button key={b.id} type="button" className={`node node-${s.kind}${look}`} style={place} title={s.id}
                aria-pressed={s.id === chosen} onClick={() => onPick(s.id, false)}>
                <b>{s.id}</b>
                <span className="node-state">{stateOf(s, affected)}</span>
                <span className="hint">{started ? `Started here${s.rows === null ? "" : `, ${num(s.rows)} rows`}` : work(s)}</span>
              </button>
            );
          })}
        </div>
      </div>
      <p className="legend">
        <span><i />Table</span><span><i className="key-job" />Job without a table</span>
        {affected.size > 0 && <span><i className="key-affected" />Fed by a broken step</span>}
        {edges.some((e) => e.hot) && <span><i className="key-path" />Path of the problem</span>}
      </p>
    </div>
  );
}

/** The same steps as a table: the only form on a phone, and a choice on a wide screen. */
export function StepList({ steps, linked, found, chosen, all, onAll, onPick, col }: Props & { col: Map<string, number> }) {
  const { affected, broken, feeds } = found;
  const none = <span className="hint">{linked ? "Nothing" : "Not recorded"}</span>;
  const ordered = [...steps].sort((a, b) => col.get(a.id)! - col.get(b.id)!);
  const near = (s: Step) => broken.has(s.id) || affected.has(s.id) || s.id === chosen;
  const healthy = ordered.filter((s) => !near(s)).length;
  const fold = steps.length > FOLD_OVER && !all && healthy < steps.length;
  return (
    <div className="step-list">
      <table className="stacked" aria-label="Steps">
        <thead><tr><th scope="col">Step</th><th scope="col">State</th><th scope="col">Fed by</th><th scope="col">Feeds</th><th scope="col">Rows and time</th></tr></thead>
        <tbody>
          {ordered.filter((s) => !fold || near(s)).map((s) => (
            <tr key={s.id} className={s.id === chosen ? "chosen" : undefined}>
              <th scope="row"><button type="button" className="text-button" aria-pressed={s.id === chosen} onClick={() => onPick(s.id, true)}><code>{s.id}</code></button></th>
              <Cell label="State">{stateOf(s, affected)}</Cell>
              <Cell label="Fed by">{s.feeds_from.join(", ") || none}</Cell>
              <Cell label="Feeds">{feeds.get(s.id)!.join(", ") || none}</Cell>
              <Cell label="Rows and time">{work(s)}</Cell>
            </tr>
          ))}
        </tbody>
      </table>
      {fold && <p><button type="button" className="button" onClick={onAll}>{`Show ${healthy} healthy steps`}</button></p>}
    </div>
  );
}
