import limits from "../generated/limits";

export const MAX_QUERY_LENGTH = limits.questionCharacters;

// Match the catalog's pairs, keeping apostrophes inside words intact.
const quotations = [
  /"[^"]*"|“[^“”]*”|「[^「」]*」|『[^『』]*』|《[^《》]+》|〈[^〈〉]+〉/gu,
  /‘[^‘’]*’(?![a-zA-Z0-9])|(?<![a-zA-Z0-9])'[^']*'(?![a-zA-Z0-9])/gu,
];

export function questionWithoutQuotes(question?: string, phrase?: string) {
  if (!question || !phrase) return undefined;
  const matches = quotations
    .flatMap((pattern) => Array.from(question.matchAll(pattern)))
    .filter(([pair]) => pair.slice(1, -1).trim() === phrase);
  if (matches.length !== 1) return undefined;
  const { index, 0: pair } = matches[0];
  const before = question.slice(0, index);
  const inside = pair.slice(1, -1);
  const after = question.slice(index + pair.length);
  const word = /[\p{Script=Latin}\p{N}]/u;
  const gap = (left: string, right: string) =>
    word.test(left.slice(-1)) && word.test(right.slice(0, 1)) ? " " : "";
  return before + gap(before, inside) + inside + gap(inside, after) + after;
}

function citationId(value: unknown): string | null {
  const item = value as Record<string, unknown> | null;
  if (item?.type !== "dataset" || typeof item.title !== "string") return null;
  if (!item.title.trim() || typeof item.URL !== "string") return null;
  if (!item.URL.includes("/dataset/") || typeof item.id !== "string")
    return null;
  return /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(item.id)
    ? item.id
    : null;
}

/** A downloaded citation can be larger than the request body limit. */
export function questionForSearch(text: string): string {
  if (text.length > 16_384 || !text.trimStart().startsWith("[")) return text;
  try {
    const items: unknown = JSON.parse(text);
    if (!Array.isArray(items) || items.length !== 1) return text;
    return citationId(items[0]) ?? text;
  } catch {
    // Incomplete JSON is still a question while the visitor types.
  }
  return text;
}

// Match catalog.query.meaningful_join for the joiner that read_message drops.
function meaningfulJoin(left?: string, right?: string) {
  if (!left || !right) return false;
  if (/\p{So}/u.test(right)) return /[\p{So}\p{Sk}\p{Mn}]/u.test(left);
  const excluded = /[\p{ASCII}\p{Script=Han}]/u;
  return (
    /[\p{L}\p{M}]/u.test(left) &&
    /\p{L}/u.test(right) &&
    !excluded.test(left) &&
    !excluded.test(right)
  );
}

export function questionStatus(text: string) {
  const query = questionForSearch(text);
  // The server caps the original message before cleaning pasted formatting.
  if (Array.from(query).length > MAX_QUERY_LENGTH) return "tooLong";
  const points = Array.from(query.replace(/[\u200b\ufeff\u00ad]/gu, ""));
  const kept = points.filter(
    (point, i) =>
      point !== "\u200d" || meaningfulJoin(points[i - 1], points[i + 1]),
  );
  const normalized = kept
    .join("")
    .normalize("NFKC")
    // Python str.split() treats these four separators as whitespace.
    // eslint-disable-next-line no-control-regex
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ")
    .replace(/^ | $/g, "");
  if (!normalized) return "empty";
  return Array.from(normalized).length > MAX_QUERY_LENGTH ? "tooLong" : "ready";
}

export function queryTooLong(text: string): boolean {
  return questionStatus(text) === "tooLong";
}

/** A text, and whom it goes to. */
export type Question = { text: string; agent?: string };
/** The text behind the switch. One of the two texts there and in the box is a
 * draft, the other a previous question. `original` is the question unedited.
 */
export type Alternate = Question & { isDraft: boolean; original?: Question };

export function previousQuestion({ text, agent }: Question): Alternate {
  return { text, agent, isDraft: false, original: { text, agent } };
}

/** Return the agent that stays chosen after this message. */
export function agentOf(agent?: string) {
  return agent === "search" ? undefined : agent;
}

export function isSameQuestion(one: Question, other: Question) {
  return (
    one.text.trim() === other.text.trim() &&
    agentOf(one.agent) === agentOf(other.agent)
  );
}

function isUnsent({ isDraft, original, ...question }: Alternate) {
  return isDraft || !original || !isSameQuestion(question, original);
}

/** A new submission replaces the previous question. Only the newest
 * unsent text can survive it, even when the visitor has switched boxes.
 */
export function questionTexts(
  box: Question,
  alternate: Alternate | null,
  sent: Question,
  submitting = false,
) {
  const typed = box.text && !isSameQuestion(box, sent) ? box : undefined;
  const behind =
    alternate && isUnsent(alternate) && !isSameQuestion(alternate, sent)
      ? { text: alternate.text, agent: alternate.agent }
      : undefined;
  const draft = typed ?? behind;
  if (submitting) return { box: draft, alternate: null };
  if (!draft) return { box: sent, alternate: null };
  return { box: draft, alternate: previousQuestion(sent) };
}
