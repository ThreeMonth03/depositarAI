import type { ChangeEvent, ReactNode, RefObject } from "react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import type {
  CatalogField,
  ConditionEditor,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { catalogFields, commonFields } from "./api/endpoints";
import type { ConditionEdit, ConditionGroup, ConditionValue } from "./api/turn";
import { literalText } from "./literal-text";
import type { LocalizedText } from "./locale";
import { localize, useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import MapSearch from "./map-search";
import {
  boundaryDay,
  timeEdit,
  valueLabel,
  wholeUnits,
} from "./result-conditions";
import { RetryCountdown, useRetryCountdown } from "./search-progress";

// A list shows this many values of one line without scrolling. Only a longer
// one needs a box to find a value.
const VALUES_IN_VIEW = 6;

// The API sums the compact JSON size of all catalog groups.
const MAX_CATALOG_CONDITION_BYTES = 3_500;

function catalogConditionBytes(
  state: SearchState,
  field: CatalogField,
  side: "include" | "exclude",
  values: string[],
) {
  const encoder = new TextEncoder();
  return catalogFields.reduce((total, name) => {
    const current = state[name];
    if (!current && name !== field) return total;
    const group = {
      mode: "any",
      include: current?.include ?? [],
      exclude: current?.exclude ?? [],
      ...(name === field && { [side]: values }),
    };
    return total + encoder.encode(JSON.stringify(group)).length;
  }, 0);
}

export function catalogField(group: ConditionGroup) {
  return catalogFields.find((field) => group.startsWith(field + "_"));
}

const otherFields = catalogFields.filter(
  (field) => !commonFields.includes(field),
);

export type ConditionChip = {
  group: ConditionGroup;
  label: () => string;
  descriptions: string[];
  id?: string;
};

type Editor = {
  group: ConditionValue["group"];
  id?: string;
  source: "chip" | "filter";
};

type Options = { value: string; count: number | null }[];

export function pickerFacets(search: NonNullable<TurnResult["search"]>) {
  const { facets, alternatives } = search;
  if (!alternatives) return facets;
  const options: Partial<Record<CatalogField, Options>> = { ...facets };
  for (const field of catalogFields) {
    const extra = alternatives[field];
    if (!extra?.length) continue;
    // Card totals would give two meanings to the numbers in one list.
    const labels = (facets?.[field] ?? []).map(({ value }) => value);
    options[field] = [...labels, ...extra].map((value) => ({
      value,
      count: null,
    }));
  }
  return options;
}

type ToolProps = {
  tools: ConditionEditor;
  state: SearchState;
  disabled: boolean;
  facets?: Partial<Record<CatalogField, Options>>;
};

type Reject = (message: LocalizedText, until?: number | null) => boolean;

export type SubmitEdit = (
  edit: ConditionEdit,
  label: LocalizedText,
  onReject?: Reject,
) => Promise<boolean>;

type Draft = ConditionValue | "remove" | null;

type FormProps = {
  id: string;
  form: RefObject<HTMLFormElement | null>;
  label: string;
  disabled: boolean;
  apply: (value: Draft, reject: Reject) => Promise<void>;
  close: () => void;
};

function EditorForm({
  id,
  form,
  label,
  disabled,
  apply,
  close,
  value,
  area,
  children,
}: FormProps & { value: Draft; area?: boolean; children: ReactNode }) {
  const m = useMessages();
  const [error, setError] = useState<{
    message: LocalizedText;
    until?: number | null;
    choice: ConditionValue | "remove";
  }>();
  const left = useRetryCountdown(error?.until);
  const [sending, setSending] = useState(false);
  const [changed, setChanged] = useState(false);
  const alert = useRef<HTMLParagraphElement>(null);

  useLayoutEffect(() => {
    if (error && form.current?.contains(document.activeElement))
      alert.current?.focus();
  }, [error, form]);

  const blocked = disabled || left > 0;
  const canSubmit = !blocked && !sending && !!value;
  function change(event: ChangeEvent) {
    if (
      event.target instanceof HTMLInputElement &&
      event.target.type === "search"
    )
      return;
    setChanged(true);
    setError(undefined);
  }

  async function send(choice: ConditionValue | "remove") {
    const submitted = form.current;
    setSending(true);
    setError(undefined);
    try {
      await apply(choice, (message, deadline) => {
        if (form.current !== submitted) return false;
        setError({ message, until: deadline, choice });
        return true;
      });
    } finally {
      setSending(false);
    }
  }

  function retryButton() {
    if (!error?.until) return null;
    return (
      <>
        <RetryCountdown left={left} />
        <button
          className="condition-action"
          type="button"
          disabled={blocked || sending}
          onClick={() => void send(error.choice)}
        >
          {m.retrySearch}
        </button>
      </>
    );
  }

  function actions() {
    return (
      <div className="condition-editor-actions">
        {(changed || (area && value !== null)) && (
          <p className="condition-pending" tabIndex={-1}>
            {m.finishFilter}
          </p>
        )}
        <button
          className="condition-action condition-apply"
          type="submit"
          disabled={!sending && !canSubmit}
          aria-disabled={sending || undefined}
        >
          {m.applyFilters}
        </button>
        <button
          className="condition-action condition-cancel"
          type="button"
          onClick={close}
        >
          {m.cancel}
        </button>
      </div>
    );
  }

  return (
    <form
      id={id}
      ref={form}
      className={area ? "condition-editor area-editor" : "condition-editor"}
      tabIndex={area ? -1 : undefined}
      noValidate={area}
      aria-label={label}
      onChange={change}
      onSubmit={(event) => {
        event.preventDefault();
        if (canSubmit) void send(value);
      }}
    >
      {children}
      {error && (
        <p className="condition-error" role="alert" ref={alert} tabIndex={-1}>
          {localize(error.message, m)}
        </p>
      )}

      {retryButton()}
      {actions()}
    </form>
  );
}

type PickerProps = Omit<ToolProps, "disabled"> & {
  removedBox?: string;
  initial: Editor;
  props: FormProps;
};

function AreaEditor({ state, initial, removedBox, props }: PickerProps) {
  const [value, setValue] = useState<Draft>(null);
  return (
    <EditorForm {...props} value={value} area>
      <MapSearch
        current={state.place ?? undefined}
        pending={value !== null}
        removedBox={removedBox}
        disabled={props.disabled}
        onInvalidate={() => {
          setValue(null);
        }}
        onSelect={(area) => {
          setValue(
            area ? { group: "place", area } : initial.id ? "remove" : null,
          );
        }}
      />
    </EditorForm>
  );
}

function YearEditor({ state, tools, initial, props }: PickerProps) {
  const { disabled } = props;
  const m = useMessages();
  const years = Array.from(
    { length: tools.max_year - tools.min_year + 1 },
    (_, index) => String(tools.max_year - index),
  );
  const [first, last] = wholeUnits(
    state.time?.start ?? null,
    state.time?.end ?? null,
  ).map((bound) =>
    initial.id && bound && years.includes(bound.slice(0, 4)) ? bound : "",
  );
  const [start, setStart] = useState(first);
  const [end, setEnd] = useState(last);

  const ordered = (from: string, to: string) =>
    !from || !to || boundaryDay(from, false) <= boundaryDay(to, true);
  const value: Draft =
    (start || end) && ordered(start, end) ? timeEdit(start, end) : null;
  // A month or a day that the question named stays beside its year.
  const options = (current: string, possible: (bound: string) => boolean) =>
    years
      .flatMap((year) =>
        current.startsWith(`${year}-`) ? [current, year] : [year],
      )
      .map((bound) => (
        <option key={bound} value={bound} disabled={!possible(bound)}>
          {bound.length > 4 ? m.calendarDate(bound) : bound}
        </option>
      ));
  return (
    <EditorForm {...props} value={value}>
      <div className="condition-fields">
        <label>
          {m.startYear}
          <select
            value={start}
            disabled={disabled}
            onChange={(event) => setStart(event.target.value)}
          >
            <option value="">{m.anyStartYear}</option>
            {options(first, (bound) => ordered(bound, end))}
          </select>
        </label>
        <label>
          {m.endYear}
          <select
            value={end}
            disabled={disabled}
            onChange={(event) => setEnd(event.target.value)}
          >
            <option value="">{m.anyEndYear}</option>
            {options(last, (bound) => ordered(start, bound))}
          </select>
        </label>
      </div>
    </EditorForm>
  );
}

function DelayedCount({ message }: { message: string }) {
  const [settled, setSettled] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => {
      setSettled(message);
    }, 300);
    return () => {
      clearTimeout(timer);
    };
  }, [message]);
  return settled;
}

function FacetStatus({
  lookup,
  matches,
  chosen,
}: {
  lookup: string;
  matches: number;
  chosen: number;
}) {
  const m = useMessages();
  const message = lookup ? m.facetMatches(matches, chosen) : "";
  return (
    <span className="sr-only facet-status" role="status" aria-atomic="true">
      {matches && lookup ? (
        <DelayedCount key={lookup} message={message} />
      ) : (
        message
      )}
    </span>
  );
}

function visibleOptions(
  available: { value: string; count: number | null }[],
  field: CatalogField | undefined,
  lookup: string,
  values: string[],
  other: string[],
  current: string[],
  editing: boolean,
) {
  // A checked value stays in the list, because it counts whatever is typed.
  const term = literalText(lookup.trim());
  const matches = (value: string) =>
    [value, field ? valueLabel(field, value) : ""].some((text) =>
      literalText(text).includes(term),
    );
  const candidates = available.filter(
    ({ value }) =>
      !other.includes(value) && (editing || !current.includes(value)),
  );
  const matching = new Set(candidates.filter(({ value }) => matches(value)));
  const options = candidates.filter(
    (option) => values.includes(option.value) || matching.has(option),
  );
  return { term, matching, options };
}

function choicesFor(
  tools: ConditionEditor,
  facets: ToolProps["facets"],
  field: CatalogField | undefined,
) {
  const formats = () => tools.formats.map((value) => ({ value, count: null }));
  return {
    available: field ? (facets?.[field] ?? []) : formats(),
    maximum: field ? (tools.max_catalog_values ?? 0) : tools.max_formats,
  };
}

function valueOptions({
  state,
  initial,
  tools,
  facets,
  field,
  side,
  values,
  lookup,
}: Omit<PickerProps, "props"> & {
  field?: CatalogField;
  side: "include" | "exclude";
  values: string[];
  lookup: string;
}) {
  const filter = state[field ?? "formats"];
  const current = filter?.[side] ?? [];
  const opposite = side === "include" ? "exclude" : "include";
  const other = filter?.[opposite] ?? [];
  const { available, maximum } = choicesFor(tools, facets, field);
  const shown = visibleOptions(
    available,
    field,
    lookup,
    values,
    other,
    current,
    Boolean(initial.id),
  );
  function retainedValues() {
    if (!initial.id || !field) return [];
    return current.filter(
      (value) => !available.some((option) => value === option.value),
    );
  }
  const limit = maximum - (initial.id ? 0 : current.length);
  const combined = initial.id ? values : [...current, ...values];
  function exceedsBudget() {
    return (
      field !== undefined &&
      values.length > 0 &&
      catalogConditionBytes(state, field, side, combined) >
        MAX_CATALOG_CONDITION_BYTES
    );
  }

  return {
    ...shown,
    retained: retainedValues(),
    limit,
    overBudget: exceedsBudget(),
    available,
  };
}

function ValueEditor({ state, tools, initial, facets, props }: PickerProps) {
  const { disabled } = props;
  const m = useMessages();
  const field = catalogField(initial.group);
  const name = field ? m.catalogNames[field] : m.formatFilter;
  const filter = state[field ?? "formats"];
  const [exclude, setExclude] = useState(initial.group.endsWith("_exclude"));
  const [mode, setMode] = useState(filter?.mode ?? "any");
  const [lookup, setLookup] = useState("");
  const side = exclude ? "exclude" : "include";
  const current = filter?.[side] ?? [];
  const [values, setValues] = useState<string[]>(initial.id ? current : []);
  const { term, matching, options, retained, limit, overBudget, available } =
    valueOptions({
      state,
      initial,
      tools,
      facets,
      field,
      side,
      values,
      lookup,
    });
  function draft(): Draft {
    if (!values.length || overBudget) return null;
    if (field) return { group: `${field}_${side}`, values };
    if (exclude) return { group: "formats_exclude", values };
    return { group: "formats_include", mode, values };
  }

  const checkbox = (value: string, count: number | null) => {
    const label = field ? valueLabel(field, value) : value;
    return (
      <label key={value} title={label}>
        <input
          type="checkbox"
          checked={values.includes(value)}
          disabled={!values.includes(value) && values.length >= limit}
          onChange={(event) =>
            setValues(
              event.target.checked
                ? [...values, value]
                : values.filter((item) => item !== value),
            )
          }
        />
        <span>{label}</span>
        {count !== null && (
          <span className="facet-count">{m.facetCount(count)}</span>
        )}
      </label>
    );
  };

  function fields() {
    return (
      <div className="condition-fields">
        {!initial.id && (
          <label>
            {m.filterMode(name)}
            <select
              value={exclude ? "exclude" : "include"}
              disabled={disabled}
              onChange={(event) => {
                setExclude(event.target.value === "exclude");
                setValues([]);
              }}
            >
              <option value="include">{m.includeFilter}</option>
              <option value="exclude">{m.excludeFilter}</option>
            </select>
          </label>
        )}
        {!field && !exclude && (initial.id || current.length === 0) && (
          <label>
            {m.matchFormats}
            <select
              value={mode}
              disabled={disabled}
              onChange={(event) =>
                setMode(event.target.value === "all" ? "all" : "any")
              }
            >
              <option value="any">{m.anyFormat}</option>
              <option value="all">{m.allFormats}</option>
            </select>
          </label>
        )}
      </div>
    );
  }

  function choices() {
    return (
      <>
        {field && available.length > VALUES_IN_VIEW && (
          <>
            <label className="facet-search">
              {m.searchOptions(name)}
              <input
                type="search"
                value={lookup}
                disabled={disabled}
                onChange={(event) => setLookup(event.target.value)}
              />
            </label>
            <FacetStatus
              lookup={term}
              matches={matching.size}
              chosen={values.length}
            />
          </>
        )}
        {retained.length > 0 && (
          <fieldset
            className="condition-formats facet-options"
            disabled={disabled}
          >
            <legend>{m.selectedOptions(name)}</legend>
            {retained.map((value) => checkbox(value, null))}
          </fieldset>
        )}
        <fieldset
          className={
            field ? "condition-formats facet-options" : "condition-formats"
          }
          disabled={disabled}
        >
          <legend>{m.conditionOptions(name, exclude)}</legend>
          {limit <= 0 ? null : options.length === 0 ? (
            <span>{field ? m.noFacetOptions : m.allFormatsSelected}</span>
          ) : (
            options.map(({ value, count }) => checkbox(value, count))
          )}
        </fieldset>
        <p className="condition-limit" role="status" aria-atomic="true">
          {overBudget
            ? m.filterBudget
            : values.length >= limit && m.selectionLimit}
        </p>
      </>
    );
  }

  return (
    <EditorForm {...props} value={draft()}>
      {fields()}
      {choices()}
    </EditorForm>
  );
}

