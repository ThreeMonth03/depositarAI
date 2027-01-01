import type { MouseEventHandler } from "react";

import type { TracePolicy } from "./api/endpoints";
import type { AboutSite } from "./generated/public-types";
import { useMessages } from "./locale";
import { besideSearch, NewTab } from "./new-tab";
import { type Facts, readFacts } from "./privacy/facts";
import { siteHref } from "./site-chrome";

/** One short answer for each section. The page has the rest. */
export type SiteAnswers = (
  site: string,
  facts: Facts,
) => Record<AboutSite, string>;

/** What a link to the pages about this site needs. */
export type SitePages = {
  policy?: TracePolicy;
  openHelp: MouseEventHandler<HTMLAnchorElement>;
};

/** A site can lack a part, and its pages then have no section about it. */
function isExplained(about: AboutSite, { features, operator }: Facts) {
  if (about === "help#summary") return features.ai_summary;
  if (about === "help#catalog") return features.catalog_file;
  return about !== "privacy#essentials" || !!operator;
}

/** Answer a question about the site itself, and name the page with the rest. */
export function SiteAnswer({
  about,
  otherwise,
  policy,
  openHelp,
}: SitePages & {
  about: AboutSite;
  /** For a section that only a newer version of this page knows. */
  otherwise: string;
}) {
  const m = useMessages();
  const facts = readFacts(policy ?? null);
  const answers: Partial<Record<string, string>> = m.siteAnswers(facts);
  const link = about.startsWith("help") ? (
    <a href={siteHref(`/${about}`)} onClick={openHelp}>
      {m.help}
    </a>
  ) : (
    <a href={siteHref(`/${about}`)} {...besideSearch(true)}>
      {m.privacyTitle}
      <NewTab />
    </a>
  );
  const answer = answers[about];
  return (
    <p className="message-text">
      {answer ?? otherwise}
      {answer && isExplained(about, facts) && m.seePage(link)}
    </p>
  );
}
