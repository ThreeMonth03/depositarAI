import type { CSSProperties, ReactNode } from "react";
import { useLayoutEffect, useRef, useState } from "react";

import { Caret } from "./foldout-label";
import { keepInPlace } from "./search-position";

/** Scroll to the line of the first mark. The first lines may not have it. */
function showMark(text: HTMLElement, line: number) {
  text.scrollTop = 0;
  const mark = text.querySelector("mark")?.getClientRects()[0];
  if (!mark) return;
  const above = mark.top - text.getBoundingClientRect().top;
  text.scrollTop = Math.floor(above / line) * line;
}

/** The first lines of a text, and a button only if there is more of it. */
export function ShortText({
  lines,
  button,
  source,
  children,
}: {
  lines: number;
  button: string;
  /** Of a sentence that has this text as its source. Then it opens at once. */
  source?: { "data-source-field": string; "aria-description": string };
  children: ReactNode;
}) {
  const text = useRef<HTMLParagraphElement>(null);
  const [choice, setChoice] = useState<boolean>();
  const [long, setLong] = useState(false);
  const open = choice ?? !!source;

  useLayoutEffect(() => {
    const element = text.current;
    if (!element) return undefined;
    const observer = new ResizeObserver(() => {
      // Nobody can measure the text of a closed card.
      if (!element.clientHeight) return;
      const line = parseFloat(getComputedStyle(element).lineHeight);
      setLong(element.scrollHeight > (lines + 0.5) * line);
      if (!open) showMark(element, line);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
    };
  }, [lines, open]);

  return (
    <>
      <p
        ref={text}
        className={open ? undefined : "short-text"}
        style={{ "--lines": lines } as CSSProperties}
        {...source}
      >
        {children}
      </p>
      {long && (
        <button
          type="button"
          className="pill"
          aria-expanded={open}
          onClick={({ currentTarget }) => {
            keepInPlace(currentTarget, () => {
              setChoice(!open);
            });
          }}
        >
          {button}
          <Caret />
        </button>
      )}
    </>
  );
}
