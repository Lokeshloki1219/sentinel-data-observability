import { useId, useState } from "react";
import { formatTime } from "../time";

export type Point = { run_id: string; at: string; value: number | null; in_baseline: boolean };
export type Series = {
  points: Point[];
  band: { low: number | null; high: number | null } | null;
  anomaly: { run_id: string; value: unknown } | null;
  forming: { have: number; need: number } | null;
};

const W = 640, H = 225, L = 56, R = 16, T = 16, B = 34; // the drawing's own units; the SVG scales to its box
const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 3 });
const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });

const range = (b: { low: number | null; high: number | null }) =>
  b.low === null ? `Expected range: up to ${num(b.high!)}` : b.high === null ? `Expected range: from ${num(b.low)}` : `Expected range: ${num(b.low)} to ${num(b.high)}`;

/** One measure over the stage's runs, with the detector's expected range. Reused by Health. */
export function MetricChart({ series, title }: { series: Series; title: string }) {
  const [table, setTable] = useState(false);
  const id = useId();
  const { points, band, anomaly, forming } = series;

  const values = [...points.map((p) => p.value), band?.low, band?.high].filter((v): v is number => typeof v === "number");
  const lo = Math.min(...values), hi = Math.max(...values);
  const pad = (hi - lo || Math.abs(hi) || 1) * 0.08;
  const y0 = lo - pad, y1 = hi + pad;
  const x = (i: number) => L + (points.length < 2 ? (W - L - R) / 2 : (i * (W - L - R)) / (points.length - 1));
  const y = (v: number) => T + ((y1 - v) / (y1 - y0)) * (H - T - B);

  const drawn = points.flatMap((p, i) => (p.value === null ? [] : [{ ...p, value: p.value, cx: x(i), cy: y(p.value) }]));
  const line = drawn.map((p) => `${p.cx},${p.cy}`).join(" ");
  const bandTop = y(band?.high ?? y1), bandBottom = y(band?.low ?? y0);
  const text = (p: Point) => `${formatTime(p.at).text}: ${p.value === null ? "no value" : num(p.value)}${p.in_baseline ? "" : " (not in the baseline)"}`;

  return (
    <figure className="chart">
      <figcaption className="chart-head">
        <strong>{title}</strong>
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
        <svg viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0} aria-labelledby={id} className="chart-svg">
          <title id={id}>{`${title} over ${points.length} runs${anomaly ? `; anomaly ${String(anomaly.value)}` : ""}`}</title>
          {band && <rect className="chart-band" x={L} width={W - L - R} y={Math.min(bandTop, bandBottom)} height={Math.abs(bandBottom - bandTop)} />}
          {band && <text className="chart-note" x={W - R - 4} y={Math.min(bandTop, bandBottom) + 12} textAnchor="end">Expected range</text>}
          <line className="chart-axis" x1={L} x2={L} y1={T} y2={H - B} />
          <line className="chart-axis" x1={L} x2={W - R} y1={H - B} y2={H - B} />
          <text className="chart-note" x={L - 6} y={T + 4} textAnchor="end">{num(hi)}</text>
          <text className="chart-note" x={L - 6} y={H - B} textAnchor="end">{num(lo)}</text>
          {points.length > 0 && <text className="chart-note" x={L} y={H - 10}>{day(points[0].at)}</text>}
          {points.length > 1 && <text className="chart-note" x={W - R} y={H - 10} textAnchor="end">{day(points[points.length - 1].at)}</text>}
          <polyline className="chart-line" points={line} fill="none" />
          {drawn.map((p) => (
            <g key={p.run_id} data-run={p.run_id}>
              <title>{text(p)}</title>
              <circle cx={p.cx} cy={p.cy} r="10" className="chart-hit" />
              {anomaly?.run_id === p.run_id ? (
                <g data-anomaly="">
                  <polygon className="chart-anomaly" points={`${p.cx},${p.cy - 8} ${p.cx + 8},${p.cy} ${p.cx},${p.cy + 8} ${p.cx - 8},${p.cy}`} />
                  <text className="chart-label" x={p.cx} y={p.cy < T + 28 ? p.cy + 24 : p.cy - 14} textAnchor={p.cx < W / 2 ? "start" : "end"}>{`Anomaly: ${String(anomaly.value)}`}</text>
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
