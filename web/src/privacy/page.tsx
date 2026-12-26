import { useEffect, useLayoutEffect, useState } from "react";

import type { TracePolicy } from "../api/endpoints";
import { requestTracePolicy } from "../api/endpoints";
import { setSite, useLocale, useMessages } from "../locale";
import { siteFeaturesOf } from "../site-features";
import { TabbedPage } from "../tabbed-page";
import { english } from "./en";
import { readFacts } from "./facts";
import { privacyPage } from "./outline";
import { chinese } from "./zh-tw";

const LONGEST_WAIT_MS = 2000;
const RECHECK_MS = 60_000;

export default function PrivacyPage() {
  const locale = useLocale();
  const m = useMessages();
  const [policy, setPolicy] = useState<TracePolicy | null>();

  useEffect(() => {
    let current: AbortController | undefined;
    let timer: ReturnType<typeof setTimeout>;

    function stop() {
      current?.abort();
      clearTimeout(timer);
    }

    function refresh() {
      stop();
      if (document.hidden) return;
      const request = new AbortController();
      current = request;
      // A late answer still replaces the page that says what is missing.
      timer = setTimeout(() => {
        setPolicy(null);
      }, LONGEST_WAIT_MS);
      void requestTracePolicy(request.signal)
        .then(
          (answer) => {
            if (request.signal.aborted) return;
            setSite(answer.site, siteFeaturesOf(answer).literal_search);
            setPolicy(answer);
          },
          () => {
            if (!request.signal.aborted) setPolicy(null);
          },
        )
        .finally(() => {
          if (request.signal.aborted) return;
          clearTimeout(timer);
          timer = setTimeout(refresh, RECHECK_MS);
        });
    }

    function restored(event: PageTransitionEvent) {
      if (event.persisted) refresh();
    }

    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("pageshow", restored);
    refresh();
    return () => {
      stop();
      window.removeEventListener("pageshow", restored);
      document.removeEventListener("visibilitychange", refresh);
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
