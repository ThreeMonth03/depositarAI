import { Fragment, useState } from "react";
import { safeDatasetUrl } from "./api";
import { ResultExportError, serializeResultExport } from "./search/export";
import type { ResultExportSnapshot } from "./search/export";
import type { OverviewView } from "./search/session";
import { weakFrom } from "./search/summary";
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

function timeLabel({ start, end }: NonNullable<SearchState["time"]>): string {
  if (start === null)
    return end === null ? "不限時間" : `截至 ${dateLabel(end)}`;
  const startLabel = dateLabel(start);
  if (end === null) return `${startLabel}起`;
  const endLabel = dateLabel(end);
  if (startLabel === endLabel) return startLabel;
  if (start.length === 4 && end.length === 4) return `${start}～${end} 年`;
  return `${startLabel}～${endLabel}`;
}

function coverageLabel({ start, end, status }: TemporalCoverage): string {
  if (status === "absent") return "未提供";
  if (status === "invalid") return "日期資訊無法判讀";
  if (status === "partial")
    return `${start === null ? "起始未提供" : dateLabel(start)}～${end === null ? "結束未提供" : dateLabel(end)}`;
  return timeLabel({ start, end });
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

// Name the conditions the metadata cannot yet confirm for this dataset.
function unknownLabel(card: Card): string {
  const names = (Object.keys(CONDITION_NAMES) as ConditionField[])
    .filter((field) => card.condition_parts[field] === "unknown")
    .map((field) => CONDITION_NAMES[field]);
  return names.length > 0 ? `${names.join("與")}待確認` : "部分條件待確認";
}

// An omitted field means the API did not report it; null means no filter ran.
function appliedSummary(result: TurnResult): string {
  const applied: AppliedConditions = result.search?.applied_conditions;
  if (applied === null) return "未套用任何篩選";
  if (applied !== undefined)
    return appliedParts(applied).join(" · ") || "無日期或格式篩選";
  const { time, formats, extensions } = result.state;
  return [
    "套用狀態未知",
    ...(time ? [timeLabel(time)] : []),
    ...(formats ? [formatChip(formats)] : []),
    ...(extensions ? [extensionChip(extensions)] : []),
  ].join(" · ");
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
}: {
  card: Card;
  rank: number;
  id?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const url = safeDatasetUrl(card.url);
  const collapsible = card.snippet.length > 120;
  return (
    <article className="result-card" id={id}>
      <div className="card-eyebrow">
        <span>{card.organization_title || "depositar"}</span>
        <span className="card-rank">{String(rank).padStart(2, "0")}</span>
      </div>
      <h3>
        {url ? (
          <a href={url} target="_blank" rel="noopener noreferrer">
            {card.title}
            <span aria-hidden="true">↗</span>
          </a>
        ) : (
          card.title
        )}
      </h3>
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
      <div className="card-foot">
        <div className="format-tags" aria-label="資料集資訊">
          <span>資料涵蓋：{coverageLabel(card.temporal_coverage)}</span>
          {card.resource_formats.map((format) => (
            <span key={format}>{format}</span>
          ))}
        </div>
        {card.condition_status === "unknown" && (
          <span
            className="unknown"
            title="資料的時間或格式資訊不完整，尚無法確認所有搜尋條件。"
          >
            {unknownLabel(card)}
          </span>
        )}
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
  const weak = weakFrom(result.search);
  return (
    <div className="results">
      <Conditions result={result} />
      {result.notices?.map((notice) => (
        <p className="calendar-note" key={notice}>
          {notice}
        </p>
      ))}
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
      {result.search.cards.map((card, index) => (
        <Fragment key={card.dataset_id}>
          {index === weak && (
            <p className="weak-divider" role="note">
              {weak === 0
                ? "沒有明顯相關的結果，以下結果關聯較弱。"
                : "以下結果與你的描述關聯較弱。"}
            </p>
          )}
          <ResultCard
            card={card}
            rank={index + 1}
            id={anchor && cardAnchor(anchor, index + 1)}
          />
        </Fragment>
      ))}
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
