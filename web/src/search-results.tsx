import { Fragment, useId, useState } from "react";
import type { ReactNode } from "react";
import { safeDatasetUrl } from "./api";
import { ResultExportError, serializeResultExport } from "./search/export";
import type { ResultExportSnapshot } from "./search/export";
import type { OverviewView } from "./search/session";
import { conditionsApplied, weakFrom } from "./search/summary";
import type {
  Card,
  ConditionField,
  ExtensionCondition,
  FormatCondition,
  ResourceContext,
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
  if (status === "absent") return "未提供";
  if (status === "invalid") return "日期資訊無法判讀";
  if (status === "partial")
    return `${start === null ? "起始未提供" : dateLabel(start)}～${end === null ? "結束未提供" : dateLabel(end)}`;
  const label = timeLabel({ start, end });
  return source === "title" ? `${label}（取自標題）` : label;
}

type AppliedConditions = SearchConditions | null | undefined;

function appliedParts({
  time,
  formats,
  extensions,
}: SearchConditions): string[] {
  const parts: string[] = [];
  if (time) {
    if (time.start === null && time.end === null)
      parts.push("不限資料涵蓋時間");
    else {
      const open = time.start === null || time.end === null;
      parts.push(`資料涵蓋與 ${timeLabel(time)}${open ? "的期間" : ""}重疊`);
    }
  }
  if (formats) parts.push(...formatParts(formats));
  if (extensions) parts.push(...extensionParts(extensions));
  return parts;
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
      ? [include.join(mode === "all" ? " + " : " / ")]
      : []),
    ...(exclude.length > 0 ? [`不含 ${exclude.join("、")}`] : []),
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
      ? [`副檔名 ${dotted(include, mode === "all" ? " + " : " / ")}`]
      : []),
    ...(exclude.length > 0 ? [`不含 ${dotted(exclude, "、")}`] : []),
  ].join(" · ");
}

const CONDITION_NAMES: Record<ConditionField, string> = {
  time: "時間",
  formats: "格式",
  extensions: "副檔名",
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
  return field === "formats" ? "有檔案無法判定格式" : "有檔案無法判定副檔名";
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
    <p className="unknown">
      <strong>{unknownLabel(card)}</strong>：
      {reasons.length > 0 ? reasons.join("；") : "資料資訊不完整"}。
      {fields.includes("formats") && "格式標籤只列出來源標示的格式。"}
    </p>
  );
}

// Shown above the results when none of them is confirmed, so empty or
// unrelated-looking tags do not read as an error.
function UnconfirmedNotice({
  search,
  applied,
}: {
  search: NonNullable<TurnResult["search"]>;
  applied: SearchConditions;
}) {
  const fields = FIELDS.filter((field) => applied[field]);
  const wanted = fields.length === 1 ? goal(fields[0], applied) : "";
  const counts = search.condition_counts;
  // The counts cover every checked candidate, not only the cards shown.
  const none = counts !== undefined && counts.match === 0;
  return (
    <div className="condition-notice" role="note" aria-label="條件確認說明">
      <p>
        <strong>
          {none ? "沒有結果能確認" : "列出的結果都無法確認"}
          {wanted || "同時符合所有條件"}
        </strong>
      </p>
      <p>
        {none && `比對的 ${counts.unknown} 筆候選都缺少足夠資訊。`}
        原因：{gaps(search.cards)}
        。缺少資訊不代表不符合，所以結果仍列在下方，請到資料集頁面確認。
      </p>
    </div>
  );
}

function stateParts({ time, formats, extensions }: SearchState): string[] {
  return [
    ...(time ? [timeLabel(time)] : []),
    ...(formats ? [formatChip(formats)] : []),
    ...(extensions ? [extensionChip(extensions)] : []),
  ];
}

// An omitted field means the API did not report it; null means no filter ran.
function appliedSummary(result: TurnResult): string {
  const applied: AppliedConditions = result.search?.applied_conditions;
  if (applied === null) return "未套用任何篩選";
  if (applied !== undefined)
    return appliedParts(applied).join(" · ") || "無日期或格式篩選";
  return ["套用狀態未知", ...stateParts(result.state)].join(" · ");
}

