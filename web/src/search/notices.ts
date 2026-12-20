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
  if ("code" in notice) {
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

const legacyNames: Readonly<Partial<Record<string, string>>> = {
  地區篩選: "area_filter",
  壓縮檔: "archive_format",
  試算表: "spreadsheet_format",
  可編輯文件: "editable_format",
};

interface NoticeMessages extends RegionMessages {
  omittedNames: Readonly<Partial<Record<string, string>>>;
  omittedOperands: Readonly<Partial<Record<string, (value: string) => string>>>;
  locationExcluded: (label: string) => string;
}

export function noticeLabels(
  labels: Params<"conditions_omitted">["labels"],
  messages: NoticeMessages,
): string[] {
  return labels.map(({ kind, value }) => {
    const localized =
      regionLabel(value, messages) ??
      messages.omittedNames[legacyNames[value] ?? value] ??
      value;
    if (kind === "excluded") return messages.locationExcluded(localized);
    if (kind === "category" && value.includes(" ")) {
      const separator = value.indexOf(" ");
      const key = value.slice(0, separator);
      const operand = value.slice(separator + 1);
      if (key === "region") return regionLabel(operand, messages) ?? operand;
      const render = messages.omittedOperands[key];
      if (render) return render(operand);
    }
    return localized;
  });
}
