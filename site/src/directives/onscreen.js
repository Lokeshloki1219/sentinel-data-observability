// client:onscreen is client:visible with a fallback: Astro's own directive throws without
// IntersectionObserver, and the island would then never hydrate. Here it hydrates at once instead.
/** @type {import('astro').ClientDirective} */
export default (load, _options, el) => {
  const hydrate = async () => (await load())();
  if (!("IntersectionObserver" in window)) return void hydrate();
  const io = new IntersectionObserver((entries) => {
    if (!entries.some((e) => e.isIntersecting)) return;
    io.disconnect();
    hydrate();
  });
  // astro-island is display: contents, so watch its children.
  for (const child of el.children) io.observe(child);
};
