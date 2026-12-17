import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../sentinel/web/static",
    emptyOutDir: true,
    assetsInlineLimit: 0, // the CSP blocks data: URLs, so every asset ships as a file
  },
  server: {
    fs: { allow: [".."] }, // design/tokens.css lives beside web/
    proxy: { "/api": "http://127.0.0.1:8600" }, // `sentinel web` on its default port
  },
});
