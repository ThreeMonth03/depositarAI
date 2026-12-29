import type { RefObject } from "react";
import {
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import TextareaAutosize from "react-textarea-autosize";

import { AgentChoice, useAgentTitle } from "./agents";
import type { Access } from "./api/endpoints";
import { followVisualViewport } from "./composer-viewport";
import { isEnter } from "./enter-key";
import { examplesFor, useMessages } from "./locale";
import { MAX_QUERY_LENGTH, questionStatus } from "./search/question-texts";
import type { SearchSession } from "./search/session";
import { followUpPlaceholder, type selectTurns } from "./search/turn-views";
import { siteFeaturesOf } from "./site-features";

export type Composer = {
  focus: () => void;
  setText: (text: string) => void;
  getText: () => string | undefined;
};

export type Control = RefObject<Composer | null>;

type Queue = {
  sendWhenReady: string | undefined;
  setSendWhenReady: (pending: string | undefined) => void;
};

function SearchComposer({
  control,
  queue,
  label,
  disabled,
  drafting,
  placeholder,
  setFilled,
  onSubmit,
}: {
  control: Control;
  queue: Queue;
  label?: string;
  disabled: boolean;
  drafting: SearchSession["drafting"];
  placeholder: string;
  setFilled: SearchSession["setFilled"];
  onSubmit: (text: string) => void;
}) {
  const m = useMessages();
  const input = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  const [text, showText] = useState<string>();
  const { sendWhenReady, setSendWhenReady } = queue;
  function setText(value: string) {
    showText(value);
    setFilled(!!value);
  }
  function endComposition() {
    composing.current = false;
  }
  useImperativeHandle(control, () => ({
    focus: () => input.current?.focus(),
    setText(value) {
      setSendWhenReady(undefined);
      setText(value);
    },
    getText: () => (text === undefined ? undefined : input.current?.value),
  }));
  const value = text ?? "";
  const status = questionStatus(value);
  const tooLong = status === "tooLong";
  const canSubmit = !disabled && status === "ready";
  // Enter during the access check sends the question once the check is over.
  function sendOrQueue(field: HTMLTextAreaElement) {
    if (drafting !== "access") field.form?.requestSubmit();
    else if (questionStatus(field.value) === "ready") {
      // An input method can change the box without telling React.
      setText(field.value);
      setSendWhenReady(field.value);
    }
  }
  useEffect(() => {
    if (sendWhenReady && !disabled) input.current?.form?.requestSubmit();
  }, [sendWhenReady, disabled]);
  return (
    <>
      {tooLong && (
        <div
          id="query-length-error"
          className="state-notice error"
          role="alert"
        >
          <p>{m.queryLength(MAX_QUERY_LENGTH)}</p>
        </div>
      )}
      <form
        className="composer"
        role="search"
        aria-label={m.composerRegion}
        onMouseDown={(event) => {
          if (event.button === 0 && event.target === event.currentTarget) {
            event.preventDefault();
            input.current?.focus();
          }
        }}
        onSubmit={(event) => {
          event.preventDefault();
          const field = input.current;
          if (disabled || !field) return;
          // Let the answer take focus unless the visitor returns to type.
          field.blur();
          const visible = field.value;
          if (
            questionStatus(visible) !== "ready" ||
            (sendWhenReady && visible !== sendWhenReady)
          ) {
            setSendWhenReady(undefined);
            setText(visible);
            field.focus();
            return;
          }
          setText("");
          setSendWhenReady(undefined);
          onSubmit(visible);
        }}
      >
        <TextareaAutosize
          ref={input}
          id="search-input"
          name="input"
          autoComplete="off"
          enterKeyHint="search"
          value={value}
          onCompositionStart={() => {
            composing.current = true;
            setSendWhenReady(undefined);
          }}
          onCompositionEnd={endComposition}
          onBlur={endComposition}
          onChange={(event) => {
            setText(event.currentTarget.value);
            setSendWhenReady(undefined);
          }}
          onKeyDown={(event) => {
            // Safari can omit compositionend after a dead key. The first
            // plain key clears the flag but could still finish a candidate.
            const wasComposing = composing.current;
            if (!event.nativeEvent.isComposing) endComposition();
            if (!isEnter(event) || event.shiftKey) return;
            if (event.ctrlKey || event.altKey || event.metaKey) return;
            event.preventDefault();
            if (event.repeat || wasComposing) return;
            sendOrQueue(event.currentTarget);
          }}
          aria-label={label ?? m.composerInput}
          aria-invalid={tooLong || undefined}
          aria-describedby={tooLong ? "query-length-error" : undefined}
          placeholder={placeholder}
          disabled={disabled && !drafting}
        />
        <button
          type="submit"
          className="primary-action"
          disabled={!canSubmit}
          aria-label={m.composerSubmit}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M12 19V5m-6 6 6-6 6 6" />
          </svg>
        </button>
      </form>
    </>
  );
}

export function searchWords(
  m: ReturnType<typeof useMessages>,
  access: Access | null,
  turns: ReturnType<typeof selectTurns>,
) {
  const literal = siteFeaturesOf(access?.trace_policy).literal_search;
  return {
    literal,
    placeholder: turns.latest
      ? followUpPlaceholder(turns, m)
      : m.searchPlaceholder,
    subtitle: literal ? m.literal.label : m.homeSubtitle,
    label: literal ? m.literal.label : undefined,
    examples: examplesFor(m, literal),
  };
}

export function SearchBox({
  composer,
  queue,
  words,
  drafting,
  alternate,
  switchText,
  agents,
  agent,
  setAgent,
  setFilled,
  disabled,
  submit,
  hasConversation,
  fillQuery,
}: {
  composer: Control;
  queue: Queue;
  words: ReturnType<typeof searchWords>;
  drafting: SearchSession["drafting"];
  alternate: SearchSession["alternate"];
  switchText: () => void;
  agents: Access["agents"];
  agent?: string;
  setAgent: SearchSession["setAgent"];
  setFilled: SearchSession["setFilled"];
  disabled: boolean;
  submit: SearchSession["submit"];
  hasConversation: boolean;
  fillQuery: (query: string) => void;
}) {
  const m = useMessages();
  const titleOf = useAgentTitle();
  const asked = agents?.find(({ name }) => name === agent);
  const { examples, label } = words;
  function prompt() {
    if (drafting === "turn") return "";
    if (label) return label;
    if (asked) return m.agentPlaceholder(titleOf(asked.title));
    return words.placeholder;
  }
  const area = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (hasConversation && area.current)
      return followVisualViewport(area.current);
    return undefined;
  }, [hasConversation]);
  return (
    <>
      <div ref={area} className="composer-area">
        {alternate && !drafting && (
          <button
            type="button"
            className="pill switch-question"
            disabled={disabled}
            onClick={switchText}
          >
            {alternate.isDraft ? m.editDraft : m.editPreviousQuestion}
            <span>{alternate.text}</span>
          </button>
        )}
        <SearchComposer
          control={composer}
          queue={queue}
          label={label}
          disabled={disabled}
          drafting={drafting}
          placeholder={prompt()}
          setFilled={setFilled}
          onSubmit={(text) => void submit(text)}
        />
        {agents && (
          <AgentChoice
            agents={agents}
            chosen={agent}
            disabled={disabled}
            onChoose={(name) => {
              setAgent(name);
              composer.current?.focus();
            }}
          />
        )}
      </div>
      {!hasConversation && examples.length > 0 && (
        <section className="examples" aria-label={m.searchExamplesRegion}>
          {examples.map((example) => (
            <button
              key={example}
              type="button"
              className="pill"
              disabled={disabled && drafting !== "access"}
              aria-label={m.fillExample(example)}
              onClick={() => {
                setAgent(undefined);
                fillQuery(example);
              }}
            >
              {example}
            </button>
          ))}
        </section>
      )}
    </>
  );
}
