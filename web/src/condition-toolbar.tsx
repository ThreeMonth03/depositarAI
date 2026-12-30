import type { ReactNode } from "react";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";

import type { CatalogField } from "./api/endpoints";
import { catalogFields, commonFields } from "./api/endpoints";
import type { ConditionEdit, ConditionGroup } from "./api/turn";
import type {
  ConditionChip,
  EditorGroup,
  Reject,
  SubmitEdit,
  ToolProps,
} from "./condition-editor";
import {
  catalogField,
  FilterWait,
  focusPendingFilter,
  nameOf,
  Picker,
} from "./condition-editor";
import { Caret } from "./foldout-label";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { SearchButton } from "./search-button";

const otherFields = catalogFields.filter(
  (field) => !commonFields.includes(field),
);

/** A panel that only tells something about the list. */
type InfoName = "searchWords" | "periods";
type InfoPanel = { name: InfoName; content: ReactNode };

type Panel = { group: EditorGroup; info?: undefined } | { info: InfoName };

/** The condition that a panel changes. It can have two sides, one per chip. */
function fieldOf(group: ConditionGroup) {
  if (group === "time" || group === "place") return group;
  return group.startsWith("formats_") ? "formats" : catalogField(group);
}

/** Whether a chip opens the panel of its condition. */
const isEditable = (
  chip: ConditionChip,
): chip is ConditionChip & { group: EditorGroup } =>
  !!chip.id && !!fieldOf(chip.group);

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
    <SearchButton
      className={tucked ? "pill tucked" : "pill"}
      aria-expanded={open}
      aria-controls={open ? panelId : undefined}
      disabled={disabled}
      onClick={(event) => {
        onOpen(event.currentTarget);
      }}
    >
      {name}
      <Caret />
    </SearchButton>
  );
}

/** A filter in force. Its name opens the editor, and the cross removes it. */
function FilterToken({
  chip: { label, descriptions },
  open,
  panelId,
  disabled,
  locked,
  onOpen,
  onRemove,
}: {
  chip: ConditionChip;
  open?: boolean;
  panelId?: string;
  disabled?: boolean;
  /** Opening the panel sends nothing, so it has its own rule. */
  locked?: boolean;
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
        <SearchButton
          aria-label={m.modifyCondition(label())}
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          disabled={locked}
          onClick={(event) => {
            onOpen(event.currentTarget);
          }}
        >
          {label()} <Caret />
        </SearchButton>
      ) : (
        <span aria-hidden="true">{label()}</span>
      )}
      {descriptions.map((description) => (
        <span className="applied-item sr-only" key={description}>
          {description}
        </span>
      ))}
      {onRemove && (
        <SearchButton
          className="condition-remove"
          aria-label={m.removeCondition(label())}
          disabled={disabled}
          onClick={onRemove}
        >
          ×
        </SearchButton>
      )}
    </span>
  );
}

type Editing = Omit<ToolProps, "facets"> & {
  filterWait: number;
  removedBox?: string;
  onEdit: SubmitEdit;
};

/** After a refused filter, a visitor can still prepare the next one. */
const isLocked = (editing?: Editing) =>
  !!editing?.disabled && !editing.filterWait;

type ToolbarProps = {
  editing?: Editing;
  facets?: ToolProps["facets"];
  chips: ConditionChip[];
  topic?: string | null;
  appliedCount: number;
  panels: InfoPanel[];
  onJump?: () => void;
};

