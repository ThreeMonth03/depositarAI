import type { ReactNode } from "react";

import { inUnit } from "../duration";
import limits from "../generated/limits";
import {
  type Facts,
  mixed,
  onlySummarize,
  periodOfDays,
} from "../privacy/facts";
import type { SiteAnswers } from "../site-answer";

const keptFor = (days: number) => {
  const { amount, unit } = periodOfDays(days);
  return inUnit("en", amount, unit);
};

function processing(services: Facts["services"]) {
  if (services === null)
    return "Your question is processed on servers that this site manages. It isn’t sent to an outside AI service.";
  if (!services)
    return "This page can’t show at the moment where your question is processed, so please don’t enter personal data.";
  if (onlySummarize(services))
    return "Your question is processed on servers that this site manages. Only the AI summary is written by an outside AI service. This service may get your question, so please don’t enter personal data.";
  return `Your question may be sent to an outside ${mixed(services) ? "" : "AI "}service, so please don’t enter personal data.`;
}

export const siteAnswers: SiteAnswers = (
  site,
  { features, operator, days, services },
) => ({
  "help#usage": `This site searches the public datasets on ${site}, in English or Chinese. The files are on the source page of each dataset.`,
  "help#conditions":
    "You can write filters such as the period or the file format in your sentence, for example “since 2020, CSV only”. The period is the time that the data describes, not the day when it was uploaded.",
  "help#terms":
    "Searching is free, and you don’t need an account. How you may use the data depends on the licence of each dataset and file, so check the source page first.",
  "help#no-results": `This site searches only the public datasets on ${site}. If nothing fits, use fewer filters or a broader word.`,
  "help#contents":
    "When you see the results, you can ask what is in a dataset. The search only knows the beginning of some PDF files and the column names of some CSV files, so open the file to be sure.",
  "help#summary": features.ai_summary
    ? "The AI summary can be incomplete or wrong. The number after each sentence leads to the dataset below, so check it before you cite anything."
    : "This site has no AI summary.",
  "help#results":
    "When you see the results, select “Download and share” to save the list, export the citations or copy a link to the search.",
  "help#page":
    "Select “Earlier results” to see that list again. “Go back to this search” searches again and counts as one question. To print the page or make the text larger, use your browser’s own functions. The site doesn’t work without a network.",
  "help#limits": `One search allows up to ${String(limits.searchQuestions)} questions. Each change of a filter counts as one.`,
  "help#catalog": `${features.catalog_file ? "You can download the full catalog, without the data files. When it changes, the site writes a new file, usually at night. " : ""}Publishers update and correct their datasets, and this site shows them as they were at its last update.`,
  "privacy#records":
    "The site records your questions to improve the search, so please don’t enter personal data.",
  "privacy#deletion": days
    ? `Search records are kept for ${keptFor(days.questions)} and then deleted automatically. Only the people who maintain the site and its servers can read them. The log files of the services also keep a copy, for which there is no fixed time.`
    : "How long search records are kept depends on the settings of this site. Only the people who maintain the site and its servers can read them.",
  "privacy#processing": processing(services),
  "privacy#essentials": operator
    ? `This site is run by ${operator.name}.`
    : "This site doesn’t name who runs it.",
});

export const seePage = (page: ReactNode) => <> See {page}.</>;
