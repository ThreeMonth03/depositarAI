import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";

import { ESLint } from "eslint";

const eslint = new ESLint();

async function ruleErrors(source, filePath, rule) {
  const [{ messages }] = await eslint.lintText(source, { filePath });
  return messages.filter(
    ({ ruleId, severity }) => ruleId === rule && severity === 2,
  );
}

function cognitiveFixture(extraBranch = "") {
  // Five nested ifs score 1 + 2 + 3 + 4 + 5. A sibling if adds one.
  const depth = 5;
  const conditions = Array.from(
    { length: depth },
    (_, i) => "if (flags[" + i + "]) {\n",
  );
  return (
    "export function check(flags: boolean[]) {\n" +
    conditions.join("") +
    "return true;\n" +
    "}\n".repeat(depth) +
    extraBranch +
    "return false;\n}"
  );
}

function cyclomaticFixture(cases) {
  const branches = Array.from(
    { length: cases },
    (_, i) => "case " + i + ": return " + i + ";\n",
  );
  return (
    "export function check(value: number) { switch (value) {\n" +
    branches.join("") +
    "default: return -1;\n} }"
  );
}

const sharedRules = {
  "consistent-return": "export function f(a) { if (a) return 1; }",
  "max-lines": "\n".repeat(1000) + "export const a = 1;",
  "no-param-reassign": "export function f(a) { a = 1; return a; }",
  "no-shadow": "const a = 1; export const f = (a) => a;",
  "sonarjs/super-linear-regex": "export const f = (a) => /a+b/.test(a);",
};

for (const file of [
  "../deploy/edge-tls/vm-maintenance.js",
  "../scripts/ci/runner/node-test-proof.mjs",
  "acceptance/private-runtime.spec.ts",
  "src/api/errors.ts",
  "tests/english-fixture.ts",
]) {
  test(file + " follows the shared rules", async () => {
    for (const [rule, source] of Object.entries(sharedRules))
      assert.equal((await ruleErrors(source, file, rule)).length, 1, rule);
  });
}

const kinds = ["js", "jsx", "cjs", "mjs", "ts", "tsx", "cts", "mts"];

function trackedScripts() {
  const patterns = kinds.map((kind) => ":/*." + kind);
  const files = execFileSync("git", ["ls-files", "--", ...patterns], {
    encoding: "utf8",
  });
  // The public contract generates these files.
  return files
    .trim()
    .split("\n")
    .filter((file) => !file.startsWith("src/generated/"));
}

test("ESLint checks every JavaScript and TypeScript file", async () => {
  const { scripts } = JSON.parse(readFileSync("package.json", "utf8"));
  assert.match(scripts["lint:eslint"], / \. \.\.$/);
  const added = ["src/", "tests/", "../", "../scripts/"].flatMap((directory) =>
    kinds.map((kind) => directory + "new-file." + kind),
  );
  const missed = [];
  for (const file of [...trackedScripts(), ...added]) {
    const config = await eslint.calculateConfigForFile(file);
    if (!config?.rules?.complexity) missed.push(file);
  }
  assert.deepEqual(missed, []);
});

test("Prettier checks every JavaScript and TypeScript file", () => {
  // The check names every file in its scope when it expects CRLF.
  const { stderr } = spawnSync(
    "npm",
    // Hosted CI turns colors on, which would hide the names from the pattern.
    ["run", "format:check", "--", "--no-color", "--end-of-line", "crlf"],
    { encoding: "utf8" },
  );
  const checked = new Set(
    Array.from(stderr.matchAll(/^\[warn\] (.+)$/gm), ([, file]) => file),
  );
  assert.deepEqual(
    trackedScripts().filter((file) => !checked.has(file)),
    [],
  );
});

test("njs modules mark an unused catch binding with an underscore", async () => {
  for (const [name, count] of [
    ["error", 1],
    ["_error", 0],
  ]) {
    const source =
      "export default (a) => { try { a(); } catch (" +
      name +
      ") { a = null; } };";
    for (const file of [
      "edge-tls/vm-maintenance.js",
      "config/public-entry/antibot/abuse-control.js",
    ])
      assert.equal(
        (await ruleErrors(source, "../deploy/" + file, "no-unused-vars"))
          .length,
        count,
      );
  }
});

