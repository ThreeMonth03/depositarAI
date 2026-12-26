import { graphemes } from "./graphemes";
import { literalText } from "./literal-text";

const han = /\p{Script=Han}/u;
const wordChar = "[\\p{Script=Latin}\\p{M}\\p{N}_]";

// Prefer a complete phrase. For unspaced Chinese, also try the words of
// the topic, never arbitrary pairs of characters from the description.
function candidates(topic: string) {
  const terms = new Set([topic]);
  const runs = topic.matchAll(
    /\p{Script=Han}+|[\p{Script=Latin}\p{M}\p{N}]+/gu,
  );
  for (const [run] of runs) {
    terms.add(run);
    if (!han.test(run) || typeof Intl.Segmenter !== "function") continue;
    const words = new Intl.Segmenter("zh-TW", { granularity: "word" });
    for (const { segment } of words.segment(run)) terms.add(segment);
  }
  return [...terms].sort((a, b) => b.length - a.length);
}

function worthMarking(term: string, isWholeTopic: boolean) {
  const length = Array.from(term).length;
  if (length > 24 || !/\p{L}/u.test(term)) return false;
  if (han.test(term)) return length >= 2;
  // Short fragments of a longer English topic often match only a joiner.
  return length >= (isWholeTopic ? 3 : 4);
}

/** Match a term as a whole: "rain" doesn't stand in "training". */
function wholeTerm(term: string) {
  const literal = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const before = /^\p{Script=Han}/u.test(term) ? "" : `(?<!${wordChar})`;
  const after = /\p{Script=Han}$/u.test(term) ? "" : `(?!${wordChar})`;
  return new RegExp(before + literal + after, "iu");
}

function patternsFor(topic?: string | null) {
  const phrase = literalText(topic?.trim() ?? "");
  return candidates(phrase)
    .filter((term) => worthMarking(term, term === phrase))
    .map(wholeTerm);
}

type Span = { start: number; end: number };

function originalSpan(
  parts: Intl.Segments,
  offsets: number[],
  match: RegExpExecArray,
) {
  const first = parts.containing(offsets[match.index]);
  const last = parts.containing(offsets[match.index + match[0].length - 1]);
  if (!first || !last) return null;
  return { start: first.index, end: last.index + last.segment.length };
}

/** Prepare both forms once. Even a partial topic match beats a translation. */
export function makeTopicHighlighter(
  topic: string | null,
  translation?: string | null,
) {
  const patterns = [...patternsFor(topic), ...patternsFor(translation)];
  return (text: string, visible?: (span: Span) => boolean) => {
    if (!patterns.length) return null;
    const parts = graphemes(text);
    if (!parts) return null;
    // Compatibility forms can expand. Keep the original cluster for each
    // UTF-16 unit so the page underlines the publisher's spelling.
    const offsets: number[] = [];
    let folded = "";
    for (const { segment, index } of parts) {
      folded += literalText(segment);
      while (offsets.length < folded.length) offsets.push(index);
    }
    for (const pattern of patterns) {
      const match = pattern.exec(folded);
      if (!match) continue;
      const span = originalSpan(parts, offsets, match);
      if (span && (!visible || visible(span))) return span;
    }
    return null;
  };
}

export type TopicHighlighter = ReturnType<typeof makeTopicHighlighter>;
