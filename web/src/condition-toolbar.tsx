import type { ReactNode } from "react";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";

import type { CatalogField } from "./api/endpoints";
import { catalogFields, commonFields } from "./api/endpoints";
import type { ConditionEdit, ConditionGroup } from "./api/turn";
import type {
  ConditionChip,
  Draft,
  Editor,
  Reject,
  SubmitEdit,
  ToolProps,
} from "./condition-editor";
import { catalogField, focusPendingFilter, Picker } from "./condition-editor";
import type { LocalizedText } from "./locale";
import { localize, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

const otherFields = catalogFields.filter(
  (field) => !commonFields.includes(field),
);

/** A panel that only tells something about the list. */
type InfoName = "searchWords" | "periods";
type InfoPanel = { name: InfoName; content: ReactNode };

type Panel = { editor: Editor; info?: undefined } | { info: InfoName };

function canEdit(group: ConditionGroup, box?: boolean) {
  return (
    box ||
    group === "time" ||
    group.startsWith("formats_") ||
    catalogField(group)
  );
}

function PillLabel({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <span className="disclosure-caret" aria-hidden="true">
        ▾
      </span>
    </>
  );
}

/** A button that opens its panel under the row. */
function PanelButton({
  name,
  open,
  panelId,
  tucked,
  disabled,
  onOpen,
}: {
  name: string;
  open: boolean;
  panelId: string;
  /** The button waits until the visitor asks for more. */
  tucked?: boolean;
  disabled?: boolean;
  onOpen: (button: HTMLButtonElement) => void;
}) {
  return (
    <button
      type="button"
      className={tucked ? "pill tucked" : "pill"}
      aria-expanded={open}
      aria-controls={open ? panelId : undefined}
      disabled={disabled}
      onClick={(event) => {
        onOpen(event.currentTarget);
      }}
    >
      <PillLabel>{name}</PillLabel>
    </button>
  );
}

/** A filter in force. Its name opens the editor, and the cross removes it. */
function FilterToken({
  chip: { label, descriptions },
  open,
  panelId,
  disabled,
  onOpen,
  onRemove,
}: {
  chip: ConditionChip;
  open?: boolean;
  panelId?: string;
  disabled?: boolean;
  onOpen?: (button: HTMLButtonElement) => void;
  onRemove?: () => void;
}) {
  const m = useMessages();
  return (
    <span
      className={
        onOpen || onRemove
          ? "condition-chip condition-control"
          : "condition-chip"
      }
      title={descriptions.join(m.detailSeparator)}
    >
      {onOpen ? (
        <button
          type="button"
          aria-label={m.modifyCondition(label())}
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          disabled={disabled}
          onClick={(event) => {
            onOpen(event.currentTarget);
          }}
        >
          {label()}
        </button>
      ) : (
        <span aria-hidden="true">{label()}</span>
      )}
      {descriptions.map((description) => (
        <span className="applied-item sr-only" key={description}>
          {description}
        </span>
      ))}
      {onRemove && (
        <button
          className="condition-remove"
          type="button"
          aria-label={m.removeCondition(label())}
          disabled={disabled}
          onClick={onRemove}
        >
          ×
        </button>
      )}
    </span>
  );
}

type Editing = Omit<ToolProps, "facets"> & {
  removedBox?: string;
  onEdit: SubmitEdit;
};

type ToolbarProps = {
  editing?: Editing;
  facets?: ToolProps["facets"];
  chips: ConditionChip[];
  topic?: string | null;
  appliedCount: number;
  panels: InfoPanel[];
  onJump?: () => void;
};

const editorOf = (panel: Panel | null) =>
  panel && "editor" in panel ? panel.editor : null;

function FilterTokens({
  chips,
  appliedCount,
  editing,
  openId,
  panelId,
  onOpen,
  onRemove,
}: Pick<ToolbarProps, "chips" | "appliedCount" | "editing"> & {
  openId?: string;
  panelId: string;
  onOpen: (button: HTMLButtonElement, editor: Editor) => void;
  onRemove: (chip: ConditionChip) => void;
}) {
  const m = useMessages();
  if (!chips.length) return null;
  const complete = appliedCount === chips.length;
  return (
    <div
      className="conditions"
      role={complete ? "group" : undefined}
      aria-label={complete ? m.appliedFilters : undefined}
    >
      {chips.map((chip) => {
        const { group, id } = chip;
        // A drawn area goes away on the map where it was drawn.
        const box =
          group === "place" && !!editing?.state.place?.startsWith("bbox:");
        return (
          <FilterToken
            key={group}
            chip={chip}
            open={!!id && openId === id}
            panelId={panelId}
            disabled={editing?.disabled}
            onOpen={
              id && canEdit(group, box)
                ? (button) => {
                    onOpen(button, {
                      group: group as Editor["group"],
                      id,
                      source: "chip",
                    });
                  }
                : undefined
            }
            onRemove={
              id && !box
                ? () => {
                    onRemove(chip);
                  }
                : undefined
            }
          />
        );
      })}
    </div>
  );
}

/** The filters in force, and the buttons to change them. */
export function ConditionToolbar(props: ToolbarProps) {
  const { editing, facets, chips, topic, appliedCount, panels, onJump } = props;
  const m = useMessages();
  const [panel, setPanel] = useState<Panel | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const row = useRef<HTMLDivElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const info = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  const filtersId = useId();
  const filtersTrigger = useRef<HTMLButtonElement>(null);
  const moreId = useId();
  const moreTrigger = useRef<HTMLButtonElement>(null);
  const editor = editorOf(panel);
  const disabled = !!editing?.disabled;
  const state = editing?.state;

  useEffect(() => {
    if (!panel) return;
    if (panel.info !== undefined) info.current?.focus({ preventScroll: true });
    else if (panel.editor.group === "place") form.current?.focus();
    else
      (
        form.current?.querySelector<HTMLElement>("input[type=search]") ??
        form.current?.querySelector<HTMLElement>("select, input")
      )?.focus();
  }, [panel]);

  function open(button: HTMLButtonElement, target: Panel) {
    if (focusPendingFilter(form.current)) return;
    if (trigger.current === button && panel) {
      close();
      return;
    }
    trigger.current = button;
    setPanel(target);
  }

  function close() {
    setPanel(null);
    const button = trigger.current;
    if (button?.getClientRects().length) button.focus();
    else filtersTrigger.current?.focus();
  }

  async function apply(value: Draft, reject: Reject) {
    if (!editor || !value || disabled || !editing) return;
    const submittedForm = form.current;
    const edit = draftEdit(editor, value);
    if (!edit) return;
    const label = submissionLabel(editor, value);
    const applied = await editing.onEdit(edit, label, reject);
    if (applied && form.current === submittedForm) close();
  }

  function submissionLabel(target: Editor, value: Draft): LocalizedText {
    if (
      value === "remove" &&
      target.group === "place" &&
      state?.place?.startsWith("bbox:")
    )
      return (messages) => messages.removeCondition(messages.mapBox);
    return editorLabel(target, chips);
  }

  // The reply leaves out a condition for which the catalog has no data.
  const offered = (fields: CatalogField[]) =>
    fields.filter((field) => !facets || facets[field] || state?.[field]);
  const staysVisible = (field: CatalogField) =>
    commonFields.includes(field) || !!state?.[field];

  /** Whether the button of the open panel goes away with the other ones. */
  function hidesWithMore() {
    if (!panel) return false;
    if (panel.info !== undefined) return true;
    const field = catalogField(panel.editor.group);
    return panel.editor.source === "filter" && field && !staysVisible(field);
  }

  const filterButton = (
    name: string,
    group: Editor["group"],
    target?: string,
    tucked = false,
  ) => (
    <PanelButton
      key={group}
      name={name}
      open={editor?.source === "filter" && editor.group === group}
      panelId={id}
      tucked={tucked}
      disabled={disabled}
      onOpen={(button) => {
        open(button, { editor: { group, id: target, source: "filter" } });
      }}
    />
  );

  const catalogButton = (field: CatalogField) =>
    filterButton(
      m.catalogNames[field],
      `${field}_include`,
      undefined,
      !moreOpen && !staysVisible(field),
    );

  const infoButton = (name: InfoName, tucked = false) => (
    <PanelButton
      key={name}
      name={m[name]}
      open={panel?.info === name}
      panelId={id}
      tucked={tucked}
      onOpen={(button) => {
        open(button, { info: name });
      }}
    />
  );

  function filterButtons({ tools }: Editing) {
    const hasCatalog = !!tools.max_catalog_values;
    const others = hasCatalog ? offered(otherFields) : [];
    return (
      <>
        <button
          type="button"
          ref={filtersTrigger}
          className="pill filter-disclosure"
          aria-expanded={filtersOpen}
          aria-controls={filtersId}
          onClick={() => {
            if (filtersOpen && trigger.current?.closest(".filter-actions")) {
              if (focusPendingFilter(form.current)) return;
              setPanel(null);
            }
            setFiltersOpen(!filtersOpen);
          }}
        >
          <PillLabel>{m.filters}</PillLabel>
        </button>
        <div className="filter-actions" id={filtersId}>
          {filterButton(m.timeFilter, "time", tools.ids.time)}
          {filterButton(m.areaFilter, "place", tools.ids.place)}
          {filterButton(m.formatFilter, "formats_include")}
          {hasCatalog && offered(commonFields).map(catalogButton)}
          {others.length + panels.length > 0 && (
            <button
              type="button"
              ref={moreTrigger}
              className="pill more-conditions"
              aria-expanded={moreOpen}
              aria-controls={moreId}
              onClick={() => {
                if (moreOpen && hidesWithMore()) {
                  if (focusPendingFilter(form.current)) return;
                  setPanel(null);
                }
                setMoreOpen(!moreOpen);
              }}
            >
              <PillLabel>{m.moreConditions}</PillLabel>
            </button>
          )}
          <div className="other-conditions" id={moreId}>
            {others.map(catalogButton)}
            {panels.map(({ name }) => infoButton(name, !moreOpen))}
          </div>
        </div>
      </>
    );
  }

  function openPanel() {
    if (!panel) return null;
    if (panel.info !== undefined)
      return (
        <div
          id={id}
          ref={info}
          className="condition-info"
          role="group"
          aria-label={m[panel.info]}
          tabIndex={-1}
        >
          {panels.find(({ name }) => name === panel.info)?.content}
        </div>
      );
    if (!editing) return null;
    return (
      <Picker
        key={`${panel.editor.source}:${panel.editor.group}:${panel.editor.id ?? ""}`}
        initial={panel.editor}
        removedBox={editing.removedBox}
        state={editing.state}
        tools={editing.tools}
        facets={facets}
        props={{
          id,
          form,
          label: localize(editorLabel(panel.editor, chips), m),
          disabled,
          apply,
          close,
        }}
      />
    );
  }

  /** Close what is open, from the inside out. */
  const onEscape = useEffectEvent((event: KeyboardEvent) => {
    if (!isEscapeIn(row.current, event)) return;
    const group = [
      { shown: filtersOpen, setShown: setFiltersOpen, by: filtersTrigger },
      { shown: moreOpen, setShown: setMoreOpen, by: moreTrigger },
    ].find(({ shown, by }) => shown && by.current?.getClientRects().length);
    if (!panel && !group) return;
    event.preventDefault();
    if (panel) {
      close();
      return;
    }
    group?.setShown(false);
    group?.by.current?.focus();
  });

  useEffect(() => {
    // A list inside the panel gets the key first, and may use it up.
    document.addEventListener("keydown", onEscape);
    return () => {
      document.removeEventListener("keydown", onEscape);
    };
  }, []);

  function jumpButton() {
    if (!onJump || panel || !filtersOpen) return null;
    return (
      <button
        type="button"
        className="text-action"
        onClick={() => {
          setFiltersOpen(false);
          onJump();
        }}
      >
        {m.goToResults}
      </button>
    );
  }

  const empty = [editing, chips.length, panels.length].every((part) => !part);
  if (empty) return null;
  return (
    <div
      ref={row}
      className="condition-tools"
      role="group"
      aria-label={m.adjustFilters}
      tabIndex={-1}
    >
      <div className="condition-row">
        {topic && (
          <span className="search-topic">
            {m.topicLabel}
            {topic}
          </span>
        )}
        <FilterTokens
          chips={chips}
          appliedCount={appliedCount}
          editing={editing}
          openId={editor?.source === "chip" ? editor.id : undefined}
          panelId={id}
          onOpen={(button, target) => {
            open(button, { editor: target });
          }}
          onRemove={({ id: key, label }) => {
            const own = editor?.source === "chip" && editor.id === key;
            if (!own && focusPendingFilter(form.current)) return;
            if (key)
              void editing?.onEdit({ op: "remove", id: key }, (messages) =>
                messages.removeCondition(label()),
              );
          }}
        />
        {editing
          ? filterButtons(editing)
          : panels.map(({ name }) => infoButton(name))}
      </div>
      {openPanel()}
      {jumpButton()}
    </div>
  );
}

function isEscapeIn(element: HTMLElement | null, event: KeyboardEvent) {
  const { key, target, defaultPrevented } = event;
  if (key !== "Escape" || defaultPrevented) return false;
  return target instanceof Node && !!element?.contains(target);
}

function draftEdit(
  { id }: Editor,
  value: NonNullable<Draft>,
): ConditionEdit | undefined {
  if (value === "remove") return id ? { op: "remove", id } : undefined;
  return id ? { op: "update", id, value } : { op: "add", value };
}

function editorLabel(
  target: Editor,
  chips: ConditionChip[],
): (messages: Messages) => string {
  if (target.source === "chip") {
    const label = chips.find(
      (chip) => chip.group === target.group && chip.id === target.id,
    )?.label;
    if (label) return (messages) => messages.modifyCondition(label());
  }
  if (target.group === "place") return (messages) => messages.areaFilter;
  if (target.group === "time")
    return (messages) => (target.id ? messages.editTime : messages.addTime);
  const field = catalogField(target.group);
  return (messages) =>
    messages.addCondition(
      field ? messages.catalogNames[field] : messages.formatFilter,
    );
}