function Picker(props: PickerProps) {
  if (props.initial.group === "place") return <AreaEditor {...props} />;
  if (props.initial.group === "time") return <YearEditor {...props} />;
  return <ValueEditor {...props} />;
}

function canEdit(group: ConditionGroup, box?: boolean) {
  return (
    box ||
    group === "time" ||
    group.startsWith("formats_") ||
    catalogField(group)
  );
}

/** Focus the pending choice before a different action can discard it. */
export function focusPendingFilter(root: HTMLElement | null) {
  const prompt = root?.querySelector<HTMLElement>(".condition-pending");
  prompt?.focus();
  return !!prompt;
}

export function ConditionToolbar({
  tools,
  state,
  disabled,
  facets,
  chips,
  topic,
  appliedCount,
  onJump,
  removedBox,
  onEdit,
}: ToolProps & {
  removedBox?: string;
  chips: ConditionChip[];
  topic?: string | null;
  appliedCount: number;
  onJump?: () => void;
  onEdit: SubmitEdit;
}) {
  const m = useMessages();
  const [editor, setEditor] = useState<Editor | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  const filtersId = useId();
  const filtersTrigger = useRef<HTMLButtonElement>(null);
  const moreId = useId();
  const moreTrigger = useRef<HTMLButtonElement>(null);
  const placeBox = state.place?.startsWith("bbox:");

  useEffect(() => {
    if (editor?.group === "place") {
      form.current?.focus();
      return;
    }
    const input =
      form.current?.querySelector<HTMLElement>("input[type=search]");
    (
      input ?? form.current?.querySelector<HTMLElement>("select, input")
    )?.focus();
  }, [editor]);

  function open(button: HTMLButtonElement, target: Editor) {
    if (focusPendingFilter(form.current)) return;
    if (trigger.current === button && editor) {
      close();
      return;
    }
    trigger.current = button;
    setEditor(target);
  }

  function close() {
    setEditor(null);
    const button = trigger.current;
    if (button?.getClientRects().length) button.focus();
    else filtersTrigger.current?.focus();
  }

  async function apply(value: Draft, reject: Reject) {
    if (!editor || !value || disabled) return;
    const submittedForm = form.current;
    const edit: ConditionEdit | undefined =
      value === "remove"
        ? editor.id
          ? { op: "remove", id: editor.id }
          : undefined
        : editor.id
          ? { op: "update", id: editor.id, value }
          : { op: "add", value };
    if (!edit) return;
    const label = submissionLabel(editor, value);
    const applied = await onEdit(edit, label, reject);
    if (applied && form.current === submittedForm) close();
  }

  function submissionLabel(target: Editor, value: Draft): LocalizedText {
    if (
      value === "remove" &&
      target.group === "place" &&
      state.place?.startsWith("bbox:")
    )
      return (messages) => messages.removeCondition(messages.mapBox);
    return editorLabel(target);
  }

  function editorLabel(target: Editor): (messages: Messages) => string {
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

  function filterButton(
    name: string,
    group: Editor["group"],
    target?: string,
    className = "condition-action",
  ) {
    const isOpen = editor?.source === "filter" && editor.group === group;
    return (
      <button
        key={group}
        type="button"
        className={className}
        aria-expanded={isOpen}
        aria-controls={isOpen ? id : undefined}
        disabled={disabled}
        onClick={(event) =>
          open(event.currentTarget, { group, id: target, source: "filter" })
        }
      >
        {name}{" "}
        <span className="disclosure-caret" aria-hidden="true">
          ▾
        </span>
      </button>
    );
  }

  // The reply leaves out a condition for which the catalog has no data.
  const offered = (fields: CatalogField[]) =>
    fields.filter((field) => !facets || facets[field] || state[field]);
  const others = offered(otherFields);
  const staysVisible = (field: CatalogField) =>
    commonFields.includes(field) || !!state[field];

  function catalogButton(field: CatalogField) {
    const isShown = moreOpen || staysVisible(field);
    return filterButton(
      m.catalogNames[field],
      `${field}_include`,
      undefined,
      isShown ? undefined : "condition-action tucked",
    );
  }

  function jumpButton() {
    if (!onJump || editor || !(filtersOpen || moreOpen)) return null;
    return (
      <button
        type="button"
        className="condition-action"
        onClick={() => {
          setFiltersOpen(false);
          setMoreOpen(false);
          onJump();
        }}
      >
        {m.goToResults}
      </button>
    );
  }

  function picker() {
    if (!editor) return null;
    return (
      <Picker
        key={`${editor.source}:${editor.group}:${editor.id ?? ""}`}
        initial={editor}
        removedBox={removedBox}
        state={state}
        tools={tools}
        facets={facets}
        props={{
          id,
          form,
          label: localize(editorLabel(editor), m),
          disabled,
          apply,
          close,
        }}
      />
    );
  }

  return (
    <div
      className="condition-tools"
      role="group"
      aria-label={m.adjustFilters}
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        if (editor) {
          event.preventDefault();
          close();
        } else if (
          filtersOpen &&
          filtersTrigger.current?.getClientRects().length
        ) {
          event.preventDefault();
          setFiltersOpen(false);
          filtersTrigger.current.focus();
        } else if (moreOpen && moreTrigger.current?.getClientRects().length) {
          event.preventDefault();
          setMoreOpen(false);
          moreTrigger.current.focus();
        }
      }}
    >
      <div className="condition-row">
        <div
          className="conditions"
          role={
            appliedCount === chips.length && appliedCount > 0
              ? "group"
              : undefined
          }
          aria-label={
            appliedCount === chips.length && appliedCount > 0
              ? m.appliedFilters
              : undefined
          }
        >
          {topic && (
            <span className="condition-chip search-topic">
              <span className="sr-only">{m.topicLabel}</span>
              {topic}
            </span>
          )}
          {chips.map(({ group, label, descriptions, id: key }, index) => {
            const box = group === "place" && placeBox;
            const editable = key && canEdit(group, box);
            const openChip = editor?.source === "chip" && editor.id === key;
            return (
              <span className="condition-group" key={group}>
                {index > 0 && (
                  <span className="condition-join">{m.andFilter}</span>
                )}
                <span
                  className="condition-chip condition-control"
                  title={descriptions.join(m.detailSeparator)}
                >
                  {editable ? (
                    <button
                      type="button"
                      aria-label={m.modifyCondition(label())}
                      aria-expanded={openChip}
                      aria-controls={openChip ? id : undefined}
                      disabled={disabled}
                      onClick={(event) =>
                        open(event.currentTarget, {
                          group: group as Editor["group"],
                          id: key,
                          source: "chip",
                        })
                      }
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
                  {key && !box && (
                    <button
                      className="condition-remove"
                      type="button"
                      aria-label={m.removeCondition(label())}
                      disabled={disabled}
                      onClick={() => {
                        if (!openChip && focusPendingFilter(form.current))
                          return;
                        void onEdit({ op: "remove", id: key }, (messages) =>
                          messages.removeCondition(label()),
                        );
                      }}
                    >
                      ×
                    </button>
                  )}
                </span>
              </span>
            );
          })}
        </div>
        <button
          type="button"
          ref={filtersTrigger}
          className="condition-action filter-disclosure"
          aria-expanded={filtersOpen}
          aria-controls={filtersId}
          onClick={() => {
            if (filtersOpen && trigger.current?.closest(".filter-actions")) {
              if (focusPendingFilter(form.current)) return;
              setEditor(null);
            }
            setFiltersOpen(!filtersOpen);
          }}
        >
          {m.filters}
          {appliedCount > 0 && <span>{m.appliedCount(appliedCount)}</span>}
          <span className="disclosure-caret" aria-hidden="true">
            ▾
          </span>
        </button>
        <div className="filter-actions" id={filtersId}>
          {filterButton(m.timeFilter, "time", tools.ids.time)}
          {filterButton(m.areaFilter, "place", tools.ids.place)}
          {filterButton(m.formatFilter, "formats_include")}
          {tools.max_catalog_values && (
            <>
              {offered(commonFields).map(catalogButton)}
              {others.length > 0 && (
                <button
                  type="button"
                  ref={moreTrigger}
                  className="condition-action more-conditions"
                  aria-expanded={moreOpen}
                  aria-controls={moreId}
                  onClick={() => {
                    const field = editor && catalogField(editor.group);
                    if (
                      moreOpen &&
                      editor?.source === "filter" &&
                      field &&
                      !staysVisible(field)
                    ) {
                      if (focusPendingFilter(form.current)) return;
                      setEditor(null);
                    }
                    setMoreOpen(!moreOpen);
                  }}
                >
                  {m.moreConditions}{" "}
                  <span className="disclosure-caret" aria-hidden="true">
                    ▾
                  </span>
                </button>
              )}
              <div className="other-conditions" id={moreId}>
                {others.map(catalogButton)}
              </div>
            </>
          )}
        </div>
      </div>
      {picker()}
      {jumpButton()}
    </div>
  );
}
