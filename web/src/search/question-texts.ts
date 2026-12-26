import limits from "../generated/limits";

export const MAX_QUERY_LENGTH = limits.questionCharacters;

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

export function queryTooLong(text: string): boolean {
  const query = questionForSearch(text);
  // Match the BFF's code point limits before and after NFKC and space folding.
  if (Array.from(query).length > MAX_QUERY_LENGTH) return true;
  const normalized = query
    .normalize("NFKC")
    // Python str.split() treats these four separators as whitespace.
    // eslint-disable-next-line no-control-regex
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ")
    .replace(/^ | $/g, "");
  return Array.from(normalized).length > MAX_QUERY_LENGTH;
}

type Text = { text: string; agent?: string };
type Alternate = Text & { isDraft: boolean };

/** A new submission replaces the previous question. Only the newest
 * unsent text can survive it, even when the visitor has switched boxes.
 */
export function questionTexts(
  box: Text,
  alternate: Alternate | null,
  sent: Text,
  submitting = false,
) {
  const typed = box.text && box.text.trim() !== sent.text ? box : undefined;
  const draft = typed ?? (alternate?.isDraft ? alternate : undefined);
  if (submitting) return { box: draft, alternate: null };
  if (!draft) return { box: sent, alternate: null };
  return {
    box: draft,
    alternate: { text: sent.text, agent: sent.agent, isDraft: false },
  };
}
