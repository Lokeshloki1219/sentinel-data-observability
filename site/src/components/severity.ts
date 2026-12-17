// Each severity's shape on a 16px grid (DESIGN.md, Severity): its silhouette carries the grade without colour.
export const SHAPES: Record<string, string> = {
  critical: "M5.2 1.5h5.6l3.7 3.7v5.6l-3.7 3.7H5.2L1.5 10.8V5.2z",
  high: "M8 1.8l6.5 12H1.5z",
  medium: "M8 1.5l6.5 6.5-6.5 6.5L1.5 8z",
  low: "M8 2a6 6 0 1 0 0 12A6 6 0 1 0 8 2z",
};
export const WORDS: Record<string, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };
