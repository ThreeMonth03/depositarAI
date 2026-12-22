import fs from "fs";

const BLOCK_MS = 10 * 60 * 1000;
const defenseEvents = [
  "edge_rate",
  "blocked_requests",
  "challenge_failed",
  "challenge_issued",
  "challenge_passed",
  "challenge_rejected",
  "challenge_retry",
  "challenge_error",
  "anubis_rate",
  "edge_unavailable",
];
const rules = {
  challenge: [12, 120000],
  invalid_pass: [12, 120000],
  quota: [12, 120000],
  repeated_query: [8, 120000],
  unsafe_refusal: [5, 180000],
};

function sourceAddress(r) {
  const address = r.rawVariables.binary_remote_addr;
  if (!address || r.variables.abuse_exempt === "1") return "";
  // Normalize IPv4-mapped IPv6 without grouping unrelated IPv6 visitors.
  const hex = address.toString("hex");
  return hex.startsWith("00000000000000000000ffff") ? hex.slice(24) : hex;
}

function client(r) {
  const address = sourceAddress(r);
  if (!address) return "";
  const v = r.variables;
  let token;
  let kind;
  if (v.entry_anubis_endpoint === "2") {
    const cookie =
      /(?:^|;)[ \t]*techaro\.lol-anubis-cookie-verification(?:-[a-f0-9]{8})?=([a-f0-9-]{36})[ \t]*(?:;|$)/;
    const match = cookie.exec(v.http_cookie || "");
    if (!match || match[1] !== v.arg_id) return "";
    token = match[1];
    kind = "proof";
  } else if (v.entry_route === "@search" || v.entry_route === "@access") {
    token = v.entry_pass_token;
    kind = "pass";
  }
  // Use the entire credential. A failed signature must never affect a
  // genuine pass with the same claims, or another visitor behind the NAT.
  return token
    ? address +
        ":" +
        kind +
        ":" +
        hashes.createHash("sha256").update(token).digest("hex")
    : "";
}

function blocked(r) {
  const key = client(r);
  const until = key && ngx.shared.abuse_blocks.get(key);
  return until
    ? String(Math.max(0, Math.ceil((until - Date.now()) / 1000)))
    : "0";
}

function isEdgeLimited(v) {
  return (
    v.limit_req_status === "REJECTED" || v.limit_conn_status === "REJECTED"
  );
}

function isLimited(v) {
  return (
    isEdgeLimited(v) || v.upstream_http_x_depositar_admission === "rate_limit"
  );
}

function signal(r) {
  const v = r.variables;
  if (v.entry_anubis_endpoint === "2") {
    return v.audit_event === "challenge_rejected" && v.upstream_status === "403"
      ? ["challenge", ""]
      : [];
  }
  if (v.audit_check_event === "challenge_failed") return ["invalid_pass", ""];
  if (v.audit_check_event !== "challenge") return [];
  if (
    v.upstream_http_x_depositar_admission === "individual_quota" &&
    r.status === 429
  ) {
    return ["quota", ""];
  }
  if (v.audit_route === "turn" && r.status === 200) {
    return turnSignal(v.upstream_http_x_depositar_turn_signal);
  }
  return [];
}

function turnSignal(turn) {
  if (/^[a-f0-9]{32}$/.test(turn)) return ["repeated_query", turn];
  return turn === "unsafe" ? ["unsafe_refusal", ""] : [];
}

// Return the rule when this hit raises an alert or starts a block.
function countHit(key, evidence, now) {
  const rule = evidence[0];
  const threshold = rules[rule][0];
  const window = rules[rule][1];
  const counter = [key, rule, evidence[1]].join(":");
  const counts = ngx.shared.abuse_counts;
  // Passing a timeout to incr would extend the window on every hit.
  counts.add(counter, 0, window);
  const hits = counts.incr(counter, 1, 0);
  if (rule === "repeated_query") return hits === threshold ? rule : "";
  const blocks = ngx.shared.abuse_blocks;
  return hits >= threshold && blocks.add(key, now + BLOCK_MS, BLOCK_MS)
    ? rule
    : "";
}

