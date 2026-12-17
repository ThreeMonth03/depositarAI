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

export function noticeLabels(
  labels: Params<"conditions_omitted">["labels"],
  messages: {
    omittedNames: Readonly<Partial<Record<string, string>>>;
    locationExcluded: (label: string) => string;
  },
): string[] {
  return labels.map(({ kind, value }) =>
    kind === "excluded"
      ? messages.locationExcluded(value)
      : (messages.omittedNames[value] ?? value),
  );
}
