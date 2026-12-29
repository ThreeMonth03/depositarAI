import type { ComponentProps } from "react";

/** A link to a page of another site, which opens in a new tab. */
export function OutsideLink({ children, ...link }: ComponentProps<"a">) {
  return (
    <a {...link} target="_blank" rel="noopener noreferrer">
      {children} <span aria-hidden="true">↗</span>
    </a>
  );
}
