#!/usr/bin/env node
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const { createRequire } = require("node:module");
const path = require("node:path");
const { parseArgs } = require("node:util");

const usage = [
  "node scripts/operations/office-smoke.cjs (--config FILE | --entry URL)",
  "  --output DIRECTORY [--temp-base DIRECTORY] QUERY [QUERY ...]",
].join("\n");
const localFilesystems = new Set([
  "bcachefs",
  "btrfs",
  "ext2",
  "ext3",
  "ext4",
  "f2fs",
  "ramfs",
  "tmpfs",
  "xfs",
  "zfs",
]);
const defaultTemp = path.join(path.sep, "tmp");
const pageTimeout = 50_000;
const searchTimeout = 160_000;
const evidenceTimeout = 15_000;

class ProductFailure extends Error {}

function entryUrl(raw) {
  if (typeof raw !== "string" || !/^https?:\/\//i.test(raw)) {
    throw new Error("entry_url_invalid");
  }
  const entry = new URL(raw);
  if (
    entry.protocol !== "https:" ||
    entry.username ||
    entry.password ||
    entry.hash
  ) {
    throw new Error("entry_url_invalid");
  }
  return entry;
}

function parseOptions(args) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      config: { type: "string" },
      entry: { type: "string" },
      output: { type: "string" },
      "temp-base": { type: "string" },
      help: { type: "boolean", short: "h" },
    },
  });
  if (values.help) return { help: true };
  if (
    (values.config === undefined) === (values.entry === undefined) ||
    values.config === "" ||
    !values.output
  ) {
    throw new Error("entry_or_output_missing");
  }
  if (
    values["temp-base"] === "" ||
    !positionals.length ||
    positionals.some((query) => !query.trim())
  ) {
    throw new Error("temp_base_or_queries_invalid");
  }
  return {
    config: values.config,
    entry: values.entry === undefined ? undefined : entryUrl(values.entry),
    output: values.output,
    tempBase: values["temp-base"],
    queries: positionals,
  };
}

function configuredEntry(config) {
  try {
    const product = JSON.parse(fs.readFileSync(config, "utf8"));
    const profilePath = product.native_public_entry;
    if (!path.isAbsolute(profilePath)) throw new Error();
    const profile = JSON.parse(fs.readFileSync(profilePath, "utf8"));
    const entry = entryUrl(profile.public_origin);
    if (entry.pathname !== "/" || entry.search) {
      throw new Error();
    }
    return entry;
  } catch {
    throw new Error("native_public_entry_config_invalid");
  }
}

function filesystem(target) {
  try {
    return execFileSync("findmnt", ["-n", "-o", "FSTYPE", "-T", target], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
      timeout: 5_000,
    }).trim();
  } catch {
    throw new Error("temp_base_filesystem_unavailable");
  }
}

function localTempBase(explicitBase, runtimeDir, filesystemAt = filesystem) {
  let resolved;
  try {
    resolved = fs.realpathSync(explicitBase ?? (runtimeDir || defaultTemp));
  } catch (error) {
    if (explicitBase !== undefined || !runtimeDir || error.code !== "ENOENT") {
      throw new Error("temp_base_unavailable", { cause: error });
    }
    resolved = fs.realpathSync(defaultTemp);
  }
  if (!fs.statSync(resolved).isDirectory())
    throw new Error("temp_base_not_directory");
  if (!localFilesystems.has(filesystemAt(resolved))) {
    throw new Error("temp_base_not_local");
  }
  return resolved;
}

function exitCode(statuses) {
  if (statuses.includes("harness_error")) return 2;
  if (statuses.includes("product_failure")) return 1;
  return 0;
}

function matchesResponse(response, entry, method, pathname) {
  const url = new URL(response.url());
  return (
    url.origin === entry.origin &&
    url.pathname === pathname &&
    response.request().method() === method
  );
}

async function interactionProof(reply, { version, interaction }) {
  const proof = interaction?.answer;
  const authorization = await reply.request().headerValue("authorization");
  if (
    !Number.isInteger(version) ||
    version < 1 ||
    typeof proof !== "string" ||
    !/^[a-f0-9]{32}$/.test(proof) ||
    !authorization
  ) {
    throw new ProductFailure("interaction_proof_missing");
  }
  return { authorization, version, proof };
}

