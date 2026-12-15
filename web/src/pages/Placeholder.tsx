/** Stands in for a page a later change builds. */
export function Placeholder({ title, text, level = 1 }: { title: string; text: string; level?: 1 | 2 }) {
  const Heading = level === 1 ? "h1" : "h2";
  return (
    <div className="page">
      <Heading>{title}</Heading>
      <p>{text}</p>
    </div>
  );
}
