/** When this browser last looked at the incident list. A row is "new" if it was created after. */

const KEY = "sentinel-last-seen";

export const lastSeen = {
  get(): Date | null {
    try {
      const raw = localStorage.getItem(KEY);
      const d = raw ? new Date(raw) : null;
      return d && !Number.isNaN(d.getTime()) ? d : null;
    } catch {
      return null; // storage blocked: nothing is marked
    }
  },
  mark(now: Date): void {
    try {
      localStorage.setItem(KEY, now.toISOString());
    } catch {
      // storage blocked: the next visit has no marks
    }
  },
};
