import type { ReactNode } from "react";
import { useLayoutEffect, useRef } from "react";
import { flushSync } from "react-dom";

/** Keep the text in place for Find in page and links to text fragments. */
export function FindableGroup({
  id,
  open,
  onFound,
  children,
}: {
  id?: string;
  open: boolean;
  onFound: () => void;
  children: ReactNode;
}) {
  const group = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = group.current;
    if (!element || open) return undefined;
    // React writes hidden as a boolean. Browsers without until-found
    // still treat the attribute as hidden.
    element.setAttribute("hidden", "until-found");
    function reveal(event: Event) {
      // Commit before the browser removes hidden and scrolls to the text.
      if (event.target === element) flushSync(onFound);
    }
    element.addEventListener("beforematch", reveal);
    return () => {
      element.removeEventListener("beforematch", reveal);
    };
  }, [open, onFound]);

  return (
    <div ref={group} id={id} hidden={!open}>
      {children}
    </div>
  );
}
