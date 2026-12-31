import type { MouseEvent, MouseEventHandler, ReactNode } from "react";
import { useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { FindableGroup } from "./findable-group";
import { useLocale, useMessages } from "./locale";
import { PageLanguage } from "./page-parts";
import { followHere } from "./plain-click";
import { SiteFooter, SiteHeader, siteHref } from "./site-chrome";

export type Section = { id: string; heading: string; content: ReactNode };

export type PageGroup = {
  label: string;
  /** The first section gives the group its address. */
  sections: readonly Section[];
  /** Addresses of sections that belong here, but that this site may not have. */
  otherAddresses?: readonly string[];
};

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
  isHelp = false,
  groups,
  hasSearch,
  returnToSearch,
}: {
  title: string;
  isHelp?: boolean;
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
    window.addEventListener("popstate", followAddress);
    return () => {
      window.removeEventListener("popstate", followAddress);
    };
  }, []);

  function openFoundGroup(id: string) {
    history.replaceState(history.state, "", `#${id}`);
    setHash(location.hash);
  }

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

  // On its own page, the link opens the first tab. It loads nothing, because a
  // search can still wait behind Help.
  const help = isHelp
    ? {
        href: siteHref(`/help#${groups[0].sections[0].id}`),
        "aria-current": "page" as const,
        onClick: (event: MouseEvent<HTMLAnchorElement>) => {
          openGroup(event, !current);
        },
      }
    : undefined;
  return (
    <div className="app-shell">
      <SiteHeader backToSearch returnToSearch={returnToSearch} help={help} />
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
            {groups.map(({ label, sections }, index) => (
              <FindableGroup
                key={sections[0].id}
                open={index === current}
                onFound={() => {
                  openFoundGroup(sections[0].id);
                }}
              >
                {sections.map(({ id, heading: name, content }) => (
                  <section aria-labelledby={id} key={id}>
                    <h2
                      id={id}
                      tabIndex={-1}
                      className={name === label ? "named-by-tab" : undefined}
                    >
                      {name}
                    </h2>
                    {content}
                  </section>
                ))}
              </FindableGroup>
            ))}
          </PageLanguage>
        </div>
      </main>
      <SiteFooter hasSearch={hasSearch} />
    </div>
  );
}
