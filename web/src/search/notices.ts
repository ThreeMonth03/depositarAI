import type { PublicTurnResult } from "../generated/public-types";

type Notice = PublicTurnResult["message"];
type Coded = Extract<Notice, { code: string }>;
type Code = Coded["code"];
type Params<K, N = Coded> = N extends Coded
  ? K extends N["code"]
    ? N["params"]
    : never
  : never;

export type NoticeCatalog = {
  [K in Code]: (params: Params<K>) => string | undefined;
};

export function renderNotice(notice: Notice, catalog: NoticeCatalog): string {
  // A newer site can send a code that this page doesn't know.
  if ("code" in notice && Object.hasOwn(catalog, notice.code)) {
    const render = catalog[notice.code] as (
      params: Coded["params"],
    ) => string | undefined;
    const value = render(notice.params);
    if (value !== undefined) return value;
  }
  return notice.text ?? "";
}

export function hasNoticeCode<K extends Code>(
  notice: Notice,
  code: K,
): notice is Coded & { code: K; params: Params<K> } {
  return "code" in notice && notice.code === code;
}

export function isValueSearch(result: PublicTurnResult) {
  return (
    result.status === "ok" &&
    !!result.search &&
    (result.notices ?? []).some((notice) =>
      hasNoticeCode(notice, "value_not_answered"),
    )
  );
}

/** "58 datasets", and what was counted. */
export type Count = { total: string; rule?: string };

// How `_total` in browse.py begins the answer, and the heading for it.
const openings = [
  [/^有 ([\d,]+) 筆資料集符合：/, "$1 筆資料集"],
  [/^沒有(?:資料集符合|確認符合的資料集)：/, "0 筆資料集"],
  [/^(目錄共有 [\d,]+ 筆資料集)。/, "$1"],
  [/^([\d,]+) (datasets?) match(?:es)?: /, "$1 $2"],
  [/^No (?:dataset matches|confirmed match): /, "0 datasets"],
  [/^(The catalog has [\d,]+ datasets)\. ?/, "$1"],
] as const;

/** A count as a heading and the text below it. Other texts have no parts. */
export function countParts(text: string): Count | undefined {
  for (const [pattern, heading] of openings) {
    const opening = pattern.exec(text)?.[0];
    if (!opening) continue;
    const rest = text.slice(opening.length);
    return {
      total: opening.replace(pattern, heading),
      rule: rest.charAt(0).toUpperCase() + rest.slice(1),
    };
  }
  return undefined;
}

/** The answer to "how many", if the list has the datasets that it counts. */
export function countAnswer(
  { search, followup_notice: notice }: PublicTurnResult,
  catalog: NoticeCatalog,
): Count | undefined {
  // Every other notice has a code. A counted list has no order of relevance.
  if (!notice || "code" in notice || search?.relevant_count !== null)
    return undefined;
  const answer = renderNotice(notice, catalog);
  // A site that can't count says so, and then lists what a search finds.
  if (!/\d/.test(answer)) return undefined;
  // It is a heading, and a heading of one sentence has no full stop.
  return (
    countParts(answer) ?? { total: answer.replace(/^([^。.]+)[。.]$/, "$1") }
  );
}

const regionKeys = {
  北部: "regionNorth",
  中部: "regionCentral",
  南部: "regionSouth",
  東部: "regionEast",
  離島: "regionIslands",
  西部: "regionWest",
  東北部: "regionNortheast",
  西北部: "regionNorthwest",
  東南部: "regionSoutheast",
  西南部: "regionSouthwest",
  中南部: "regionCentralSouth",
} as const;
type RegionMessages = Record<
  (typeof regionKeys)[keyof typeof regionKeys],
  string
>;

export function regionLabel(value: string, messages: RegionMessages) {
  return Object.hasOwn(regionKeys, value)
    ? messages[regionKeys[value as keyof typeof regionKeys]]
    : undefined;
}

/** Explain phrases that set no condition, such as "licence commercial use". */
export function unsetChoices(
  names: Record<string, string>,
  explain: (phrase: string, name: string) => string,
) {
  return Object.fromEntries(
    Object.entries(names).map(([field, name]) => [
      field,
      (phrase: string) => explain(phrase, name),
    ]),
  );
}

interface NoticeMessages extends RegionMessages {
  omittedNames: Readonly<Partial<Record<string, string>>>;
  omittedOperands: Readonly<Partial<Record<string, (value: string) => string>>>;
  locationExcluded: (label: string) => string;
}

export function removedLimits({
  labels,
  explanation,
}: Params<"conditions_omitted">) {
  if (
    explanation === "unsupported" &&
    labels.every(({ kind }) => kind === "excluded")
  )
    return labels.map(({ value }) => value);
  return [];
}

function omittedName(value: string, messages: NoticeMessages) {
  const name = Object.hasOwn(messages.omittedNames, value)
    ? messages.omittedNames[value]
    : undefined;
  return regionLabel(value, messages) ?? name ?? value;
}

type Labels = Params<"conditions_omitted">["labels"];

export function excludedNames(labels: Labels, messages: NoticeMessages) {
  return labels.map(({ value }) => omittedName(value, messages));
}

/** The words of the visitor, which the server can have quoted already. */
export function unquotedLabels(labels: Labels, messages: NoticeMessages) {
  return noticeLabels(labels, messages).map((label) =>
    label.replace(/^「(.*)」$/s, "$1"),
  );
}

export function noticeLabels(
  labels: Labels,
  messages: NoticeMessages,
): string[] {
  return labels.map(({ kind, value }) => {
    const localized = omittedName(value, messages);
    if (kind === "excluded") return messages.locationExcluded(localized);
    if (kind === "category" && value.includes(" ")) {
      const separator = value.indexOf(" ");
      const key = value.slice(0, separator);
      const operand = value.slice(separator + 1);
      if (key === "region") return regionLabel(operand, messages) ?? operand;
      const render = messages.omittedOperands[key];
      if (render && Object.hasOwn(messages.omittedOperands, key))
        return render(operand);
    }
    return localized;
  });
}
