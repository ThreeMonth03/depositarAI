import observabilityDays from "./observability.json" with { type: "json" };

export type Retention =
  | { amount: number; unit: "day" | "hour" | "minute" }
  | { amount: number; unit: "month" | "year"; days: number };

export const retention = {
  sessions: { amount: 30, unit: "minute" },
  replyRecovery: { amount: 10, unit: "minute" },
  // Both quota windows must match the deployed public-entry profile.
  turnQuota: { amount: 2, unit: "hour" },
  sessionQuota: { amount: 1, unit: "hour" },
  sourceKey: { amount: 24, unit: "hour" },
  abuseSampling: { amount: 2, unit: "minute" },
  abuseCounters: { amount: 3, unit: "minute" },
  abuseBlock: { amount: 10, unit: "minute" },
  qaLoki: { amount: 1, unit: "year", days: observabilityDays.qa },
  accessLoki: { amount: 6, unit: "month", days: observabilityDays.access },
  prometheus: { amount: 13, unit: "month", days: observabilityDays.metrics },
} satisfies Record<string, Retention>;

export const privacyPolicy = {
  traceSessionCap: 100,
};
