/** Times: the viewer's own zone, named, with UTC in the title; ages for lists. */

// locale: the viewer's by default; tests pass one so they read the same on any machine
export function formatTime(iso: string, locale?: string): { text: string; title: string } {
  const d = new Date(iso);
  const text = d.toLocaleString(locale, {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short",
  });
  return { text, title: d.toISOString().slice(0, 16).replace("T", " ") + " UTC" };
}

/** "Dec 14, 09:22" in tables and pickers; the full time and UTC stay in the title. */
export function when(iso: string, locale?: string): string {
  return new Date(iso).toLocaleString(locale, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

/** "Updated 14:02": the viewer's clock, no zone (the title carries UTC). */
export function clock(d: Date, locale?: string): string {
  return d.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

export function ago(iso: string, now: Date = new Date()): string {
  const minutes = Math.floor((now.getTime() - new Date(iso).getTime()) / 60_000);
  if (minutes < 1) return "just now"; // also a clock a little ahead of the server's
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  const days = Math.floor(hours / 24);
  return days === 1 ? "1 day ago" : `${days} days ago`;
}
