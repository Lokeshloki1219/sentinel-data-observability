import { useEffect, useId, useRef, useState } from "react";
import { formatTime } from "../time";

export type Point = { run_id: string; at: string; value: number | null; in_baseline: boolean };
export type Series = {
  points: Point[];
  band: { low: number | null; high: number | null } | null;
  anomaly: { run_id: string; value: unknown } | null;
  forming: { have: number; need: number } | null;
};

const H = 180, L = 56, R = 16, T = 16, B = 34; // the drawing is as wide as its box, so text keeps its size
const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 3 });
const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });

/** Three to six round values across [a, b], for the y axis. */
export function ticks(a: number, b: number): number[] {
  const raw = (b - a || Math.abs(b) || 1) / 4;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((x) => x >= raw)!;
  const out: number[] = [];
  for (let v = Math.ceil(a / step) * step; v <= b + step * 1e-9; v += step) out.push(Number(v.toPrecision(12)));
  return out;
}

/** "row_count" as "Row count", "null_rate.amount" as "Null rate, amount". */
export function measure(metric: string): string {
  const [name, ...column] = metric.split(".");
  const words = name.replace(/_/g, " ");
  return `${words.charAt(0).toUpperCase()}${words.slice(1)}${column.length ? `, ${column.join(".")}` : ""}`;
}

const range = (b: { low: number | null; high: number | null }) =>
  b.low === null ? `Expected range: up to ${num(b.high!)}` : b.high === null ? `Expected range: from ${num(b.low)}` : `Expected range: ${num(b.low)} to ${num(b.high)}`;

