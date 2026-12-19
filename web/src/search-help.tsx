import type { MouseEvent } from "react";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { Access } from "./api/endpoints";
import searchSymbol from "./assets/search-symbol.svg?no-inline";
import searchSymbolDark from "./assets/search-symbol-dark.svg?no-inline";
import { setLocale, useLocale, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

export function BrandMark({
  size = "small",
  nameId,
  onClick,
}: {
  size?: "large" | "small";
  nameId?: string;
  onClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const m = useMessages();
  return (
    <a
      className={`brand-mark ${size === "large" ? "brand-mark-large" : "wordmark"}`}
      href="/"
      aria-label={m.homeLink}
      onClick={onClick}
    >
      <picture>
        <source
          media="(prefers-color-scheme: dark)"
          srcSet={searchSymbolDark}
        />
        <img src={searchSymbol} alt="" width="64" height="64" />
      </picture>
      <span id={nameId}>
        depositar <span className="brand-accent">AI</span>
      </span>
    </a>
  );
}

export function LocaleToggle() {
  const locale = useLocale();
  const messages = useMessages();
  const targetLocale = locale === "zh-TW" ? "en" : "zh-TW";
  const toChinese = targetLocale === "zh-TW";
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function switchLanguage() {
    if (busy) return;
    setBusy(true);
    setFailed(false);
    try {
      await setLocale(targetLocale);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        className="locale-toggle"
        aria-label={toChinese ? messages.languageSwitch : undefined}
        title={toChinese ? undefined : messages.languageSwitch}
        aria-busy={busy || undefined}
        onClick={() => void switchLanguage()}
      >
        <span lang={toChinese ? "zh-Hant-TW" : "en"}>
          {messages.languageTarget}
        </span>
      </button>
      {failed && (
        <span className="sr-only" role="alert">
          {messages.languageLoadFailed}
        </span>
      )}
    </>
  );
}

const helpPath = "/help";
const mobileHelpQuery = "(max-width: 42rem)";
const chapters = [
  "usage",
  "conditions",
  "limits",
  "privacy",
  "test-records",
] as const;
type ChapterId = (typeof chapters)[number];

function followHere(event: MouseEvent<HTMLAnchorElement>) {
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

export function useHelpNavigation() {
  const m = useMessages();
  const [showHelp, setShowHelp] = useState(location.pathname === helpPath);
  const searchScroll = useRef(0);
  const helpLink = useRef<HTMLAnchorElement>(null);
  const previousView = useRef(showHelp);
  const searchRestoration = useRef(history.scrollRestoration);
  const pointerNavigation = useRef(false);

  const focusDestination = useCallback((target: HTMLElement | null) => {
    const fromPointer = pointerNavigation.current;
    pointerNavigation.current = false;
    if (!target) return;
    // Hiding the old view can drop focus before the browser transfers it.
    if (fromPointer) {
      target.classList.add("pointer-navigation-focus");
      target.addEventListener(
        "blur",
        () => target.classList.remove("pointer-navigation-focus"),
        { once: true },
      );
    }
    target.focus({ preventScroll: true });
  }, []);

  useLayoutEffect(() => {
    const syncView = () => {
      const nextView = location.pathname === helpPath;
      if (nextView === previousView.current) return;
      if (nextView) searchScroll.current = window.scrollY;
      // Keep the search layout in place when the browser restores its entry.
      flushSync(() => setShowHelp(nextView));
    };
    window.addEventListener("popstate", syncView);
    return () => window.removeEventListener("popstate", syncView);
  }, []);

  useLayoutEffect(() => {
    document.title = showHelp ? m.helpTitle : "depositar AI";
    if (showHelp) history.scrollRestoration = "manual";
    if (previousView.current && !showHelp) {
      focusDestination(helpLink.current);
      window.scrollTo(0, searchScroll.current);
    }
    previousView.current = showHelp;
  }, [showHelp, focusDestination, m.helpTitle]);

  function openHelp(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    pointerNavigation.current = event.detail > 0;
    searchScroll.current = window.scrollY;
    history.pushState({ fromSearch: true }, "", helpPath);
    setShowHelp(true);
  }

  function returnToSearch(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    pointerNavigation.current = event.detail > 0;
    if (history.state?.fromSearch === true)
      history.go(-1 - (history.state.chapterSteps ?? 0));
    else {
      history.replaceState(null, "", "/");
      history.scrollRestoration = searchRestoration.current;
      setShowHelp(false);
    }
  }

  return {
    showHelp,
    helpPath,
    helpLink,
    openHelp,
    returnToSearch,
    focusDestination,
  };
}

function currentChapter() {
  return chapters.find((id) => location.hash === `#${id}`);
}

function guestAllowance(access: Access | null, m: Messages) {
  if (access?.mode !== "anonymous") return null;
  const { turns, window_seconds: seconds } = access.limits;
  return turns === null || seconds === null ? null : (
    <p>{m.guestAllowance(turns, seconds)}</p>
  );
}

export function SearchHelp({
  clock,
  access,
  returnToSearch,
  focusDestination,
}: {
  clock: string;
  access: Access | null;
  returnToSearch: (event: MouseEvent<HTMLAnchorElement>) => void;
  focusDestination: (target: HTMLElement | null) => void;
}) {
  const m = useMessages();
  const title = useRef<HTMLHeadingElement>(null);
  const sections = useRef<HTMLDivElement>(null);
  const selected = useRef<{ id: ChapterId; scrollY: number } | null>(null);
  const [chapter, setChapter] = useState(() => currentChapter() ?? chapters[0]);

  function scrollToChapter(id: ChapterId) {
    const heading = document.getElementById(id);
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView();
    selected.current = { id, scrollY: window.scrollY };
  }

  useLayoutEffect(() => {
    const mobile = window.matchMedia(mobileHelpQuery);
    const initialChapter = currentChapter();
    if (initialChapter) {
      if (mobile.matches) scrollToChapter(initialChapter);
      else
        document.getElementById(initialChapter)?.focus({ preventScroll: true });
    } else {
      focusDestination(title.current);
      window.scrollTo(0, 0);
    }

    const syncChapter = () => {
      if (location.pathname !== helpPath) return;
      const id = currentChapter();
      if (mobile.matches && id) scrollToChapter(id);
      else selected.current = null;
      setChapter(id ?? chapters[0]);
    };
    const updateChapter = () => {
      if (!mobile.matches) return;
      const target = selected.current;
      if (target?.scrollY === window.scrollY) {
        const heading = document.getElementById(target.id);
        const top = heading?.getBoundingClientRect().top;
        if (top !== undefined && top >= 0 && top < window.innerHeight) return;
      }
      selected.current = null;
      const readingLine = Math.min(window.innerHeight / 3, 144);
      let visible: ChapterId = chapters[0];
      for (const id of chapters) {
        const heading = document.getElementById(id);
        if (heading && heading.getBoundingClientRect().top <= readingLine)
          visible = id;
      }
      if (
        window.scrollY > 0 &&
        Math.ceil(window.scrollY + window.innerHeight) >=
          document.documentElement.scrollHeight
      )
        visible = chapters[chapters.length - 1];
      setChapter(visible);
    };
    const observer = new ResizeObserver(updateChapter);
    if (sections.current) observer.observe(sections.current);
    window.addEventListener("scroll", updateChapter, { passive: true });
    window.addEventListener("resize", updateChapter);
    window.addEventListener("popstate", syncChapter);
    mobile.addEventListener("change", syncChapter);
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", updateChapter);
      window.removeEventListener("resize", updateChapter);
      window.removeEventListener("popstate", syncChapter);
      mobile.removeEventListener("change", syncChapter);
    };
  }, [focusDestination]);

  const content = {
    usage: (
      <>
        <p>{m.helpQuery}</p>
        <p>{m.helpCitations}</p>
        <p>{m.helpRefine}</p>
        <p>{m.helpDownload}</p>
      </>
    ),
    conditions: (
      <>
        <p>{m.helpDates}</p>
        <p>{m.helpScope}</p>
        <p>{m.helpLunar}</p>
        {clock && <p className="help-note">{m.helpClock(clock)}</p>}
      </>
    ),
    limits: (
      <>
        <p>{m.helpNewSearch}</p>
        <p>{m.helpSession}</p>
        {guestAllowance(access, m)}
      </>
    ),
    privacy: (
      <>
        <p>{m.helpIndexedData}</p>
        <p>{m.helpPrivacyDetails}</p>
        <p>
          <a className="help-link" href="/privacy">
            {m.privacyTitle}
          </a>
        </p>
      </>
    ),
    "test-records": (
      <>
        <p>{m.helpOptIn}</p>
        <p>{m.helpWithdraw}</p>
      </>
    ),
  };

  return (
    <div className="app-shell">
      <header className="help-header">
        <BrandMark onClick={returnToSearch} />
        <div className="help-actions">
          <LocaleToggle />
          <a className="help-link" href="/" onClick={returnToSearch}>
            <span aria-hidden="true">←</span> {m.backToSearch}
          </a>
        </div>
      </header>
      <main className="help-page" aria-labelledby="help-title">
        <h1 id="help-title" tabIndex={-1} ref={title}>
          {m.help}
        </h1>
        <div className="help-layout">
          <nav className="help-nav" aria-label={m.helpChaptersLabel}>
            {chapters.map((id) => (
              <a
                key={id}
                href={`#${id}`}
                aria-current={chapter === id ? "location" : undefined}
                onClick={(event) => {
                  if (!followHere(event)) return;
                  const hash = `#${id}`;
                  if (window.matchMedia(mobileHelpQuery).matches) {
                    history.replaceState(history.state, "", hash);
                    scrollToChapter(id);
                    setChapter(id);
                    return;
                  }
                  if (location.hash !== hash) {
                    const state = history.state;
                    // The return link skips all help entries opened from search.
                    history.pushState(
                      {
                        ...state,
                        chapterSteps: (state?.chapterSteps ?? 0) + 1,
                      },
                      "",
                      hash,
                    );
                  }
                  setChapter(id);
                }}
              >
                {m.helpChapters[id]}
              </a>
            ))}
          </nav>
          <div className="help-content" ref={sections}>
            {chapters.map((id) => (
              <section
                aria-labelledby={id}
                data-current={chapter === id}
                key={id}
              >
                <h2 id={id} tabIndex={-1}>
                  {m.helpChapters[id]}
                </h2>
                {content[id]}
              </section>
            ))}
          </div>
        </div>
      </main>
    </div>
  );
}
