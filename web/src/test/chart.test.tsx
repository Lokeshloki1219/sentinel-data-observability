import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { measure, MetricChart, ticks, type Series } from "../charts/MetricChart";

const at = (d: number) => `2026-12-${String(d).padStart(2, "0")}T06:00:00+00:00`;
const series = (o: Partial<Series> = {}): Series => ({
  points: [
    { run_id: "r1", at: at(1), value: 100, in_baseline: true },
    { run_id: "r2", at: at(2), value: 104, in_baseline: true },
    { run_id: "r3", at: at(3), value: 98, in_baseline: false },
    { run_id: "r4", at: at(4), value: 20, in_baseline: false },
  ],
  band: { low: 90, high: 110 },
  anomaly: { run_id: "r4", value: 20 },
  forming: null,
  ...o,
});

describe("MetricChart", () => {
  it("draws points in run order with the date in each tooltip", () => {
    const { container } = render(<MetricChart title="row_count" series={series()} />);
    const marks = [...container.querySelectorAll("[data-run]")];
    expect(marks.map((m) => m.getAttribute("data-run"))).toEqual(["r1", "r2", "r3", "r4"]);
    expect(marks[0].querySelector("title")!.textContent).toMatch(/2026/);
    expect(marks[0].querySelector("title")!.textContent).toMatch(/100/);
  });

  it("draws runs outside the baseline hollow", () => {
    const { container } = render(<MetricChart title="row_count" series={series()} />);
    const excluded = [...container.querySelectorAll("[data-excluded]")].map((m) => m.closest("[data-run]")!.getAttribute("data-run"));
    expect(excluded).toEqual(["r3"]); // the anomaly has its own mark
  });

  it("marks the anomaly with a shape and a text label", () => {
    const { container } = render(<MetricChart title="row_count" series={series()} />);
    expect(container.querySelector("[data-anomaly] rect")).not.toBeNull();
    expect(screen.getByText(/Anomaly: 20/)).toBeInTheDocument();
  });

  it("keeps the anomaly label inside the plot: first point reads rightward, last leftward", () => {
    const first = series({ anomaly: { run_id: "r1", value: 100 } });
    const { container, rerender } = render(<MetricChart title="row_count" series={first} />);
    expect(container.querySelector("[data-anomaly] text")!.getAttribute("text-anchor")).toBe("start");
    rerender(<MetricChart title="row_count" series={series()} />);
    expect(container.querySelector("[data-anomaly] text")!.getAttribute("text-anchor")).toBe("end");
  });

  it("never starts the axis below zero for a measure that cannot be negative", () => {
    const { container } = render(<MetricChart title="row_count" series={series({ points: series().points.map((p, i) => (i === 3 ? { ...p, value: 0 } : p)), anomaly: { run_id: "r4", value: 0 } })} />);
    const zero = [...container.querySelectorAll("g")].find((g) => g.querySelector(".chart-grid") && g.textContent === "0")!;
    expect(zero.querySelector("line")!.getAttribute("y1")).toBe(container.querySelector(".chart-axis")!.getAttribute("y1"));
  });

  it("dates runs along the axis, each day once, not only the first and last", () => {
    const points = Array.from({ length: 28 }, (_, i) => ({ run_id: `r${i}`, at: at(1 + Math.floor(i / 2)), value: 100, in_baseline: true }));
    const { container } = render(<MetricChart title="row_count" series={series({ points, anomaly: null })} />);
    const days = [...container.querySelectorAll("[data-day]")].map((n) => n.textContent!);
    expect(days.length).toBeGreaterThan(3);
    expect(new Set(days).size).toBe(days.length);
    expect(days.at(-1)).toMatch(/14/);
  });

  it("puts the chart in the tab order, and the table toggle before it", () => {
    const { container } = render(<MetricChart title="row_count" series={series()} />);
    expect(container.querySelector("svg")!.getAttribute("tabindex")).toBe("0");
    expect(screen.getByRole("button", { name: "Show as table" })).toBeVisible();
  });

  it("says when the baseline is still forming", () => {
    render(<MetricChart title="row_count" series={series({ forming: { have: 3, need: 7 } })} />);
    expect(screen.getByText("Baseline forming: 3 of 7 runs")).toBeInTheDocument();
  });

  it("shows the same data as a table", async () => {
    const { container } = render(<MetricChart title="row_count" series={series()} />);
    expect(screen.queryByRole("table")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show as table" }));
    const table = screen.getByRole("table", { name: "row_count" });
    expect(within(table).getAllByRole("row")).toHaveLength(5);
    const rows = within(table).getAllByRole("row");
    expect(rows[4]).toHaveTextContent("Anomaly"); // r4
    expect(rows[1]).not.toHaveTextContent("Anomaly");
    expect(rows[3]).toHaveTextContent("No"); // r3 is outside the baseline
    expect(screen.getByText("Expected range: 90 to 110")).toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
    expect(screen.getByRole("button", { name: "Show as chart" })).toBeInTheDocument();
  });
});

describe("measure", () => {
  it("names a metric in words, its column last", () => {
    expect(measure("row_count")).toBe("Row count");
    expect(measure("null_rate.customer_id")).toBe("Null rate, customer_id");
  });
});

describe("ticks", () => {
  it("gives round values inside the range", () => {
    expect(ticks(1750, 5400)).toEqual([2000, 3000, 4000, 5000]);
    expect(ticks(0, 1)).toEqual([0, 0.25, 0.5, 0.75, 1]);
  });
});
