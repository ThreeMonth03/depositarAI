import type { ReactNode } from "react";

import type { SearchState } from "./api/endpoints";
import type { SubmitEdit } from "./condition-editor";
import { useMessages } from "./locale";
import { conditionChips } from "./result-conditions";
import type { SearchMessage } from "./search/messages";

function describe(state: SearchState) {
  return [
    state.topic,
    ...conditionChips(state).map(({ label }) => label()),
    state.unapplied_time?.text,
  ]
    .filter(Boolean)
    .join(" · ");
}

export function RestoreSearch({
  source,
  disabled,
  onEdit,
}: {
  source: SearchMessage;
  disabled: boolean;
  onEdit: SubmitEdit;
}) {
  const m = useMessages();
  const state = source.savedSearch?.state ?? source.result?.state;
  const version = source.searchVersion;
  if (!state || !version) return null;
  const description = describe(state);
  return (
    <button
      className="show-more-results"
      type="button"
      disabled={disabled}
      aria-label={m.restoreSearchLabel(version, description)}
      onClick={(event) => {
        // The new heading takes focus unless the visitor moved elsewhere.
        event.currentTarget.blur();
        void onEdit({ op: "restore", version }, (messages) =>
          messages.restoredSearch(describe(state)),
        );
      }}
    >
      {m.restoreSearch}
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
        <p>{describe(state)}</p>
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
