import {
  Fragment,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { FormEvent } from "react";
import { catalogFields } from "./api";
import type {
  CatalogFacets,
  CatalogField,
  ConditionEdit,
  ConditionGroup,
  ConditionTools,
  ConditionValue,
  SearchState,
} from "./api";

export const catalogNames: Record<CatalogField, string> = {
  publisher: "發布者",
  data_type: "資料類型",
  language: "語言",
};

const languageLabels = new Map([
  ["zho", "中文"],
  ["eng", "英文"],
  // Chromium aliases these codes to broader language names.
  ["tgl", "他加祿語"],
  ["cmn", "華語"],
  // Chromium does not supply localized names for these codes.
  ["nan", "閩南語"],
  ["nut", "儂語"],
  ["lha", "拉哈語"],
]);
let languageNames: Intl.DisplayNames | undefined;

export function languageLabel(value: string): string {
  const label = languageLabels.get(value);
  if (label !== undefined) return label;
  try {
    languageNames ??= new Intl.DisplayNames("zh-Hant-TW", {
      type: "language",
      fallback: "none",
    });
    return languageNames.of(value) ?? value;
  } catch {
    return value;
  }
}

// The API sums the compact JSON size of the three catalog groups.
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
    const group =
      name === field
        ? {
            mode: "any",
            include: current?.include ?? [],
            exclude: current?.exclude ?? [],
            [side]: values,
          }
        : current;
    return group ? total + encoder.encode(JSON.stringify(group)).length : total;
  }, 0);
}

function catalogField(group: ConditionGroup) {
  return catalogFields.find((field) => group.startsWith(field + "_"));
}

export type ConditionChip = {
  group: ConditionGroup;
  label: string;
  descriptions: string[];
};

type Editor = {
  group: ConditionValue["group"];
  id?: string;
  label: string;
};

type ToolProps = {
  tools: ConditionTools;
  state: SearchState;
  disabled: boolean;
  facets?: CatalogFacets;
};

