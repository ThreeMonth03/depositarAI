import { Fragment, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { catalogFields, safeDatasetUrl, summaryLabels } from "./api";
import type { ReportInteraction } from "./api";
import { AnswerFeedback, CardFeedback } from "./search-feedback";
import {
  catalogNames,
  ConditionGuidance,
  ConditionToolbar,
  languageLabel,
  RelaxConditions,
} from "./condition-tools";
import type { ConditionChip } from "./condition-tools";
import { areaLabel, isMapArea } from "./map-area";
import { ResultExportError, serializeResultExport } from "./search/export";
import type { ResultExportSnapshot } from "./search/export";
import type { OverviewView } from "./search/session";
import {
  conditionsApplied,
  groupDuplicates,
  resultCount,
  weakFrom,
} from "./search/summary";
import type {
  Card,
  ConditionField,
  ConditionTools,
  ConditionEdit,
  ExtensionCondition,
  FormatCondition,
  InferredLanguage,
  ResourceContext,
  ResourceLink,
  SearchConditions,
  SearchState,
  TemporalCoverage,
  TurnResult,
} from "./api";

function dateLabel(value: string): string {
  const [year, month, day] = value.split("-");
  return `${year} 年${month ? ` ${Number(month)} 月` : ""}${day ? ` ${Number(day)} 日` : ""}`;
}

function lastDay(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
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
  const [start, end] = wholeUnits(time.start, time.end);
  if (start === null)
    return end === null ? "不限時間" : `截至 ${dateLabel(end)}`;
  const startLabel = dateLabel(start);
  if (end === null) return `${startLabel}起`;
  const endLabel = dateLabel(end);
  if (startLabel === endLabel) return startLabel;
  if (start.length === 4 && end.length === 4) return `${start}～${end} 年`;
  return `${startLabel}～${endLabel}`;
}

function coverageLabel({
  start,
  end,
  status,
  source,
}: TemporalCoverage): string {
  if (status === "absent") return "資料集未填涵蓋日期";
  if (status === "invalid") return "日期資訊無法判讀";
  if (status === "partial")
    return `${start === null ? "起始未提供" : dateLabel(start)}～${end === null ? "結束未提供" : dateLabel(end)}`;
  const label = timeLabel({ start, end });
  return source === "title" ? `${label}（取自標題）` : label;
}

type AppliedConditions = SearchConditions | null | undefined;
type AppliedChip = Pick<ConditionChip, "label" | "descriptions"> &
  Partial<Pick<ConditionChip, "group">>;

function appliedChips(conditions: SearchConditions) {
  const { time, formats, extensions } = conditions;
  const chips: AppliedChip[] = [];
  if (time) {
    const label = timeLabel(time);
    const open = time.start === null || time.end === null;
    const description =
      time.start === null && time.end === null
        ? "不限資料涵蓋時間"
        : `資料涵蓋與 ${label}${open ? "的期間" : ""}重疊`;
    chips.push({ label, descriptions: [description] });
  }
  if (formats)
    chips.push({
      label: formatChip(formats),
      descriptions: formatParts(formats),
    });
  if (extensions)
    chips.push({
      label: extensionChip(extensions),
      descriptions: extensionParts(extensions),
    });
  return [...chips, ...catalogChips(conditions)].filter(
    ({ descriptions }) => descriptions.length > 0,
  );
}

function markInferredLanguages<T extends AppliedChip>(
  chips: T[],
  cards: Card[],
  language: SearchConditions["language"],
): T[] {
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
    const selectedLabels = selected.map(languageLabel);
    const different = used
      .map(languageLabel)
      .filter((label) => !selectedLabels.includes(label));
    const suffix = different.length
      ? `（含推測：${different.join("、")}）`
      : "（含推測）";
    const label = `${chip.label}${suffix}`;
    return { ...chip, label, descriptions: [label] };
  });
}

// Dataset-level wording: "lists" means some resource of the dataset declares
// the format; exclusion holds only when every resource declares a format.
function formatParts({ mode, include, exclude }: FormatCondition): string[] {
  const parts: string[] = [];
  if (include.length > 0)
    parts.push(
      mode === "all" && include.length > 1
        ? `同時列有 ${include.join(" 和 ")}`
        : `至少列有 ${include.join(" 或 ")}`,
    );
  if (exclude.length > 0) parts.push(`不含 ${exclude.join("、")}`);
  return parts;
}

