const BLOCK_MS = 10 * 60 * 1000;
const rules = {
    burst: [20, 10000],
    challenge: [12, 120000],
    quota: [12, 120000],
    repeated_query: [8, 120000],
    unsafe_refusal: [5, 180000],
};

function client(r) {
    const address = r.rawVariables.binary_remote_addr;
    if (!address || r.variables.abuse_exempt === "1") return "";
    // Normalize IPv4-mapped IPv6 without grouping unrelated IPv6 visitors.
    const hex = address.toString("hex");
    return hex.startsWith("00000000000000000000ffff") ? hex.slice(24) : hex;
}

function blocked(r) {
    const key = client(r);
    const until = key && ngx.shared.abuse_blocks.get(key);
    return until ? String(Math.max(0, Math.ceil((until - Date.now()) / 1000))) : "0";
}

function isLimited(r) {
    const v = r.variables;
    return v.limit_req_status === "REJECTED" || v.limit_conn_status === "REJECTED"
        || v.upstream_http_x_depositar_admission === "rate_limit";
}

function signals(r) {
    const v = r.variables;
    const result = [];
    if (isLimited(r)) result.push(["burst", ""]);
    if (v.audit_event === "challenge_rejected" || v.audit_event === "challenge_retry"
        || (v.audit_check_event === "challenge_failed" && v.abuse_same_origin === "1")) {
        result.push(["challenge", ""]);
    }
    if (v.upstream_http_x_depositar_admission === "client_quota") {
        result.push(["quota", ""]);
    }
    if (v.audit_route === "turn" && r.status === 200) {
        const turn = v.upstream_http_x_depositar_turn_signal || "";
        if (/^[a-f0-9]{32}$/.test(turn)) result.push(["repeated_query", turn]);
        if (turn === "unsafe") result.push(["unsafe_refusal", ""]);
    }
    return result;
}

// A fixed-size, evicting zone bounds measurements under source churn. The
// separate block zone never evicts an unexpired block to admit a new one.
function record(r) {
    const key = client(r);
    if (!key || r.variables.abuse_rejected === "1") return "";
    const now = Date.now();
    const blocks = ngx.shared.abuse_blocks;
    if (blocks.get(key)) return "";
    const evidence = signals(r);
    for (let index = 0; index < evidence.length; index++) {
        const rule = evidence[index][0];
        const qualifier = evidence[index][1];
        const threshold = rules[rule][0];
        const window = rules[rule][1];
        const counter = [key, rule, qualifier].join(":");
        try {
            const counts = ngx.shared.abuse_counts;
            // Passing a timeout to incr would extend the window on every hit.
            counts.add(counter, 0, window);
            if (counts.incr(counter, 1, 0) >= threshold
                && blocks.add(key, now + BLOCK_MS, BLOCK_MS)) {
                return rule;
            }
        } catch (error) {
            // Admission, challenge and quota policies still run if the
            // bounded abuse state cannot allocate a new entry.
            if (error.name !== "SharedMemoryError") throw error;
            return "";
        }
    }
    return "";
}

function subject(r) {
    const key = client(r);
    const keys = ngx.shared.audit_keys;
    if (!keys.get("abuse_hmac")) {
        keys.add("abuse_hmac", Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString("hex"));
    }
    const secret = keys.get("abuse_hmac");
    return key && secret ? hashes.createHmac("sha256", Buffer.from(secret, "hex"))
        .update(key).digest("hex").slice(0, 32) : "";
}

function sampled(r) {
    const v = r.variables;
    if (v.abuse_rule) return "1";
    const kind = v.abuse_rejected === "1" ? "block"
        : isLimited(r) || v.audit_event === "rate_limit" ? "rate"
        : v.upstream_http_x_depositar_admission ? "quota" : "";
    // Bound output also during distributed floods. Keep the first and every
    // 32nd per-client hit, with a site-wide limit on those samples.
    if (!kind) return "1";
    const counts = ngx.shared.abuse_samples;
    const minute = Math.floor(Date.now() / 60000);
    const address = r.rawVariables.binary_remote_addr || Buffer.alloc(0);
    const key = kind + ":" + minute + ":" + address.toString("hex");
    const count = counts.incr(key, 1, 0, 120000);
    if (count % 32 !== 1 || ngx.shared.abuse_log_budget.incr(String(minute), 1, 0) > 120) return "0";
    return String(count);
}
