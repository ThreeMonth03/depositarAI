import { expect, test } from "@playwright/test";
import { decodeAccess, decodeSession, decodeTraceReply } from "../src/api";
import { anonymousAccess, privateAccess } from "./access-fixture";

const tracePolicy = {
  available: true,
  notice_version: "search-trace-v3",
  retention_days: 7,
};
const disabledTrace = {
  enabled: false,
  test_session_id: null,
  notice_version: tracePolicy.notice_version,
  retention_days: tracePolicy.retention_days,
  capture_status: "disabled",
  deletion_status: "none",
};
const consentedTrace = {
  ...disabledTrace,
  enabled: true,
  test_session_id: "a".repeat(32),
  capture_status: "ready",
};
const session = {
  token: "fixture-token_A",
  version: 0,
  expires_in: 1800,
  max_turns: 20,
  trace: disabledTrace,
};
const notice = {
  kind: "scheduled",
  start: "2030-01-15T13:00:00Z",
  end: "2030-01-15T14:00:00Z",
  text: "🛠".repeat(120),
};
const unsafeInteger = Number.MAX_SAFE_INTEGER + 1;
const timerLimit = 2_147_483_647 / 1000;

test("access accepts compact, rollback and extensible payloads", () => {
  for (const input of [
    privateAccess,
    anonymousAccess,
    { ...privateAccess, trace_policy: tracePolicy },
    { ...anonymousAccess, login_url: null, logout_url: null },
    {
      ...anonymousAccess,
      future: { flag: true },
      principal: { ...anonymousAccess.principal, label: "guest" },
      limits: { ...anonymousAccess.limits, burst: 2 },
      trace_policy: { ...tracePolicy, available: false, retention_days: 0.5 },
      site_notice: { ...notice, language: "zh-TW" },
    },
  ]) {
    expect(decodeAccess(input)).toStrictEqual(input);
  }
});

test("access rejects incomplete, mistyped and inconsistent payloads", () => {
  for (const input of [
    null,
    [],
    { ...privateAccess, mode: undefined },
    { ...privateAccess, principal: undefined },
    { ...privateAccess, limits: undefined },
    { ...privateAccess, can_search: "true" },
    { ...privateAccess, principal: anonymousAccess.principal },
    { ...privateAccess, limits: anonymousAccess.limits },
    { ...privateAccess, login_url: null },
    { ...privateAccess, logout_url: null },
    { ...privateAccess, login_url: null, logout_url: "/logout" },
    { ...privateAccess, trace_policy: null },
    { ...privateAccess, trace_policy: { ...tracePolicy, available: "yes" } },
    {
      ...privateAccess,
      trace_policy: { ...tracePolicy, notice_version: "v4" },
    },
    { ...privateAccess, trace_policy: { ...tracePolicy, retention_days: 0 } },
    { ...anonymousAccess, principal: { kind: "guest", id: null } },
    { ...anonymousAccess, principal: { kind: "guest", id: "A".repeat(64) } },
    {
      ...anonymousAccess,
      principal: { ...anonymousAccess.principal, kind: "private" },
    },
    ...[0, 1.5, unsafeInteger].map((turns) => ({
      ...anonymousAccess,
      limits: { ...anonymousAccess.limits, turns },
    })),
    ...[undefined, 59, 60.5, unsafeInteger].map((window_seconds) => ({
      ...anonymousAccess,
      limits: { ...anonymousAccess.limits, window_seconds },
    })),
  ]) {
    expect(() => decodeAccess(input), JSON.stringify(input)).toThrow(
      /^invalid_access_response$/,
    );
  }
});

test("an invalid site notice is discarded without discarding access", () => {
  for (const site_notice of [
    null,
    [],
    { ...notice, kind: "maintenance" },
    { ...notice, text: " " },
    { ...notice, text: "🛠".repeat(121) },
    { ...notice, text: 120 },
    { ...notice, start: "invalid" },
    { ...notice, end: notice.start },
    { ...notice, start: notice.end, end: notice.start },
    { ...notice, end: undefined },
  ]) {
    expect(decodeAccess({ ...anonymousAccess, site_notice })).toStrictEqual(
      anonymousAccess,
    );
  }
});

test("session keeps compact and compatibility replies and exact timer boundary", () => {
  const { trace, ...withoutTrace } = session;
  for (const input of [
    withoutTrace,
    session,
    { ...session, revision: "" },
    {
      ...session,
      expires_in: timerLimit,
      max_turns: Number.MAX_SAFE_INTEGER,
      future: true,
      trace: { ...trace, future: "trace" },
    },
  ]) {
    expect(decodeSession(input)).toStrictEqual(input);
  }
});

test("session validation precedes validation of its optional trace", () => {
  for (const input of [
    [],
    { ...session, token: undefined },
    { ...session, token: "" },
    { ...session, token: "with spaces" },
    { ...session, version: "0" },
    { ...session, version: 1, trace: null },
    ...[0, timerLimit + 0.001, Infinity, "1800"].map((expires_in) => ({
      ...session,
      expires_in,
    })),
    ...[undefined, 0, 1.5, unsafeInteger].map((max_turns) => ({
      ...session,
      max_turns,
    })),
  ]) {
    expect(() => decodeSession(input), JSON.stringify(input)).toThrow(
      /^invalid_session_response$/,
    );
  }
  expect(() => decodeSession({ ...session, trace: null })).toThrow(
    /^invalid_trace_response$/,
  );
});

test("trace preserves consent, old notice versions and unknown fields", () => {
  for (const trace of [
    disabledTrace,
    consentedTrace,
    { ...consentedTrace, enabled: false, deletion_status: "pending" },
    { ...disabledTrace, notice_version: "search-trace-v1" },
    {
      ...disabledTrace,
      notice_version: "search-trace-v2",
      retention_days: 0.5,
    },
    { ...consentedTrace, extra: { tier: 2 } },
  ]) {
    expect(decodeTraceReply({ trace, status: "active" })).toStrictEqual(trace);
  }
});

test("trace distinguishes missing replies from invalid fields and consent IDs", () => {
  for (const input of [null, [], {}, { trace: undefined }]) {
    expect(() => decodeTraceReply(input)).toThrow(/^missing_trace_response$/);
  }
  for (const trace of [
    null,
    [],
    { ...disabledTrace, enabled: 0 },
    { ...disabledTrace, test_session_id: undefined },
    { ...consentedTrace, test_session_id: null },
    { ...consentedTrace, test_session_id: "A".repeat(32) },
    { ...consentedTrace, test_session_id: "a".repeat(31) },
    { ...disabledTrace, notice_version: "search-trace-v4" },
    { ...disabledTrace, retention_days: Infinity },
    { ...disabledTrace, capture_status: "other" },
    { ...disabledTrace, deletion_status: undefined },
  ]) {
    expect(() => decodeTraceReply({ trace }), JSON.stringify(trace)).toThrow(
      /^invalid_trace_response$/,
    );
    expect(() => decodeSession({ ...session, trace })).toThrow(
      /^invalid_trace_response$/,
    );
  }
});
