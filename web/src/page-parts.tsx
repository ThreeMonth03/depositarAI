import type { ReactNode } from "react";
import { createContext, use } from "react";

import { inUnit } from "./duration";
import limits from "./generated/limits";
import { linkToSearch } from "./search/link";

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

/** A search to try. The link opens it in a new tab. */
export function Example({
  query,
  children,
}: {
  query: string;
  children: string;
}) {
  return (
    <p className="page-example">
      <strong>{query}</strong>
      <a href={linkToSearch(query)} target="_blank" rel="noopener">
        {children}
      </a>
    </p>
  );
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