type SubmitEdit = (edit: ConditionEdit, label: string) => Promise<false | void>;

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
        起始年份
        <select
          value={start}
          disabled={disabled}
          onChange={(event) => setStart(event.target.value)}
        >
          <option value="">不限起年</option>
          {years.map((year) => (
            <option key={year} disabled={!!end && year > end}>
              {year}
            </option>
          ))}
        </select>
      </label>
      <label>
        結束年份
        <select
          value={end}
          disabled={disabled}
          onChange={(event) => setEnd(event.target.value)}
        >
          <option value="">不限迄年</option>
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
  const field = catalogField(initial.group);
  const name = field ? catalogNames[field] : "格式";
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
  const options = available.filter(
    ({ value }) =>
      !other.includes(value) &&
      (initial.id || !current.includes(value)) &&
      value
        .normalize("NFKC")
        .toLowerCase()
        .includes(lookup.trim().normalize("NFKC").toLowerCase()),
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
    const label = field === "language" ? languageLabel(value) : value;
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
        {count !== null && <span className="facet-count">{count} 筆</span>}
      </label>
    );
  };

  return (
    <>
      <div className="condition-fields">
        {!initial.id && (
          <label>
            {name}條件
            <select
              value={exclude ? "exclude" : "include"}
              disabled={disabled}
              onChange={(event) => {
                setExclude(event.target.value === "exclude");
                setValues([]);
              }}
            >
              <option value="include">包含</option>
              <option value="exclude">排除</option>
            </select>
          </label>
        )}
        {!field && !exclude && (initial.id || current.length === 0) && (
          <label>
            符合方式
            <select
              value={mode}
              disabled={disabled}
              onChange={(event) =>
                setMode(event.target.value === "all" ? "all" : "any")
              }
            >
              <option value="any">任一格式</option>
              <option value="all">所有格式</option>
            </select>
          </label>
        )}
      </div>
      {field === "publisher" && (
        <label className="facet-search">
          搜尋發布者
          <input
            type="search"
            value={lookup}
            disabled={disabled}
            onChange={(event) => setLookup(event.target.value)}
          />
        </label>
      )}
      {retained.length > 0 && (
        <fieldset
          className="condition-formats facet-options"
          disabled={disabled}
        >
          <legend>已選取的{name}</legend>
          {retained.map((value) => checkbox(value, null))}
        </fieldset>
      )}
      <fieldset
        className={
          field ? "condition-formats facet-options" : "condition-formats"
        }
        disabled={disabled}
      >
        <legend>
          {exclude ? "要排除的" : "要包含的"}
          {name}
        </legend>
        {limit <= 0 ? (
          <span>已達選取上限。</span>
        ) : options.length === 0 ? (
          <span>{field ? "目前沒有符合的選項。" : "可用格式已選完。"}</span>
        ) : (
          options.map(({ value, count }) => checkbox(value, count))
        )}
      </fieldset>
      {field && (
        <p className="condition-budget-status" role="status" aria-atomic="true">
          {overBudget && "目錄條件合計超過 3,500 位元組，請減少選取的標籤。"}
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
  applied,
  appliedCount,
  onEdit,
}: ToolProps & {
  chips: ConditionChip[];
  topic?: string | null;
  applied: boolean;
  appliedCount: number;
  onEdit: SubmitEdit;
}) {
  const [editor, setEditor] = useState<Editor | null>(null);
  const [value, setValue] = useState<ConditionValue | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  const filtersId = useId();
  const filtersTrigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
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

  async function apply(event: FormEvent) {
    event.preventDefault();
    if (!editor || !value || disabled) return;
    const submittedForm = form.current;
    const applied = await onEdit(
      editor.id ? { op: "update", id: editor.id, value } : { op: "add", value },
      editor.label,
    );
    if (applied !== false && form.current === submittedForm) close();
  }

  function remove(group: ConditionGroup, label: string) {
    const id = tools.ids[group];
    if (id) onEdit({ op: "remove", id }, `移除條件：${label}`);
  }

  const timeEditor: Editor = {
    group: "time",
    id: tools.ids.time,
    label: tools.ids.time ? "修改時間條件" : "新增時間條件",
  };

  return (
    <div
      className="condition-tools"
      role="group"
      aria-label="調整搜尋條件"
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
        }
      }}
    >
      <div
        className="conditions"
        role={applied ? "group" : undefined}
        aria-label={applied ? "本輪搜尋條件" : undefined}
      >
        {topic && (
          <span className="condition-chip search-topic">
            <span className="sr-only">主題：</span>
            {topic}
          </span>
        )}
        {chips.map(({ group, label, descriptions }) => {
          const key = tools.ids[group];
          const editable =
            key &&
            (group === "time" ||
              group.startsWith("formats_") ||
              catalogField(group));
          return (
            <Fragment key={group}>
              {chips[0]?.group !== group && (
                <span className="condition-join">且</span>
              )}
              <span
                className="condition-chip condition-control"
                title={descriptions.join("；")}
              >
                {editable ? (
                  <button
                    type="button"
                    aria-label={`修改條件：${label}`}
                    aria-expanded={
                      !!editor &&
                      editor.id === key &&
                      editor.label === `修改條件：${label}`
                    }
                    aria-controls={
                      editor?.id === key &&
                      editor.label === `修改條件：${label}`
                        ? id
                        : undefined
                    }
                    disabled={disabled}
                    onClick={(event) =>
                      open(event.currentTarget, {
                        group: group as Editor["group"],
                        id: key,
                        label: `修改條件：${label}`,
                      })
                    }
                  >
                    {label}
                  </button>
                ) : (
                  <span aria-hidden="true">{label}</span>
                )}
                {descriptions.map((description) => (
                  <span className="applied-item sr-only" key={description}>
                    {description}
                  </span>
                ))}
                {key && (
                  <button
                    className="condition-remove"
                    type="button"
                    aria-label={`移除條件：${label}`}
                    disabled={disabled}
                    onClick={() => remove(group, label)}
                  >
                    ×
                  </button>
                )}
              </span>
            </Fragment>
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
        更多篩選
        {appliedCount > 0 && <span>已套用 {appliedCount} 項</span>}
      </button>
      <div className="filter-actions" id={filtersId}>
        <button
          type="button"
          className="condition-action"
          aria-expanded={editor?.label === timeEditor.label}
          aria-controls={editor?.label === timeEditor.label ? id : undefined}
          disabled={disabled}
          onClick={(event) => open(event.currentTarget, timeEditor)}
        >
          時間 <span aria-hidden="true">▾</span>
        </button>
        <button
          type="button"
          className="condition-action"
          aria-expanded={editor?.label === "新增格式條件"}
          aria-controls={editor?.label === "新增格式條件" ? id : undefined}
          disabled={disabled}
          onClick={(event) =>
            open(event.currentTarget, {
              group: "formats_include",
              label: "新增格式條件",
            })
          }
        >
          格式 <span aria-hidden="true">▾</span>
        </button>
        {tools.max_catalog_values &&
          catalogFields.map((field) => {
            const name = catalogNames[field];
            const label = `新增${name}條件`;
            return (
              <button
                key={field}
                type="button"
                className="condition-action"
                aria-expanded={editor?.label === label}
                aria-controls={editor?.label === label ? id : undefined}
                disabled={disabled}
                onClick={(event) =>
                  open(event.currentTarget, {
                    group: `${field}_include`,
                    label,
                  })
                }
              >
                {name} <span aria-hidden="true">▾</span>
              </button>
            );
          })}
      </div>
      {editor && (
        <form
          key={editor.label}
          id={id}
          ref={form}
          className="condition-editor"
          aria-label={editor.label}
          onSubmit={apply}
        >
          {editor.group === "time" ? (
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
              套用
            </button>
            <button
              className="condition-action condition-cancel"
              type="button"
              onClick={close}
            >
              取消
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

export function RelaxConditions({
  choices,
  disabled,
  onEdit,
  onRelax,
}: {
  choices: { id: string; label: string; group: ConditionGroup }[];
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onRelax?: () => void;
}) {
  if (!choices.length && !onRelax) return null;
  return (
    <div className="relax-conditions" role="group" aria-label="放寬條件">
      <p>放寬條件再試：</p>
      {choices.map(({ id, label, group }) => (
        <button
          className="condition-action"
          type="button"
          key={id}
          disabled={disabled}
          onClick={() => onEdit?.({ op: "remove", id }, `移除條件：${label}`)}
        >
          {group === "time" ? "不限年份" : `移除 ${label} 條件`}
        </button>
      ))}
      {!choices.length && onRelax && (
        <button
          className="condition-action"
          type="button"
          disabled={disabled}
          onClick={onRelax}
        >
          調整搜尋文字
        </button>
      )}
    </div>
  );
}

export function ConditionGuidance({
  warning,
  editor,
}: {
  warning: string;
  editor?: { tools: ConditionTools; disabled: boolean; onEdit: SubmitEdit };
}) {
  return (
    <div className="relax-conditions condition-guidance">
      <p>{warning}</p>
      {editor?.tools.choices?.map(({ id, label }) => (
        <button
          className="condition-action"
          type="button"
          key={id}
          disabled={editor.disabled}
          onClick={() => editor.onEdit({ op: "choose", id }, label)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
