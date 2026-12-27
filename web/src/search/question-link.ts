import { graphemes } from "../graphemes";
import { questionForSearch } from "./question-texts";

/**
 * A link to a search carries the question behind the "#", because browsers
 * keep that part of an address to themselves. So the question gets into no log
 * of the site.
 */
const parameter = "q";

export function linkToSearch(question: string): string {
  const fields = new URLSearchParams({ [parameter]: question });
  return `${location.origin}/#${fields.toString()}`;
}

/** Return the question of the opened link once, and clear it from the address. */
export function takeLinkedQuestion(maxLength: number): string | null {
  if (location.pathname !== "/") return null;
  const question = new URLSearchParams(location.hash.slice(1)).get(parameter);
  if (question === null) return null;
  history.replaceState(history.state, "", location.pathname + location.search);
  // Anybody can write a link, so it can't fill in more than a search may have.
  if (question.length <= maxLength) return question;
  // A pasted citation can fit as a dataset ID even when its JSON cannot.
  const query = questionForSearch(question);
  const parts = graphemes(query);
  if (!parts) {
    // Without segmentation, only a question that fits in full is safe.
    return query.length <= 2 * maxLength &&
      Array.from(query).length <= maxLength
      ? query
      : "";
  }
  let remaining = maxLength;
  for (const { index, segment } of parts) {
    if (segment.length > 2 * remaining) return query.slice(0, index);
    remaining -= Array.from(segment).length;
    if (remaining < 0) return query.slice(0, index);
  }
  return query;
}
