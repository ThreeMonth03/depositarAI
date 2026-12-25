import type { Features } from "../features";
import choices from "../generated/choices";
import type { PageGroup } from "../tabbed-page";

/** What the texts of Help have to know about this site and this search. */
export type HelpFacts = {
  site: string;
  /** The day that a search takes as today, already written as a date. */
  clock?: string;
  /** How many questions a visitor has. The private entry counts none. */
  allowance?: { turns: number; seconds: number };
};

/** Help in one language. */
export type HelpPage = (facts: HelpFacts) => PageGroup[];

/** Leave out what Help says about the parts that this site lacks. */
export const helpFor = (
  { ai_summary, catalog_file }: Features,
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
export function wholeUnits(seconds: number) {
  for (const [unit, size] of [
    ["hour", 3600],
    ["minute", 60],
  ] as const)
    if (seconds % size === 0) return { amount: seconds / size, unit };
  return { amount: seconds, unit: "second" as const };
}

export const catalogAddress = "/catalog.sqlite.gz";
export const skillAddress =
  "https://github.com/ThreeMonth03/depositarAI/blob/main/skills/ckan-catalog/SKILL.md";
