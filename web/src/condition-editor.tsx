import type { ChangeEvent, ReactNode, RefObject } from "react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import type {
  CatalogField,
  ConditionEditor,
  SearchState,
  TurnResult,
} from "./api/endpoints";
import { catalogFields } from "./api/endpoints";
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
import { reasons } from "./search/sending";
import { SearchButton } from "./search-button";
import {
  RetryCountdown,
  SpokenWait,
  useRetryCountdown,
} from "./search-progress";

// A list shows this many values of one line without scrolling. Only a longer
// one needs a box to find a value.
const VALUES_IN_VIEW = 6;

// The API sums the compact JSON size of all catalog groups.
const MAX_CATALOG_CONDITION_BYTES = 3_500;

type Side = "include" | "exclude";

function catalogConditionBytes(
  state: SearchState,
  field: CatalogField,
  side: Side,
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

/** The name of the condition that a panel changes. */
export function nameOf(group: EditorGroup, m: Messages) {
  if (group === "time") return m.timeFilter;
  if (group === "place") return m.areaFilter;
  const field = catalogField(group);
  return field ? m.catalogNames[field] : m.formatFilter;
}

export type ConditionChip = {
  group: ConditionGroup;
  label: () => string;
  descriptions: string[];
  id?: string;
};

/** The panel of a filter, by the side that it opens with. */
export type EditorGroup = ConditionValue["group"];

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

export type ToolProps = {
  tools: ConditionEditor;
  state: SearchState;
  disabled: boolean;
  facets?: Partial<Record<CatalogField, Options>>;
};

export type Reject = (message: LocalizedText, until?: number | null) => boolean;

export type SubmitEdit = (
  edit: ConditionEdit,
  label: LocalizedText,
  onReject?: Reject,
) => Promise<boolean>;

/** What the form sends, once there is something to send. */
type Draft = ConditionEdit | null;

type FormProps = {
  id: string;
  form: RefObject<HTMLFormElement | null>;
  label: string;
  disabled: boolean;
  filterWait: number;
  apply: (edit: ConditionEdit, reject: Reject) => Promise<void>;
  close: () => void;
};

/** A refusal of one filter holds back every other change as well. */
export function FilterWait({ left }: { left: number }) {
  const m = useMessages();
  return (
    left > 0 && (
      <p id={reasons.filter} className="retry-countdown">
        {m.filterWait(left)}
      </p>
    )
  );
}

function EditorForm({
  id,
  form,
  label,
  disabled,
  filterWait,
  apply,
  close,
  draft,
  missing,
  refusal,
  area,
  children,
}: FormProps & {
  draft: Draft;
  /** What the visitor has to choose before there is a value. */
  missing?: string;
  /** The id of another text that says why there is no value. */
  refusal?: string;
  area?: boolean;
  children: ReactNode;
}) {
  const m = useMessages();
  const [error, setError] = useState<{
    message: LocalizedText;
    until?: number | null;
    edit: ConditionEdit;
  }>();
  const left = useRetryCountdown(error?.until);
  const [sending, setSending] = useState(false);
  const [changed, setChanged] = useState(false);
  const [held, setHeld] = useState(false);
  const alert = useRef<HTMLParagraphElement>(null);
  const prompt = useId();

  useLayoutEffect(() => {
    if (error && form.current?.contains(document.activeElement))
      alert.current?.focus();
  }, [error, form]);

  const blocked = disabled || left > 0 || filterWait > 0;
  const canSubmit = !blocked && !sending && !!draft;
  function change(event: ChangeEvent) {
    if (
      event.target instanceof HTMLInputElement &&
      event.target.type === "search"
    )
      return;
    setChanged(true);
    setError(undefined);
  }

  async function send(edit: ConditionEdit) {
    const submitted = form.current;
    setSending(true);
    setError(undefined);
    try {
      await apply(edit, (message, deadline) => {
        if (form.current !== submitted) return false;
        setError({ message, until: deadline, edit });
        return true;
      });
    } finally {
      setSending(false);
    }
  }

  function retryButton() {
    if (!error?.until) return <FilterWait left={filterWait} />;
    return (
      <>
        <RetryCountdown left={left} id={reasons.filter} />
        <SearchButton
          className="pill"
          disabled={blocked || sending}
          onClick={() => void send(error.edit)}
        >
          {m.retrySearch}
        </SearchButton>
      </>
    );
  }

  function nextStep() {
    const pending = changed || (area && !!draft);
    const text = draft ? pending && m.finishFilter : missing;
    // The first text only shows for somebody who tries something else before.
    const quiet = draft && !held;
    return (
      text && (
        <p
          id={prompt}
          className={[pending && "condition-pending", quiet && "sr-only"]
            .filter(Boolean)
            .join(" ")}
          tabIndex={-1}
          onFocus={() => {
            setHeld(true);
          }}
        >
          {text}
        </p>
      )
    );
  }

  function actions() {
    return (
      <div className="condition-editor-actions">
        {nextStep()}
        <SearchButton
          className="primary-action"
          type="submit"
          disabled={!sending && !canSubmit}
          aria-disabled={sending || undefined}
          {...(!blocked &&
            !draft && { "aria-describedby": missing ? prompt : refusal })}
        >
          {m.applyFilters}
        </SearchButton>
        <button className="pill" type="button" onClick={close}>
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
        if (canSubmit) void send(draft);
      }}
    >
      {children}
      {error && (
        <p className="condition-error" role="alert" ref={alert} tabIndex={-1}>
          {localize(error.message, m)}
          {error.until != null && (
            <SpokenWait
              said={localize(error.message, m)}
              until={error.until}
              key={error.until}
            />
          )}
        </p>
      )}

      {retryButton()}
      {actions()}
    </form>
  );
}

