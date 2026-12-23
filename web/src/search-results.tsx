import type { ReactNode } from "react";
import { Fragment, useEffect, useId, useRef, useState } from "react";

import type { ReportInteraction } from "./api/endpoints";
import type {
  Card,
  ConditionField,
  ConditionSet,
  ConditionTools,
  ExtensionCondition,
  FormatCondition,
  InferredLanguage,
  ResourceContext,
  ResourceLink,
  SearchConditions,
  SearchState,
  TemporalCoverage,
  TurnResult,
} from "./api/endpoints";
import { catalogFields, safeDatasetUrl } from "./api/endpoints";
import type { ConditionChip, SubmitEdit } from "./condition-tools";
import {
  ConditionToolbar,
  languageLabel,
  RelaxConditions,
} from "./condition-tools";
import { getMessages, localize, useLocale, useMessages } from "./locale";
import { areaLabel, isAreaPreference } from "./map-area";
import type { ResultExportSnapshot } from "./search/export";
import { ResultExportError, serializeResultExport } from "./search/export";
import { hasNoticeCode, noticeLabels, renderNotice } from "./search/notices";
import type { OverviewView } from "./search/session";
import { conditionsApplied, resultSections } from "./search/summary";
import { AnswerFeedback, CardFeedback } from "./search-feedback";

