import type { ReactNode } from "react";

const SHAPE = {
  ok: <circle cx="8" cy="8" r="6.25" />,
  warn: <polygon points="8,1.5 15,14 1,14" />,
  bad: <polygon points="5,1 11,1 15,5 15,11 11,15 5,15 1,11 1,5" />,
};

/** A state as a silhouette plus words, so it never rests on colour alone. */
export function Mark({ kind, children }: { kind: keyof typeof SHAPE; children: ReactNode }) {
  return (
    <span className={`mark mark-${kind}`}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">{SHAPE[kind]}</svg>
      {children}
    </span>
  );
}
