import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [
    react(),
    {
      // Build the start script as a file of its own and load it first.
      name: "startup-recovery",
      apply: "build",
      buildStart() {
        const id = "src/startup-recovery.ts";
        this.emitFile({ type: "chunk", id, name: "startup-recovery" });
      },
      transformIndexHtml: {
        order: "post",
        handler(_html, { bundle = {} }) {
          return Object.values(bundle)
            .filter(({ name }) => name === "startup-recovery")
            .map(({ fileName }) => ({
              tag: "script",
              attrs: { src: `/${fileName}` },
              injectTo: "head-prepend" as const,
            }));
        },
      },
    },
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