async function probeInteractionRoute(page, reply, turn) {
  const response = await page.evaluate(
    async ({ authorization, version, proof }) => {
      const result = await fetch("/api/interactions", {
        method: "POST",
        credentials: "same-origin",
        redirect: "error",
        headers: {
          "Content-Type": "application/json",
          Authorization: authorization,
        },
        body: JSON.stringify({ action: "smoke_route_probe", version, proof }),
        signal: AbortSignal.timeout(5_000),
      }).catch(() => null);
      return result
        ? {
            status: result.status,
            requestId: result.headers.get("x-request-id"),
            errorCode:
              result.status === 422
                ? (await result.json().catch(() => null))?.error?.code
                : null,
          }
        : null;
    },
    await interactionProof(reply, turn),
  );
  if (!response) throw new ProductFailure("interaction_request_failed");
  if (response.status !== 422) {
    throw new ProductFailure(`interaction_http_${response.status}`);
  }
  if (response.errorCode !== "invalid_request") {
    throw new ProductFailure("interaction_validation_response_missing");
  }
  return /^[a-f0-9]{32}$/.test(response.requestId) ? response.requestId : null;
}

async function search(page, entry, query, report) {
  const home = await page.goto(entry.href, { waitUntil: "domcontentloaded" });
  if (!home || !home.ok()) {
    throw new ProductFailure(
      home ? `entry_http_${home.status()}` : "entry_missing",
    );
  }
  if (new URL(page.url()).origin !== entry.origin) {
    throw new ProductFailure("entry_origin_changed");
  }

  const input = page.locator('textarea[aria-label="搜尋或追問"]:enabled');
  const accessError = page.locator(".access-unavailable:visible");
  await input.or(accessError).first().waitFor();
  if (await accessError.isVisible())
    throw new ProductFailure("entry_unavailable");
  await input.fill(query);
  const submit = page.getByRole("button", { name: "送出搜尋", exact: true });
  if (await page.locator("#query-length-error").isVisible()) {
    throw new Error("query_too_long");
  }
  const [reply] = await Promise.all([
    page.waitForResponse(
      (response) =>
        matchesResponse(response, entry, "POST", "/api/turn") ||
        (response.status() >= 400 &&
          matchesResponse(response, entry, "POST", "/api/session")),
      { timeout: searchTimeout },
    ),
    submit.click(),
  ]);
  if (!reply.ok()) throw new ProductFailure(`search_http_${reply.status()}`);
  const turn = (await reply.json().catch(() => null)) ?? {};
  const { result } = turn;
  if (Array.isArray(result?.notices)) {
    report.notices.push(
      ...result.notices.filter((notice) => typeof notice === "string"),
    );
  }
  const cards = result?.search?.cards;
  report.card_count = Array.isArray(cards) ? cards.length : 0;
  if (result?.status !== "ok" || !Array.isArray(cards)) {
    throw new ProductFailure("search_returned_error");
  }
  if (!report.card_count) throw new ProductFailure("no_results");

  const visibleCards = page.locator(".results article.result-card:visible");
  await visibleCards.first().waitFor({ timeout: evidenceTimeout });
  report.default_visible_count = await visibleCards.count();
  report.interaction_request_id = await probeInteractionRoute(
    page,
    reply,
    turn,
  );
}

async function releaseSession(page, entry) {
  try {
    const reset = page.getByRole("button", { name: /新搜尋/ }).first();
    if (!(await reset.isVisible())) return "not_offered";
    const [response] = await Promise.all([
      page.waitForResponse(
        (reply) => matchesResponse(reply, entry, "DELETE", "/api/session"),
        { timeout: evidenceTimeout },
      ),
      reset.click({ timeout: evidenceTimeout }),
    ]);
    return response.ok() ? "released" : "rejected";
  } catch {
    return "unconfirmed";
  }
}

function failure(error) {
  if (error instanceof ProductFailure)
    return ["product_failure", error.message];
  if (error.name === "TimeoutError")
    return ["product_failure", "page_or_search_timeout"];
  if (error.message.includes("net::ERR_"))
    return ["product_failure", "entry_navigation_failed"];
  return [
    "harness_error",
    error.message === "query_too_long" ? error.message : "browser_error",
  ];
}

function writePrivate(filename, data) {
  fs.writeFileSync(filename, data, { flag: "wx", mode: 0o600 });
}

