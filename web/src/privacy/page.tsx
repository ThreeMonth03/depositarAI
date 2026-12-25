import { useEffect, useLayoutEffect, useState } from "react";

import type { TracePolicy } from "../api/endpoints";
import { requestTracePolicy } from "../api/endpoints";
import { useLocale, useMessages } from "../locale";
import { TabbedPage } from "../tabbed-page";
import { english } from "./en";
import { readFacts } from "./facts";
import { privacyPage } from "./outline";
import { chinese } from "./zh-tw";

const LONGEST_WAIT_MS = 2000;

export default function PrivacyPage() {
  const locale = useLocale();
  const m = useMessages();
  const [policy, setPolicy] = useState<TracePolicy | null>();

  useEffect(() => {
    let active = true;
    const show = (answer: TracePolicy | null) => {
      if (active) setPolicy(answer);
    };
    // A late answer still replaces the page that says what is missing.
    const timer = setTimeout(() => {
      setPolicy((answer) => answer ?? null);
    }, LONGEST_WAIT_MS);
    void requestTracePolicy()
      .then(show, () => {
        show(null);
      })
      .finally(() => {
        clearTimeout(timer);
      });
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, []);

  useLayoutEffect(() => {
    document.documentElement.lang = locale;
    document.title = `${m.privacyTitle} | ${m.siteTitle}`;
  }, [locale, m.privacyTitle, m.siteTitle]);

  // Sentences depend on the settings of the site, so none is shown and then
  // replaced.
  if (policy === undefined) return null;
  const texts = locale === "en" ? english : chinese;
  return (
    <TabbedPage
      title={m.privacyTitle}
      groups={privacyPage(texts, readFacts(policy))}
    />
  );
}
