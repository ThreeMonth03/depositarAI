import type { TracePolicy } from "../api/endpoints";
import limits from "../generated/limits";

export type Period = { amount: number; unit: string; days?: number };

/**
 * Name a number of days in the longest unit that fits.
 *
 * Whole years of 365 days are years. Other periods are months of 30 days if
 * nothing is left over, where a whole year counts as 12 months: 180 days are
 * 6 months, and 395 days are 13 months. All others stay days.
 */
export function periodOfDays(days: number): Period {
  const years = Math.floor(days / 365);
  const rest = days % 365;
  if (years && !rest) return { amount: years, unit: "year", days };
  if (rest % 30 === 0)
    return { amount: years * 12 + rest / 30, unit: "month", days };
  return { amount: days, unit: "day" };
}

export type RetentionKey =
  | "sessions"
  | "replyRecovery"
  | "sourceKey"
  | "abuseSampling"
  | "abuseCounters"
  | "abuseBlock"
  | "qaLoki"
  | "accessLoki"
  | "prometheus";

/**
 * List how long the site keeps its data.
 *
 * A value of null means that the site has no monitoring, and undefined that
 * the website doesn't know the days. The page must tell the two apart, or it
 * would claim that a site keeps nothing.
 */
export function retentionPeriods(
  records: TracePolicy["records"],
): Record<RetentionKey, Period | null | undefined> {
  const monitoring = records?.monitoring;
  const kept = (
    days: "questions_days" | "access_days" | "metrics_days",
  ): Period | null | undefined => monitoring && periodOfDays(monitoring[days]);
  return {
    sessions: { amount: limits.searchMinutes, unit: "minute" },
    replyRecovery: { amount: limits.replyMinutes, unit: "minute" },
    sourceKey: { amount: limits.sourceKeyHours, unit: "hour" },
    abuseSampling: { amount: limits.abuseSampleMinutes, unit: "minute" },
    abuseCounters: { amount: limits.abuseCountMinutes, unit: "minute" },
    abuseBlock: { amount: limits.abuseBlockMinutes, unit: "minute" },
    qaLoki: kept("questions_days"),
    accessLoki: kept("access_days"),
    prometheus: kept("metrics_days"),
  };
}