function lastDay(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function timeBound(value: string | null, end: boolean): string | null {
  if (value?.length === 4) return `${value}-${end ? "12-31" : "01-01"}`;
  if (value?.length !== 7) return value;
  const [year, month] = value.split("-").map(Number);
  return `${value}-${end ? lastDay(year, month) : "01"}`;
}

// Write an interval in the coarsest whole unit it covers: 2035-01-01 to
// 2035-12-31 is "2035", 2024-03-01 to 2024-03-31 is "2024-03".
function wholeUnits(
  start: string | null,
  end: string | null,
): [string | null, string | null] {
  const [s, e] = [start, end].map((value) => value?.split("-").map(Number));
  if (
    (!s || ((s[1] ?? 1) === 1 && (s[2] ?? 1) === 1)) &&
    (!e || ((e[1] ?? 12) === 12 && (e[2] ?? 31) === 31))
  )
    return [s ? String(s[0]) : null, e ? String(e[0]) : null];
  const month = (parts: number[]) =>
    `${parts[0]}-${String(parts[1]).padStart(2, "0")}`;
  if (
    (!s || (s.length > 1 && (s[2] ?? 1) === 1)) &&
    (!e || (e.length > 1 && (e[2] ?? 31) >= lastDay(e[0], e[1])))
  )
    return [s ? month(s) : null, e ? month(e) : null];
  return [start, end];
}

function timeLabel(time: NonNullable<SearchState["time"]>): string {
  const m = getMessages();
  const [start, end] = wholeUnits(time.start, time.end);
  if (start === null)
    return end === null ? m.anyTime : m.endsBy(m.calendarDate(end));
  const startLabel = m.calendarDate(start);
  if (end === null) return m.startsFrom(startLabel);
  const endLabel = m.calendarDate(end);
  if (startLabel === endLabel) return startLabel;
  if (start.length === 4 && end.length === 4) return m.yearRange(start, end);
  return m.dateRange(startLabel, endLabel);
}

function coverageLabel({
  start,
  end,
  status,
  source,
}: TemporalCoverage): string | undefined {
  const m = getMessages();
  if (status === "absent" || status === "invalid") return undefined;
  if (status === "partial")
    return start !== null
      ? m.coverageMissingEnd(m.calendarDate(start))
      : end !== null
        ? m.coverageMissingStart(m.calendarDate(end))
        : undefined;
  const label = timeLabel({ start, end });
  return source === "title" ? m.coverageFromTitle(label) : label;
}

type AppliedConditions = SearchConditions | null | undefined;
type SearchConditionChip = ConditionChip & { value: string };

function markInferredLanguages(
  chips: ConditionChip[],
  cards: Card[],
  language: SearchConditions["language"],
): ConditionChip[] {
  if (!language) return chips;
  const inferred = new Set<InferredLanguage>();
  for (const card of cards) {
    if (
      !card.language?.length &&
      card.inferred_language &&
      card.condition_parts.language === "match"
    )
      inferred.add(card.inferred_language);
  }
  return chips.map((chip) => {
    const side =
      chip.group === "language_include"
        ? "include"
        : chip.group === "language_exclude"
          ? "exclude"
          : null;
    if (!side) return chip;
    const selected = language[side];
    const used = [...inferred].filter(
      (value) => side === "exclude" || selected.includes(value),
    );
    if (!used.length) return chip;
    const label = () => {
      const selectedLabels = selected.map(languageLabel);
      const different = used
        .map(languageLabel)
        .filter((item) => !selectedLabels.includes(item));
      return chip.label() + getMessages().inferredSuffix(different);
    };
    return { ...chip, label, descriptions: [label()] };
  });
}

// Dataset-level wording: "lists" means some resource of the dataset declares
// the format; exclusion holds only when every resource declares a format.
function formatParts({ mode, include, exclude }: FormatCondition): string[] {
  const m = getMessages();
  const parts: string[] = [];
  if (include.length > 0)
    parts.push(
      mode === "all" && include.length > 1
        ? m.formatAll(include)
        : m.formatAny(include),
    );
  if (exclude.length > 0)
    parts.push(m.formatNone(exclude.join(m.listSeparator)));
  return parts;
}

function formatChip({ mode, include, exclude }: FormatCondition): string {
  const m = getMessages();
  return [
    ...(include.length > 0
      ? [include.join(mode === "all" ? m.andJoin : m.orJoin)]
      : []),
    ...(exclude.length > 0 ? [m.formatNone(exclude.join(m.orJoin))] : []),
  ].join(" · ");
}

function dotted(values: string[], separator: string): string {
  return values.map((value) => `.${value}`).join(separator);
}

// Literal file-name extensions, shown with their dot as the user wrote them.
function extensionParts({
  mode,
  include,
  exclude,
}: ExtensionCondition): string[] {
  const m = getMessages();
  const parts: string[] = [];
  if (include.length > 0)
    parts.push(
      mode === "all" && include.length > 1
        ? m.extensionAll(dotted(include, m.andLongJoin))
        : m.extensionAny(dotted(include, m.orJoin)),
    );
  if (exclude.length > 0)
    parts.push(m.extensionNone(dotted(exclude, m.listSeparator)));
  return parts;
}

function extensionChip({ mode, include, exclude }: ExtensionCondition): string {
  const m = getMessages();
  return [
    ...(include.length > 0
      ? [
          m.extensionLabel(
            dotted(include, mode === "all" ? m.andJoin : m.orJoin),
          ),
        ]
      : []),
    ...(exclude.length > 0 ? [m.formatNone(dotted(exclude, m.orJoin))] : []),
  ].join(" · ");
}

function placeConditionLabel(place: string): string | undefined {
  const m = getMessages();
  const label = areaLabel(place);
  return isAreaPreference(place) && label ? m.preferredPlace(label) : label;
}

function conditionChips(
  conditions: Pick<
    SearchState,
    "time" | "formats" | "extensions" | (typeof catalogFields)[number]
  > & { place?: string | null },
) {
  const m = getMessages();
  const chips: SearchConditionChip[] = [];
  const { time } = conditions;
  if (time) {
    const label = timeLabel(time);
    const open = time.start === null || time.end === null;
    const description =
      time.start === null && time.end === null
        ? m.anyCoverage
        : m.timeOverlap(label, open);
    chips.push({
      group: "time",
      label: () => timeLabel(time),
      descriptions: [description],
      value: JSON.stringify([
        timeBound(time.start, false),
        timeBound(time.end, true),
      ]),
    });
  }
  const place = conditions.place;
  if (place) {
    const label = placeConditionLabel(place);
    if (label)
      chips.push({
        group: "place",
        label: () => placeConditionLabel(place) ?? place,
        descriptions: [label],
        value: place,
      });
  }
  for (const group of ["formats", "extensions"] as const) {
    const filter = conditions[group];
    if (!filter) continue;
    const [parts, label] =
      group === "formats"
        ? [formatParts, formatChip]
        : [extensionParts, extensionChip];
    for (const side of ["include", "exclude"] as const) {
      if (filter[side].length === 0) continue;
      const each = {
        ...filter,
        [side === "include" ? "exclude" : "include"]: [],
      };
      chips.push({
        group: `${group}_${side}`,
        label: () => label(each),
        descriptions: parts(each),
        value: JSON.stringify([
          side === "include" ? each.mode : null,
          ...byCodeUnit(each[side]),
        ]),
      });
    }
  }
  return [...chips, ...catalogChips(conditions)];
}

// Chip values need the same order in every locale.
function byCodeUnit(values: readonly string[]): string[] {
  return [...values].sort((a, b) => Number(a > b) - Number(a < b));
}

function catalogChips(
  state: Pick<SearchState, (typeof catalogFields)[number]>,
): SearchConditionChip[] {
  return catalogFields.flatMap((field) =>
    (["include", "exclude"] as const).flatMap((side) => {
      const values = state[field]?.[side];
      if (!values?.length) return [];
      const label = () => {
        const m = getMessages();
        const name = m.catalogNames[field];
        const action = side === "include" ? name : m.excludeCatalog(name);
        const labels =
          field === "language" ? values.map(languageLabel) : values;
        return `${action} ${labels.join(m.orJoin)}`;
      };
      return [
        {
          group: `${field}_${side}`,
          label,
          descriptions: [label()],
          value: JSON.stringify(byCodeUnit(values)),
        },
      ];
    }),
  );
}

const FIELDS: ConditionField[] = [
  "time",
  "place",
  "formats",
  "extensions",
  ...catalogFields,
];

function conditionName(field: ConditionField) {
  const m = getMessages();
  return field in m.catalogNames
    ? m.catalogNames[field as keyof typeof m.catalogNames]
    : m.conditionNames[field as keyof typeof m.conditionNames];
}

function unknownFields(card: Card): ConditionField[] {
  return FIELDS.filter((field) => card.condition_parts[field] === "unknown");
}

// Name the conditions the metadata cannot yet confirm for this dataset.
function unknownLabel(fields: ConditionField[]): string {
  const m = getMessages();
  const names = fields.map(conditionName);
  return names.length > 0 ? m.checkConditions(names) : m.someConditionsUnknown;
}

// Why the metadata cannot confirm one condition: missing evidence, which
// is not evidence of a mismatch.
function gap(card: Card, field: ConditionField): string {
  const m = getMessages();
  if (field === "time")
    return card.temporal_coverage.source === "title"
      ? m.timeTitleImprecise
      : m.timeGaps[card.temporal_coverage.status];
  if (field === "place") return m.placeMissing;
  if (field === "formats") return m.someFormatsMissing;
  if (field === "extensions") return m.someExtensionsMissing;
  return m.conditionMissing(conditionName(field));
}

function gaps(cards: Card[]): string {
  const m = getMessages();
  const reasons = cards.flatMap((card) => {
    const fields = unknownFields(card);
    return fields.length > 0
      ? fields.map((field) => gap(card, field))
      : [m.incompleteMetadata];
  });
  return [...new Set(reasons)].join(m.listSeparator);
}

// What one applied condition asks for, e.g. "涵蓋 2035 年".
function goal(field: ConditionField, applied: SearchConditions): string {
  const m = getMessages();
  if (field === "time" && applied.time) {
    const label = timeLabel(applied.time);
    const open = applied.time.start === null || applied.time.end === null;
    return m.goalCoverage(label, open);
  }
  if (field === "formats" && applied.formats)
    return formatParts(applied.formats).join(m.listSeparator);
  if (field === "extensions" && applied.extensions)
    return extensionParts(applied.extensions).join(m.listSeparator);
  return "";
}

function UnknownNote({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const m = useMessages();
  const fields = unknownFields(card).filter((field) => field !== "place");
  if (fields.length === 0 && card.condition_parts.place === "unknown")
    return null;
  const reasons = fields.map((field) => {
    const wanted = applied ? goal(field, applied) : "";
    return gap(card, field) + (wanted ? m.unknownWork(wanted) : "");
  });
  return (
    <details className="unknown">
      <summary>{unknownLabel(fields)}</summary>
      <p>
        {m.sentenceEnd(
          reasons.length > 0
            ? reasons.join(m.detailSeparator)
            : m.incompleteMetadata,
        )}
      </p>
    </details>
  );
}

function stateParts(
  state: Pick<
    SearchState,
    "time" | "formats" | "extensions" | (typeof catalogFields)[number]
  >,
): string[] {
  const { time, formats, extensions } = state;
  return [
    ...(time ? [timeLabel(time)] : []),
    ...(formats ? [formatChip(formats)] : []),
    ...(extensions ? [extensionChip(extensions)] : []),
    ...catalogChips(state).map(({ label }) => label()),
  ];
}

function omittedConditionNames(result: TurnResult): string[] {
  const m = getMessages();
  const names = new Set<string>();
  for (const notice of result.notices ?? []) {
    if (hasNoticeCode(notice, "conditions_omitted"))
      for (const label of noticeLabels(notice.params.labels, m))
        names.add(label);
  }
  if (result.state.unapplied_time && result.status !== "degraded")
    names.add(m.lunarDate);
  return [...names];
}

function conditionCaption(
  result: TurnResult,
  unconfirmed: boolean,
): string | null {
  const m = getMessages();
  const { search } = result;
  const applied = search?.applied_conditions;
  const omitted = omittedConditionNames(result);
  if (omitted.length > 0)
    return m.filtersOmitted(omitted.join(m.listSeparator));
  if (applied === undefined) return m.conditionsUnknown;
  if (!unconfirmed) return null;
  return search?.condition_counts?.match === 0
    ? m.noConfirmedConditions
    : m.unconfirmedConditions;
}

const CONDITION_NOTICE_CODES = new Set([
  "range_corrected",
  "ambiguous_place",
  "no_preferred_area_match",
]);

function ResultNotices({
  result,
  unconfirmed,
}: {
  result: TurnResult;
  unconfirmed: boolean;
}) {
  const m = useMessages();
  const locale = useLocale();
  const [dismissed, setDismissed] = useState(false);
  if (result.status === "degraded")
    return (
      <div className="result-notices">
        <p className="turn-notice">{renderNotice(result.message, m.notices)}</p>
      </div>
    );
  const notices = result.notices ?? [];
  const places = new Set(
    notices.flatMap((notice) =>
      hasNoticeCode(notice, "place_exclusion_unapplied")
        ? noticeLabels(notice.params.labels, m)
        : [],
    ),
  );
  const label = [...places].join(m.listSeparator);
  const place = result.state.place ?? result.search?.applied_conditions?.place;
  const localizedPlace =
    locale === "en" && place ? placeConditionLabel(place) : undefined;
  const appliedLabel = result.applied_place_label;
  const area = appliedLabel
    ? m.appliedAreaNotice(localizedPlace ?? appliedLabel)
    : undefined;
  const standaloneNotice = (notice: TurnResult["message"]) =>
    ("code" in notice && CONDITION_NOTICE_CODES.has(notice.code)) ||
    (hasNoticeCode(notice, "calendar_converted") && notice.params.inferred);
  const visibleNotices = notices.filter(standaloneNotice);

  return (
    <div className="result-notices">
      {area && <p className="result-context">{area}</p>}
      {visibleNotices.map((notice, index) => (
        <p className="turn-notice" key={index}>
          {renderNotice(notice, m.notices)}
        </p>
      ))}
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
                dismissed && hasNoticeCode(notice, "place_exclusion_unapplied")
              ),
          ),
        }}
        unconfirmed={unconfirmed}
      />
    </div>
  );
}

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
  const generalOrder = search.warnings.includes("rerank_fallback");
  const kept = [state.topic, ...stateParts(state)].filter(Boolean);
  const unknown = applied === undefined;
  const hasDetails =
    (unknown && kept.length > 0) ||
    lunar ||
    result.notices?.length ||
    unconfirmed ||
    generalOrder;
  if (!caption && !hasDetails) return null;
  if (!hasDetails)
    return <p className="result-context condition-caption">{caption}</p>;
  const counts = search.condition_counts;
  const wanted = applied
    ? FIELDS.filter(
        (field) =>
          applied[field] &&
          (field !== "place" || !isAreaPreference(applied.place)),
      )
        .map((field) => goal(field, applied))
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
          {result.notices?.map((notice, index) => (
            <p className="calendar-note" key={index}>
              {renderNotice(notice, m.notices)}
            </p>
          ))}
          {unconfirmed && (
            <p>
              {counts?.match === 0
                ? m.noConditionEvidence(counts.unknown)
                : m.insufficientVisibleEvidence}
              {wanted && m.needConfirmation(wanted)}
              {m.conditionReason(gaps(search.cards))}
            </p>
          )}
          {generalOrder && <p>{m.generalOrdering}</p>}
        </div>
      </details>
    </div>
  );
}