type PickerProps = Omit<ToolProps, "disabled"> & {
  removedBox?: string;
  group: EditorGroup;
  props: FormProps;
};

/** Without a choice, a filter in force goes, and a new one isn't ready. */
const emptied = (id?: string): Draft => (id ? { op: "remove", id } : null);

const editFor = (value: ConditionValue, id?: string): ConditionEdit =>
  id ? { op: "update", id, value } : { op: "add", value };

function AreaEditor({ state, tools, removedBox, props }: PickerProps) {
  const m = useMessages();
  const id = tools.ids.place;
  const [draft, setDraft] = useState<Draft>(null);
  return (
    <EditorForm
      {...props}
      draft={draft}
      missing={id ? m.chooseOtherArea : m.chooseArea}
      area
    >
      <MapSearch
        current={state.place ?? undefined}
        pending={draft !== null}
        removedBox={removedBox}
        disabled={props.disabled}
        onInvalidate={() => {
          setDraft(null);
        }}
        onSelect={(area) => {
          setDraft(area ? editFor({ group: "place", area }, id) : emptied(id));
        }}
      />
    </EditorForm>
  );
}

function YearEditor({ state, tools, props }: PickerProps) {
  const { disabled } = props;
  const id = tools.ids.time;
  const m = useMessages();
  const years = Array.from(
    { length: tools.max_year - tools.min_year + 1 },
    (_, index) => String(tools.max_year - index),
  );
  const [first, last] = wholeUnits(
    state.time?.start ?? null,
    state.time?.end ?? null,
  ).map((bound) =>
    id && bound && years.includes(bound.slice(0, 4)) ? bound : "",
  );
  const [start, setStart] = useState(first);
  const [end, setEnd] = useState(last);

  const ordered = (from: string, to: string) =>
    !from || !to || boundaryDay(from, false) <= boundaryDay(to, true);
  const period = ordered(start, end) ? timeEdit(start, end) : null;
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
    <EditorForm
      {...props}
      draft={start || end ? period && editFor(period, id) : emptied(id)}
      missing={m.chooseYear}
    >
      <div className="condition-fields">
        <label>
          {m.startYear}
          <select
            value={start}
            disabled={disabled}
            onChange={(event) => setStart(event.target.value)}
          >
            <option value="">{m.anyYear}</option>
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
            <option value="">{m.anyYear}</option>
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
) {
  // A checked value stays in the list, because it counts whatever is typed.
  const term = literalText(lookup.trim());
  const matches = (value: string) =>
    [value, field ? valueLabel(field, value) : ""].some((text) =>
      literalText(text).includes(term),
    );
  const candidates = available.filter(({ value }) => !other.includes(value));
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
  tools,
  facets,
  field,
  side,
  values,
  lookup,
}: Omit<PickerProps, "props" | "group"> & {
  field?: CatalogField;
  side: Side;
  values: string[];
  lookup: string;
}) {
  const filter = state[field ?? "formats"];
  const other = filter?.[side === "include" ? "exclude" : "include"] ?? [];
  const { available, maximum } = choicesFor(tools, facets, field);
  // The list of the catalog can lack a value that was chosen before.
  const retained = (field ? (filter?.[side] ?? []) : []).filter(
    (value) => !available.some((option) => value === option.value),
  );
  const overBudget =
    field !== undefined &&
    values.length > 0 &&
    catalogConditionBytes(state, field, side, values) >
      MAX_CATALOG_CONDITION_BYTES;

  return {
    ...visibleOptions(available, field, lookup, values, other),
    retained,
    maximum,
    overBudget,
    available,
  };
}

