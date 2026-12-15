import { describe, expect, it } from "vitest";
import { ago, formatTime } from "../time";

describe("formatTime", () => {
  it("shows the viewer's zone by name and UTC in the title (TZ=Asia/Kolkata)", () => {
    const t = formatTime("2026-12-14T20:40:00Z");
    expect(t.text).toContain("02:10");
    expect(t.text).toMatch(/IST|GMT\+5:30/);
    expect(t.title).toContain("20:40 UTC");
    expect(t.title).toContain("2026-12-14");
  });

  it("reads an explicit offset", () => {
    expect(formatTime("2026-12-14T21:40:00+01:00").title).toBe("2026-12-14 20:40 UTC");
  });
});

describe("ago", () => {
  const now = new Date("2026-12-14T21:00:00Z");
  it.each([
    ["2026-12-14T20:59:30Z", "just now"],
    ["2026-12-14T21:00:30Z", "just now"],
    ["2026-12-14T20:59:00Z", "1 min ago"],
    ["2026-12-14T20:40:00Z", "20 min ago"],
    ["2026-12-14T20:00:00Z", "1 hour ago"],
    ["2026-12-14T18:00:00Z", "3 hours ago"],
    ["2026-12-13T21:00:00Z", "1 day ago"],
    ["2026-12-04T21:00:00Z", "10 days ago"],
  ])("%s is %s", (iso, want) => {
    expect(ago(iso, now)).toBe(want);
  });
});
