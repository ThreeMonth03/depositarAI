import type { ReactNode } from "react";

/** The control of a <details> that opens in place. */
export function FoldoutLabel({ children }: { children: ReactNode }) {
  return (
    <summary className="text-action">
      {children}
      <span className="disclosure-caret" aria-hidden="true">
        ▾
      </span>
    </summary>
  );
}