function formatChip({ mode, include, exclude }: FormatCondition): string {
  return [
    ...(include.length > 0
      ? [include.join(mode === "all" ? " 且 " : " 或 ")]
      : []),
    ...(exclude.length > 0 ? [`不含 ${exclude.join(" 或 ")}`] : []),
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
  const parts: string[] = [];
  if (include.length > 0)
    parts.push(
      mode === "all" && include.length > 1
        ? `同時有副檔名 ${dotted(include, " 和 ")}`
        : `副檔名有 ${dotted(include, " 或 ")}`,
    );
  if (exclude.length > 0) parts.push(`不含副檔名 ${dotted(exclude, "、")}`);
  return parts;
}

function extensionChip({ mode, include, exclude }: ExtensionCondition): string {
  return [
    ...(include.length > 0
      ? [`副檔名 ${dotted(include, mode === "all" ? " 且 " : " 或 ")}`]
      : []),
    ...(exclude.length > 0 ? [`不含 ${dotted(exclude, " 或 ")}`] : []),
  ].join(" · ");
}

function committedChips(state: SearchState): ConditionChip[] {
  const chips: ConditionChip[] = [];
  if (state.time && (state.time.start || state.time.end)) {
    const time = {
      ...state.time,
      field: "data_coverage",
      relation: "overlaps",
      endpoints: "inclusive",
    } as const;
    const [chip] = appliedChips({
      time,
      formats: null,
      extensions: null,
      place: null,
    });
    chips.push({ group: "time", ...chip });
  }
  for (const group of ["formats", "extensions"] as const) {
    const filter = state[group];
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
        label: label(each),
        descriptions: parts(each),
      });
    }
  }
  return [...chips, ...catalogChips(state)];
}

function catalogChips(
  state: Pick<SearchState, (typeof catalogFields)[number]>,
): ConditionChip[] {
  return catalogFields.flatMap((field) =>
    (["include", "exclude"] as const).flatMap((side) => {
      const values = state[field]?.[side];
      if (!values?.length) return [];
      const name = catalogNames[field];
      const action = side === "include" ? name : `排除${name}`;
      const labels = field === "language" ? values.map(languageLabel) : values;
      const label = `${action} ${labels.join(" 或 ")}`;
      return [{ group: `${field}_${side}`, label, descriptions: [label] }];
    }),
  );
}

const CONDITION_NAMES: Record<ConditionField, string> = {
  time: "時間",
  place: "地點",
  formats: "格式",
  extensions: "副檔名",
  ...catalogNames,
};

const FIELDS = Object.keys(CONDITION_NAMES) as ConditionField[];

function unknownFields(card: Card): ConditionField[] {
  return FIELDS.filter((field) => card.condition_parts[field] === "unknown");
}

// Name the conditions the metadata cannot yet confirm for this dataset.
function unknownLabel(card: Card): string {
  const names = unknownFields(card).map((field) => CONDITION_NAMES[field]);
  return names.length > 0 ? `${names.join("與")}待確認` : "部分條件待確認";
}

const TIME_GAPS: Record<TemporalCoverage["status"], string> = {
  absent: "資料沒有標示涵蓋時間",
  invalid: "涵蓋時間無法判讀",
  partial: "只標示涵蓋時間的一端",
  complete: "涵蓋時間不夠精確",
};

// Why the metadata cannot confirm one condition: missing evidence, which
// is not evidence of a mismatch.
function gap(card: Card, field: ConditionField): string {
  if (field === "time")
    return card.temporal_coverage.source === "title"
      ? "標題的年份不夠精確"
      : TIME_GAPS[card.temporal_coverage.status];
  if (field === "place") return "資料缺少可確認的地理範圍";
  if (field === "formats") return "有檔案無法判定格式";
  if (field === "extensions") return "有檔案無法判定副檔名";
  return `資料沒有標示${CONDITION_NAMES[field]}`;
}

function gaps(cards: Card[]): string {
  const reasons = cards.flatMap((card) => {
    const fields = unknownFields(card);
    return fields.length > 0
      ? fields.map((field) => gap(card, field))
      : ["資料資訊不完整"];
  });
  return [...new Set(reasons)].join("、");
}

