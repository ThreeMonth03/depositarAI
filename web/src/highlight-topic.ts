import { graphemes } from "./graphemes";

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

/** Prepare the topic once for all cards. Return UTF-16 slice offsets. */
export function makeTopicHighlighter(topic: string | null) {
  const phrase = topic?.trim() ?? "";
  const patterns = candidates(phrase)
    .filter((term) => worthMarking(term, term === phrase))
    .map(wholeTerm);
  return (text: string) => {
    for (const pattern of patterns) {
      const match = pattern.exec(text);
      if (match) {
        const parts = graphemes(text);
        const first = parts?.containing(match.index);
        const last = parts?.containing(match.index + match[0].length - 1);
        if (!first || !last) return null;
        return { start: first.index, end: last.index + last.segment.length };
      }
    }
    return null;
  };
}

export type TopicHighlighter = ReturnType<typeof makeTopicHighlighter>;