const MAX_NAMED_CONDITIONS = 4;

function conditionNames(conditions: ConditionSet): string[] {
  const m = getMessages();
  const lunar = conditions.unapplied_time;
  return [
    ...conditionChips(conditions).map(({ label }) => label()),
    ...(lunar ? [m.searchedAsText(lunar.text)] : []),
  ];
}

/** Say what a follow-up did to the conditions, also when it did nothing. */
export function conditionChanges({ changes }: TurnResult): string {
  if (!changes) return "";
  const m = getMessages();
  const [added, removed, kept] = [
    changes.added,
    changes.removed,
    changes.kept,
  ].map(conditionNames);
  // The condition row has every condition, except for the removed ones.
  const short = (names: string[]) => {
    const label = names.slice(0, MAX_NAMED_CONDITIONS).join(m.listSeparator);
    const more = names.length - MAX_NAMED_CONDITIONS;
    return more > 0 ? m.andMore(label, more) : label;
  };
  if (!added.length && !removed.length)
    return m.conditionsUnchanged(short(kept));
  return [
    added.length ? m.conditionsAdded(short(added)) : "",
    removed.length ? m.conditionsRemoved(removed.join(m.listSeparator)) : "",
    kept.length ? m.conditionsKept(short(kept)) : "",
  ]
    .join("")
    .trim();
}

