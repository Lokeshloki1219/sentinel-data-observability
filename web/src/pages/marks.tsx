import type { ReactNode } from "react";

// ok is the check mark; warn is the Medium diamond and bad the Critical octagon, the same silhouettes as the severity marks
const SHAPE = {
  ok: <path d="M2.5 8.5 6.5 12.5 13.5 3.5" fill="none" strokeWidth="2.25" strokeLinecap="round" />,
  warn: <polygon points="8,1 15,8 8,15 1,8" />,
  bad: <polygon points="5,1 11,1 15,5 15,11 11,15 5,15 1,11 1,5" />,
};

/** A table that keeps its own width: it scrolls sideways inside a labelled, focusable region instead of the page. */
export function TableScroll({ label, children }: { label: string; children: ReactNode }) {
  return <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>{children}</div>;
}

/** A state as a silhouette plus words, so it never rests on colour alone. */
export function Mark({ kind, children }: { kind: keyof typeof SHAPE; children: ReactNode }) {
  return (
    <span className={`mark mark-${kind}`}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">{SHAPE[kind]}</svg>
      {children}
    </span>
  );
}
