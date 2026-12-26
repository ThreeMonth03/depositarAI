// Segment indices are UTF-16 offsets, ready for String.slice.
const segmenter =
  typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
    : undefined;

export function graphemes(text: string) {
  return segmenter?.segment(text);
}

export function shortQuery(text: string) {
  const parts = graphemes(text);
  if (!parts) return text;
  let remaining = 24;
  for (const { index } of parts) {
    if (remaining === 0) return text.slice(0, index) + "…";
    remaining--;
  }
  return text;
}

// Keep the last character and all following punctuation with the citation.
export function citationStart(text: string) {
  const parts = graphemes(text);
  if (!parts) return text.length - (Array.from(text).at(-1)?.length ?? 0);
  let start = text.length;
  while (start > 0) {
    const part = parts.containing(start - 1);
    if (!part) return 0;
    start = part.index;
    if (!/^\p{P}/u.test(part.segment)) break;
  }
  return start;
}
