import { useState } from "react";

import { AgentResults } from "./agents";
import type { TurnResult } from "./api/endpoints";
import { conditionFields, safeDatasetUrl } from "./api/endpoints";
import { fileTitle } from "./card-facts";
import type { SubmitEdit } from "./condition-editor";
import { type RestoreAction, UndoChange } from "./earlier-results";
import type { PlaceChoice } from "./generated/public-types";
import { getMessages, useMessages } from "./locale";
import { areaLabel, isAreaPreference } from "./map-area";
import { ResourceLanding } from "./result-cards";
import {
  conditionChanges,
  gaps,
  stateParts,
  wantedLabel,
} from "./result-conditions";
import {
  hasNoticeCode,
  isValueSearch,
  noticeLabels,
  removedLimits,
  renderNotice,
} from "./search/notices";

export function omittedConditionNames(result: TurnResult): string[] {
  return [...new Set([...otherOmissions(result), ...placeExclusions(result)])];
}

function placeExclusions(result: TurnResult) {
  const m = getMessages();
  return new Set(
    (result.notices ?? []).flatMap((notice) =>
      hasNoticeCode(notice, "place_exclusion_unapplied")
        ? noticeLabels(notice.params.labels, m)
        : [],
    ),
  );
}

function otherOmissions(result: TurnResult): string[] {
  const m = getMessages();
  const names = new Set<string>();
  for (const notice of result.notices ?? []) {
    if (
      hasNoticeCode(notice, "conditions_omitted") &&
      !removedLimits(notice.params).length
    )
      for (const label of noticeLabels(notice.params.labels, m))
        names.add(label);
  }
  if (result.state.unapplied_time && result.status !== "degraded")
    names.add(m.lunarDate);
  return [...names];
}

function omissionCaption(result: TurnResult, omitted: string[]) {
  const m = getMessages();
  const caption = m.filtersOmitted(omitted.join(m.listSeparator));
  const search = result.search;
  if (
    !search?.cards.length ||
    !search.warnings.includes("condition_filter_unavailable")
  )
    return caption;
  return m.filterNotice(caption, m.widerResults);
}

function conditionCaption(
  result: TurnResult,
  unconfirmed: boolean,
): string | null {
  const m = getMessages();
  const { search } = result;
  const applied = search?.applied_conditions;
  const omitted = otherOmissions(result);
  if (omitted.length > 0) return omissionCaption(result, omitted);
  if (applied === undefined) return m.conditionsUnknown;
  if (!unconfirmed) return null;
  return search?.condition_counts?.match === 0
    ? m.noConfirmedConditions
    : m.unconfirmedConditions;
}

type PlaceEditor = {
  onEdit: SubmitEdit;
  disabled: boolean;
  canChoosePlace: boolean;
};

function PlaceButtons({
  choice,
  editor,
}: {
  choice: PlaceChoice;
  editor: PlaceEditor;
}) {
  const m = useMessages();
  return (
    <span className="conditions">
      {choice.codes?.map((code) => {
        const label = areaLabel(`county:${code}`, m);
        if (!label) return null;
        return (
          <button
            key={code}
            type="button"
            className="condition-action"
            aria-label={m.choosePlace(label)}
            disabled={editor.disabled}
            onClick={() => {
              void editor.onEdit(
                {
                  op: "add",
                  value: { group: "place_choice", name: choice.value, code },
                },
                (messages) =>
                  messages.choosePlace(
                    areaLabel(`county:${code}`, messages) ?? label,
                  ),
              );
            }}
          >
            {label}
          </button>
        );
      })}
    </span>
  );
}

function NoticeLines({
  notices = [],
  className = "turn-notice",
  canRestore = false,
  editor,
}: {
  editor?: PlaceEditor;
  notices?: TurnResult["notices"];
  className?: string;
  canRestore?: boolean;
}) {
  const m = useMessages();
  return notices.map((notice, index) => {
    if (
      editor?.canChoosePlace &&
      hasNoticeCode(notice, "ambiguous_place") &&
      notice.params.codes?.length &&
      notice.params.codes.every((code) => areaLabel(`county:${code}`, m))
    )
      return (
        <p className={className} key={index}>
          {m.pickPlace(notice.params.value)}
          <PlaceButtons choice={notice.params} editor={editor} />
        </p>
      );
    return (
      <p className={className} key={index}>
        {canRestore && hasNoticeCode(notice, "search_unchanged")
          ? m.unchangedWithHistory
          : renderNotice(notice, m.notices)}
      </p>
    );
  });
}

