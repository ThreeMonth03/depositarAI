import type { ReactNode } from "react";

/** The arrow of a control that opens something. It turns when that is open. */
export function Caret() {
  return (
    <span className="disclosure-caret" aria-hidden="true">
      ▾
    </span>
  );
}

/** The control of a <details> that opens in place. */
export function FoldoutLabel({ children }: { children: ReactNode }) {
  return (
    <summary className="text-action">
      {children}
      <Caret />
    </summary>
  );
}