async function runQuery(context, entry, query, output, index, summary) {
  const report = {
    query,
    status: "ok",
    card_count: 0,
    default_visible_count: 0,
    elapsed_ms: 0,
    notices: [],
  };
  summary.queries.push(report);
  const page = context.pages()[0];
  page.setDefaultTimeout(pageTimeout);
  const started = performance.now();
  try {
    await search(page, entry, query, report);
  } catch (error) {
    [report.status, report.reason] = failure(error);
  } finally {
    report.elapsed_ms = Math.round(performance.now() - started);
    try {
      const notices = await page
        .locator(
          '[role="alert"]:visible, .turn-notice:visible, .site-notice:visible',
        )
        .allTextContents();
      report.notices = [
        ...new Set([...report.notices, ...notices.map((text) => text.trim())]),
      ].filter(Boolean);
      const image = await page.screenshot({
        animations: "disabled",
        fullPage: true,
        timeout: evidenceTimeout,
      });
      const name = `query-${index + 1}.png`;
      writePrivate(path.join(output, name), image);
      report.screenshot = name;
    } catch {
      report.evidence_error = "screenshot_or_notices_unavailable";
      if (report.status === "ok") report.status = "harness_error";
    } finally {
      report.session_release = await releaseSession(page, entry);
      if (["rejected", "unconfirmed"].includes(report.session_release)) {
        summary.warnings.push(
          `query_${index + 1}_session_release_${report.session_release}`,
        );
      }
    }
  }
}

async function run(options, output, summary) {
  let scratch;
  let context;
  let interrupted = false;
  const tmpdir = process.env.TMPDIR;
  const interrupt = () => {
    interrupted = true;
    if (context) context.close().catch(() => {});
  };
  const signals = ["SIGINT", "SIGTERM", "SIGHUP"];
  for (const signal of signals) process.on(signal, interrupt);
  try {
    const entry = options.entry ?? configuredEntry(options.config);
    const base = localTempBase(options.tempBase, process.env.XDG_RUNTIME_DIR);
    scratch = fs.mkdtempSync(path.join(base, "office-smoke-"));
    process.env.TMPDIR = scratch; // Playwright also creates temp files in Node.
    const browserEnv = {
      ...process.env,
      TMP: scratch,
      TEMP: scratch,
      XDG_CACHE_HOME: path.join(scratch, "cache"),
      XDG_CONFIG_HOME: path.join(scratch, "config"),
    };
    const requireWeb = createRequire(
      path.join(__dirname, "../..", "web", "package.json"),
    );
    const { chromium } = requireWeb("@playwright/test");
    for (const [index, query] of options.queries.entries()) {
      if (interrupted) break;
      context = await chromium.launchPersistentContext(
        path.join(scratch, `profile-${index}`),
        {
          channel: "chromium",
          env: browserEnv,
          handleSIGINT: false,
          handleSIGTERM: false,
          handleSIGHUP: false,
          locale: "zh-TW",
          timezoneId: "Asia/Taipei",
          viewport: { width: 1440, height: 1100 },
          reducedMotion: "reduce",
          timeout: pageTimeout,
        },
      );
      try {
        if (!interrupted)
          await runQuery(context, entry, query, output, index, summary);
      } finally {
        await context
          .close()
          .catch(() => summary.warnings.push("browser_close_failed"));
        context = undefined;
      }
    }
  } finally {
    for (const signal of signals) process.off(signal, interrupt);
    if (tmpdir === undefined) delete process.env.TMPDIR;
    else process.env.TMPDIR = tmpdir;
    if (scratch) {
      try {
        fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 2 });
      } catch {
        summary.warnings.push("scratch_cleanup_failed");
      }
    }
  }
  if (interrupted) throw new Error("interrupted");
}

async function main(args) {
  process.umask(0o077);
  let options;
  try {
    options = parseOptions(args);
  } catch {
    console.error(usage);
    return 2;
  }
  if (options.help) {
    console.log(usage);
    return 0;
  }

  const summary = { status: "ok", queries: [], warnings: [] };
  let output;
  try {
    output = fs.mkdtempSync(
      path.join(fs.realpathSync(options.output), "office-smoke-"),
    );
    await run(options, output, summary);
  } catch (error) {
    summary.status = "harness_error";
    const reasons =
      /^(?:native_public_entry_config_invalid|temp_base_\w+|interrupted)$/;
    summary.reason = reasons.test(error.message)
      ? error.message
      : "harness_setup_failed";
    console.error(summary.reason);
  }
  const code = exitCode([
    summary.status,
    ...summary.queries.map(({ status }) => status),
  ]);
  summary.status = ["ok", "product_failure", "harness_error"][code];
  for (const warning of summary.warnings) console.warn(`Warning: ${warning}`);
  if (output) {
    try {
      const filename = path.join(output, "summary.json");
      writePrivate(filename, JSON.stringify(summary, null, 2) + "\n");
      console.log(filename);
    } catch {
      console.error("summary_write_failed");
      return 2;
    }
  }
  return code;
}

if (require.main === module) {
  main(process.argv.slice(2)).then((code) => {
    process.exitCode = code;
  });
}

module.exports = {
  configuredEntry,
  exitCode,
  localTempBase,
  parseOptions,
  probeInteractionRoute,
};