function ConditionChanges({
  result,
  className,
}: {
  result: TurnResult;
  className: string;
}) {
  useMessages();
  const text = conditionChanges(result);
  return text && <p className={`condition-changes ${className}`}>{text}</p>;
}

/** Explain a reply. The line about the conditions is next to their row. */
export function TurnNotice(props: {
  result: TurnResult;
  hasEarlierResults: boolean;
}) {
  return (
    <>
      <ReplyNotice {...props} />
      {!props.result.search && (
        <ConditionChanges result={props.result} className="turn-notice" />
      )}
    </>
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
    return (
      <p className="turn-notice">
        {m.fileVersion(date)}{" "}
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {name}
          </a>
        ) : (
          name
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

function ResourceLanding({
  resource,
  onOpen,
}: {
  resource: ResourceLink;
  onOpen?: () => void;
}) {
  const href = safeDatasetUrl(resource.url);
  if (!href) return <span>{resource.name}</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={onOpen}
      onAuxClick={(event) => {
        if (event.button === 1) onOpen?.();
      }}
    >
      {resource.name} <span aria-hidden="true">↗</span>
    </a>
  );
}

// The catalog stores at most 320 Unicode code points of PDF text.
function fileExcerpt(text: string) {
  if ([...text].length !== 320 || /(?:…|\.\.\.)\s*$/.test(text)) return text;
  return text.replace(/(?<=\s)[a-zA-Z0-9]{1,32}$/, "").trimEnd() + "…";
}

function ResourcePreview({
  resource,
  onOpen,
}: {
  resource: ResourceContext;
  onOpen: () => void;
}) {
  const m = useMessages();
  const url = safeDatasetUrl(resource.url);
  return (
    <div className="resource-context">
      <div className="resource-name">
        <span>{resource.format}</span>
        {url ? (
          <a
            href={url}
            title={resource.name}
            target="_blank"
            rel="noopener noreferrer"
            onClick={onOpen}
            onAuxClick={(event) => {
              if (event.button === 1) onOpen();
            }}
          >
            {resource.name.trim() || m.openFileSource}{" "}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          resource.name
        )}
      </div>
      {resource.format === "CSV" ? (
        <details>
          <summary>{m.csvExcerpt}</summary>
          <div
            className="resource-columns"
            tabIndex={0}
            aria-label={m.csvExcerptLabel}
          >
            {resource.columns.map((column, index) => (
              <code key={index}>{column}</code>
            ))}
          </div>
        </details>
      ) : (
        <details>
          <summary>{m.fileExcerpt}</summary>
          <p>{fileExcerpt(resource.excerpt)}</p>
        </details>
      )}
    </div>
  );
}

function cardAnchor(anchor: string, rank: number): string {
  return `result-${anchor}-${rank}`;
}

// Model text is rendered as text; citations come only from checked sources.
function OverviewPanel({
  overview,
  cards,
  anchor,
  onRetry,
  showNote,
}: {
  overview: OverviewView;
  cards: Card[];
  anchor: string;
  onRetry?: () => void;
  showNote: boolean;
}) {
  const m = useMessages();
  const bodyId = useId();
  const summary = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const ready = overview.state === "ready";
  const absent = overview.state === "failed" && !overview.retry;

  useEffect(() => {
    if (!ready || expanded) return undefined;
    const shown = summary.current!;
    const observer = new ResizeObserver(() => {
      setOverflowing(shown.scrollHeight > shown.clientHeight);
    });
    observer.observe(shown);
    return () => observer.disconnect();
  }, [expanded, ready]);

  return (
    <section className="overview" aria-label={m.overview}>
      <div className="overview-header">
        <h3 className="overview-title">
          <span aria-hidden="true">✦</span> {m.overview}
        </h3>
        {ready && (expanded || overflowing) && (
          <button
            type="button"
            className="text-button overview-toggle"
            aria-controls={bodyId}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? m.overviewCollapse : m.overviewExpand}
          </button>
        )}
      </div>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {overview.state === "ready"
          ? m.overviewReady
          : overview.state === "failed"
            ? localize(overview.message, m)
            : ""}
      </p>
      <div
        id={bodyId}
        className="overview-preview"
        data-expanded={expanded}
        data-absent={absent}
      >
        {overview.state === "loading" && (
          <p className="overview-status">{m.overviewLoading}</p>
        )}
        {overview.state === "ready" && (
          <>
            <p
              className="overview-text"
              ref={summary}
              onFocus={({ target }) => {
                // A source link after the last shown line opens the summary.
                const end = summary.current!.getBoundingClientRect().bottom;
                if (target.getBoundingClientRect().top >= end)
                  setExpanded(true);
              }}
            >
              {overview.sentences.map((sentence, index) => {
                const text = sentence.text.trimEnd();
                const ending = /\S\p{M}*\p{P}*$/u.exec(text)?.[0] ?? text;
                return (
                  <Fragment key={index}>
                    {text.slice(0, text.length - ending.length)}
                    <span className="overview-citation-tail">
                      {ending}
                      <span className="overview-citations">
                        {sentence.sources.map((rank) => (
                          <a
                            className="overview-cite"
                            key={rank}
                            href={`#${cardAnchor(anchor, rank)}`}
                            aria-label={m.overviewSource(
                              rank,
                              cards[rank - 1]?.title ?? "",
                            )}
                            onClick={() => {
                              const target = document.getElementById(
                                cardAnchor(anchor, rank),
                              );
                              for (
                                let parent = target?.parentElement;
                                parent;
                                parent = parent.parentElement
                              ) {
                                if (parent instanceof HTMLDetailsElement)
                                  parent.open = true;
                              }
                            }}
                          >
                            {rank}
                          </a>
                        ))}
                      </span>
                    </span>{" "}
                  </Fragment>
                );
              })}
            </p>
            <div className="overview-footer">
              {showNote && <p className="overview-note">{m.overviewNote}</p>}
              <AnswerFeedback />
            </div>
          </>
        )}
        {overview.state === "failed" && (
          <p className="overview-status">
            {localize(overview.message, m)}
            {overview.retry && onRetry && (
              <>
                {" "}
                <button
                  className="overview-retry"
                  type="button"
                  onClick={onRetry}
                >
                  {m.overviewRetry}
                </button>
              </>
            )}
          </p>
        )}
      </div>
    </section>
  );
}

function DatasetChip({
  label,
  name,
  explanation,
}: {
  label: string;
  name: string;
  explanation?: string;
}) {
  if (explanation) {
    return (
      <details className="unknown-area">
        <summary className="dataset-chip" aria-label={name}>
          {label}
        </summary>
        <p>{explanation}</p>
      </details>
    );
  }
  return (
    <span className="dataset-chip" role="group" aria-label={name}>
      <span aria-hidden="true">{label}</span>
    </span>
  );
}

function AreaCoverage({ counties }: { counties?: string[] }) {
  const m = useMessages();
  const names = counties?.flatMap((code) => areaLabel(`county:${code}`) ?? []);
  if (!names) {
    return (
      <DatasetChip
        label={m.unknownArea}
        name={m.coverageArea(m.unknownArea)}
        explanation={m.sentenceEnd(m.placeMissing)}
      />
    );
  }
  const full = names.join(m.listSeparator) || m.mappedArea;
  const short =
    names.length > 2
      ? m.areaMore(names.slice(0, 2).join(m.listSeparator), names.length - 2)
      : full;
  return <DatasetChip label={short} name={m.coverageArea(full)} />;
}

function ResultCard({
  card,
  rank,
  id,
  applied,
  weak,
  report,
  duplicates,
  heading: Heading,
}: {
  card: Card;
  rank: number;
  id?: string;
  applied: AppliedConditions;
  weak: boolean;
  report?: ReportInteraction;
  duplicates?: ReactNode;
  heading: "h3" | "h4";
}) {
  const m = useMessages();
  const [expanded, setExpanded] = useState(false);
  const description = useId();
  const url = safeDatasetUrl(card.url);
  const title = card.title.trim();
  const {
    summary,
    filename_years = [],
    missing_links = [],
  } = card.presentation ?? {};
  const collapsible = card.snippet.length > 120;
  const target = { dataset_id: card.dataset_id, rank };
  const timeCoverage = coverageLabel(card.temporal_coverage);
  function reportClick() {
    void report?.({ action: "result_click", ...target }).catch(() => {});
  }
  return (
    <article className="result-card" id={id} tabIndex={id ? -1 : undefined}>
      <Heading className="card-title">
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={reportClick}
            onAuxClick={(event) => {
              if (event.button === 1) reportClick();
            }}
          >
            {title || m.viewDataset}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          title || m.untitledDataset
        )}
      </Heading>
      <div className="card-byline">
        <span>{card.organization_title || "depositar"}</span>
        <span className="card-marks">
          {weak && <span className="weak-label">{m.weakerLabel}</span>}
          <span className="card-rank">{String(rank).padStart(2, "0")}</span>
        </span>
      </div>
      {summary && (
        <p className="excerpt">
          <strong className="summary-source">
            {m.summarySources[summary.source]}
          </strong>{" "}
          {summary.text}
        </p>
      )}
      {card.snippet && (
        <p
          id={collapsible ? description : undefined}
          className={collapsible && !expanded ? "excerpt clamped" : "excerpt"}
        >
          {card.snippet}
        </p>
      )}
      {collapsible && (
        <button
          type="button"
          className="description-toggle"
          aria-expanded={expanded}
          aria-controls={description}
          aria-label={m.descriptionAction(expanded, title || m.untitledDataset)}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? m.collapseDescription : m.expandDescription}
        </button>
      )}
      {(card.matched_resources?.length || card.resource_context.length) > 0 && (
        <div className="resource-contexts" aria-label={m.resultFiles}>
          {card.matched_resources
            ?.filter(
              (matched) =>
                !card.resource_context.some(
                  (preview) => preview.url === matched.url,
                ),
            )
            .map((resource) => (
              <div className="resource-context" key={resource.url}>
                <div className="resource-name">
                  {resource.format && <span>{resource.format}</span>}
                  <ResourceLanding resource={resource} onOpen={reportClick} />
                </div>
              </div>
            ))}
          {card.resource_context.map((resource) => (
            <ResourcePreview
              key={resource.resource_id}
              resource={resource}
              onOpen={reportClick}
            />
          ))}
        </div>
      )}
      {missing_links.length > 0 && (
        <details>
          <summary>{m.missingFileLinks}</summary>
          <ul>
            {missing_links.map((name, index) => (
              <li key={index}>{name || m.unnamedFile}</li>
            ))}
          </ul>
        </details>
      )}
      <div className="format-tags" aria-label={m.datasetInfo}>
        {timeCoverage && (
          <DatasetChip
            label={timeCoverage}
            name={m.coverageTime(timeCoverage)}
          />
        )}
        <AreaCoverage counties={card.coverage_counties} />
        {card.resource_formats.map((format) => (
          <DatasetChip
            key={format}
            label={format}
            name={m.cardFormat(format)}
          />
        ))}
        {filename_years.length > 0 && (
          <span>{m.filenameYears(filename_years.join(m.listSeparator))}</span>
        )}
        {card.language?.length ? (
          <span>{card.language.map(languageLabel).join(m.listSeparator)}</span>
        ) : card.inferred_language ? (
          <span>
            {m.inferredLanguage(languageLabel(card.inferred_language))}
          </span>
        ) : null}
        {card.condition_status === "unknown" && (
          <UnknownNote card={card} applied={applied} />
        )}
      </div>
      <CardFeedback {...target} />
      {duplicates}
    </article>
  );
}

