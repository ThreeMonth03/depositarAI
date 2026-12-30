import type { ComponentProps, ReactNode } from "react";
import { useLayoutEffect, useRef } from "react";

import type { SearchState } from "./api/endpoints";
import type { SubmitEdit } from "./condition-editor";
import { FoldoutLabel } from "./foldout-label";
import { useMessages } from "./locale";
import { conditionChips } from "./result-conditions";
import { type SearchMessage, searchState } from "./search/messages";
import { SearchButton } from "./search-button";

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

function RestoreButton({
  source,
  disabled,
  onEdit,
  ...button
}: RestoreAction & ComponentProps<"button">) {
  const state = searchState(source);
  const version = source.searchVersion;
  if (!state || !version) return null;
  return (
    <SearchButton
      {...button}
      aria-disabled={disabled}
      onClick={(event) => {
        if (disabled) return;
        event.currentTarget.focus({ preventScroll: true });
        void onEdit({ op: "restore", version }, (messages) =>
          messages.restoredSearch(describeSearch(state)),
        );
      }}
    />
  );
}

/** Take back a change of the conditions. The new results get the focus. */
export function UndoChange({
  change,
  ...action
}: RestoreAction & { change: string }) {
  const m = useMessages();
  return (
    <RestoreButton
      {...action}
      className="pill restore-search undo-change"
      aria-label={m.undoChangeLabel(change)}
    >
      {m.undoChange}
    </RestoreButton>
  );
}

export function RestoreSearch(action: RestoreAction) {
  const m = useMessages();
  const trigger = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const button = trigger.current;
    return () => {
      // Withdrawing a shared record can drop a saved search mid-navigation.
      if (button && document.activeElement === button)
        button
          .closest(".message")
          ?.querySelector<HTMLElement>(".turn-heading")
          ?.focus();
    };
  }, []);
  const { source } = action;
  const state = searchState(source);
  if (!state || !source.searchVersion) return null;
  return (
    <RestoreButton
      {...action}
      ref={trigger}
      className="pill restore-search"
      aria-label={m.restoreSearchLabel(
        source.searchVersion,
        describeSearch(state),
      )}
    >
      {m.restoreSearch}
    </RestoreButton>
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
      className="pill jump-link"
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
  isRepeated,
  count,
  available,
  disabled,
  onEdit,
  onToggle,
  children,
}: {
  source: SearchMessage;
  /** Another search with the same line looked for other words beside it. */
  isRepeated: boolean;
  count?: string;
  available: boolean;
  disabled: boolean;
  onEdit: SubmitEdit;
  onToggle: (open: boolean) => void;
  children?: ReactNode;
}) {
  const m = useMessages();
  const state = searchState(source);
  if (!state || !source.searchVersion) return null;
  const action = available && (
    <RestoreSearch source={source} disabled={disabled} onEdit={onEdit} />
  );
  if (!children) {
    const line = describeSearch(state);
    return (
      <div className="previous-results">
        <p>
          {isRepeated ? m.numberedSearch(source.searchVersion, line) : line}
        </p>
        {action}
      </div>
    );
  }
  return (
    <>
      {action}
      <details
        className="previous-results"
        onToggle={(event) => {
          onToggle(event.currentTarget.open);
        }}
      >
        <FoldoutLabel>{m.previousResults(count)}</FoldoutLabel>
        {children}
      </details>
    </>
  );
}
