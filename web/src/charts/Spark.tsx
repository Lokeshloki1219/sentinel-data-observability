import type { Band } from "../format";

/** A measure's last runs as one small line, drawn against its expected range so calm data looks calm. */
export function Spark({ values, band }: { values: (number | null)[]; band: Band | null }) {
  const seen = values.filter((v): v is number => v !== null);
  if (seen.length < 2) return null;
  const top = Math.max(...seen, band?.high ?? -Infinity), low = Math.min(...seen, band?.low ?? (Math.min(...seen) >= 0 ? 0 : Infinity));
  const y = (v: number) => (top === low ? 12 : 22 - ((v - low) / (top - low)) * 20);
  const at = values.flatMap((v, i) => (v === null ? [] : [`${((i / (values.length - 1)) * 126 + 1).toFixed(1)},${y(v).toFixed(1)}`]));
  return <svg className="spark" viewBox="0 0 128 24" width="128" height="24" aria-hidden="true" focusable="false"><polyline points={at.join(" ")} fill="none" /></svg>;
}
