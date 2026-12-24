/** Where each step of a pipeline goes on the map, and which steps a problem reaches. No drawing here. */

export type Step = {
  id: string; kind: "table" | "job"; feeds_from: string[]; status: string | null;
  severity: string | null; handled: boolean; incident_id: string | null;
  rows: number | null; duration_seconds: number | null;
};
export type Box = { id: string; x: number; y: number; step: Step | null; folded: Step[] };
export type Edge = { from: string; to: string; path: string; hot: boolean };

export const W = 198, H = 84, GAP_X = 56, GAP_Y = 22;
export const FOLD_OVER = 30; // a pipeline with more steps than this folds its healthy ones

export function reach(steps: Step[]) {
  const by = new Map(steps.map((s) => [s.id, s]));
  const feeds = new Map<string, string[]>(steps.map((s) => [s.id, []]));
  for (const s of steps) for (const u of s.feeds_from) feeds.get(u)?.push(s.id);
  const broken = new Set(steps.filter((s) => s.severity).map((s) => s.id));
  const after = (from: Iterable<string>) => {
    const seen = new Set<string>(), queue = [...from];
    for (let id = queue.pop(); id !== undefined; id = queue.pop()) {
      for (const next of feeds.get(id) ?? []) if (!seen.has(next)) { seen.add(next); queue.push(next); }
    }
    return seen;
  };
  const reached = after(broken);
  const affected = new Set([...reached].filter((id) => !broken.has(id)));
  // it started at the broken steps that no other broken step feeds; in a loop, at the first of them
  const starts = [...broken].filter((id) => !reached.has(id));
  if (broken.size && !starts.length) starts.push([...broken][0]);
  return { by, feeds, broken, affected, starts, later: after(starts) };
}

/** Each step's column: after everything that feeds it. A loop in the recorded links is cut, not followed forever. */
export function columns(steps: Step[]): Map<string, number> {
  const by = new Map(steps.map((s) => [s.id, s])), at = new Map<string, number>(), open = new Set<string>();
  const place = (s: Step): number => {
    const known = at.get(s.id);
    if (known !== undefined) return known;
    if (open.has(s.id)) return -1;
    open.add(s.id);
    const col = Math.max(-1, ...s.feeds_from.flatMap((u) => (by.has(u) ? [place(by.get(u)!)] : []))) + 1;
    open.delete(s.id);
    at.set(s.id, col);
    return col;
  };
  steps.forEach(place);
  return at;
}

export function layout(steps: Step[], linked: boolean, fold: boolean, chosen: string | null) {
  const { broken, affected } = reach(steps);
  const col = linked ? columns(steps) : new Map(steps.map((s, i) => [s.id, i]));
  const wide = Math.max(0, ...col.values()) + 1;
  const near = (id: string) => broken.has(id) || affected.has(id);

  const boxes: Box[][] = Array.from({ length: wide }, (_, x) => {
    const here = steps.filter((s) => col.get(s.id) === x);
    const keep = fold ? here.filter((s) => near(s.id) || s.id === chosen) : here;
    const rest = here.filter((s) => !keep.includes(s));
    const single = (s: Step): Box => ({ id: s.id, x: 0, y: 0, step: s, folded: [] });
    return [...keep.map(single), ...(rest.length > 1 ? [{ id: `fold:${x}`, x: 0, y: 0, step: null, folded: rest }] : rest.map(single))];
  });

  // each column in the order of what feeds it, so fewer lines cross; the folded box goes last
  const row = new Map<string, number>();
  boxes.forEach((column) => {
    const middle = (b: Box) => {
      if (!b.step) return Infinity;
      const ups = b.step.feeds_from.flatMap((u) => (row.has(u) ? [row.get(u)!] : []));
      return ups.length ? ups.reduce((a, n) => a + n, 0) / ups.length : 1e6;
    };
    const order = new Map(column.map((b, i) => [b, [middle(b), i]]));
    column.sort((a, b) => { const [p, i] = order.get(a)!, [q, j] = order.get(b)!; return p === q ? i - j : p - q; });
    column.forEach((b, y) => (b.step ? [b.step] : b.folded).forEach((s) => row.set(s.id, y)));
  });

  const tall = Math.max(1, ...boxes.map((c) => c.length));
  const height = tall * (H + GAP_Y) - GAP_Y, width = Math.max(1, wide) * (W + GAP_X) - GAP_X;
  const big = steps.length > FOLD_OVER;
  const home = new Map<string, Box>();
  boxes.forEach((column, x) => {
    const top = big ? 0 : (height - (column.length * (H + GAP_Y) - GAP_Y)) / 2;
    column.forEach((b, y) => {
      b.x = x * (W + GAP_X); b.y = top + y * (H + GAP_Y);
      (b.step ? [b.step] : b.folded).forEach((s) => home.set(s.id, b));
    });
  });

  const edges = new Map<string, Edge>();
  if (linked) for (const s of steps) for (const u of s.feeds_from) {
    const a = home.get(u), b = home.get(s.id);
    if (!a || !b || a === b) continue;
    const key = `${a.id}>${b.id}`, hot = near(u) && near(s.id);
    if (edges.get(key)?.hot || (edges.has(key) && !hot)) continue;
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, m = (x1 + x2) / 2;
    edges.set(key, { from: a.id, to: b.id, hot, path: `M${x1} ${y1}C${m} ${y1} ${m} ${y2} ${x2} ${y2}` });
  }
  return { boxes: boxes.flat(), edges: [...edges.values()].sort((p, q) => Number(p.hot) - Number(q.hot)), width, height, col };
}