// A fixed-size, evicting zone bounds measurements under source churn. The
// separate block zone never evicts an unexpired block to admit a new one.
function record(r) {
  const key = client(r);
  if (!key || r.variables.abuse_rejected === "1") return "";
  const now = Date.now();
  if (ngx.shared.abuse_blocks.get(key)) return "";
  const evidence = signal(r);
  if (!evidence.length) return "";
  try {
    return countHit(key, evidence, now);
  } catch (error) {
    // Admission, challenge and quota policies still run if the
    // bounded abuse state cannot allocate a new entry.
    if (error.name !== "SharedMemoryError") throw error;
  }
  return "";
}

function subject(r) {
  const key = sourceAddress(r);
  const keys = ngx.shared.audit_keys;
  if (!keys.get("abuse_hmac")) {
    keys.add(
      "abuse_hmac",
      Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString("hex"),
    );
  }
  const secret = keys.get("abuse_hmac");
  return key && secret
    ? hashes
        .createHmac("sha256", Buffer.from(secret, "hex"))
        .update(key)
        .digest("hex")
        .slice(0, 32)
    : "";
}

function sampled(r) {
  const v = r.variables;
  countDefense(r);
  if (v.abuse_rule) return "1";
  const kind =
    v.abuse_rejected === "1"
      ? "block"
      : isLimited(v) || v.audit_event === "rate_limit"
        ? "rate"
        : v.upstream_http_x_depositar_admission
          ? "quota"
          : "";
  // Bound output also during distributed floods. Keep the first and every
  // 32nd per-client hit, with a site-wide limit on those samples.
  if (!kind) return "1";
  const counts = ngx.shared.abuse_samples;
  const minute = Math.floor(Date.now() / 60000);
  const address = r.rawVariables.binary_remote_addr || Buffer.alloc(0);
  const key = kind + ":" + minute + ":" + address.toString("hex");
  const count = counts.incr(key, 1, 0, 120000);
  if (
    count % 32 !== 1 ||
    ngx.shared.abuse_log_budget.incr(String(minute), 1, 0) > 120
  )
    return "0";
  return String(count);
}

// The log-phase variable is evaluated once even on a discarded sample.
function countDefense(r) {
  const v = r.variables;
  if (v.audit_route === "health") return;
  const counts = ngx.shared.defense_counts;
  if (v.abuse_rejected === "1") counts.incr("blocked_requests", 1, 0);
  if (isEdgeLimited(v)) counts.incr("edge_rate", 1, 0);
  const check = v.audit_check_event;
  if (check === "challenge_failed" || check === "challenge_error") {
    counts.incr(check, 1, 0);
  }
  const outcome = defenseOutcome(r);
  if (outcome) counts.incr(outcome, 1, 0);
}

function defenseOutcome(r) {
  const v = r.variables;
  const outcome = v.audit_event;
  const call = v.entry_anubis_call;
  if (/^challenge_(passed|rejected|retry|error)$/.test(outcome)) return outcome;
  if (outcome === "unavailable" && isEdgeFailure(r)) return "edge_unavailable";
  if (outcome === "rate_limit" && /^[12]$/.test(call)) return "anubis_rate";
  return outcome === "challenge" && call === "1" && v.upstream_status === "403"
    ? "challenge_issued"
    : "";
}

function isEdgeFailure(r) {
  const v = r.variables;
  // APISIX supplies its audit ID even on upstream failures.
  if (v.upstream_http_x_request_id) return false;
  return !v.upstream_status || r.status === 502 || r.status === 504;
}

function publishCounts() {
  const lines = defenseEvents.map((defense) =>
    JSON.stringify({
      event: "defense_count",
      defense,
      total: ngx.shared.defense_counts.get(defense) || 0,
    }),
  );
  fs.appendFileSync("/dev/stdout", lines.join("\n") + "\n");
}