const CONDITION_NOTICE_CODES = new Set([
  "search_unchanged",
  "range_corrected",
  "searched_as_text",
  "ambiguous_place",
  "no_preferred_area_match",
]);

export function ResultNotices({
  editor,
  result,
  canRestore,
  unconfirmed,
}: {
  result: TurnResult;
  unconfirmed: boolean;
  editor?: PlaceEditor;
  canRestore: boolean;
}) {
  const m = useMessages();
  const [dismissed, setDismissed] = useState(false);
  if (result.status === "degraded")
    return (
      <div className="result-notices">
        <p className="turn-notice">{renderNotice(result.message, m.notices)}</p>
      </div>
    );
  const notices = result.notices ?? [];
  const emptyValue = result.search?.cards.length === 0 && isValueSearch(result);
  const fileNotice =
    result.followup_notice &&
    hasNoticeCode(result.followup_notice, "file_contents_unavailable");
  const label = [...placeExclusions(result)].join(m.listSeparator);
  const standaloneNotice = (notice: TurnResult["message"]) =>
    ("code" in notice && CONDITION_NOTICE_CODES.has(notice.code)) ||
    (hasNoticeCode(notice, "conditions_omitted") &&
      removedLimits(notice.params).length > 0) ||
    (hasNoticeCode(notice, "calendar_converted") && notice.params.inferred);
  const visibleNotices = notices.filter(standaloneNotice);

  return (
    <div className="result-notices">
      {emptyValue && !result.followup_notice && (
        <p className="turn-notice">{m.notices.direct_value_unavailable({})}</p>
      )}
      <NoticeLines
        notices={visibleNotices}
        canRestore={canRestore}
        editor={editor}
      />
      {label && !dismissed && (
        <div className="conditions place-exclusion-notice">
          <span className="condition-chip condition-control">
            {m.filtersOmitted(label)}
            <button
              className="condition-remove"
              type="button"
              aria-label={m.dismissOmission(label)}
              onClick={(event) => {
                const results = event.currentTarget.closest(".results");
                const target =
                  results?.querySelector<HTMLElement>(".condition-tools") ??
                  results
                    ?.closest(".previous-results")
                    ?.querySelector("summary");
                target?.focus();
                setDismissed(true);
              }}
            >
              ×
            </button>
          </span>
        </div>
      )}
      <AboutResult
        result={{
          ...result,
          notices: notices.filter(
            (notice) =>
              !standaloneNotice(notice) &&
              !(
                (emptyValue || fileNotice) &&
                hasNoticeCode(notice, "value_not_answered")
              ) &&
              !(
                dismissed && hasNoticeCode(notice, "place_exclusion_unapplied")
              ),
          ),
        }}
        unconfirmed={unconfirmed}
      />
    </div>
  );
}

