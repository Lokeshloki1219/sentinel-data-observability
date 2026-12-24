import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import preact from "@astrojs/preact";
import starlightLinksValidator from "starlight-links-validator";

// Code blocks that scroll sideways must be reachable by keyboard (axe: scrollable-region-focusable).
const focusableCode = {
  name: "focusable-code",
  hooks: {
    postprocessRenderedBlock({ renderData }) {
      const visit = (node) => {
        if (node.tagName === "pre") node.properties = { ...node.properties, tabindex: 0 };
        node.children?.forEach(visit);
      };
      visit(renderData.blockAst);
    },
  },
};

// client:onscreen: like client:visible, but still hydrates where IntersectionObserver is missing.
const onscreen = {
  name: "client-onscreen",
  hooks: {
    "astro:config:setup": ({ addClientDirective }) =>
      addClientDirective({ name: "onscreen", entrypoint: new URL("./src/directives/onscreen.js", import.meta.url) }),
  },
};

export default defineConfig({
  site: "https://lokeshloki1219.github.io",
  base: "/sentinel-data-observability",
  // The NYC 311 page was removed; keep its old address working.
  redirects: { "/examples/nyc-311-ida": "/sentinel-data-observability/what-it-catches/" },
  integrations: [
    // Preact with React compatibility: the card is written against React's API at a fraction of its size.
    preact({ compat: true }),
    onscreen,
    starlight({
      title: "Sentinel",
      customCss: ["../design/tokens.css", "./src/styles/fonts.css", "./src/styles/starlight.css"],
      plugins: [starlightLinksValidator()],
      expressiveCode: { plugins: [focusableCode] },
      sidebar: [
        { label: "Quick start", slug: "docs/quick-start" },
        { label: "Try it on your pipeline", slug: "docs/try-on-your-pipeline" },
        { label: "Guides", items: ["docs/guides/plain-python", "docs/guides/dbt", "docs/guides/airflow", "docs/guides/web-app", "docs/guides/postgres-store", "docs/guides/ai-providers"] },
        { label: "Concepts", items: ["docs/concepts/six-layers", "docs/concepts/what-it-detects", "docs/concepts/contracts", "docs/concepts/actions-and-approval", "docs/concepts/audit-log"] },
        { label: "Reference", items: ["docs/reference/settings", "docs/reference/cli", "docs/reference/contract-fields"] },
        { label: "Security", slug: "docs/security" },
        { label: "Limitations", slug: "docs/limitations" },
        { label: "Changelog", slug: "docs/changelog" },
      ],
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/Lokeshloki1219/sentinel-data-observability",
        },
      ],
    }),
  ],
});
