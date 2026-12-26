import type { ReactNode } from "react";
import { useLayoutEffect, useRef } from "react";

import type { SearchState } from "./api/endpoints";
import type { SubmitEdit } from "./condition-editor";
import { useMessages } from "./locale";
import { conditionChips } from "./result-conditions";
import type { SearchMessage } from "./search/messages";

export function describeSearch(state: SearchState, separator = " · ") {
  return [
    state.topic,
    ...conditionChips(state).map(({ label }) => label()),
    state.unapplied_time?.text,
  ]
    .filter(Boolean)
    .join(separator);
}

export type RestoreAction = {
  source: SearchMessage;
  disabled: boolean;
  onEdit: SubmitEdit;
};

export function RestoreSearch({
  source,
  disabled,
  onEdit,
  undo,
}: RestoreAction & { undo?: string }) {
  const m = useMessages();
  const trigger = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    // After an undo, the heading of the new results takes the focus.
    if (undo) return undefined;
    const button = trigger.current;
    return () => {
      // Withdrawing a shared record can drop a saved search mid-navigation.
      if (button && document.activeElement === button)
        button
          .closest(".message")
          ?.querySelector<HTMLElement>(".turn-heading")
          ?.focus();
    };
  }, [undo]);
  const state = source.savedSearch?.state ?? source.result?.state;
  const version = source.searchVersion;
  if (!state || !version) return null;
  const description = describeSearch(state);
  return (
    <button
      ref={trigger}
      className={
        undo ? "restore-search undo-change" : "show-more-results restore-search"
      }
      type="button"
      aria-disabled={disabled}
      aria-label={
        undo
          ? m.undoChangeLabel(undo)
          : m.restoreSearchLabel(version, description)
      }
      onClick={(event) => {
        if (disabled) return;
        event.currentTarget.focus({ preventScroll: true });
        void onEdit({ op: "restore", version }, (messages) =>
          messages.restoredSearch(describeSearch(state)),
        );
      }}
    >
      {undo ? m.undoChange : m.restoreSearch}
    </button>
  );
}

export function ViewResults({
  id,
  children,
}: {
  id: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={(event) => {
        const target = event.currentTarget
          .closest(".transcript")
          ?.querySelector<HTMLElement>(`[data-message-id="${id}"]`);
        const details = target?.querySelector<HTMLDetailsElement>(
          "details.previous-results",
        );
        // Use the disclosure's own toggle to update the visible summaries.
        if (details) details.open = true;
        const heading = target?.querySelector<HTMLElement>(".turn-heading");
        heading?.focus({ preventScroll: true });
        heading?.scrollIntoView({ block: "start" });
      }}
    >
      {children}
    </button>
  );
}

export function EarlierResults({
  source,
  count,
  available,
  disabled,
  onEdit,
  onToggle,
  children,
}: {
  source: SearchMessage;
  count?: string;
  available: boolean;
  disabled: boolean;
  onEdit: SubmitEdit;
  onToggle: (open: boolean) => void;
  children?: ReactNode;
}) {
  const m = useMessages();
  const state = source.savedSearch?.state ?? source.result?.state;
  if (!state || !source.searchVersion) return null;
  const action = available && (
    <RestoreSearch source={source} disabled={disabled} onEdit={onEdit} />
  );
  if (!children)
    return (
      <div className="previous-results">
        <p>{describeSearch(state)}</p>
        {action}
      </div>
    );
  return (
    <>
      {action}
      <details
        className="previous-results"
        onToggle={(event) => {
          onToggle(event.currentTarget.open);
        }}
      >
        <summary>{m.previousResults(count ?? "")}</summary>
        {children}
      </details>
    </>
  );
}