// This function is older than the limit. Its ceiling in web/eslint.config.js
// keeps it from growing.
// eslint-disable-next-line complexity
function AboutResult({
  result,
  unconfirmed,
}: {
  result: TurnResult;
  unconfirmed: boolean;
}) {
  const m = useMessages();
  const { search, state } = result;
  if (!search) return null;
  const applied = search.applied_conditions;
  const caption = conditionCaption(result, unconfirmed);
  const lunar = state.unapplied_time;
  const kept = [state.topic, ...stateParts(state)].filter(Boolean);
  const unknown = applied === undefined;
  const hasDetails =
    (unknown && kept.length > 0) ||
    lunar ||
    result.notices?.length ||
    unconfirmed;
  if (!caption && !hasDetails) return null;
  if (!hasDetails)
    return <p className="result-context condition-caption">{caption}</p>;
  const counts = search.condition_counts;
  const wanted = applied
    ? conditionFields
        .filter(
          (field) =>
            applied[field] &&
            (field !== "place" || !isAreaPreference(applied.place)),
        )
        .map((field) => wantedLabel(field, applied))
        .filter(Boolean)
        .join(m.listSeparator)
    : "";
  return (
    <div
      className={caption ? "result-context condition-notice" : "result-context"}
    >
      {caption && <p className="condition-caption">{caption}</p>}
      <details className="diagnostics">
        <summary>{m.aboutResults}</summary>
        <div className="result-details">
          {unknown ? (
            <>
              {caption !== m.conditionsUnknown && (
                <p>{m.sentenceEnd(m.conditionsUnknown)}</p>
              )}
              {kept.length > 0 && <p>{m.keptConditions(kept.join(" · "))}</p>}
            </>
          ) : null}
          {lunar && <p>{m.lunarQuery(lunar.text)}</p>}
          <NoticeLines notices={result.notices} className="calendar-note" />
          {unconfirmed && (
            <p>
              {counts?.match === 0
                ? m.noConditionEvidence(counts.unknown)
                : m.insufficientVisibleEvidence}
              {wanted && m.needConfirmation(wanted)}
              {m.conditionReason(gaps(search.cards))}
            </p>
          )}
        </div>
      </details>
    </div>
  );
}

export function ConditionChanges({
  result,
  className,
  undo,
}: {
  result: TurnResult;
  className: string;
  undo?: RestoreAction;
}) {
  useMessages();
  const text = conditionChanges(result);
  return (
    text && (
      <p className={className}>
        <span className="condition-changes">{text}</span>
        {undo && <UndoChange {...undo} change={text} />}
      </p>
    )
  );
}

/** Explain a reply. The line about the conditions is next to their row. */
export function TurnNotice(props: {
  result: TurnResult;
  hasEarlierResults: boolean;
}) {
  const { search, notices, quotes, answer } = props.result;
  return (
    <>
      {quotes && <FileQuotes quotes={quotes} />}
      {answer && <AgentResults answer={answer} />}
      {!search && notices?.length ? (
        <NoticeLines notices={notices} />
      ) : (
        <ReplyNotice {...props} />
      )}
      {!search && (
        <ConditionChanges result={props.result} className="turn-notice" />
      )}
    </>
  );
}

// The text of a file is a stranger's: it is shown as text, never as HTML.
function FileQuotes({ quotes }: { quotes: NonNullable<TurnResult["quotes"]> }) {
  const m = useMessages();
  const several = new Set(quotes.map((quote) => quote.dataset_id)).size > 1;
  return (
    <div className="resource-contexts">
      {quotes.map(({ dataset_title, file, text }, index) => (
        <figure className="resource-context" key={index}>
          <blockquote>
            {file.format === "CSV" && m.columnNames}
            {text}
          </blockquote>
          <figcaption>
            <ResourceLanding resource={file} />
            {several && <span>{dataset_title}</span>}
          </figcaption>
        </figure>
      ))}
    </div>
  );
}

function ReplyNotice({
  result,
  hasEarlierResults,
}: {
  result: TurnResult;
  hasEarlierResults: boolean;
}) {
  const m = useMessages();
  if (result.catalog_sources) {
    if (!result.catalog_sources.length) return null;
    return (
      <div className="resource-contexts" aria-label={m.catalogSources}>
        {result.catalog_sources.map((resource, index) => (
          <div className="resource-name" key={resource.url}>
            <span>[{index + 1}]</span>
            <ResourceLanding resource={resource} />
          </div>
        ))}
      </div>
    );
  }
  if (result.version_resource) {
    const { name, date, url } = result.version_resource;
    const href = safeDatasetUrl(url);
    const title = fileTitle(name, href, m);
    return (
      <p className="turn-notice">
        {m.fileVersion(date)}{" "}
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {title}
          </a>
        ) : (
          title
        )}
      </p>
    );
  }
  if (result.followup_notice)
    return (
      <p className="turn-notice">
        {renderNotice(result.followup_notice, m.notices)}
      </p>
    );
  if (result.changes) return null;
  if (result.status === "clarification_required")
    return <p className="turn-notice">{m.newFiltersPending}</p>;
  if (result.status === "rejected" && hasEarlierResults)
    return <p className="turn-notice">{m.noNewFilters}</p>;
  return null;
}
