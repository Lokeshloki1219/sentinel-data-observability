import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import react from "@astrojs/react";
import starlightLinksValidator from "starlight-links-validator";

export default defineConfig({
  site: "https://lokeshloki1219.github.io",
  base: "/sentinel-data-observability",
  integrations: [
    react(),
    starlight({
      title: "Sentinel",
      customCss: ["../design/tokens.css", "./src/styles/starlight.css"],
      plugins: [starlightLinksValidator()],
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