/** A busy service searched the user's text alone; the conditions wait. */
function PlainSearch({ state }: { state: SearchState }) {
  const kept = [state.topic, ...stateParts(state)].filter(Boolean);
  return (
    <div className="conditions" role="group" aria-label="一般搜尋">
      <p className="conditions-line">
        <strong>一般搜尋</strong>
        <span className="status-text">
          只依你輸入的文字搜尋，未套用條件、未依相關度重新排序，也不產生 AI
          摘要。
        </span>
      </p>
      {kept.length > 0 && (
        <p className="conditions-line">
          <strong>保留的條件</strong>
          <span className="status-text">
            {kept.join(" · ")}（下一輪搜尋時沿用）
          </span>
        </p>
      )}
    </div>
  );
}

function Conditions({ result }: { result: TurnResult }) {
  const { state } = result;
  const applied: AppliedConditions = result.search?.applied_conditions;
  const lunar = state.unapplied_time && (
    <span className="chip">{state.unapplied_time.text}（僅文字搜尋）</span>
  );
  if (applied === undefined)
    return (
      <div className="conditions" role="group" aria-label="本輪條件">
        <p className="conditions-line">
          <strong>本輪條件</strong>
          <span className="status-text">
            套用狀態未知：回應未提供實際套用的篩選。
          </span>
        </p>
        <div className="chips">
          <span className="chip topic">{state.topic}</span>
          {state.time && <span className="chip">{timeLabel(state.time)}</span>}
          {lunar}
          {state.formats && (
            <span className="chip">{formatChip(state.formats)}</span>
          )}
          {state.extensions && (
            <span className="chip">{extensionChip(state.extensions)}</span>
          )}
        </div>
      </div>
    );
  const parts = applied === null ? [] : appliedParts(applied);
  return (
    <div className="conditions" role="group" aria-label="本輪搜尋條件">
      <div className="chips">
        <span className="chip topic">{state.topic}</span>
        {lunar}
      </div>
      <p className="conditions-line">
        <strong>本輪已套用</strong>
        {parts.length === 0 ? (
          <span className="applied-item">
            {applied === null ? "無（未套用任何篩選）" : "無日期或格式篩選"}
          </span>
        ) : (
          parts.map((part, index) => (
            <span className="applied-item" key={part}>
              {index > 0 && <span aria-hidden="true">· </span>}
              {part}
            </span>
          ))
        )}
      </p>
    </div>
  );
}

/** Explain a turn that kept the earlier conditions instead of searching. */
export function TurnNotice({
  result,
  previous,
  showReplyGuidance,
}: {
  result: TurnResult;
  previous?: TurnResult;
  showReplyGuidance: boolean;
}) {
  if (
    result.search ||
    (result.status !== "clarification_required" && result.status !== "rejected")
  )
    return null;
  const clarification = result.status === "clarification_required";
  return (
    <div className="turn-notice">
      <p>
        <strong>{clarification ? "需要補充" : "這次輸入未採用"}</strong>
        <span className="status-text">
          {clarification
            ? "新條件尚未套用。"
            : "新條件尚未套用，原搜尋條件維持不變。"}
          {clarification && showReplyGuidance && "請在下方搜尋框回覆上述問題。"}
        </span>
      </p>
      {previous && (
        <p>
          <strong>上次結果</strong>
          <span className="status-text">
            仍可閱讀 · {appliedSummary(previous)}
          </span>
        </p>
      )}
    </div>
  );
}

