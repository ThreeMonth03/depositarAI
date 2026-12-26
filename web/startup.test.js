import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const [, , site, language, expected] = process.argv;
const html = readFileSync(resolve(site, "index.html"), "utf8");
const entry = /<script type="module"[^>]*src="\/([^"]+)"/.exec(html)[1];

Object.defineProperty(navigator, "language", { value: language });
globalThis.location = { search: "", pathname: "/" };
globalThis.document = {
  createElement: () => ({ relList: { supports: () => true } }),
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementsByTagName: () => [],
  head: { appendChild: () => {} },
  getElementById: () => null,
  documentElement: {},
};

// Node exits unsuccessfully if a cycle leaves this await unsettled.
await import(resolve(site, entry));
assert.equal(globalThis.document.documentElement.lang, expected);