function MoreResults({
  count,
  children,
}: {
  count: number;
  children: ReactNode;
}) {
  const m = useMessages();
  const [open, setOpen] = useState(false);
  const region = useId();
  return (
    <div className="more-results">
      <button
        type="button"
        className="more-results-toggle"
        aria-expanded={open}
        aria-controls={region}
        onClick={() => setOpen(!open)}
      >
        {m.showPossibleMatches(count)}{" "}
        <span aria-hidden="true">{open ? "▴" : "▾"}</span>
      </button>
      <div id={region} hidden={!open}>
        {children}
      </div>
    </div>
  );
}

function MoreResultSection({
  title,
  reason,
  children,
}: {
  title: string;
  reason: string;
  children: ReactNode;
}) {
  const heading = useId();
  return (
    <section className="more-results-section" aria-labelledby={heading}>
      <h3 id={heading}>{title}</h3>
      <p>{reason}</p>
      {children}
    </section>
  );
}

function ExportControls({
  snapshot,
  canExport,
}: {
  snapshot: ResultExportSnapshot | null;
  canExport?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const m = useMessages();
  const disclosure = useRef<HTMLDetailsElement>(null);
  const trigger = useRef<HTMLElement>(null);
  const [error, setError] = useState<
    "exportUnavailable" | "exportTooLarge" | "exportFailed" | ""
  >("");
  const available = snapshot !== null && canExport?.(snapshot) === true;

  function closeMenu() {
    trigger.current?.focus();
    if (disclosure.current) disclosure.current.open = false;
  }

  function download(format: "csv" | "json") {
    if (!snapshot || !canExport?.(snapshot)) {
      setError("exportUnavailable");
      return;
    }
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const file = serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) {
        setError("exportUnavailable");
        return;
      }
      url = URL.createObjectURL(new Blob([file.content], { type: file.mime }));
      link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      link.click();
      closeMenu();
    } catch (failure) {
      setError(
        failure instanceof ResultExportError && failure.message === "too_large"
          ? "exportTooLarge"
          : "exportFailed",
      );
    } finally {
      link?.remove();
      if (url) {
        const used = url;
        window.setTimeout(() => URL.revokeObjectURL(used), 0);
      }
    }
  }

  return (
    <details
      className="result-export"
      ref={disclosure}
      onToggle={(event) => {
        setError(
          event.currentTarget.open && !available ? "exportUnavailable" : "",
        );
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget))
          event.currentTarget.open = false;
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape" && event.currentTarget.open) {
          event.preventDefault();
          closeMenu();
        }
      }}
    >
      <summary ref={trigger}>
        {m.download}{" "}
        <span className="disclosure-caret" aria-hidden="true">
          ▾
        </span>
      </summary>
      <div className="export-actions">
        {(["csv", "json"] as const).map((format) => (
          <button
            key={format}
            type="button"
            aria-label={m.downloadFormat(format.toUpperCase())}
            disabled={!available}
            onClick={() => download(format)}
          >
            {format.toUpperCase()}
          </button>
        ))}
        {error && <p role="alert">{m[error]}</p>}
      </div>
    </details>
  );
}

