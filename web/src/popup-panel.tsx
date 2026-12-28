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
  label,
  children,
  ...details
}: Pick<ComponentProps<"details">, "id" | "className" | "onToggle"> & {
  panel: RefObject<HTMLDetailsElement | null>;
  label: ReactNode;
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
    // Come before the clicked control, because it can open the panel.
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("click", onClick, true);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [panel]);

  return (
    <details
      {...details}
      ref={panel}
      // The open panel would cover what the Tab key reaches next. A press on
      // plain text moves the focus to nothing, and the text stays readable.
      onBlur={({ currentTarget, relatedTarget }) => {
        if (relatedTarget && !currentTarget.contains(relatedTarget))
          currentTarget.open = false;
      }}
    >
      <summary
        onClick={({ currentTarget }) => {
          // Some browsers don't focus a clicked button.
          if (panel.current?.open) currentTarget.focus({ preventScroll: true });
        }}
      >
        {label}
      </summary>
      {children}
    </details>
  );
}
