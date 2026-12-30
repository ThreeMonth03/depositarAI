import type { ComponentProps } from "react";
import { useId, useRef, useState } from "react";

import type { Card } from "./api/endpoints";
import { useCopy } from "./clipboard";
import { CopyByHand } from "./copy-text";
import { useMessages } from "./locale";
import { closePanel, PopupPanel } from "./popup-panel";
import type { ExpiryWarning } from "./search/expiry";
import type { ResultExportSnapshot } from "./search/export";
import {
  downloadFile,
  ResultExportError,
  serializeCitations,
  serializeResultExport,
  summaryText,
} from "./search/export";
import type { OverviewView } from "./search/messages";
import { linkToSearch } from "./search/question-link";
import type { SearchLink } from "./search/search-link";

function expiryMessage(
  m: ReturnType<typeof useMessages>,
  { extended, exhausted }: ExpiryWarning,
  canDownload: boolean,
) {
  const notice = extended ? m.extensionGranted : m.resultsExpiring;
  if (!exhausted) return notice;
  const download = !extended && canDownload ? m.downloadBeforeExpiry : "";
  return [notice, m.extensionLimit, download].filter(Boolean).join(" ");
}

export function ExpiryNotice({
  expiring,
  openMenu,
}: {
  expiring?: ExpiryWarning;
  openMenu?: () => void;
}) {
  const m = useMessages();
  if (!expiring) return null;
  return (
    <div
      className={expiring.extended ? "result-extended" : "result-expiry"}
      role="status"
    >
      {expiryMessage(m, expiring, Boolean(openMenu))}
      {expiring.failed && <p>{m.extensionFailed}</p>}
      {expiring.refused && <p>{m.extensionFull(Boolean(openMenu))}</p>}
      <div className="notice-actions">
        {expiring.keep && (
          <button
            type="button"
            className="pill"
            aria-disabled={expiring.pending}
            onClick={expiring.keep}
          >
            {m.keepSearch}
          </button>
        )}
        {!expiring.extended && openMenu && (
          <button type="button" className="pill" onClick={openMenu}>
            {m.downloadShare}
          </button>
        )}
      </div>
    </div>
  );
}

type MenuProps = {
  cards: Card[];
  snapshot: ResultExportSnapshot | null;
  canExport?: (snapshot: ResultExportSnapshot) => boolean;
  /** Nothing, if the page must not offer a link to this search. */
  link?: SearchLink;
  overview?: OverviewView;
};

function LinkItem({ link, copy }: { link?: SearchLink; copy: () => void }) {
  const m = useMessages();
  const reasonId = useId();
  if (!link) return null;
  const { text, tooLong } = link;
  return (
    <>
      <button
        type="button"
        className="menu-item"
        disabled={!text}
        aria-describedby={text ? undefined : reasonId}
        onClick={copy}
      >
        {m.copyLink}
      </button>
      {!text && <p id={reasonId}>{tooLong ? m.linkTooLong : m.linkEmpty}</p>}
    </>
  );
}

/** A text that the browser doesn't copy, and what it leaves out. */
function RefusedCopy({
  missing,
  ...field
}: ComponentProps<typeof CopyByHand> & { missing?: string[] }) {
  const m = useMessages();
  return (
    <>
      <CopyByHand {...field} />
      {missing?.length ? (
        <p>{m.linkOmissions(missing.join(m.listSeparator))}</p>
      ) : null}
    </>
  );
}

