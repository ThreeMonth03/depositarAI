import {
  Fragment,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { FormEvent } from "react";
import type {
  ConditionEdit,
  ConditionGroup,
  ConditionTools,
  ConditionValue,
  SearchState,
} from "./api";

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

function FormatEditor({
  state,
  tools,
  disabled,
  initial,
  onChange,
}: ToolProps & {
  initial: Editor;
  onChange: (value: ConditionValue | null) => void;
}) {
  const [exclude, setExclude] = useState(initial.group === "formats_exclude");
  const [mode, setMode] = useState(state.formats?.mode ?? "any");
  const [values, setValues] = useState<string[]>(
    initial.id ? (state.formats?.[exclude ? "exclude" : "include"] ?? []) : [],
  );
  const current = state.formats?.[exclude ? "exclude" : "include"] ?? [];
  const other = state.formats?.[exclude ? "include" : "exclude"] ?? [];
  const options = tools.formats.filter(
    (format) =>
      !other.includes(format) && (initial.id || !current.includes(format)),
  );
  const limit = tools.max_formats - (initial.id ? 0 : current.length);

  useLayoutEffect(() => {
    onChange(
      values.length === 0
        ? null
        : exclude
          ? { group: "formats_exclude", values }
          : { group: "formats_include", mode, values },
    );
  }, [exclude, mode, values, onChange]);

  return (
    <>
      <div className="condition-fields">
        {!initial.id && (
          <label>
            格式條件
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
        {!exclude && (initial.id || current.length === 0) && (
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
      <fieldset className="condition-formats" disabled={disabled}>
        <legend>{exclude ? "要排除的格式" : "要包含的格式"}</legend>
        {limit <= 0 || options.length === 0 ? (
          <span>可用格式已選完。</span>
        ) : (
          options.map((format) => (
            <label key={format}>
              <input
                type="checkbox"
                checked={values.includes(format)}
                disabled={!values.includes(format) && values.length >= limit}
                onChange={(event) =>
                  setValues(
                    event.target.checked
                      ? [...values, format]
                      : values.filter((value) => value !== format),
                  )
                }
              />
              {format}
            </label>
          ))
        )}
      </fieldset>
    </>
  );
}

export function ConditionToolbar({
  tools,
  state,
  disabled,
  chips,
  topic,
  suggest,
  applied,
  onEdit,
}: ToolProps & {
  chips: ConditionChip[];
  topic?: string | null;
  suggest: boolean;
  applied: boolean;
  onEdit: SubmitEdit;
}) {
  const [editor, setEditor] = useState<Editor | null>(null);
  const [value, setValue] = useState<ConditionValue | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    form.current?.querySelector<HTMLElement>("select, input")?.focus();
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
            key && (group === "time" || group.startsWith("formats_"));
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
                    aria-controls={editor ? id : undefined}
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
        <button
          type="button"
          className="condition-action"
          aria-expanded={editor?.label === timeEditor.label}
          aria-controls={editor ? id : undefined}
          disabled={disabled}
          onClick={(event) => open(event.currentTarget, timeEditor)}
        >
          時間 <span aria-hidden="true">▾</span>
        </button>
        <button
          type="button"
          className="condition-action"
          aria-expanded={editor?.label === "新增格式條件"}
          aria-controls={editor ? id : undefined}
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
      </div>
      {editor && (
        <form
          key={editor.label}
          id={id}
          ref={form}
          className="condition-editor"
          aria-label={editor.label}
          onSubmit={apply}
          onKeyDown={(event) => {
            if (event.key === "Escape") close();
          }}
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
            <FormatEditor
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
      {suggest && chips.some(({ group }) => tools.ids[group]) && (
        <div className="relax-conditions" role="group" aria-label="放寬條件">
          <p>沒有找到符合的資料，可以試試：</p>
          {chips.map(({ group, label }) =>
            tools.ids[group] ? (
              <button
                className="condition-action"
                type="button"
                key={group}
                disabled={disabled}
                onClick={() => remove(group, label)}
              >
                {group === "time" ? "不限年份" : `移除 ${label} 條件`}
              </button>
            ) : null,
          )}
        </div>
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
