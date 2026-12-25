import type { PageGroup, Section } from "../tabbed-page";
import type { Facts } from "./facts";
import { atEntry, counted, ifShared } from "./facts";

type Text = (facts: Facts) => Section;

/** All sections in one language. */
export type Texts = {
  tabs: { essentials: string; sharing: string; allData: string };
  operator: (operator: NonNullable<Facts["operator"]>) => Section;
  records: Text;
  deletion: Text;
  connection: Text;
  processing: Text;
  sharing: Text;
  allData: Text;
  searchEvents: Text;
  activeSearch: Text;
  services: Text;
  searchLinks: Section;
  cookies: Section;
  quotas: () => Section;
  accessLogs: Text;
  abuse: Text;
  logFiles: Text;
  metrics: Text;
  countries: Text;
};

/** Choose the sections for this site, so that both languages have the same. */
export function privacyPage(texts: Texts, facts: Facts): PageGroup[] {
  return [
    {
      label: texts.tabs.essentials,
      sections: [
        ...(facts.operator ? [texts.operator(facts.operator)] : []),
        texts.records(facts),
        texts.deletion(facts),
        ...atEntry(facts, texts.connection(facts)),
        texts.processing(facts),
      ],
    },
    ...ifShared(facts, {
      label: texts.tabs.sharing,
      sections: [texts.sharing(facts)],
    }),
    {
      label: texts.tabs.allData,
      // Not every site has these sections, but old links name them.
      otherAddresses: [
        "ai-services",
        "cookies",
        "quotas",
        "abuse-audit",
        "metrics",
        "country-counts",
      ],
      sections: [
        texts.allData(facts),
        texts.searchEvents(facts),
        texts.activeSearch(facts),
        ...(facts.services === null ? [] : [texts.services(facts)]),
        texts.searchLinks,
        ...atEntry(facts, texts.cookies),
        ...atEntry(facts, texts.quotas()),
        texts.accessLogs(facts),
        ...atEntry(facts, texts.abuse(facts)),
        texts.logFiles(facts),
        ...counted(facts, texts.metrics(facts), texts.countries(facts)),
      ],
    },
  ];
}
