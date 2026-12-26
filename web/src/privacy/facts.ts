import type { TracePolicy } from "../api/endpoints";
import type { SiteFeatures } from "../site-features";
import { siteFeaturesOf } from "../site-features";

type Period = { amount: number; unit: string };
type Kept = Record<"questions" | "access" | "metrics", number>;

/** What the texts of the privacy page have to know about this site. */
export type Facts = {
  operator?: { name: string; email: string };
  /** Whether people can share a search now, and for how long it is kept. */
  sharing?: {
    unavailable?: "contact" | "other";
    days: number;
  };
  /**
   * What the logs contain. Without an answer, a text may claim neither that
   * they have the original words or addresses, nor that they don't.
   */
  keepsOriginals?: boolean;
  keepsAddresses?: boolean;
  /**
   * The days of the monitoring. A value of null means that the site has none,
   * and undefined that the website doesn't know the days. The two must look
   * different, or the page would claim that a site keeps nothing.
   */
  days: Kept | null | undefined;
  /**
   * Whether the monitoring has connection logs. They come from the public
   * entry, and those with addresses are still there after it was closed.
   */
  accessKept: boolean;
  /** Undefined if the website doesn't know. The site may claim neither then. */
  countsCountries?: boolean;
  /**
   * The work that services outside do. A value of null means that there is
   * none, and undefined that the website doesn't know.
   */
  services: Service[] | null | undefined;
  /** If false, the services are only those of the agents. */
  modelsKnown: boolean;
  /** The agents of this site, by the names that a visitor sees. */
  agents: Title[];
  features: SiteFeatures;
};

export type Title = { zh: string; en: string };

/**
 * What a service outside does for the site, and who runs it: "answer" is to
 * understand the question and to write the summary, which two services can
 * also share as "question" and "summary".
 */
export type Service = {
  work: "answer" | "question" | "summary" | "scope" | "agents";
  provider: string;
  /** Those that use the service, for the work "agents". */
  agents?: Title[];
};

/** Leave out the check by a service that gets all of it for another work. */
export const mentioned = (services: Service[]) =>
  services.filter(
    ({ work, provider }) =>
      work !== "scope" ||
      !services.some(
        (other) =>
          other.provider === provider &&
          (other.work === "answer" || other.work === "question"),
      ),
  );

/** Whether an agent uses one of them, which needn’t be an AI service. */
export const mixed = (services: Facts["services"]) =>
  !!services?.some(({ work }) => work === "agents");

/** A summary or an agent may never be asked about a particular message. */
export const maySend = (services: Service[]) =>
  services.every(({ work }) => work === "agents" || work === "summary");

/** Name each provider once. */
export const providers = (services: Service[]) => [
  ...new Set(services.map(({ provider }) => provider)),
];

/** Leave out the statistics that a site doesn't have. */
export function counted<T>(
  { days, countsCountries, features }: Facts,
  metrics: T,
  countries: T,
): T[] {
  if (days === null) return [];
  // Countries are counted from the requests at the public entry.
  if (!features.public_entry || countsCountries === false) return [metrics];
  return [metrics, countries];
}

/** Leave out what only a site with this feature has. */
const onlyWith =
  (feature: keyof SiteFeatures) =>
  <T>({ features }: Pick<Facts, "features">, part: T): T[] =>
    features[feature] ? [part] : [];
export const atEntry = onlyWith("public_entry");
export const ifShared = onlyWith("sharing");
export const ifSummarized = onlyWith("ai_summary");

/** Read the answer of the website, or null if there is none. */
export function readFacts(policy: TracePolicy | null): Facts {
  const records = policy?.records;
  const monitoring = records?.monitoring;
  return {
    operator: policy?.operator,
    sharing: policy ? readSharing(policy) : undefined,
    keepsOriginals: records?.raw_questions,
    keepsAddresses: records?.addresses,
    days: monitoring && {
      questions: monitoring.questions_days,
      access: monitoring.access_days,
      metrics: monitoring.metrics_days,
    },
    accessKept: readAccess(policy),
    // The monitoring also counts them from the logs with addresses.
    countsCountries: monitoring
      ? monitoring.countries || records.addresses
      : undefined,
    ...readServices(policy),
    agents: agentsOf(policy).map(({ title }) => title),
    features: siteFeaturesOf(policy),
  };
}

function readAccess(policy: TracePolicy | null) {
  const { monitoring, addresses } = policy?.records ?? {};
  const { public_entry } = siteFeaturesOf(policy);
  return monitoring !== null && (public_entry || addresses === true);
}

const agentsOf = (policy: TracePolicy | null) => policy?.agents ?? [];

function readServices(
  policy: TracePolicy | null,
): Pick<Facts, "services" | "modelsKnown"> {
  const modelsKnown =
    !!policy?.ai_services || !!siteFeaturesOf(policy).literal_search;
  const services = ofModels(policy);
  const users = agentsOf(policy);
  for (const provider of new Set(users.flatMap((user) => user.providers)))
    services.push({
      work: "agents",
      provider,
      agents: users
        .filter((user) => user.providers.includes(provider))
        .map(({ title }) => title),
    });
  if (services.length) return { services, modelsKnown };
  return { services: modelsKnown ? null : undefined, modelsKnown };
}

function ofModels(policy: TracePolicy | null): Service[] {
  if (!policy?.ai_services) return [];
  const { answer, scope, summary = answer } = policy.ai_services;
  const services: Service[] = [];
  const add = (work: Service["work"], provider: string | null) => {
    if (provider !== null) services.push({ work, provider });
  };
  const { ai_summary: hasSummary } = siteFeaturesOf(policy);
  if (hasSummary && summary === answer) add("answer", answer);
  else {
    add("question", answer);
    if (hasSummary) add("summary", summary);
  }
  add("scope", scope);
  return services;
}

function readSharing(policy: TracePolicy): Facts["sharing"] {
  const contact = policy.unavailable_reason === "deletion_contact_missing";
  return {
    unavailable: policy.available ? undefined : contact ? "contact" : "other",
    days: policy.retention_days,
  };
}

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
  if (years && !rest) return { amount: years, unit: "year" };
  if (rest % 30 === 0) return { amount: years * 12 + rest / 30, unit: "month" };
  return { amount: days, unit: "day" };
}
