// Links that open in a new tab.
import type { ComponentProps } from "react";

/** Leaving the search page ends the search, so a link must not replace it. */
export const besideSearch = (hasSearch: boolean) =>
  hasSearch ? { target: "_blank", rel: "noopener" } : {};

/** The sign of a link that opens in a new tab. */
export const NewTab = () => <span aria-hidden="true"> ↗</span>;

/** A link to a page of another site. */
export function OutsideLink({ children, ...link }: ComponentProps<"a">) {
  return (
    <a {...link} target="_blank" rel="noopener noreferrer">
      {children} <span aria-hidden="true">↗</span>
    </a>
  );
}