function FilterTokens({
  chips,
  appliedCount,
  editing,
  openGroup,
  panelId,
  onOpen,
  onRemove,
}: Pick<ToolbarProps, "chips" | "appliedCount" | "editing"> & {
  openGroup?: EditorGroup;
  panelId: string;
  onOpen: (button: HTMLButtonElement, group: EditorGroup) => void;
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
      {chips.map((chip) => (
        <FilterToken
          key={chip.group}
          chip={chip}
          open={!!chip.id && openGroup === chip.group}
          panelId={panelId}
          disabled={editing?.disabled}
          locked={isLocked(editing)}
          onOpen={
            isEditable(chip)
              ? (button) => {
                  onOpen(button, chip.group);
                }
              : undefined
          }
          onRemove={
            chip.id
              ? () => {
                  onRemove(chip);
                }
              : undefined
          }
        />
      ))}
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
  const openGroup = panel?.info === undefined ? panel?.group : undefined;
  const disabled = isLocked(editing);

  useEffect(() => {
    if (!panel) return;
    if (panel.info !== undefined) info.current?.focus({ preventScroll: true });
    else if (panel.group === "place") form.current?.focus();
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

  async function apply(edit: ConditionEdit, reject: Reject) {
    if (!openGroup || disabled || !editing) return;
    const submittedForm = form.current;
    const label = editLabel(edit, openGroup, chips);
    const applied = await editing.onEdit(edit, label, reject);
    if (applied && form.current === submittedForm) close();
  }

  // A chip stands in place of the button of its condition.
  const isUnset = (group: EditorGroup) =>
    !chips.some(
      (chip) => isEditable(chip) && fieldOf(chip.group) === fieldOf(group),
    );
  const catalogGroups = (fields: CatalogField[]): EditorGroup[] =>
    editing?.tools.max_catalog_values
      ? fields
          // The reply leaves out a condition without any data in the catalog.
          .filter((field) => !facets || facets[field] || editing.state[field])
          .map((field) => `${field}_include` as const)
      : [];
  const common = [
    "time" as const,
    "place" as const,
    "formats_include" as const,
    ...catalogGroups(commonFields),
  ].filter(isUnset);
  const others = catalogGroups(otherFields).filter(isUnset);

  /** Whether the button of the open panel goes away with the other ones. */
  const hidesWithMore = () =>
    panel?.info !== undefined || (!!openGroup && others.includes(openGroup));

  const filterButton = (group: EditorGroup, tucked = false) => (
    <PanelButton
      key={group}
      name={nameOf(group, m)}
      open={openGroup === group}
      panelId={id}
      tucked={tucked}
      disabled={disabled}
      onOpen={(button) => {
        open(button, { group });
      }}
    />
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

  function filterButtons() {
    if (common.length + others.length + panels.length === 0) return null;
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
          {m.filters}
          <Caret />
        </button>
        <div className="filter-actions" id={filtersId}>
          {common.map((group) => filterButton(group))}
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
              {m.moreConditions}
              <Caret />
            </button>
          )}
          <div className="other-conditions" id={moreId}>
            {others.map((group) => filterButton(group, !moreOpen))}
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
        key={panel.group}
        group={panel.group}
        removedBox={editing.removedBox}
        state={editing.state}
        tools={editing.tools}
        facets={facets}
        props={{
          id,
          form,
          label: nameOf(panel.group, m),
          disabled,
          filterWait: editing.filterWait,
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
        className="pill"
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
          openGroup={openGroup}
          panelId={id}
          onOpen={(button, group) => {
            open(button, { group });
          }}
          onRemove={({ id: key, group, label }) => {
            if (group !== openGroup && focusPendingFilter(form.current)) return;
            if (key)
              void editing?.onEdit({ op: "remove", id: key }, (messages) =>
                messages.removeCondition(label()),
              );
          }}
        />
        {editing ? filterButtons() : panels.map(({ name }) => infoButton(name))}
      </div>
      {openPanel()}
      {!openGroup && editing && <FilterWait left={editing.filterWait} />}
      {jumpButton()}
    </div>
  );
}

function isEscapeIn(element: HTMLElement | null, event: KeyboardEvent) {
  const { key, target, defaultPrevented } = event;
  if (key !== "Escape" || defaultPrevented) return false;
  return target instanceof Node && !!element?.contains(target);
}

type Label = (messages: Messages) => string;

/** What the search shows as the words of the visitor. */
function editLabel(
  edit: ConditionEdit,
  group: EditorGroup,
  chips: ConditionChip[],
): Label {
  const chip = "id" in edit && chips.find((item) => item.id === edit.id);
  if (!chip) {
    // The panel can add to the other side than the one that it opened with.
    const side = "value" in edit ? edit.value.group : group;
    return (messages) =>
      side.endsWith("_exclude")
        ? messages.addExclusion(nameOf(group, messages))
        : messages.addCondition(nameOf(group, messages));
  }
  return (messages) =>
    edit.op === "remove"
      ? messages.removeCondition(chip.label())
      : messages.modifyCondition(chip.label());
}
