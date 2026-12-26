import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const [, , site, language, expected] = process.argv;
const html = readFileSync(resolve(site, "index.html"), "utf8");
const entry = html.match(/<script type="module"[^>]*src="\/([^"]+)"/)[1];

Object.defineProperty(navigator, "language", { value: language });
globalThis.location = { search: "", pathname: "/" };
globalThis.document = {
  createElement: () => ({ relList: { supports: () => true } }),
  querySelector: () => null,
  getElementsByTagName: () => [],
  head: { appendChild: () => {} },
  getElementById: () => null,
  documentElement: {},
};

// Node exits unsuccessfully if a cycle leaves this await unsettled.
await import(resolve(site, entry));
assert.equal(document.documentElement.lang, expected);
