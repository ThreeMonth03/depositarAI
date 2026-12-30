import type { ComponentProps } from "react";
import { createContext, use } from "react";

/** The id of the text that says why no search can start now. */
export const LockReason = createContext<string | undefined>(undefined);

/** A button that is locked while no search can start. Then it names the reason
 * that the page shows.
 */
export function SearchButton(props: ComponentProps<"button">) {
  const reason = use(LockReason);
  const isLocked = props.disabled || props["aria-disabled"];
  return (
    <button
      type="button"
      aria-describedby={isLocked ? reason : undefined}
      {...props}
    />
  );
}
