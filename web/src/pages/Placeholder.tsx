import { useTitle } from "../shell/Shell";

/** A page with only a title and one sentence, such as "Page not found". Its h1 also names the tab. */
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
