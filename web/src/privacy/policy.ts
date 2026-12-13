// Public disclosure defaults. Match these values to the enabled deployment
// settings before taking the page out of draft.
export type Retention =
  | { amount: number; unit: "day" | "hour" | "minute" }
  | { files: number; fileSizeMB: number };

export const retention = {
  sessions: { amount: 30, unit: "minute" },
  replyRecovery: { amount: 10, unit: "minute" },
  turnQuota: { amount: 1, unit: "hour" },
  sessionQuota: { amount: 1, unit: "hour" },
  appLogs: { files: 3, fileSizeMB: 5 },
  ingressLogs: { files: 2, fileSizeMB: 5 },
  nativeGatewayLogs: { files: 3, fileSizeMB: 5 },
  sourceKey: { amount: 24, unit: "hour" },
  optInTrace: { amount: 7, unit: "day" },
  abuseSampling: { amount: 2, unit: "minute" },
  abuseCounters: { amount: 3, unit: "minute" },
  abuseBlock: { amount: 10, unit: "minute" },
  qaLoki: { amount: 365, unit: "day" },
  accessLoki: { amount: 180, unit: "day" },
  prometheus: { amount: 0, unit: "day" },
} satisfies Record<string, Retention>;

export const privacyPolicy = {
  showDraftBanner: true,
  recordRawQuestions: false,
  abuseAuditEnabled: false,
  observabilityEnabled: false,
  recordIpAndUserAgent: false,
  traceSessionCap: 100,
  contactEmail: null as string | null,
};