function ResourcePreview({ resource }: { resource: ResourceContext }) {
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
}: {
  overview: OverviewView;
  cards: Card[];
  anchor: string;
  onRetry?: () => void;
}) {
  if (overview.state === "none") return null;
  return (
    <section
      className="overview"
      aria-label="AI 摘要"
      aria-live="polite"
      aria-busy={overview.state === "loading"}
    >
      <h2 className="overview-title">
        <span aria-hidden="true">✦</span> AI 摘要
      </h2>
      {overview.state === "loading" && (
        <p className="overview-status">正在整理相關資料的重點…</p>
      )}
      {overview.state === "ready" && (
        <>
          <p className="overview-text">
            {overview.sentences.map((sentence, index) => (
              <Fragment key={index}>
                {sentence.text}
                {sentence.sources.map((rank) => (
                  <a
                    className="overview-cite"
                    key={rank}
                    href={`#${cardAnchor(anchor, rank)}`}
                    aria-label={`來源：第 ${rank} 筆「${cards[rank - 1]?.title ?? ""}」`}
                  >
                    {rank}
                  </a>
                ))}{" "}
              </Fragment>
            ))}
          </p>
          <p className="overview-note">
            由 AI 依下列資料集的描述整理，可能不完整，請以資料集頁面為準。
          </p>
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
  level = 3,
}: {
  card: Card;
  rank: number;
  id?: string;
  applied: AppliedConditions;
  weak: boolean;
  level?: 3 | 4;
}) {
  const [expanded, setExpanded] = useState(false);
  const Title = level === 4 ? "h4" : "h3";
  const url = safeDatasetUrl(card.url);
  const collapsible = card.snippet.length > 120;
  return (
    <article className="result-card" id={id}>
      <div className="card-eyebrow">
        <span>{card.organization_title || "depositar"}</span>
        <span className="card-marks">
          {weak && <span className="weak-label">關聯較弱</span>}
          <span className="card-rank">{String(rank).padStart(2, "0")}</span>
        </span>
      </div>
      <Title className="card-title">
        {url ? (
          <a href={url} target="_blank" rel="noopener noreferrer">
            {card.title}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          card.title
        )}
      </Title>
      <p className={collapsible && !expanded ? "excerpt clamped" : "excerpt"}>
        {card.snippet}
      </p>
      {collapsible && (
        <button
          className="text-button"
          aria-expanded={expanded}
          aria-label={`${expanded ? "收合" : "展開"}「${card.title}」的描述`}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? "收合描述" : "展開描述"}
        </button>
      )}
      {card.resource_context.length > 0 && (
        <div className="resource-contexts" aria-label="檔案內容節錄">
          {card.resource_context.map((resource) => (
            <ResourcePreview key={resource.resource_id} resource={resource} />
          ))}
        </div>
      )}
      {card.condition_status === "unknown" && (
        <UnknownNote card={card} applied={applied} />
      )}
      <div className="card-foot">
        <div className="format-tags" aria-label="資料集資訊">
          <span>資料涵蓋：{coverageLabel(card.temporal_coverage)}</span>
          {card.resource_formats.map((format) => (
            <span key={format}>{format}</span>
          ))}
        </div>
        {url && (
          <a
            className="source-link"
            href={url}
            target="_blank"
            rel="noopener noreferrer"
          >
            查看資料集 <span aria-hidden="true">↗</span>
          </a>
        )}
      </div>
    </article>
  );
}

type Run = { start: number; cards: Card[]; confirmed: boolean };

// Consecutive cards sharing a condition status within one relevance tier.
// The API orders confirmed before unconfirmed inside each tier, so the
// groups keep the ranked order and every card keeps its rank.
function conditionRuns(cards: Card[], weak: number | null): Run[] {
  const runs: Run[] = [];
  cards.forEach((card, index) => {
    const confirmed = card.condition_status === "match";
    const last = runs[runs.length - 1];
    if (last && last.confirmed === confirmed && index !== weak)
      last.cards.push(card);
    else runs.push({ start: index, cards: [card], confirmed });
  });
  return runs;
}

// Shown first when no result reaches the relevance floor: the honest
// answer and what to try, before the collapsed weaker results.
function NoRelevantNotice({ filtered }: { filtered: boolean }) {
  return (
    <div className="relevance-notice" role="note" aria-label="相關性說明">
      <p>
        <strong>沒有找到和這次描述明顯相關的資料</strong>
      </p>
      <p>
        可以換個說法或改用更常見的名稱再試
        {filtered && "，也可以放寬時間、格式或副檔名條件"}
        。關聯較弱的結果預設收合在下方。
      </p>
    </div>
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
  const [error, setError] = useState("");
  const available = snapshot !== null && canExport?.(snapshot) === true;

  function download(format: "csv" | "json") {
    if (!snapshot || !canExport?.(snapshot)) return;
    let url: string | undefined;
    let link: HTMLAnchorElement | undefined;
    try {
      const file = serializeResultExport(snapshot, format);
      if (!canExport(snapshot)) return;
      url = URL.createObjectURL(new Blob([file.content], { type: file.mime }));
      link = document.createElement("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      link.click();
      setError("");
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
    <div className="result-export" aria-label="下載本次結果清單">
      <div className="export-actions">
        <button
          className="text-button"
          disabled={!available}
          onClick={() => download("csv")}
        >
          下載清單 CSV
        </button>
        <button
          className="text-button"
          disabled={!available}
          onClick={() => download("json")}
        >
          下載清單 JSON
        </button>
      </div>
      <p>
        {available
          ? "僅含本次顯示的有界清單，不代表全部符合結果；資料狀態以此快照為準。"
          : "此輪未提供可確認的清單資料，下載暫時不可用。"}
      </p>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

export function Results({
  result,
  exportSnapshot,
  canExportSnapshot,
  anchor,
  overview,
  onRetryOverview,
}: {
  result: TurnResult;
  exportSnapshot?: ResultExportSnapshot | null;
  canExportSnapshot?: (snapshot: ResultExportSnapshot) => boolean;
  anchor?: string;
  overview?: OverviewView;
  onRetryOverview?: () => void;
}) {
  if (!result.search) return null;
  const { cards } = result.search;
  const weak = weakFrom(result.search);
  const applied = result.search.applied_conditions;
  const grouped = conditionsApplied(result.search) && applied ? applied : null;
  const card = (item: Card, index: number, level?: 4) => (
    <ResultCard
      key={item.dataset_id}
      card={item}
      rank={index + 1}
      id={anchor && cardAnchor(anchor, index + 1)}
      applied={applied}
      weak={weak !== null && index >= weak}
      level={level}
    />
  );
  const group = (run: Run) => (
    <div className="result-group" key={run.start}>
      <h3 className="result-group-title">
        {run.confirmed ? "符合條件" : `條件待確認（${gaps(run.cards)}）`}{" "}
        <span className="result-group-count">{run.cards.length} 筆</span>
      </h3>
      {run.cards.map((item, offset) => card(item, run.start + offset, 4))}
    </div>
  );
  // The cards ranked in [from, to); no condition group crosses the first
  // weaker card, so the relevant tier and the weaker tier render apart.
  const tier = (from: number, to: number) =>
    grouped
      ? conditionRuns(cards, weak)
          .filter((run) => run.start >= from && run.start < to)
          .map(group)
      : cards.slice(from, to).map((item, offset) => card(item, from + offset));
  return (
    <div className="results">
      {result.status === "degraded" ? (
        <PlainSearch state={result.state} />
      ) : (
        <Conditions result={result} />
      )}
      {result.notices?.map((notice) => (
        <p className="calendar-note" key={notice}>
          {notice}
        </p>
      ))}
      {weak === 0 && <NoRelevantNotice filtered={grouped !== null} />}
      {grouped &&
        cards.length > 0 &&
        cards.every((item) => item.condition_status !== "match") && (
          <UnconfirmedNotice search={result.search} applied={grouped} />
        )}
      {overview && anchor && (
        <OverviewPanel
          overview={overview}
          cards={result.search.cards}
          anchor={anchor}
          onRetry={onRetryOverview}
        />
      )}
      <div className="result-note">
        <span>
          資料集{" "}
          <span className="result-count">{result.search.cards.length}</span>
        </span>
        <span>{(result.timing_ms.total / 1000).toFixed(1)} 秒</span>
      </div>
      {exportSnapshot !== undefined && (
        <ExportControls
          snapshot={exportSnapshot}
          canExport={canExportSnapshot}
        />
      )}
      {result.search.cards.length === 0 && (
        <p className="notice">試著放寬年份、移除格式限制，或換個主題再找找。</p>
      )}
      {tier(0, weak ?? cards.length)}
      {weak !== null && (
        <WeakResults count={cards.length - weak}>
          {tier(weak, cards.length)}
        </WeakResults>
      )}
      <details className="diagnostics">
        <summary>搜尋詳情</summary>
        <p>
          資料來源：公開 metadata 快照，以及已建入索引的 CSV 欄位與 PDF
          文字節錄。
        </p>
        <p>
          地名僅作文字比對，未啟用地理篩選。日期指資料涵蓋範圍，不是上架日期。
        </p>
        <p>
          API 版本：<code>{result.revision}</code>
        </p>
        <p>
          快照：<code>{result.search.catalog_manifest_sha256}</code>
        </p>
        {result.search.warnings.length > 0 && (
          <p>診斷：{result.search.warnings.join(", ")}</p>
        )}
      </details>
    </div>
  );
}
