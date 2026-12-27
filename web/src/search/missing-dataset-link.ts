import type { TurnResult } from "../api/endpoints";
import { shortReference } from "../api/errors";
import { getMessages } from "../locale";
import { incompleteSearch } from "./result-sections";

type Search = NonNullable<TurnResult["search"]>;

/** The draft names the catalog and the search, but never the words of it. */
export function missingDatasetLink(
  search: Search,
  email?: string,
  requestId?: string,
) {
  if (incompleteSearch(search)) return undefined;
  if (search.cards.length && search.relevant_count !== 0) return undefined;
  if (!email || !/^[\w.+-]+@[\w.-]+$/.test(email)) return undefined;
  const version = search.data_version;
  if (!version || !/^data-[0-9a-f]{24}$/.test(version)) return undefined;
  const m = getMessages();
  const subject = encodeURIComponent(m.missingDatasetSubject);
  const lines = [m.catalogVersion(version)];
  if (requestId) lines.push(m.searchReference(shortReference(requestId)));
  const body = encodeURIComponent(lines.join("\r\n"));
  return `mailto:${email}?subject=${subject}&body=${body}`;
}
