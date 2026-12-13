import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [
    react(),
    {
      name: "preload-entry-css",
      apply: "build",
      transformIndexHtml: {
        order: "post",
        handler(html) {
          // Reuse Vite's stylesheet URL and credentials mode for the preload.
          const links = html.matchAll(
            /<link rel="stylesheet" crossorigin href="([^"]+)">/g,
          );
          return Array.from(links, ([, href]) => ({
            tag: "link",
            attrs: { rel: "preload", as: "style", href, crossorigin: "" },
            injectTo: "head-prepend",
          }));
        },
      },
    },
  ],
  build: { sourcemap: false },
});