export function Results({
  result,
  report,
  exportSnapshot,
  canExportSnapshot,
  anchor,
  overview,
  onRetryOverview,
  showOverviewNote = false,
  showMore = false,
  conditionEditor,
  onRelax,
  disabled,
}: {
  result: TurnResult;
  report?: ReportInteraction;
  exportSnapshot?: ResultExportSnapshot | null;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
  showOverviewNote?: boolean;
  showMore?: boolean;
  onRelax?: () => void;
  disabled?: boolean;
  conditionEditor?: {
    state: SearchState;
    tools: ConditionTools;
    disabled: boolean;
    notice?: ReactNode;
    onEdit: SubmitEdit;
  };
}) {
  const m = useMessages();
  if (!result.search) return null;
  const { cards } = result.search;
  const sections = resultSections(
    result.search,
    result.comparison_visible_count,
  );
  const {
    label: countLabel,
    mapArea,
    relevant,
    unknownLocationCount,
  } = sections;
  const applied = result.search.applied_conditions;
  const filtered = conditionsApplied(result.search);
  const hasConfirmed = cards.some((item) => item.condition_status === "match");
  const unconfirmed = filtered && cards.length > 0 && !hasConfirmed;
  const appliedChips = applied ? conditionChips(applied) : [];
  const committed = conditionEditor
    ? conditionChips(conditionEditor.state).filter(
        ({ group }) => conditionEditor.tools.ids[group],
      )
    : [];
  // A session edit ID belongs to the committed value, which may differ from
  // the condition applied to the results still on screen.
  const chips = markInferredLanguages(
    (applied ? appliedChips : committed).map((chip) => ({
      ...chip,
      id: committed.some(
        ({ group, value }) => group === chip.group && value === chip.value,
      )
        ? conditionEditor?.tools.ids[chip.group]
        : undefined,
    })),
    cards,
    applied?.language,
  );
  const topic = result.status === "ok" ? result.state.topic : null;
  const zeroConfirmed = !hasConfirmed && (filtered || mapArea);
  const areaPreference = isAreaPreference(
    applied?.place ?? conditionEditor?.state.place,
  );
  const relaxChoices = chips.flatMap(({ group, label, id }) =>
    id && (group !== "place" || !areaPreference) ? [{ group, label, id }] : [],
  );
  const renderCard = (
    index: number,
    heading: "h3" | "h4",
    duplicates?: ReactNode,
  ) => (
    <ResultCard
      key={cards[index].dataset_id}
      card={cards[index]}
      report={report}
      rank={index + 1}
      id={anchor && cardAnchor(anchor, index + 1)}
      applied={applied}
      weak={relevant !== null && index >= relevant}
      duplicates={duplicates}
      heading={heading}
    />
  );
  const renderSection = (indexes: number[], heading: "h3" | "h4") =>
    indexes.map((index) => {
      const duplicates = sections.duplicates.get(index) ?? [];
      return renderCard(
        index,
        heading,
        duplicates.length > 0 && (
          <details>
            <summary>{m.duplicates(duplicates.length)}</summary>
            {duplicates.map((member) => renderCard(member, heading))}
          </details>
        ),
      );
    });
  const { primary, weaker, pending, noLocation } = sections;
  const moreCount = pending.length + noLocation.length + weaker.length;
  const zeroStrong = primary.length === 0;
  const relax = (zeroConfirmed || zeroStrong) && (
    <RelaxConditions
      choices={relaxChoices}
      disabled={conditionEditor?.disabled ?? disabled}
      onEdit={conditionEditor?.onEdit}
      onRelax={onRelax}
    />
  );
  const feedback = overview?.state !== "ready" &&
    overview?.state !== "loading" && <AnswerFeedback />;
  const locationCount = cards.filter(
    (item) => item.condition_parts.place === "match",
  ).length;
  return (
    <div className="results">
      {!zeroStrong && relax}
      {overview && anchor && (
        <OverviewPanel
          overview={overview}
          cards={result.search.cards}
          anchor={anchor}
          onRetry={onRetryOverview}
          showNote={showOverviewNote}
        />
      )}
      <div className="result-note">
        <div className="result-overview">
          <span className="result-total">
            <span className="result-count">{primary.length}</span> {countLabel}
            {result.timing_ms.total !== undefined && (
              <span className="result-duration">
                {m.resultDuration(result.timing_ms.total / 1000)}
              </span>
            )}
          </span>
          {topic && !conditionEditor && chips.length === 0 && (
            <span className="search-topic">
              {m.topicLabel}
              {topic}
            </span>
          )}
        </div>
        {exportSnapshot !== undefined && (
          <ExportControls
            snapshot={exportSnapshot}
            canExport={canExportSnapshot}
          />
        )}
      </div>
      <ResultNotices result={result} unconfirmed={unconfirmed} />
      <ConditionChanges result={result} className="result-context" />
      {!conditionEditor && chips.length > 0 && (
        <div className="conditions" role="group" aria-label={m.appliedFilters}>
          {topic && (
            <span className="condition-chip search-topic">
              <span className="sr-only">{m.topicLabel}</span>
              {topic}
            </span>
          )}
          {chips.map(({ group, label, descriptions }) => (
            <span
              className="condition-chip"
              key={group}
              title={descriptions.join(m.detailSeparator)}
            >
              <span aria-hidden="true">{label()}</span>
              {descriptions.map((description) => (
                <span className="applied-item sr-only" key={description}>
                  {description}
                </span>
              ))}
            </span>
          ))}
        </div>
      )}
      {conditionEditor && (
        <ConditionToolbar
          {...conditionEditor}
          chips={chips}
          facets={result.status === "ok" ? result.search.facets : undefined}
          topic={topic}
          appliedCount={appliedChips.length}
        />
      )}
      {conditionEditor?.notice}
      {result.search.warnings.includes("vector_recall_unavailable") && (
        <p className="result-context">{m.keywordSearchNotice}</p>
      )}
      {mapArea && (
        <p className="result-context">
          {m.mapResultCounts(
            Boolean(applied?.place?.startsWith("bbox:")),
            locationCount,
            unknownLocationCount,
          )}
        </p>
      )}
      {renderSection(primary, "h3")}
      {zeroStrong && relax}
      {moreCount > 0 && (
        <MoreResults count={moreCount}>
          {pending.length > 0 && (
            <MoreResultSection
              title={m.conditionsNotConfirmed}
              reason={m.sentenceEnd(gaps(pending.map((index) => cards[index])))}
            >
              {renderSection(pending, "h4")}
            </MoreResultSection>
          )}
          {noLocation.length > 0 && (
            <MoreResultSection
              title={m.noLocationInformation}
              reason={m.sentenceEnd(m.placeMissing)}
            >
              {renderSection(noLocation, "h4")}
            </MoreResultSection>
          )}
          {weaker.length > 0 && (
            <MoreResultSection
              title={m.possibleMatches}
              reason={m.weakerReason}
            >
              {renderSection(weaker, "h4")}
            </MoreResultSection>
          )}
          {zeroStrong && feedback}
        </MoreResults>
      )}
      {showMore && conditionEditor && (
        <button
          type="button"
          className="show-more-results"
          disabled={conditionEditor.disabled}
          onClick={() =>
            void conditionEditor.onEdit(
              { op: "repeat" },
              (messages) => messages.loadMoreResults,
            )
          }
        >
          {m.loadMoreResults}
        </button>
      )}
      {!zeroStrong && feedback}
    </div>
  );
}