test("njs modules reject syntax that nginx cannot parse", async () => {
  const filePath = "../deploy/edge-tls/vm-maintenance.js";
  for (const source of [
    "export default class {}",
    "const [a] = [1]; export default { a };",
    "const { a } = { a: 1 }; export default { a };",
    "export default (a = 1) => a;",
    "export default [...[1]];",
    "for (const a of [1]) ngx.log(ngx.INFO, a);",
    "export default function* generate() {}",
    "try { ngx.log(ngx.INFO, 1); } catch {}",
  ]) {
    const [{ messages }] = await eslint.lintText(source, { filePath });
    assert.equal(messages.length, 1, source);
    const [{ fatal, ruleId }] = messages;
    assert(fatal || ruleId === "no-restricted-syntax", source);
  }
});

for (const [rule, atLimit, overLimit] of [
  [
    "sonarjs/cognitive-complexity",
    cognitiveFixture(),
    cognitiveFixture("if (flags[5]) return true;\n"),
  ],
  ["complexity", cyclomaticFixture(9), cyclomaticFixture(10)],
]) {
  test(rule + " accepts its limit and rejects one more branch", async () => {
    for (const file of ["src/api/errors.ts", "tests/english-fixture.ts"]) {
      assert.equal((await ruleErrors(atLimit, file, rule)).length, 0);
      assert.equal((await ruleErrors(overLimit, file, rule)).length, 1);
    }
  });
}

test("typed SonarJS rules reject deprecated, unordered and mixed results", async () => {
  for (const [rule, source] of Object.entries({
    "sonarjs/deprecation":
      "export const f = (event: KeyboardEvent) => event.keyCode;",
    "sonarjs/function-return-type":
      'export function f(a: boolean) { if (a) return 1; return "b"; }',
    "sonarjs/no-alphabetical-sort":
      "export const f = (a: string[]) => [...a].sort();",
    "sonarjs/prefer-regexp-exec":
      "export const f = (a: string) => a.match(/b/);",
  }))
    assert.equal(
      (await ruleErrors(source, "src/api/errors.ts", rule)).length,
      1,
      rule,
    );
});

test("strict type checking rejects interpolating a possibly undefined string", async () => {
  const rule = "@typescript-eslint/restrict-template-expressions";
  const file = "src/api/errors.ts";
  assert.equal(
    (
      await ruleErrors(
        "export const check = (value?: string) => `${value}`;",
        file,
        rule,
      )
    ).length,
    1,
  );
});

test("JSX lint catches missing text, keyboard handlers and shortcut conflicts", async () => {
  const filePath = "src/search-results.tsx";
  const [{ messages }] = await eslint.lintText(
    'export const fixture = <div accessKey="s" onClick={() => {}} onMouseOver={() => {}}><img src="a.png" /></div>;',
    { filePath },
  );
  assert.deepEqual(
    messages
      .filter(
        ({ ruleId, severity }) =>
          ruleId?.startsWith("jsx-a11y-x/") && severity === 2,
      )
      .map(({ ruleId }) => ruleId)
      .sort(),
    [
      "jsx-a11y-x/alt-text",
      "jsx-a11y-x/click-events-have-key-events",
      "jsx-a11y-x/mouse-events-have-key-events",
      "jsx-a11y-x/no-access-key",
      "jsx-a11y-x/no-static-element-interactions",
    ],
  );
});

test("production TypeScript rejects a missing return path", (context) => {
  const directory = mkdtempSync(join(tmpdir(), "web-typecheck-"));
  context.after(() => rmSync(directory, { recursive: true }));
  const config = join(directory, "tsconfig.json");
  const source = join(directory, "fixture.ts");
  writeFileSync(
    config,
    JSON.stringify({
      extends: resolve("tsconfig.json"),
      include: ["fixture.ts"],
    }),
  );
  writeFileSync(
    source,
    "export function check(flag: boolean) { if (flag) return 1; }",
  );
  const run = spawnSync(
    process.execPath,
    [
      "node_modules/typescript-native/bin/tsc",
      "--project",
      config,
      "--pretty",
      "false",
    ],
    { encoding: "utf8" },
  );
  assert.ifError(run.error);
  assert.equal(run.status, 1, run.stdout + run.stderr);
  assert.match(run.stdout, /fixture\.ts.*\berror TS7030:/);
});
