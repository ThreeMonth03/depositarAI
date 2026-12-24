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
  return Array.from(question).slice(0, maxLength).join("");
}
