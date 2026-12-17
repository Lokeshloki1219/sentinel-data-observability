import type { ReactNode } from "react";
import { Link, useLocation, useParams } from "react-router-dom";

/** The inbox split: incident list left, the chosen incident right. Below 64rem, one at a time. */
export function Split({ list, incident }: { list: ReactNode; incident: ReactNode }) {
  const { id } = useParams();
  const { search } = useLocation();
  return (
    <div className="split" data-selected={id === undefined ? undefined : ""}>
      <section className="split-list" aria-label="Incidents" tabIndex={0}>{list}</section>
      <section className="split-incident" aria-label="Incident" tabIndex={0}>
        <Link className="split-back" to={{ pathname: "/", search }}>Back to incidents</Link>
        {incident}
      </section>
    </div>
  );
}
