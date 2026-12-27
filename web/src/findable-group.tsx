import type { ReactNode } from "react";
import { useLayoutEffect, useRef } from "react";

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
      // The browser removes hidden itself. If the page did that first, the
      // browser would leave a closed <details> around this group closed.
      if (event.target === element) setTimeout(onFound);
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
