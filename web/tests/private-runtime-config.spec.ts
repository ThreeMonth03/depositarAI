import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

test("private runtime lists its test using only the public data identity", () => {
  const parent = mkdtempSync(join(tmpdir(), "private-runtime-config-"));
  try {
    const web = fileURLToPath(new URL("../", import.meta.url));
    const list = (dataVersion: string) =>
      spawnSync(
        process.execPath,
        [
          "node_modules/@playwright/test/cli.js",
          "test",
          "--config",
          "playwright.private-runtime.config.ts",
          "--list",
        ],
        {
          cwd: web,
          encoding: "utf8",
          env: {
            HOME: parent,
            DEPOSITAR_ACCEPT_PRIVATE_RUNTIME: "1",
            DEPOSITAR_PRIVATE_RUNTIME_LAUNCHED: "1",
            DEPOSITAR_PRIVATE_RUNTIME_OUTPUT: join(parent, "output"),
            DEPOSITAR_EXPECT_DATA_VERSION: dataVersion,
          },
        },
      );
    const valid = list("data-" + "a1".repeat(12));
    expect(valid.status, valid.stderr).toBe(0);
    expect(valid.stdout).toContain("private-runtime.spec.ts");
    for (const value of [
      "",
      "data-" + "a".repeat(23),
      "data-" + "A".repeat(24),
    ]) {
      const invalid = list(value);
      expect(invalid.status).toBe(1);
      expect(invalid.stderr).toContain("Expected public data version");
    }
  } finally {
    rmSync(parent, { recursive: true, force: true });
  }
});
