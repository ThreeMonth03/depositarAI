import type { ComponentProps, ReactNode, RefObject } from "react";
import { useEffect } from "react";

/** Close a panel and give the focus back to the button that opened it. */
export function closePanel(panel: HTMLDetailsElement | null) {
  if (!panel) return;
  panel.open = false;
  panel.querySelector("summary")?.focus({ preventScroll: true });
}

/** A panel over the page. It closes when the visitor leaves it. */
export function PopupPanel({
  panel,
  look,
  label,
  children,
  ...details
}: Pick<ComponentProps<"details">, "id" | "className" | "onToggle"> & {
  panel: RefObject<HTMLDetailsElement | null>;
  look: "pill" | "text-action";
  label: string;
  children: ReactNode;
}) {
  useEffect(() => {
    const element = panel.current;
    if (!element) return undefined;
    const dismiss = () => {
      const focused = document.activeElement;
      if (!focused || focused === document.body || element.contains(focused))
        closePanel(element);
      // The visitor has chosen another control, which keeps the focus.
      else element.open = false;
    };
    const onClick = ({ target }: MouseEvent) => {
      if (element.open && target instanceof Node && !element.contains(target))
        dismiss();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && element.open && !event.defaultPrevented) {
        event.preventDefault();
        dismiss();
      }
    };
    // The open panel would cover what the Tab key reaches next. A press on
    // plain text moves the focus to nothing, and the text stays readable.
    const onFocusIn = ({ target }: FocusEvent) => {
      if (target instanceof Node && !element.contains(target))
        element.open = false;
    };
    // Come before the clicked control, because it can open the panel.
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("focusin", onFocusIn);
    };
  }, [panel]);

  return (
    <details {...details} ref={panel}>
      <summary
        className={look}
        onClick={({ currentTarget }) => {
          // Some browsers don't focus a clicked button.
          if (panel.current?.open) currentTarget.focus({ preventScroll: true });
        }}
      >
        {label}
        <span className="disclosure-caret" aria-hidden="true">
          ▾
        </span>
      </summary>
      {children}
    </details>
  );
}
