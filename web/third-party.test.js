import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

import { build } from "vite";

const { output } = await build({
  configLoader: "native",
  logLevel: "error",
  build: { write: false },
});
const { source } = output.find(
  ({ fileName }) => fileName === "assets/third-party.txt",
);
// The ID of a helper is "\0vite/preload-helper.js", for example. In the bundled
// validators, comments have the IDs.
const ids = [
  ...output.flatMap(({ moduleIds = [] }) => moduleIds),
  ...readFileSync("src/generated/public-validators.mjs", "utf8").split("\n"),
];
const names = new Set(
  ids
    .flatMap((id) => id.split(/node_modules\/|\0|\\0/).slice(1))
    .map((path) => path.split("/", path.startsWith("@") ? 2 : 1).join("/")),
);
for (const name of ["react", "vite", "ajv"]) assert.ok(names.has(name), name);
// Our file has one copy of the MIT text for the helpers of all tools.
const own = readFileSync("src/third-party.txt", "utf8");
const mit = readFileSync("node_modules/ajv/LICENSE", "utf8").trim();
assert.ok(source.endsWith(own));
assert.ok(own.includes(mit.slice(mit.indexOf("Permission is"))));
// Our own code is under AGPL-3.0-or-later, which allows these. Vite leaves out
// the brackets of a package that names no licence.
const allowed = ["0BSD", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MIT"];
const titles = /^## (\S+ - \S+)(?: \((.+)\))?$/gm;
for (const [, title, licence] of source.matchAll(titles))
  assert.ok(allowed.includes(licence), `check whether we may use ${title}`);
for (const name of names) {
  const folder = `node_modules/${name}`;
  const file = readdirSync(folder).find((f) => /^licen[cs]e/i.test(f));
  const text = file && readFileSync(`${folder}/${file}`, "utf8").trim();
  const listed = source.split(`\n## ${name} - `)[1]?.split("\n## ")[0];
  const complete =
    text && listed
      ? listed.includes(text)
      : own.includes(text ? /^Copyright .+/m.exec(text)[0] : `## ${name} (`);
  assert.ok(complete, `third-party.txt needs the licence of ${name}`);
}