/** One measure over the stage's runs, with the detector's expected range. Reused by Health. */
export function MetricChart({ series, title }: { series: Series; title: string }) {
  const [table, setTable] = useState(false);
  const [width, setWidth] = useState(640);
  const box = useRef<HTMLElement>(null);
  const id = useId();
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => setWidth(Math.round(el.clientWidth) || 640));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  const W = Math.max(280, width);
  const { points, band, anomaly, forming } = series;

  const values = [...points.map((p) => p.value), band?.low, band?.high].filter((v): v is number => typeof v === "number");
  const lo = Math.min(...values), hi = Math.max(...values);
  const pad = (hi - lo || Math.abs(hi) || 1) * 0.08;
  // a count or a rate has nothing below zero, and a fall by half or more is drawn against zero so its size reads true
  const y0 = lo < 0 ? lo - pad : lo < hi / 2 ? 0 : Math.max(0, lo - pad), y1 = hi + pad;
  const x = (i: number) => L + (points.length < 2 ? (W - L - R) / 2 : (i * (W - L - R)) / (points.length - 1));
  const y = (v: number) => T + ((y1 - v) / (y1 - y0)) * (H - T - B);

  const drawn = points.flatMap((p, i) => (p.value === null ? [] : [{ ...p, value: p.value, cx: x(i), cy: y(p.value) }]));
  const line = drawn.map((p) => `${p.cx},${p.cy}`).join(" ");
  const bandTop = y(band?.high ?? y1), bandBottom = y(band?.low ?? y0);
  // one date per day, as many as fit; the last run always keeps its own
  const dated = points.flatMap((p, i) => (i && day(p.at) === day(points[i - 1].at) ? [] : [i]));
  const every = Math.max(1, Math.ceil(dated.length / Math.max(1, Math.floor((W - L - R) / 84))));
  const picked = dated.filter((_, k) => k % every === 0);
  const end = dated.at(-1)!;
  if (picked.at(-1) !== end) {
    if (picked.length > 1 && x(end) - x(picked.at(-1)!) < 84) picked.pop();
    picked.push(end);
  }
  const text = (p: Point) => `${formatTime(p.at).text}: ${p.value === null ? "no value" : num(p.value)}${p.in_baseline ? "" : " (not in the baseline)"}`;

  /** The label sits beside the mark, on the side the line is not coming from; at the right edge, above or below it. */
  function AnomalyLabel({ text, p, prev }: { text: string; p: { cx: number; cy: number }; prev?: { cy: number } }) {
    if (p.cx + 12 + text.length * 7.5 <= W - R) return <text className="chart-label" x={p.cx + 12} y={p.cy + 4} textAnchor="start">{text}</text>;
    const below = p.cy < T + 28 || (prev !== undefined && prev.cy < p.cy);
    const y = below && p.cy + 24 < H - B - 4 ? p.cy + 24 : p.cy - 14; // never down on the axis labels
    return <text className="chart-label" x={p.cx} y={y} textAnchor="end">{text}</text>;
  }

  return (
    <figure className="chart" ref={box}>
      <figcaption className="chart-head">
        <strong>{title}</strong>
        {band && <span className="chart-key"><span className="chart-swatch" aria-hidden="true" />Expected range</span>}
        <button type="button" className="button" aria-pressed={table} onClick={() => setTable(!table)}>
          {table ? "Show as chart" : "Show as table"}
        </button>
      </figcaption>
      {forming && <p className="hint">{`Baseline forming: ${forming.have} of ${forming.need} runs`}</p>}
      {table ? (
        <>
        {band && <p className="hint">{range(band)}</p>}
        <table className="chart-table" aria-label={title}>
          <thead><tr><th scope="col">Run</th><th scope="col">Time</th><th scope="col">Value</th><th scope="col">In baseline</th><th scope="col">Marker</th></tr></thead>
          <tbody>
            {points.map((p) => (
              <tr key={p.run_id}>
                <th scope="row">{p.run_id}</th>
                <td>{formatTime(p.at).text}</td>
                <td>{p.value === null ? "none" : num(p.value)}</td>
                <td>{p.in_baseline ? "Yes" : "No"}</td>
                <td>{anomaly?.run_id === p.run_id ? "Anomaly" : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </>
      ) : (
        <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0} aria-labelledby={id} className="chart-svg">
          <title id={id}>{`${title} over ${points.length} runs${anomaly ? `; anomaly ${String(anomaly.value)}` : ""}`}</title>
          {band && <rect className="chart-band" x={L} width={W - L - R} y={Math.min(bandTop, bandBottom)} height={Math.abs(bandBottom - bandTop)} />}
          {ticks(y0, y1).map((v) => (
            <g key={v}>
              <line className="chart-grid" x1={L} x2={W - R} y1={y(v)} y2={y(v)} />
              <text className="chart-note" x={L - 6} y={y(v) + 4} textAnchor="end">{num(v)}</text>
            </g>
          ))}
          <line className="chart-axis" x1={L} x2={W - R} y1={H - B} y2={H - B} />
          {picked.map((i) => (
            <text key={i} data-day="" className="chart-note" x={x(i)} y={H - 10}
              textAnchor={i === 0 ? "start" : x(i) > W - R - 28 ? "end" : "middle"}>{day(points[i].at)}</text>
          ))}
          <polyline className="chart-line" points={line} fill="none" />
          {drawn.map((p) => (
            <g key={p.run_id} data-run={p.run_id}>
              <title>{text(p)}</title>
              <circle cx={p.cx} cy={p.cy} r="10" className="chart-hit" />
              {anomaly?.run_id === p.run_id ? (
                <g data-anomaly="">
                  <rect className="chart-anomaly" x={p.cx - 7} y={p.cy - 7} width="14" height="14" />
                  <AnomalyLabel text={`Anomaly: ${typeof anomaly.value === "number" ? num(anomaly.value) : String(anomaly.value)}`} p={p} prev={drawn[drawn.indexOf(p) - 1]} />
                </g>
              ) : p.in_baseline ? (
                <circle className="chart-dot" cx={p.cx} cy={p.cy} r="4" />
              ) : (
                <circle className="chart-dot chart-hollow" data-excluded="" cx={p.cx} cy={p.cy} r="4" />
              )}
            </g>
          ))}
        </svg>
      )}
    </figure>
  );
}
