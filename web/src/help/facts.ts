import choices from "../generated/choices";
import type { SiteFeatures } from "../site-features";
import type { PageGroup } from "../tabbed-page";
import type * as zhTW from "./zh-tw";

/** What the texts of Help have to know about this site and this search. */
export type HelpFacts = {
  site: string;
  literal?: boolean;
  example?: string;
  usesTaiwan: boolean;
  /** Whether a search is open in this tab. */
  hasSearch?: boolean;
  /** The day that a search takes as today, already written as a date. */
  clock?: string;
  /** How many questions a visitor has. The private entry counts none. */
  allowance?: { turns: number; seconds: number };
};

/** The sections of Help in their order. The texts come from one language. */
export const helpPage = (texts: typeof zhTW, facts: HelpFacts): PageGroup[] => {
  const { site, literal, usesTaiwan, clock, allowance } = facts;
  return [
    {
      label: texts.labels.find,
      sections: [
        texts.usage(facts),
        ...(literal ? [] : [texts.conditions(usesTaiwan, clock)]),
        texts.noResults(site, literal),
        ...(literal ? [] : [texts.contents]),
        texts.summary,
        texts.results(literal),
        texts.page,
        texts.terms(literal),
        texts.searchLimits(allowance),
      ],
    },
    { label: texts.labels.catalog, sections: [texts.catalog(site)] },
  ];
};

/** Leave out what Help says about the parts that this site lacks. */
export const helpFor = (
  { ai_summary, catalog_file }: SiteFeatures,
  groups: PageGroup[],
) =>
  groups
    .map((group) => ({
      ...group,
      sections: group.sections.filter(
        ({ id }) =>
          (ai_summary || id !== "summary") &&
          (catalog_file || id !== "catalog"),
      ),
    }))
    .filter(({ sections }) => sections.length);

type Texts = Record<
  "catalogNames" | "examples",
  Partial<Record<string, string>>
>;
const examplesIn = ({ catalogNames, examples }: Texts) =>
  Object.entries(examples).map(([field, text]) => [catalogNames[field], text]);

/** The choices of the filter bar, so that Help knows a new one by itself. */
export const choiceTexts = {
  zh: {
    examples: examplesIn(choices.zh),
    names: new Intl.ListFormat("zh-TW", { type: "conjunction" }).format(
      Object.values(choices.zh.catalogNames),
    ),
  },
  en: {
    examples: examplesIn(choices.en),
    names: new Intl.ListFormat("en-GB", { type: "disjunction" }).format(
      Object.values(choices.en.catalogNames).map((name) => name.toLowerCase()),
    ),
  },
};

/** Split a period into its largest whole unit, such as 7200 into 2 hours. */
export function largestUnit(seconds: number) {
  for (const [unit, size] of [
    ["hour", 3600],
    ["minute", 60],
  ] as const)
    if (seconds % size === 0) return { amount: seconds / size, unit };
  return { amount: seconds, unit: "second" as const };
}

/** Where the files stand that Help offers. */
export const address = {
  catalog: "/catalog.sqlite.gz",
  program: "/skills/ckan-catalog/catalog.py",
  skill: "/skills/ckan-catalog/SKILL.md",
};