/** Copy the link or the summary, and say what is on the clipboard now. */
function CopyItems({
  cards,
  link,
  overview,
}: Pick<MenuProps, "cards" | "link" | "overview">) {
  const m = useMessages();
  // The link on the clipboard keeps its question in another language.
  const [copied, setCopied] = useState<SearchLink>();
  const { outcome, value, copy } = useCopy();
  const summary =
    overview?.state === "ready" && summaryText(overview.sentences, cards);
  if (!link && !summary) return null;

  function copyAs(what: typeof copied, text: string) {
    setCopied(what);
    void copy(text);
  }
  const texts = copied
    ? {
        done: m.linkCopied(copied.text, copied.leftOut),
        byHand: m.copyLinkByHand,
        missing: copied.leftOut,
        rows: 1,
      }
    : {
        done: m.summaryCopied,
        byHand: m.copySummaryByHand,
        missing: undefined,
        rows: 5,
      };
  return (
    <>
      <LinkItem
        link={link}
        copy={() => {
          if (link) copyAs(link, linkToSearch(link.text));
        }}
      />
      {summary && (
        <button
          type="button"
          className="menu-item"
          onClick={() => {
            copyAs(undefined, summary);
          }}
        >
          {m.copySummary}
        </button>
      )}
      <p className="menu-outcome" aria-live="polite">
        {outcome === "copied" && texts.done}
      </p>
      {outcome === "refused" && (
        <RefusedCopy
          value={value}
          label={texts.byHand}
          rows={texts.rows}
          missing={texts.missing}
        />
      )}
      <hr />
    </>
  );
}

function DownloadItems({
  cards,
  snapshot,
  canExport,
  onDone,
}: Pick<MenuProps, "cards" | "snapshot" | "canExport"> & {
  onDone: () => void;
}) {
  const m = useMessages();
  const [error, setError] = useState<
    "exportUnavailable" | "exportTooLarge" | "exportFailed" | ""
  >("");
  // The menu can draw again on its own after the search has ended.
  const available = snapshot !== null && canExport?.(snapshot) === true;

  function download(format: "csv" | "json" | "ris") {
    if (!snapshot || !canExport?.(snapshot)) {
      setError("exportUnavailable");
      return;
    }
    try {
      const file =
        format === "ris"
          ? serializeCitations(cards.slice(0, snapshot.items.length), format)
          : serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) {
        setError("exportUnavailable");
        return;
      }
      downloadFile(file);
      onDone();
    } catch (failure) {
      setError(
        failure instanceof ResultExportError && failure.message === "too_large"
          ? "exportTooLarge"
          : "exportFailed",
      );
    }
  }

  const shown = available ? error : "exportUnavailable";
  return (
    <>
      {(["csv", "json", "ris"] as const).map((format) => (
        <button
          key={format}
          type="button"
          className="menu-item"
          disabled={!available}
          onClick={() => {
            download(format);
          }}
        >
          {format === "ris"
            ? m.downloadCitations
            : m.downloadList(format.toUpperCase())}
        </button>
      ))}
      {shown && <p role="alert">{m[shown]}</p>}
    </>
  );
}

/** What a visitor can take along from a search, in one menu. */
export function DownloadShare({
  expiring,
  ...menu
}: MenuProps & { expiring?: ExpiryWarning }) {
  const m = useMessages();
  const panel = useRef<HTMLDetailsElement>(null);
  // A closed menu forgets what it copied and what went wrong.
  const [closed, setClosed] = useState(0);
  const { cards, snapshot, canExport } = menu;
  const hasMenu = cards.length > 0;
  const available = snapshot !== null && canExport?.(snapshot) === true;
  return (
    <>
      {hasMenu && (
        <PopupPanel
          className="result-export"
          panel={panel}
          label={m.downloadShare}
          onToggle={({ currentTarget }) => {
            if (!currentTarget.open) setClosed((times) => times + 1);
          }}
        >
          <div
            key={closed}
            className="export-panel"
            role="group"
            aria-label={m.downloadShare}
          >
            <CopyItems {...menu} />
            <DownloadItems
              {...menu}
              onDone={() => {
                closePanel(panel.current);
              }}
            />
          </div>
        </PopupPanel>
      )}
      <ExpiryNotice
        expiring={expiring}
        openMenu={
          hasMenu && available
            ? () => {
                if (panel.current) panel.current.open = true;
                panel.current?.querySelector("summary")?.focus();
              }
            : undefined
        }
      />
    </>
  );
}
