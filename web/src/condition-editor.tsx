import type { SubmitEvent } from "react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import type {
  CatalogFacets,
  CatalogField,
  ConditionEditor,
  SearchState,
} from "./api/endpoints";
import { catalogFields, commonFields } from "./api/endpoints";
import type { ConditionEdit, ConditionGroup, ConditionValue } from "./api/turn";
import type { LocalizedText } from "./locale";
import { localize, useMessages } from "./locale";
import MapSearch from "./map-search";
import { valueLabel } from "./result-conditions";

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

function catalogField(group: ConditionGroup) {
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

type ToolProps = {
  tools: ConditionEditor;
  state: SearchState;
  disabled: boolean;
  facets?: CatalogFacets;
};

export type SubmitEdit = (
  edit: ConditionEdit,
  label: LocalizedText,
) => Promise<false | void>;

function YearEditor({
  state,
  tools,
  editing,
  disabled,
  onChange,
}: ToolProps & {
  editing: boolean;
  onChange: (value: ConditionValue | null) => void;
}) {
  const m = useMessages();
  const years = Array.from(
    { length: tools.max_year - tools.min_year + 1 },
    (_, index) => String(tools.max_year - index),
  );
  const bound = (value: string | null | undefined) => {
    const year = value?.slice(0, 4);
    return editing && year && years.includes(year) ? year : "";
  };
  const [start, setStart] = useState(bound(state.time?.start));
  const [end, setEnd] = useState(bound(state.time?.end));

  // Apply must see the same bounds as the controls, even on the next keypress.
  useLayoutEffect(() => {
    const valid = (start || end) && (!start || !end || start <= end);
    onChange(
      valid
        ? {
            group: "time",
            start_year: start ? Number(start) : null,
            end_year: end ? Number(end) : null,
          }
        : null,
    );
  }, [start, end, onChange]);

  return (
    <div className="condition-fields">
      <label>
        {m.startYear}
        <select
          value={start}
          disabled={disabled}
          onChange={(event) => setStart(event.target.value)}
        >
          <option value="">{m.anyStartYear}</option>
          {years.map((year) => (
            <option key={year} disabled={!!end && year > end}>
              {year}
            </option>
          ))}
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
          {years.map((year) => (
            <option key={year} disabled={!!start && year < start}>
              {year}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

const searchForm = (text: string) => text.normalize("NFKC").toLowerCase();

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
  const [settled, setSettled] = useState("");
  const message = lookup ? m.facetMatches(matches, chosen) : "";
  useEffect(() => {
    if (!message || !matches) return undefined;
    const timer = setTimeout(() => {
      setSettled(message);
    }, 300);
    return () => {
      clearTimeout(timer);
    };
  }, [lookup, matches, message]);
  return (
    <span className="sr-only facet-status" role="status" aria-atomic="true">
      {matches && lookup ? settled : message}
    </span>
  );
}

function ValueEditor({
  state,
  tools,
  disabled,
  initial,
  facets,
  onChange,
}: ToolProps & {
  initial: Editor;
  onChange: (value: ConditionValue | null) => void;
}) {
  const m = useMessages();
  const field = catalogField(initial.group);
  const name = field ? m.catalogNames[field] : m.formatFilter;
  const filter = state[field ?? "formats"];
  const [exclude, setExclude] = useState(initial.group.endsWith("_exclude"));
  const [mode, setMode] = useState(filter?.mode ?? "any");
  const [lookup, setLookup] = useState("");
  const side = exclude ? "exclude" : "include";
  const current = filter?.[side] ?? [];
  const other = filter?.[exclude ? "include" : "exclude"] ?? [];
  const [values, setValues] = useState<string[]>(initial.id ? current : []);
  const available = field
    ? (facets?.[field] ?? [])
    : tools.formats.map((value) => ({ value, count: null }));
  // A checked value stays in the list, because it counts whatever is typed.
  const term = searchForm(lookup.trim());
  const matches = (value: string) =>
    [value, field ? valueLabel(field, value) : ""].some((text) =>
      searchForm(text).includes(term),
    );
  const candidates = available.filter(
    ({ value }) =>
      !other.includes(value) && (initial.id || !current.includes(value)),
  );
  const matching = new Set(candidates.filter(({ value }) => matches(value)));
  const options = candidates.filter(
    (option) => values.includes(option.value) || matching.has(option),
  );
  const retained =
    initial.id && field
      ? current.filter(
          (value) => !available.some((option) => value === option.value),
        )
      : [];
  const maximum = field ? (tools.max_catalog_values ?? 0) : tools.max_formats;
  const limit = maximum - (initial.id ? 0 : current.length);
  const overBudget =
    field !== undefined &&
    values.length > 0 &&
    catalogConditionBytes(
      state,
      field,
      side,
      initial.id ? values : [...current, ...values],
    ) > MAX_CATALOG_CONDITION_BYTES;

  useLayoutEffect(() => {
    onChange(
      values.length === 0 || overBudget
        ? null
        : field
          ? { group: `${field}_${side}`, values }
          : exclude
            ? { group: "formats_exclude", values }
            : { group: "formats_include", mode, values },
    );
  }, [exclude, field, mode, overBudget, side, values, onChange]);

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

  return (
    <>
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
        {limit <= 0 ? (
          <span>{m.selectionLimit}</span>
        ) : options.length === 0 ? (
          <span>{field ? m.noFacetOptions : m.allFormatsSelected}</span>
        ) : (
          options.map(({ value, count }) => checkbox(value, count))
        )}
      </fieldset>
      {field && (
        <p className="condition-budget-status" role="status" aria-atomic="true">
          {overBudget && m.filterBudget}
        </p>
      )}
    </>
  );
}

export function ConditionToolbar({
  tools,
  state,
  disabled,
  facets,
  chips,
  topic,
  appliedCount,
  removedBox,
  onEdit,
}: ToolProps & {
  removedBox?: string;
  chips: ConditionChip[];
  topic?: string | null;
  appliedCount: number;
  onEdit: SubmitEdit;
}) {
  const m = useMessages();
  const [editor, setEditor] = useState<Editor | null>(null);
  const [value, setValue] = useState<ConditionValue | "remove" | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  const filtersId = useId();
  const filtersTrigger = useRef<HTMLButtonElement>(null);
  const moreId = useId();
  const moreTrigger = useRef<HTMLButtonElement>(null);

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
    if (trigger.current === button && editor) {
      close();
      return;
    }
    trigger.current = button;
    setValue(null);
    setEditor(target);
  }

  function close() {
    setEditor(null);
    trigger.current?.focus();
  }

  async function apply(event: SubmitEvent) {
    event.preventDefault();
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
    const applied = await onEdit(edit, editorLabel(editor));
    if (applied !== false && form.current === submittedForm) close();
  }

  function editorLabel(target: Editor): LocalizedText {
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
          const box = group === "place" && state.place?.startsWith("bbox:");
          const editable =
            key &&
            (box ||
              group === "time" ||
              group.startsWith("formats_") ||
              catalogField(group));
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
                    aria-expanded={
                      !!editor && editor.id === key && editor.source === "chip"
                    }
                    aria-controls={
                      editor?.id === key && editor.source === "chip"
                        ? id
                        : undefined
                    }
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
                    onClick={() =>
                      void onEdit({ op: "remove", id: key }, (messages) =>
                        messages.removeCondition(label()),
                      )
                    }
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
          if (filtersOpen && trigger.current?.closest(".filter-actions"))
            setEditor(null);
          setFiltersOpen(!filtersOpen);
        }}
      >
        {m.moreFilters}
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
                  )
                    setEditor(null);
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
      {editor && (
        <form
          key={`${editor.source}:${editor.group}:${editor.id ?? ""}`}
          id={id}
          ref={form}
          className={
            editor.group === "place"
              ? "condition-editor area-editor"
              : "condition-editor"
          }
          tabIndex={editor.group === "place" ? -1 : undefined}
          noValidate={editor.group === "place"}
          aria-label={localize(editorLabel(editor), m)}
          onSubmit={apply}
        >
          {editor.group === "place" ? (
            <MapSearch
              current={state.place ?? undefined}
              removedBox={removedBox}
              disabled={disabled}
              onInvalidate={() => {
                setValue(null);
              }}
              onSelect={(area) =>
                setValue(
                  area ? { group: "place", area } : editor.id ? "remove" : null,
                )
              }
            />
          ) : editor.group === "time" ? (
            <YearEditor
              state={state}
              tools={tools}
              disabled={disabled}
              editing={!!editor.id}
              onChange={setValue}
            />
          ) : (
            <ValueEditor
              facets={facets}
              state={state}
              tools={tools}
              disabled={disabled}
              initial={editor}
              onChange={setValue}
            />
          )}
          <div className="condition-editor-actions">
            <button
              className="condition-action condition-apply"
              type="submit"
              disabled={disabled || !value}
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
        </form>
      )}
    </div>
  );
}

export function RelaxConditions({
  choices,
  topic,
  disabled,
  onEdit,
  onRelax,
}: {
  choices: (Pick<ConditionChip, "label" | "group"> & {
    id: string;
    count?: number;
  })[];
  topic: string | null;
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onRelax?: () => void;
}) {
  const m = useMessages();
  if (!choices.length && !onRelax) return null;
  const [name, hint] = choices.length
    ? [m.relaxFilters, m.relaxHint]
    : [m.editQuery, m.rephraseHint];
  return (
    <div className="relax-conditions" role="group" aria-label={name}>
      <p>{hint}</p>
      {choices.map(({ id, label, group, count }) => (
        <button
          className="condition-action"
          type="button"
          key={id}
          disabled={disabled}
          onClick={() =>
            onEdit?.({ op: "remove", id }, (messages) =>
              messages.removeCondition(label()),
            )
          }
        >
          {count && topic
            ? m.withoutFilter(label(), count, topic)
            : group === "time"
              ? m.anyYear
              : m.removeRelaxedCondition(label())}
        </button>
      ))}
      {!choices.length && onRelax && (
        <button
          className="condition-action"
          type="button"
          disabled={disabled}
          onClick={onRelax}
        >
          {m.editQuery}
        </button>
      )}
    </div>
  );
}
