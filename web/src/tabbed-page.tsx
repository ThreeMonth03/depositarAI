import type { MouseEvent, MouseEventHandler, ReactNode } from "react";
import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { useLocale, useMessages } from "./locale";
import { PageLanguage } from "./page-parts";
import { SiteFooter, SiteHeader } from "./site-chrome";

export type Section = { id: string; heading: string; content: ReactNode };

export type PageGroup = {
  label: string;
  /** The first section gives the group its address. */
  sections: readonly Section[];
  /** Addresses of sections that belong here, but that this site may not have. */
  otherAddresses?: readonly string[];
};

/** Take over a plain click, and leave clicks that open a new tab alone. */
export function followHere(event: MouseEvent<HTMLAnchorElement>) {
  if (
    event.button ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  )
    return false;
  event.preventDefault();
  return true;
}

/** Count the history entries that the tabs added since the page was opened. */
export function tabSteps() {
  const state = history.state as { tabSteps?: number } | null;
  return state?.tabSteps ?? 0;
}

/**
 * Show a title, tabs and one group of sections at a time.
 *
 * The address decides which group is open. It can name any section, so links
 * to a section keep working when the section moves to another group.
 */
export function TabbedPage({
  title,
  groups,
  hasSearch,
  returnToSearch,
}: {
  title: string;
  groups: readonly PageGroup[];
  hasSearch?: boolean;
  returnToSearch?: MouseEventHandler<HTMLAnchorElement>;
}) {
  const m = useMessages();
  const locale = useLocale();
  const heading = useRef<HTMLHeadingElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const [hash, setHash] = useState(location.hash);
  const current = Math.max(
    groups.findIndex(({ sections, otherAddresses = [] }) =>
      [...sections.map(({ id }) => id), ...otherAddresses].includes(
        hash.slice(1),
      ),
    ),
    0,
  );

  useLayoutEffect(() => {
    // React writes `hidden` as a boolean. This value lets the browser's text
    // search look into closed groups. Older browsers just keep them hidden.
    for (const group of card.current?.children ?? [])
      if (group.hasAttribute("hidden"))
        group.setAttribute("hidden", "until-found");
  }, [current]);

  const shown = groups
    .flatMap(({ sections }) => sections.map(({ id }) => id))
    .join();
  useLayoutEffect(() => {
    // A late answer of the website can remove the heading with the focus.
    if (document.activeElement === document.body) heading.current?.focus();
  }, [shown]);

  useLayoutEffect(() => {
    // Only the address that opened the page moves the focus.
    const addressed = document.getElementById(location.hash.slice(1));
    const target = card.current?.contains(addressed)
      ? addressed
      : heading.current;
    target?.scrollIntoView();
    target?.focus({ preventScroll: true });
  }, []);

  useLayoutEffect(() => {
    // Listen before the page is painted, or a quick change of the address is
    // lost. Render at once: the browser restores the scroll position or looks
    // for the text right after these events.
    const followAddress = () => {
      flushSync(() => {
        setHash(location.hash);
      });
    };
    const openFoundGroup = (event: Event) => {
      const found = (event.target as Element).querySelector("h2");
      if (!found) return;
      history.replaceState(history.state, "", `#${found.id}`);
      followAddress();
    };
    const element = card.current;
    window.addEventListener("popstate", followAddress);
    element?.addEventListener("beforematch", openFoundGroup);
    return () => {
      window.removeEventListener("popstate", followAddress);
      element?.removeEventListener("beforematch", openFoundGroup);
    };
  }, []);

  function openGroup(event: MouseEvent<HTMLAnchorElement>, isOpen: boolean) {
    if (!followHere(event)) return;
    const address = event.currentTarget.hash;
    if (isOpen) history.replaceState(history.state, "", address);
    else
      history.pushState(
        { ...(history.state as object | null), tabSteps: tabSteps() + 1 },
        "",
        address,
      );
    setHash(address);
  }

  return (
    <div className="app-shell">
      <SiteHeader backToSearch returnToSearch={returnToSearch} />
      <main className="tabbed-page" aria-labelledby="page-title">
        <h1 id="page-title" tabIndex={-1} ref={heading}>
          {title}
        </h1>
        <nav className="page-tabs" aria-label={m.pageTopics}>
          {groups.map(({ label, sections: [first] }, index) => (
            <a
              key={first.id}
              href={`#${first.id}`}
              aria-current={index === current ? "location" : undefined}
              onClick={(event) => {
                openGroup(event, index === current);
              }}
            >
              {label}
            </a>
          ))}
        </nav>
        <div className="page-card" ref={card}>
          <PageLanguage value={locale}>
            {groups.map(({ sections }, index) => (
              <div key={sections[0].id} hidden={index !== current}>
                {sections.map(({ id, heading: name, content }) => (
                  <section aria-labelledby={id} key={id}>
                    <h2 id={id} tabIndex={-1}>
                      {name}
                    </h2>
                    {content}
                  </section>
                ))}
              </div>
            ))}
          </PageLanguage>
        </div>
      </main>
      <SiteFooter hasSearch={hasSearch} />
    </div>
  );
}