const chosenBySide = (
  filter?: Partial<Record<Side, string[]>> | null,
): Record<Side, string[]> => ({
  include: filter?.include ?? [],
  exclude: filter?.exclude ?? [],
});

/** The values to include or to exclude. One panel changes both. */
function ValueEditor({ state, tools, group, facets, props }: PickerProps) {
  const { disabled } = props;
  const m = useMessages();
  const field = catalogField(group);
  const name = nameOf(group, m);
  const filter = state[field ?? "formats"];
  const [side, setSide] = useState<Side>(
    group.endsWith("_exclude") ? "exclude" : "include",
  );
  const exclude = side === "exclude";
  const [mode, setMode] = useState(filter?.mode ?? "any");
  const [lookup, setLookup] = useState("");
  // What is chosen on one side stays while the panel shows the other one.
  const [drafts, setDrafts] = useState(() => chosenBySide(filter));
  const values = drafts[side];
  const { term, matching, options, retained, maximum, overBudget, available } =
    valueOptions({ state, tools, facets, field, side, values, lookup });
  function condition(): ConditionValue {
    if (field) return { group: `${field}_${side}`, values };
    if (exclude) return { group: "formats_exclude", values };
    return { group: "formats_include", mode, values };
  }
  const id = tools.ids[`${field ?? "formats"}_${side}`];
  const edit = values.length ? editFor(condition(), id) : emptied(id);

  // Without anything to choose, or with too much, the list says so itself.
  const refusal = useId();
  const missing = () =>
    !values.length && options.length > 0 ? m.chooseValue : undefined;

  const limitStatus = () => (
    <p
      id={overBudget ? refusal : undefined}
      className={
        overBudget ? "condition-limit condition-pending" : "condition-limit"
      }
      role="status"
      aria-atomic="true"
      tabIndex={-1}
    >
      {overBudget
        ? m.filterBudget
        : values.length >= maximum && m.selectionLimit}
    </p>
  );

  const checkbox = (value: string, count: number | null) => {
    const label = field ? valueLabel(field, value) : value;
    return (
      <label key={value} title={label}>
        <input
          type="checkbox"
          checked={values.includes(value)}
          disabled={!values.includes(value) && values.length >= maximum}
          onChange={(event) =>
            setDrafts({
              ...drafts,
              [side]: event.target.checked
                ? [...values, value]
                : values.filter((item) => item !== value),
            })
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
        <label>
          {m.filterMode(name)}
          <select
            value={side}
            disabled={disabled}
            onChange={({ target }) => {
              setSide(target.value === "exclude" ? "exclude" : "include");
            }}
          >
            <option value="include">{m.includeFilter}</option>
            <option value="exclude">{m.excludeFilter}</option>
          </select>
        </label>
        {!field && !exclude && (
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
            <legend className="sr-only">{m.selectedOptions(name)}</legend>
            {retained.map((value) => checkbox(value, null))}
          </fieldset>
        )}
        <fieldset
          className={
            field ? "condition-formats facet-options" : "condition-formats"
          }
          disabled={disabled}
        >
          <legend className="sr-only">
            {m.conditionOptions(name, exclude)}
          </legend>
          {options.length === 0 ? (
            <span id={overBudget ? undefined : refusal}>
              {m.noFacetOptions}
            </span>
          ) : (
            options.map(({ value, count }) => checkbox(value, count))
          )}
        </fieldset>
        {limitStatus()}
      </>
    );
  }

  return (
    <EditorForm
      {...props}
      draft={overBudget ? null : edit}
      missing={missing()}
      refusal={refusal}
    >
      {fields()}
      {choices()}
    </EditorForm>
  );
}

export function Picker(props: PickerProps) {
  if (props.group === "place") return <AreaEditor {...props} />;
  if (props.group === "time") return <YearEditor {...props} />;
  return <ValueEditor {...props} />;
}

/** Focus the pending choice before a different action can discard it. */
export function focusPendingFilter(root: HTMLElement | null) {
  const prompt = root?.querySelector<HTMLElement>(".condition-pending");
  prompt?.focus();
  return !!prompt;
}
