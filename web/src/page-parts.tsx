import type { ReactNode } from "react";
import { createContext, use } from "react";

import { inUnit } from "./duration";
import limits from "./generated/limits";
import { besideSearch } from "./new-tab";
import { linkToSearch } from "./search/question-link";

/**
 * The language of the page around a value. The English texts wait for this
 * file, and locale.ts waits for them, so this file can't ask locale.ts.
 */
export const PageLanguage = createContext("zh-TW");

/** A value in a text, with a name by which a test finds it. */
export function Value({
  name,
  children,
}: {
  name: string;
  children: ReactNode;
}) {
  return <span data-value={name}>{children}</span>;
}

/** A question of this site. The link leads to the search with it in the box. */
export function ExampleLink({
  question,
  hasSearch = false,
}: {
  question?: string;
  /** A search in this tab would end, so the example opens beside it. */
  hasSearch?: boolean;
}) {
  return (
    question && (
      <p className="page-example">
        <a
          className="pill"
          href={linkToSearch(question)}
          {...besideSearch(hasSearch)}
        >
          {question}
          {hasSearch && <span aria-hidden="true">↗</span>}
        </a>
      </p>
    )
  );
}

/** The same retention period in the help and the privacy notice. */
export function SearchDuration() {
  return use(PageLanguage) === "en" ? (
    <>
      Your search lasts <Limit name="searchMinutes" /> from your first question.
      Shortly before it ends, you can keep it for <Limit name="searchMinutes" />{" "}
      more, up to <Limit name="searchExtensions" /> times. When the site is
      busy, this may not be possible.
    </>
  ) : (
    <>
      從你第一次提問起，搜尋保留 <Limit name="searchMinutes" />
      。快到期時，你可以再保留 <Limit name="searchMinutes" />
      ，最多延長 <Limit name="searchExtensions" /> 次。網站忙碌時可能無法延長。
    </>
  );
}

/** One of the limits in src/depositarai/limits.json, with its unit. */
export function Limit({ name }: { name: keyof typeof limits }) {
  const locale = use(PageLanguage);
  const amount = limits[name];
  const unit = /(Minute|Hour|Day|Mebibyte)s$/.exec(name)?.[1].toLowerCase();
  const text =
    unit === "mebibyte"
      ? `${String(amount)} MiB`
      : unit
        ? inUnit(locale, amount, unit)
        : String(amount);
  return <Value name={`limits.${name}`}>{text}</Value>;
}

/** A table whose rows stand one below the other on a phone. */
export function Table({
  head,
  rows,
}: {
  head: readonly string[];
  rows: readonly (readonly ReactNode[])[];
}) {
  return (
    <table className="page-table">
      <thead>
        <tr>
          {head.map((name) => (
            <th key={name} scope="col">
              {name}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(([first, ...others], row) => (
          <tr key={row}>
            <th scope="row">{first}</th>
            {others.map((cell, index) => (
              <td key={head[index + 1]} data-label={head[index + 1]}>
                {cell}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