// What one applied condition asks for, e.g. "涵蓋 2035 年".
function goal(field: ConditionField, applied: SearchConditions): string {
  if (field === "time" && applied.time) {
    const label = timeLabel(applied.time);
    const open = applied.time.start === null || applied.time.end === null;
    return `涵蓋${/^[0-9]/.test(label) ? " " : ""}${label}${open ? "的期間" : ""}`;
  }
  if (field === "formats" && applied.formats)
    return formatParts(applied.formats).join("、");
  if (field === "extensions" && applied.extensions)
    return extensionParts(applied.extensions).join("、");
  return "";
}

function UnknownNote({
  card,
  applied,
}: {
  card: Card;
  applied: AppliedConditions;
}) {
  const fields = unknownFields(card);
  const reasons = fields.map((field) => {
    const wanted = applied ? goal(field, applied) : "";
    return gap(card, field) + (wanted ? `，不能確定是否${wanted}` : "");
  });
  return (
    <details className="unknown">
      <summary>{unknownLabel(card)}</summary>
      <p>{reasons.length > 0 ? reasons.join("；") : "資料資訊不完整"}。</p>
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
    ...catalogChips(state).map(({ label }) => label),
  ];
}

// The wire carries localized notices. Read only their condition labels,
// including when a notice contains several sentences to fit the response limit.
function omittedConditionNames(result: TurnResult): string[] {
  const names = new Set<string>();
  const notices = [...(result.notices ?? [])];
  if (result.status === "degraded") notices.push(result.message);
  for (const notice of notices) {
    for (const [, values] of notice.matchAll(
      /(?:^|。)未套用的條件：([^。]+)/g,
    )) {
      values.split("、").forEach((value) => names.add(value));
    }
    // Older notices may describe the category without supplying its values.
    for (const [label, name] of [
      ["語言條件", "語言"],
      ["地點排除", "地點排除"],
      ["偏好條件", "偏好"],
      ["時間條件", "時間"],
      ["新的時間條件", "新時間"],
    ]) {
      if (notice.startsWith(`未套用${label}`)) names.add(name);
    }
  }
  if (result.state.unapplied_time && result.status !== "degraded")
    names.add("農曆日期");
  return [...names];
}

function conditionCaption(
  result: TurnResult,
  unconfirmed: boolean,
): string | null {
  const { search } = result;
  const applied = search?.applied_conditions;
  const omitted = omittedConditionNames(result);
  if (omitted.length > 0) return `未套用：${omitted.join("、")}`;
  if (result.status === "degraded") return "一般搜尋，未套用條件";
  if (applied === undefined) return UNKNOWN_CONDITIONS_CAPTION;
  if (!unconfirmed) return null;
  return search?.condition_counts?.match === 0
    ? "沒有結果能確認符合條件"
    : "列出的資料仍待確認是否符合條件";
}

const UNKNOWN_CONDITIONS_CAPTION = "本輪條件套用狀態未確認";

const PLACE_EXCLUSION_NOTICE =
  /未套用的條件：(排除[^。]+)。(目前不支援排除地點，結果可能包含這些地點。)/g;
const SEARCH_CLARIFICATION_NOTICES = new Set([
  "要找哪一筆資料？請提供名稱、來源，或其他能辨識的線索。",
  "想找哪一類資料集？例如河川水質或氣候觀測。",
  "先搜尋你的研究主題。你可以再指定想深入的方向。",
]);

function ResultNotices({
  result,
  unconfirmed,
}: {
  result: TurnResult;
  unconfirmed: boolean;
}) {
  const [dismissed, setDismissed] = useState(false);
  const places = new Set<string>();
  const notices = (result.notices ?? [])
    .map((notice) =>
      notice.replace(
        PLACE_EXCLUSION_NOTICE,
        (_notice, labels: string, reason: string) => {
          labels.split("、").forEach((label) => places.add(label));
          return dismissed ? "" : reason;
        },
      ),
    )
    .filter(Boolean);
  const label = [...places].join("、");
  const area = notices.find((notice) => notice.startsWith("已套用地區："));
  const summary = notices.find(
    (notice) =>
      SEARCH_CLARIFICATION_NOTICES.has(notice) ||
      notice.startsWith("已清除的條件："),
  );

  return (
    <>
      {area && <p className="turn-notice">{area}</p>}
      {summary && <p className="turn-notice">{summary}</p>}
      {label && !dismissed && (
        <div className="conditions place-exclusion-notice">
          <span className="condition-chip condition-control">
            未套用：{label}
            <button
              className="condition-remove"
              type="button"
              aria-label={`清除未套用提示：${label}`}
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
          notices: notices.filter((n) => n !== summary && n !== area),
        }}
        unconfirmed={unconfirmed}
      />
    </>
  );
}

