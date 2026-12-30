const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
  checkRecords,
  exitCode,
  localTempBase,
  parseOptions,
} = require("../scripts/operations/public-entry-smoke.cjs");

test("the previous filename still runs the same command", () => {
  const old = require("../scripts/operations/office-smoke.cjs");
  assert.equal(old.parseOptions, parseOptions);
  assert.equal(
    old.runCommand,
    require("../scripts/operations/public-entry-smoke.cjs").runCommand,
  );
});

const entry = new URL(`https://${randomUUID()}/`);

function fixtureDirectory(t) {
  const directory = fs.mkdtempSync(
    path.join(os.tmpdir(), "test-public-entry-smoke-"),
  );
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

test("parses explicit entry, scratch base and queries as separate arguments", () => {
  assert.deepEqual(
    parseOptions([
      "--entry",
      entry.href,
      "--output",
      "evidence",
      "--temp-base",
      "scratch",
      "找臺灣河川水質資料",
      "--",
      "--第二筆查詢",
    ]),
    {
      entry,
      output: "evidence",
      tempBase: "scratch",
      queries: ["找臺灣河川水質資料", "--第二筆查詢"],
    },
  );
  assert.deepEqual(parseOptions(["--help"]), { help: true });
});

test("rejects missing, conflicting and malformed arguments", () => {
  const base = ["--entry", entry.href, "--output", "evidence"];
  for (const args of [
    [],
    ["--entry", entry.href, "query"],
    ["--output", "evidence", "query"],
    [...base],
    [...base, " "],
    [...base, "--config", "product.json", "query"],
    [...base, "--temp-base=", "query"],
    [...base, "--bogus", "query"],
    ["--entry", "file:profile.json", "--output", "evidence", "query"],
    ["--entry", "http://example.test/", "--output", "evidence", "query"],
    [
      "--entry",
      `https://token@${entry.host}/`,
      "--output",
      "evidence",
      "query",
    ],
  ]) {
    assert.throws(() => parseOptions(args), JSON.stringify(args));
  }
});

test("prefers an explicit local scratch base, then the local XDG runtime dir", (t) => {
  const directory = fixtureDirectory(t);
  const runtime = fs.mkdirSync(path.join(directory, "runtime"), {
    recursive: true,
  });
  const xdg = path.join(directory, "alias");
  fs.symlinkSync(runtime, xdg);
  const filesystemAt = (resolved) => {
    assert.notEqual(resolved, xdg);
    return resolved === runtime ? "tmpfs" : "xfs";
  };
  assert.equal(
    localTempBase(directory, xdg, filesystemAt),
    fs.realpathSync(directory),
  );
  assert.equal(
    localTempBase(undefined, xdg, filesystemAt),
    fs.realpathSync(runtime),
  );
  const systemTemp = fs.realpathSync(path.join(path.sep, "tmp"));
  assert.equal(localTempBase(undefined, undefined, filesystemAt), systemTemp);
  assert.equal(
    localTempBase(undefined, path.join(directory, "missing"), filesystemAt),
    systemTemp,
  );
});

test("refuses network and unknown filesystems without falling back", (t) => {
  const directory = fixtureDirectory(t);
  const target = fs.mkdirSync(path.join(directory, "scratch"), {
    recursive: true,
  });
  const link = path.join(directory, "symlink");
  fs.symlinkSync(target, link);
  for (const fstype of ["nfs", "nfs4", "cifs", "fuse.sshfs", ""]) {
    const filesystemAt = (resolved) => {
      assert.equal(resolved, fs.realpathSync(target));
      return fstype;
    };
    assert.throws(
      () => localTempBase(link, directory, filesystemAt),
      /temp_base_not_local/,
    );
    assert.throws(
      () => localTempBase(undefined, link, filesystemAt),
      /temp_base_not_local/,
    );
  }
  const missing = path.join(directory, "missing");
  assert.throws(
    () => localTempBase(missing, directory),
    /temp_base_unavailable/,
  );
  const file = path.join(directory, "file");
  fs.writeFileSync(file, "");
  assert.throws(
    () => localTempBase(file, directory),
    /temp_base_not_directory/,
  );
});

test("maps success, product failure and harness failure to exit codes", () => {
  assert.equal(exitCode(["ok", "ok"]), 0);
  assert.equal(exitCode(["product_failure", "ok"]), 1);
  assert.equal(exitCode(["ok", "harness_error"]), 2);
  assert.equal(exitCode(["product_failure", "harness_error"]), 2);
});

test("fails if the website doesn't know how long its logs stay", async (t) => {
  const page = { evaluate: (send) => send() };
  const policy = {
    available: false,
    retention_days: 7,
    consent_version: "search-trace-v4",
  };
  const records = { raw_questions: false, addresses: false };
  const monitoring = {
    questions_days: 365,
    access_days: 180,
    metrics_days: 395,
    countries: false,
  };
  for (const [reply, message] of [
    [{ ...policy, records: { ...records, monitoring } }, null],
    [{ ...policy, records: { ...records, monitoring: null } }, null],
    [
      { ...policy, records: { ...records, monitoring: { access_days: 180 } } },
      "visitor_records_missing",
    ],
    [{ ...policy, records }, "monitoring_unknown"],
    [{}, "visitor_records_missing"],
    [null, "visitor_records_missing"],
  ]) {
    await t.test(JSON.stringify(reply), async (subtest) => {
      subtest.mock.method(globalThis, "fetch", async (url) => {
        assert.equal(url, "/trace-policy.json");
        return reply
          ? Response.json(reply)
          : new Response(null, { status: 502 });
      });
      if (message) await assert.rejects(checkRecords(page), { message });
      else await checkRecords(page);
    });
  }
});
