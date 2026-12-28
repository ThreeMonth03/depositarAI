import type { ReactNode } from "react";

import { inUnit } from "../duration";
import { traceRetentionPeriod, useLocale, useMessages } from "../locale";
import { Table, Value } from "../page-parts";
import type { Facts, Service, Title } from "./facts";
import { mentioned, periodOfDays } from "./facts";

/** What only some readers need. It opens in print and for a text search. */
export function Details({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <details className="page-details">
      <summary>{label}</summary>
      <div>{children}</div>
    </details>
  );
}

/** How long the monitoring keeps something, with the exact days if wanted. */
export function Period({
  of: name,
  days,
  exact,
}: {
  of: string;
  days: number;
  exact?: boolean;
}) {
  const locale = useLocale();
  const { amount, unit } = periodOfDays(days);
  const period = inUnit(locale, amount, unit);
  const inDays = inUnit(locale, days, "day");
  const both = locale === "en" ? ` (${inDays})` : `，即 ${inDays}`;
  return (
    <Value name={`days.${name}`}>
      {period}
      {exact && unit !== "day" && both}
    </Value>
  );
}

/** Make the cells of the table that say how long the monitoring keeps data. */
export function monitoringPeriods(
  { days, accessKept }: Facts,
  elsewhere: ReactNode,
  unknown: string,
) {
  return (name: keyof NonNullable<Facts["days"]>) => {
    const here = name === "access" && !accessKept ? null : days;
    return here ? (
      <Period of={name} days={here[name]} />
    ) : (
      <>{here === null ? elsewhere : unknown}</>
    );
  };
}

/** How long a shared record is kept. */
export function SharedDays({ days }: { days: number }) {
  return (
    <Value name="sharedRecordDays">
      {traceRetentionPeriod(useLocale(), days)}
    </Value>
  );
}

export function Mail({ address }: { address: string }) {
  return <a href={`mailto:${address}`}>{address}</a>;
}

export type Work = {
  /** What the service is used for, and what it gets, in a sentence. */
  use: string;
  gets: string;
  /** The same in the table, which lists exactly what is sent. */
  purpose: string;
  sent: string;
};
type Outside = {
  services: Service[];
  /** The words of one language for each work that a service can do. */
  words: {
    /** What stays on our servers, without the summary and with it. */
    search: string;
    searchAndSummary: string;
    inShort: (provider: string, work: Work) => string;
    works: Record<Exclude<Service["work"], "agents">, Work>;
    agents: {
      inShort: (provider: string, agents: Title[]) => string;
      purpose: (agents: Title[]) => string;
      sent: string;
    };
  };
};

/** Say for each service outside what it does and gets. */
export function OutsideInShort({
  services,
  words,
  features,
  modelsKnown,
}: Outside & Pick<Facts, "features" | "modelsKnown">) {
  const summaryHere =
    features.ai_summary &&
    !services.some(({ work }) => work === "answer" || work === "summary");
  return mentioned(services).map(({ work, provider, agents = [] }, index) => (
    <p key={`${work} ${provider}`} data-promise="outside-service">
      {modelsKnown &&
        index === 0 &&
        (summaryHere ? words.searchAndSummary : words.search)}
      {work === "agents"
        ? words.agents.inShort(provider, agents)
        : words.inShort(provider, words.works[work])}
    </p>
  ));
}

/** List exactly what is sent, for each work that a service outside does. */
export const SentOutside = ({
  head,
  services,
  words,
}: Outside & { head: string[] }) => (
  <Table
    head={head}
    rows={services.map(({ work, provider, agents = [] }) => {
      if (work === "agents") {
        const { purpose, sent } = words.agents;
        return [purpose(agents), provider, sent];
      }
      const { purpose, sent } = words.works[work];
      return [purpose, provider, sent];
    })}
  />
);

export function List({ items }: { items: readonly string[] }) {
  return (
    <ul>
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

/** Say what we record, and whether a record leads to an IP address. */
export function RecordsAndAddresses({
  facts: { keepsAddresses },
  recorded,
  withoutAddresses,
  withAddresses,
}: {
  facts: Facts;
  recorded: string;
  withoutAddresses: string;
  withAddresses: ReactNode;
}) {
  if (keepsAddresses === false)
    return (
      <p data-promise="records-without-account">
        {recorded}
        {withoutAddresses}
      </p>
    );
  // Without an answer from the server, the page claims neither.
  return (
    <p data-promise="records-can-lead-to-address">
      {recorded}
      {keepsAddresses && withAddresses}
    </p>
  );
}

/** Say when we delete a single record, and how to ask for it. */
export function DeletionOnRequest({
  facts: { keepsAddresses, operator },
  reason,
  request,
}: {
  facts: Facts;
  reason: string;
  request: (address: ReactNode) => ReactNode;
}) {
  // With addresses in the logs, we could find out whose record it is.
  const nobodyKnown = keepsAddresses === false;
  if (!nobodyKnown && !operator) return null;
  return (
    <p data-promise="deletion-on-request">
      {nobodyKnown && reason}
      {operator && request(<Mail address={operator.email} />)}
    </p>
  );
}

/** Why nobody can share a search now, in the words of the search page. */
export function NoSharing({
  reason,
}: {
  reason: NonNullable<Facts["sharing"]>["unavailable"];
}) {
  const m = useMessages();
  if (!reason) return null;
  return (
    <p data-promise="sharing-is-off">
      {reason === "contact"
        ? m.traceDeletionContactMissing
        : m.traceUnavailable}
    </p>
  );
}
