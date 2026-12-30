import { readFileSync } from "node:fs";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

import site from "./src/generated/site.ts";

const thirdParty = "assets/third-party.txt";

export default defineConfig({
  plugins: [
    react(),
    {
      // Build the start script as a file of its own.
      name: "startup-recovery",
      apply: "build",
      buildStart() {
        const id = "src/startup-recovery.ts";
        this.emitFile({ type: "chunk", id, name: "startup-recovery" });
      },
      transformIndexHtml: {
        order: "post",
        handler(html, { bundle = {} }) {
          const recovery = Object.values(bundle).find(
            ({ name }) => name === "startup-recovery",
          );
          if (!recovery) throw new Error("Missing startup-recovery");
          // Keep the preload in the head. The parser must reach the notice
          // before it waits for recovery, and install the error listener
          // before it reaches the stylesheet or runs the deferred module.
          const stylesheet =
            /<link rel="stylesheet" crossorigin href="([^"]+)">/;
          const link = stylesheet.exec(html);
          if (!link) throw new Error("Missing entry stylesheet");
          const script = `<script src="/${recovery.fileName}"></script>`;
          return {
            html: html
              .replace("<!-- source-catalog -->", site.address)
              .replace(stylesheet, "")
              .replace("</body>", `${script}\n    ${link[0]}\n  </body>`),
            tags: [
              {
                tag: "link",
                attrs: {
                  rel: "preload",
                  as: "style",
                  href: link[1],
                  crossorigin: "",
                },
                injectTo: "head-prepend",
              },
            ],
          };
        },
      },
    },
    {
      // Vite lists only the packages that it finds by itself.
      name: "third-party",
      apply: "build",
      generateBundle: {
        order: "post",
        handler(_, bundle) {
          const list = bundle[thirdParty];
          if (list?.type !== "asset") throw new Error(`Missing ${thirdParty}`);
          list.source += readFileSync("src/third-party.txt", "utf8");
        },
      },
    },
  ],
  build: {
    license: { fileName: thirdParty },
    sourcemap: false,
    rolldownOptions: {
      input: { index: "index.html", "dataset-page": "src/dataset-page.css" },
      output: {
        // The website server writes the page of a dataset and can't know a
        // hash. nginx lets no browser keep a file without one.
        assetFileNames: ({ names }) =>
          names.includes("dataset-page.css")
            ? "assets/[name][extname]"
            : "assets/[name]-[hash][extname]",
      },
    },
  },
});
