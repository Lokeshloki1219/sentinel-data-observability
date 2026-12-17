import { useTitle } from "../shell/Shell";

/** Stands in for a page a later change builds. Its h1 also names the tab. */
export function Placeholder({ title, text, level = 1 }: { title: string; text: string; level?: 1 | 2 }) {
  useTitle(level === 1 ? title : null);
  const Heading = level === 1 ? "h1" : "h2";
  return (
    <div className="page">
      <Heading>{title}</Heading>
      <p>{text}</p>
    </div>
  );
}
