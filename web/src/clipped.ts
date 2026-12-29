import { type RefObject, useEffect, useState } from "react";

/** Whether a shortened text is cut off, so that it needs a button. */
export function useClipped(
  text: RefObject<HTMLElement | null>,
  shortened: boolean,
) {
  const [clipped, setClipped] = useState(false);
  useEffect(() => {
    const element = text.current;
    if (!element || !shortened) return undefined;
    const observer = new ResizeObserver(() => {
      // A hidden text has no height. What we know about it stays true.
      // Less than half a line is the room for a finger around a link.
      if (element.clientHeight)
        setClipped(element.scrollHeight - element.clientHeight > 12);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, [text, shortened]);
  return clipped;
}
