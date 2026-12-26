import limits from "../generated/limits";

export const MAX_QUERY_LENGTH = limits.questionCharacters;

export function queryTooLong(text: string): boolean {
  // Match the BFF's code point limits before and after NFKC and space folding.
  if (Array.from(text).length > MAX_QUERY_LENGTH) return true;
  const normalized = text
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
