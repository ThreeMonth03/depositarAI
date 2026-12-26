import type { TurnResult } from "../api/endpoints";
import { getMessages } from "../locale";
import { checkFailed } from "./result-sections";

type Search = NonNullable<TurnResult["search"]>;

/** Only public catalog identity goes into the draft, never search text. */
export function missingDatasetLink(search: Search, email?: string) {
  if (checkFailed(search)) return undefined;
  if (search.warnings.includes("condition_filter_unavailable"))
    return undefined;
  if (search.cards.length && search.relevant_count !== 0) return undefined;
  if (!email || !/^[\w.+-]+@[\w.-]+$/.test(email)) return undefined;
  const version = search.data_version;
  if (!version || !/^data-[0-9a-f]{24}$/.test(version)) return undefined;
  const m = getMessages();
  const subject = encodeURIComponent(m.missingDatasetSubject);
  const body = encodeURIComponent(m.catalogVersion(version));
  return `mailto:${email}?subject=${subject}&body=${body}`;
}
