import { describe, expect, it } from "vitest";
import { amount, duration, expected, measure } from "../format";
import { columns, layout, reach, type Step } from "../flow/graph";

const step = (id: string, feeds_from: string[] = [], severity: string | null = null): Step =>
  ({ id, kind: "table", feeds_from, status: "success", severity, handled: false, incident_id: null, rows: 1, duration_seconds: 1 });
const ORDERS = [step("check"), step("raw", ["check"], "critical"), step("refunds", ["check"]), step("clean", ["raw"], "critical"),
  step("revenue", ["clean", "refunds"]), step("report", ["revenue"])];

describe("the pipeline map", () => {
  it("puts each step after everything that feeds it", () => {
    expect(Object.fromEntries(columns(ORDERS))).toEqual({ check: 0, raw: 1, refunds: 1, clean: 2, revenue: 3, report: 4 });
  });

  it("knows where a problem started and what is built from it", () => {
    const r = reach(ORDERS);
    expect(r.starts).toEqual(["raw"]);
    expect([...r.affected].sort()).toEqual(["report", "revenue"]);
    expect([...r.later].sort()).toEqual(["clean", "report", "revenue"]);
  });

  it("draws the path of the problem hot and the rest calm", () => {
    const { edges } = layout(ORDERS, true, false, null);
    const hot = edges.filter((e) => e.hot).map((e) => `${e.from}>${e.to}`);
    expect(hot.sort()).toEqual(["clean>revenue", "raw>clean", "revenue>report"]);
    expect(edges).toHaveLength(6);
  });

  it("survives a loop in the recorded links", () => {
    const loop = [step("a", ["b"], "high"), step("b", ["a"])];
    expect(columns(loop).size).toBe(2);
    expect(reach(loop).starts).toEqual(["a"]);
    expect(layout(loop, true, false, null).boxes).toHaveLength(2);
  });

  it("folds healthy steps of a big pipeline into one box per column, never a broken or chosen one", () => {
    const big = [step("bad", [], "high"), ...Array.from({ length: 34 }, (_, i) => step(`s${i}`)), step("end", ["bad", "s1"])];
    const { boxes } = layout(big, true, true, "s3");
    expect(boxes.map((b) => b.id)).toEqual(["bad", "s3", "fold:0", "end"]);
    expect(boxes.find((b) => !b.step)!.folded).toHaveLength(33);
  });

  it("without links keeps the order the steps ran in, with no lines", () => {
    const { boxes, edges } = layout([step("a"), step("b"), step("c")], false, false, null);
    expect(boxes.map((b) => b.x)).toEqual([0, 254, 508]);
    expect(edges).toEqual([]);
  });

  it("no two boxes sit on each other", () => {
    const { boxes } = layout(ORDERS, true, false, null);
    expect(new Set(boxes.map((b) => `${b.x},${b.y}`)).size).toBe(boxes.length);
  });
});

describe("numbers in words", () => {
  it("names measures", () => {
    expect(["row_count", "null_rate.customer_id", "duration_seconds", "operational.job_failed", "uniqueness.duplicate_rate"].map(measure))
      .toEqual(["Row count", "Null rate, customer_id", "Job duration", "Job failed", "Duplicate rows"]);
  });
  it("writes amounts in their own unit", () => {
    expect([108, 45, 3600, 0.4, 3720].map(duration)).toEqual(["1 min 48 s", "45 s", "1 h", "0.4 s", "1 h 2 min"]);
    expect(amount("null_rate.x", 0.384)).toBe("38.4%");
    expect(amount("null_rate.x", 0.0004)).toBe("0.04%");
    expect(amount("row_count", 6204)).toBe((6204).toLocaleString());
    expect(amount("freshness_minutes", null)).toBe("No value");
  });
  it("writes the expected range", () => {
    expect(expected("null_rate.x", { low: null, high: 0.02 })).toBe("up to 2%");
    expect(expected("null_rate.x", { low: -0.01, high: 0.02 })).toBe("up to 2%"); // a share is never below zero
    expect(expected("null_rate.x", { low: null, high: 0 })).toBe("0%");
    expect(expected("row_count", { low: 90.4, high: 110 })).toBe("90 to 110");
    expect(expected("retries", null)).toBe("No limit");
  });
});
