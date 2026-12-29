import type { MouseEventHandler, ReactNode } from "react";
import { useState } from "react";

import searchSymbol from "./assets/search-symbol.svg?no-inline";
import searchSymbolDark from "./assets/search-symbol-dark.svg?no-inline";
import {
  getLocale,
  getLogo,
  getRequestedLocale,
  getSiteAddress,
  setLocale,
  useLocale,
  useMessages,
} from "./locale";

export function siteHref(path: string) {
  if (!getRequestedLocale()) return path;
  const url = new URL(path, location.origin);
  url.searchParams.set("lang", getLocale());
  return url.pathname + url.search + url.hash;
}

export function BrandMark({
  size = "small",
  nameId,
  onClick,
}: {
  size?: "large" | "small";
  nameId?: string;
  onClick?: MouseEventHandler<HTMLAnchorElement>;
}) {
  const m = useMessages();
  const [name, ai] = m.siteTitle.split(/(?<= )(AI)$/);
  const logo = getLogo();
  const mark = (
    <>
      <picture>
        {!logo && (
          <source
            media="(prefers-color-scheme: dark)"
            srcSet={searchSymbolDark}
          />
        )}
        <img src={logo ?? searchSymbol} alt="" width="64" height="64" />
      </picture>
      <span
        id={nameId}
        className={/\p{Script=Han}/u.test(name) ? undefined : "latin-wordmark"}
      >
        {name}
        {ai && <span className="brand-accent">{ai}</span>}
      </span>
    </>
  );
  return size === "large" ? (
    <span className="brand-mark brand-mark-large">{mark}</span>
  ) : (
    <a
      className="brand-mark wordmark"
      href={siteHref("/")}
      aria-label={m.homeLink}
      onClick={onClick}
    >
      {mark}
    </a>
  );
}

function LocaleToggle() {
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
        className="text-action locale-toggle"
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
        <span className="locale-error" role="alert">
          {messages.languageLoadFailed}
        </span>
      )}
    </>
  );
}

export function SiteHeader({
  children,
  hasBrand = true,
  returnToSearch,
  backToSearch = false,
  mainAction,
}: {
  children?: ReactNode;
  /** The home page shows the name large in its middle, and not here again. */
  hasBrand?: boolean;
  returnToSearch?: MouseEventHandler<HTMLAnchorElement>;
  backToSearch?: boolean;
  /** The solid button of the page. It stands at the end. */
  mainAction?: ReactNode;
}) {
  const m = useMessages();
  return (
    <header className="site-header">
      {hasBrand && <BrandMark onClick={returnToSearch} />}
      <div className="header-actions">
        {backToSearch && (
          <a
            className="text-action help-link"
            href={siteHref("/")}
            onClick={returnToSearch}
          >
            <span aria-hidden="true">←</span> {m.backToSearch}
          </a>
        )}
        {children}
        <LocaleToggle />
        {mainAction}
      </div>
    </header>
  );
}

const NewTab = () => <span aria-hidden="true"> ↗</span>;

/** Leaving the search page ends the search, so a link must not replace it. */
export const besideSearch = (hasSearch: boolean) =>
  hasSearch ? { target: "_blank", rel: "noopener" } : {};

export function SiteFooter({
  openHelp,
  hasSearch = false,
}: {
  openHelp?: MouseEventHandler<HTMLAnchorElement>;
  hasSearch?: boolean;
}) {
  const m = useMessages();
  return (
    <footer className="site-footer">
      <a
        href={siteHref("/help")}
        onClick={openHelp}
        {...besideSearch(hasSearch && !openHelp)}
      >
        {m.help}
        {hasSearch && !openHelp && <NewTab />}
      </a>
      <span aria-hidden="true">·</span>
      <a href={siteHref("/privacy")} {...besideSearch(hasSearch)}>
        {m.privacyTitle}
        {hasSearch && <NewTab />}
      </a>
      <span aria-hidden="true">·</span>
      <a
        className="explore"
        href={getSiteAddress()}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={m.exploreNewTab}
      >
        {m.explorePrefix}
        {m.siteName}
        <NewTab />
      </a>
    </footer>
  );
}