function AboutResult({
  result,
  unconfirmed,
}: {
  result: TurnResult;
  unconfirmed: boolean;
}) {
  const { search, state } = result;
  if (!search) return null;
  const applied = search.applied_conditions;
  const caption = conditionCaption(result, unconfirmed);
  const lunar = result.status !== "degraded" && state.unapplied_time;
  const generalOrder = search.warnings.some(
    (warning) => warning === "general_order" || warning.startsWith("rerank_"),
  );
  const kept = [state.topic, ...stateParts(state)].filter(Boolean);
  const unknown = result.status !== "degraded" && applied === undefined;
  const hasDetails =
    result.status === "degraded" ||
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
    ? FIELDS.filter((field) => applied[field])
        .map((field) => goal(field, applied))
        .join("、")
    : "";
  return (
    <div
      className={caption ? "result-context condition-notice" : "result-context"}
    >
      {caption && <p className="condition-caption">{caption}</p>}
      <details className="diagnostics">
        <summary>關於這次結果</summary>
        <div className="result-details">
          {result.status === "degraded" ? (
            <>
              <p>{result.message}</p>
              {kept.length > 0 && <p>下次搜尋沿用：{kept.join(" · ")}</p>}
            </>
          ) : unknown ? (
            <>
              {caption !== UNKNOWN_CONDITIONS_CAPTION && (
                <p>{UNKNOWN_CONDITIONS_CAPTION}。</p>
              )}
              {kept.length > 0 && <p>目前保留：{kept.join(" · ")}</p>}
            </>
          ) : null}
          {lunar && <p>農曆日期只作文字搜尋：{lunar.text}</p>}
          {result.notices?.map((notice, index) => (
            <p className="calendar-note" key={index}>
              {notice}
            </p>
          ))}
          {unconfirmed && (
            <p>
              {counts?.match === 0
                ? `比對的 ${counts.unknown} 筆資料都缺少足夠資訊。`
                : "顯示的資料都缺少足夠資訊。"}
              {wanted && `待確認：${wanted}。`}
              原因：{gaps(search.cards)}。
            </p>
          )}
          {generalOrder && <p>本輪使用一般搜尋順序。</p>}
        </div>
      </details>
    </div>
  );
}

export function TurnNotice({
  result,
  hasEarlierResults,
}: {
  result: TurnResult;
  hasEarlierResults: boolean;
}) {
  if (result.catalog_sources) {
    if (!result.catalog_sources.length) return null;
    return (
      <div className="resource-contexts" aria-label="目錄來源">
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
        檔案版本 {date}{" "}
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
    return <p className="turn-notice">{result.followup_notice}</p>;
  if (result.status === "clarification_required")
    return <p className="turn-notice">新條件尚未套用。</p>;
  if (result.status === "rejected" && hasEarlierResults)
    return <p className="turn-notice">本輪未套用新條件。</p>;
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

function ResourcePreview({
  resource,
  onOpen,
}: {
  resource: ResourceContext;
  onOpen: () => void;
}) {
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
            {resource.name.trim() || "查看檔案來源"}{" "}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          resource.name
        )}
      </div>
      {resource.format === "CSV" ? (
        <details>
          <summary>CSV 欄位（節錄）</summary>
          <div
            className="resource-columns"
            tabIndex={0}
            aria-label="CSV 欄位節錄"
          >
            {resource.columns.map((column, index) => (
              <code key={index}>{column}</code>
            ))}
          </div>
        </details>
      ) : (
        <p>
          <strong>檔案摘錄：</strong>
          {resource.excerpt}
        </p>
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
  if (overview.state === "none") return null;
  const missingCoverage =
    overview.state === "ready" &&
    overview.sentences.some(({ sources }) =>
      sources.some(
        (rank) => cards[rank - 1]?.temporal_coverage.status === "absent",
      ),
    );
  return (
    <section className="overview" aria-label="AI 摘要">
      <h3 className="overview-title">
        <span aria-hidden="true">✦</span> AI 摘要
      </h3>
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {overview.state === "ready"
          ? "AI 摘要已就緒。"
          : overview.state === "failed"
            ? overview.message
            : ""}
      </p>
      {overview.state === "loading" && (
        <p className="overview-status">正在整理相關資料的重點…</p>
      )}
      {overview.state === "ready" && (
        <>
          <p className="overview-text">
            {overview.sentences.map((sentence, index) => {
              const text = sentence.text.trimEnd();
              const ending = text.match(/\S\p{M}*\p{P}*$/u)?.[0] ?? text;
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
                          aria-label={`來源：第 ${rank} 筆「${cards[rank - 1]?.title ?? ""}」`}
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
          {showNote && (
            <p className="overview-note">
              AI 依資料集描述整理，詳情請看原始資料。
              {missingCoverage && "描述提到的年份可能未填在涵蓋日期欄位。"}
            </p>
          )}
          <AnswerFeedback />
        </>
      )}
      {overview.state === "failed" && (
        <p className="overview-status">
          {overview.message}
          {overview.retry && onRetry && (
            <>
              {" "}
              <button className="text-button" onClick={onRetry}>
                再試一次
              </button>
            </>
          )}
        </p>
      )}
    </section>
  );
}

function ResultCard({
  card,
  rank,
  id,
  applied,
  weak,
  report,
  duplicates,
}: {
  card: Card;
  rank: number;
  id?: string;
  applied: AppliedConditions;
  weak: boolean;
  report?: ReportInteraction;
  duplicates?: ReactNode;
}) {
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
  function reportClick() {
    void report?.({ action: "result_click", ...target }).catch(() => {});
  }
  return (
    <article className="result-card" id={id} tabIndex={id ? -1 : undefined}>
      <h3 className="card-title">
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
            {title || "查看資料集"}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          title || "未命名資料集"
        )}
      </h3>
      <div className="card-byline">
        <span>{card.organization_title || "depositar"}</span>
        <span className="card-marks">
          {weak && <span className="weak-label">關聯較弱</span>}
          <span className="card-rank">{String(rank).padStart(2, "0")}</span>
        </span>
      </div>
      {summary && (
        <p className="excerpt">
          <strong>{summaryLabels[summary.source]}</strong> {summary.text}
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
          aria-label={`${expanded ? "收合描述" : "展開描述"}：${title || "未命名資料集"}`}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? "收合描述" : "展開描述"}
        </button>
      )}
      {!!card.matched_resources?.length && (
        <div className="resource-contexts" aria-label="符合搜尋的資源">
          {card.matched_resources.map((resource) => (
            <div className="resource-name" key={resource.url}>
              {resource.format && <span>{resource.format}</span>}
              <ResourceLanding resource={resource} onOpen={reportClick} />
            </div>
          ))}
        </div>
      )}
      {card.resource_context.length > 0 && (
        <div className="resource-contexts" aria-label="檔案內容節錄">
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
          <summary>此目錄未提供檔案連結</summary>
          <ul>
            {missing_links.map((name, index) => (
              <li key={index}>{name}</li>
            ))}
          </ul>
        </details>
      )}
      <div className="format-tags" aria-label="資料集資訊">
        <span className="card-coverage">
          {card.temporal_coverage.status !== "absent" && "資料涵蓋："}
          {coverageLabel(card.temporal_coverage)}
        </span>
        {filename_years.length > 0 && (
          <span>檔名年份：{filename_years.join("、")}</span>
        )}
        {card.language?.length ? (
          <span>{card.language.map(languageLabel).join("、")}</span>
        ) : card.inferred_language ? (
          <span>推測：{languageLabel(card.inferred_language)}</span>
        ) : null}
        {card.resource_formats.map((format) => (
          <span key={format}>{format}</span>
        ))}
        {card.condition_status === "unknown" && (
          <UnknownNote card={card} applied={applied} />
        )}
        <CardFeedback {...target} />
      </div>
      {duplicates}
    </article>
  );
}

// Weaker results stay in the page, ranked and labelled, behind one button.
function WeakResults({
  count,
  children,
}: {
  count: number;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const region = useId();
  return (
    <div className="weak-results">
      <button
        type="button"
        className="weak-toggle"
        aria-expanded={open}
        aria-controls={region}
        onClick={() => setOpen(!open)}
      >
        {`${open ? "收合" : "顯示"} ${count} 筆關聯較弱的結果`}
      </button>
      <div id={region} role="group" aria-label="關聯較弱的結果" hidden={!open}>
        {children}
      </div>
    </div>
  );
}

function ExportControls({
  snapshot,
  canExport,
}: {
  snapshot: ResultExportSnapshot | null;
  canExport?: (snapshot: ResultExportSnapshot) => boolean;
}) {
  const disclosure = useRef<HTMLDetailsElement>(null);
  const trigger = useRef<HTMLElement>(null);
  const [error, setError] = useState("");
  const available = snapshot !== null && canExport?.(snapshot) === true;
  const unavailable = "本輪清單暫時無法下載。";

  function closeMenu() {
    trigger.current?.focus();
    if (disclosure.current) disclosure.current.open = false;
  }

  function download(format: "csv" | "json") {
    if (!snapshot || !canExport?.(snapshot)) {
      setError(unavailable);
      return;
    }
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const file = serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) {
        setError(unavailable);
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
          ? "清單超過下載大小上限，未產生檔案。"
          : "無法下載此輪清單，請稍後重試。",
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
        setError(event.currentTarget.open && !available ? unavailable : "");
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
        下載 <span aria-hidden="true">▾</span>
      </summary>
      <div className="export-actions">
        {(["csv", "json"] as const).map((format) => (
          <button
            key={format}
            type="button"
            aria-label={`下載清單 ${format.toUpperCase()}`}
            disabled={!available}
            onClick={() => download(format)}
          >
            {format.toUpperCase()}
          </button>
        ))}
        {error && <p role="alert">{error}</p>}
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
    onEdit: (edit: ConditionEdit, label: string) => Promise<false | void>;
  };
}) {
  if (!result.search) return null;
  const { cards } = result.search;
  const { count, label: countLabel } = resultCount(result.search);
  const weak = weakFrom(result.search);
  const visibleCount = Math.max(
    weak ?? cards.length,
    result.comparison_visible_count ?? 0,
  );
  const applied = result.search.applied_conditions;
  const mapArea = isMapArea(applied?.place);
  const grouped = conditionsApplied(result.search) && applied ? applied : null;
  const unconfirmed =
    grouped !== null &&
    cards.length > 0 &&
    cards.every((item) => item.condition_status !== "match");
  const chips = grouped ? appliedChips(grouped) : [];
  const activeChips = conditionEditor
    ? committedChips(conditionEditor.state).filter(
        ({ group }) => conditionEditor.tools.ids[group],
      )
    : [];
  const describe = (items: { descriptions: string[] }[]) =>
    items.flatMap(({ descriptions }) => descriptions).join("；");
  const hasAppliedChips = chips.length > 0;
  const showAppliedChips =
    hasAppliedChips &&
    (!conditionEditor || describe(chips) !== describe(activeChips));
  const topic = result.status === "ok" ? result.state.topic : null;
  const zeroConfirmed = count === 0 && !!(grouped || mapArea);
  const place = areaLabel(applied?.place ?? undefined);
  const relaxChips = showAppliedChips ? [] : activeChips;
  const relaxChoices = [
    ...relaxChips,
    ...(mapArea && place ? [{ group: "place" as const, label: place }] : []),
  ].flatMap(({ group, label }) => {
    const id = conditionEditor?.tools.ids[group];
    return id ? [{ group, label, id }] : [];
  });
  const renderCard = (index: number, duplicates?: ReactNode) => (
    <ResultCard
      key={cards[index].dataset_id}
      card={cards[index]}
      report={report}
      rank={index + 1}
      id={anchor && cardAnchor(anchor, index + 1)}
      applied={applied}
      weak={weak !== null && index >= weak}
      duplicates={duplicates}
    />
  );
  const primaryIndexes: number[] = [];
  const weakerIndexes: number[] = [];
  const pendingIndexes: number[] = [];
  const noLocationIndexes: number[] = [];
  for (const [index, item] of cards.entries()) {
    if (mapArea && item.condition_parts.place === "unknown")
      noLocationIndexes.push(index);
    else if ((grouped || mapArea) && item.condition_status !== "match")
      pendingIndexes.push(index);
    else if (index >= visibleCount) weakerIndexes.push(index);
    else primaryIndexes.push(index);
  }
  const groups = groupDuplicates(cards, [
    ...primaryIndexes,
    ...weakerIndexes,
    ...pendingIndexes,
    ...noLocationIndexes,
  ]);
  const renderSection = (indexes: number[]) =>
    indexes.flatMap((index) => {
      const duplicates = groups.get(index);
      if (!duplicates) return [];
      return [
        renderCard(
          index,
          duplicates.length > 0 && (
            <details>
              <summary>另有 {duplicates.length} 筆相同資料</summary>
              {duplicates.map((member) => renderCard(member))}
            </details>
          ),
        ),
      ];
    });
  const primary = renderSection(primaryIndexes);
  const weaker = renderSection(weakerIndexes);
  const pending = renderSection(pendingIndexes);
  const noLocation = renderSection(noLocationIndexes);
  const locationCount = cards.filter(
    (item) => item.condition_parts.place === "match",
  ).length;
  return (
    <div className="results">
      {zeroConfirmed && (
        <RelaxConditions
          choices={relaxChoices}
          disabled={conditionEditor?.disabled ?? disabled}
          onEdit={conditionEditor?.onEdit}
          onRelax={onRelax}
        />
      )}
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
            <span className="result-count">{count}</span> {countLabel}
            {result.timing_ms.total !== undefined && (
              <span className="result-duration">
                {(result.timing_ms.total / 1000).toFixed(1)} 秒
              </span>
            )}
          </span>
          {topic && !conditionEditor && !showAppliedChips && (
            <span className="search-topic">主題：{topic}</span>
          )}
        </div>
        {exportSnapshot !== undefined && (
          <ExportControls
            snapshot={exportSnapshot}
            canExport={canExportSnapshot}
          />
        )}
      </div>
      {result.condition_warning && (
        <ConditionGuidance
          warning={result.condition_warning}
          editor={conditionEditor}
        />
      )}
      {showAppliedChips && (
        <div className="conditions" role="group" aria-label="本輪搜尋條件">
          {topic && !conditionEditor && (
            <span className="condition-chip search-topic">
              <span className="sr-only">主題：</span>
              {topic}
            </span>
          )}
          {markInferredLanguages(chips, cards, grouped?.language).map(
            ({ label, descriptions }) => (
              <span
                className="condition-chip"
                key={label}
                title={descriptions.join("；")}
              >
                <span aria-hidden="true">{label}</span>
                {descriptions.map((description) => (
                  <span className="applied-item sr-only" key={description}>
                    {description}
                  </span>
                ))}
              </span>
            ),
          )}
        </div>
      )}
      {conditionEditor && (
        <ConditionToolbar
          {...conditionEditor}
          chips={
            showAppliedChips
              ? activeChips
              : markInferredLanguages(activeChips, cards, grouped?.language)
          }
          facets={result.status === "ok" ? result.search.facets : undefined}
          topic={topic}
          applied={hasAppliedChips && !showAppliedChips}
          appliedCount={(showAppliedChips ? chips : activeChips).length}
        />
      )}
      {conditionEditor?.notice}
      <ResultNotices result={result} unconfirmed={unconfirmed} />
      {mapArea && (
        <p className="result-context">
          本輪結果 ·{" "}
          {applied?.place?.startsWith("bbox:") ? "框選範圍內" : "縣市範圍內"}{" "}
          {locationCount} 筆 · 位置未知 {noLocation.length} 筆
        </p>
      )}
      {primary}
      {pending.length > 0 && (
        <details className="unconfirmed-results">
          <summary>查看 {pending.length} 筆條件待確認的結果</summary>
          {pending}
        </details>
      )}
      {noLocation.length > 0 && (
        <details className="unconfirmed-results">
          <summary>查看 {noLocation.length} 筆沒有位置資訊的結果</summary>
          {noLocation}
        </details>
      )}
      {weaker.length > 0 && (
        <WeakResults count={weaker.length}>{weaker}</WeakResults>
      )}
      {showMore && conditionEditor && (
        <button
          type="button"
          className="show-more-results"
          disabled={conditionEditor.disabled}
          onClick={() =>
            void conditionEditor.onEdit({ op: "repeat" }, "顯示更多結果")
          }
        >
          顯示更多結果
        </button>
      )}
      {overview?.state !== "ready" && overview?.state !== "loading" && (
        <AnswerFeedback />
      )}
    </div>
  );
}
