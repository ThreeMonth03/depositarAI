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
import type { Sending } from "./search/sending";
import { canPress } from "./search/sending";
import type { SearchSession } from "./search/session";
import { followUpPlaceholder, type selectTurns } from "./search/turn-views";
import { siteFeaturesOf } from "./site-features";

export type Composer = {
  focus: () => void;
  setText: (text: string) => void;
  getText: () => string | undefined;
};

export type Control = RefObject<Composer | null>;

function SendButton({
  isReady,
  sending,
  reason,
}: {
  isReady: boolean;
  sending: Sending;
  /** The id of the text that says why the question can't go out. */
  reason?: string;
}) {
  const m = useMessages();
  // A disabled button would lose the focus, so this one only does nothing.
  const isWaiting = isReady && ["busy", "queued"].includes(sending);
  return (
    <button
      type="submit"
      className="primary-action"
      disabled={!isWaiting && !(isReady && canPress(sending))}
      aria-disabled={isWaiting || undefined}
      aria-describedby={reason}
      onClick={(event) => {
        if (isWaiting) event.preventDefault();
      }}
      aria-label={m.composerSubmit}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M12 19V5m-6 6 6-6 6 6" />
      </svg>
    </button>
  );
}

function SearchComposer({
  search,
  control,
  label,
  placeholder,
}: {
  search: SearchSession;
  control: Control;
  label?: string;
  placeholder: string;
}) {
  const m = useMessages();
  const input = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  const [text, showText] = useState<string>();
  const { sending, pressed, setPressed } = search;
  function setText(value: string) {
    showText(value);
    search.setFilled(!!value);
  }
  function endComposition() {
    composing.current = false;
  }
  useImperativeHandle(control, () => ({
    focus: () => input.current?.focus(),
    setText(value) {
      // A new search gets the question that starts it.
      if (value !== pressed?.question) setPressed(undefined);
      setText(value);
    },
    getText: () => (text === undefined ? undefined : input.current?.value),
  }));
  const value = text ?? "";
  const status = questionStatus(value);
  const tooLong = status === "tooLong";
  const isDue =
    pressed?.goesOut && sending === "now" && value === pressed.question;
  useEffect(() => {
    if (isDue) input.current?.form?.requestSubmit();
  }, [isDue]);

  function submit(field: HTMLTextAreaElement) {
    // Let the answer take focus unless the visitor returns to type.
    field.blur();
    const visible = field.value;
    const isOther = pressed?.goesOut && visible !== pressed.question;
    setPressed(undefined);
    if (questionStatus(visible) !== "ready" || isOther) {
      setText(visible);
      field.focus();
      return;
    }
    setText("");
    void search.submit(visible);
  }

  function press(field: HTMLTextAreaElement) {
    if (sending === "running" || questionStatus(field.value) !== "ready")
      return;
    // An input method can change the box without telling React.
    setText(field.value);
    search.press(field.value);
  }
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
      <form // eslint-disable-line jsx-a11y-x/no-noninteractive-element-interactions -- Only a mouse can press beside the text.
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
          if (!field) return;
          if (sending !== "now") press(field);
          else if (search.canSubmit()) submit(field);
        }}
      >
        <label className="sr-only" htmlFor="search-input">
          {label ?? m.composerInput}
        </label>
        <TextareaAutosize
          ref={input}
          id="search-input"
          name="input"
          autoComplete="off"
          enterKeyHint="search"
          value={value}
          onCompositionStart={() => {
            composing.current = true;
            setPressed(undefined);
          }}
          onCompositionEnd={endComposition}
          onBlur={endComposition}
          onChange={(event) => {
            setText(event.currentTarget.value);
            setPressed(undefined);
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
            event.currentTarget.form?.requestSubmit();
          }}
          aria-invalid={tooLong || undefined}
          aria-describedby={tooLong ? "query-length-error" : undefined}
          placeholder={placeholder}
        />
        <SendButton
          isReady={status === "ready"}
          sending={sending}
          reason={tooLong ? "query-length-error" : search.reason}
        />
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

/** The text behind the switch, unless "Edit" on the page brings it back. */
function textBehind({ alternate, sending }: SearchSession, editable = "") {
  if (!alternate || sending === "running") return undefined;
  const isOnPage =
    !alternate.isDraft && alternate.text.trim() === editable.trim();
  return isOnPage ? undefined : alternate;
}

export function SearchBox({
  search,
  composer,
  words,
  editable,
  hasConversation,
  fillQuery,
}: {
  search: SearchSession;
  composer: Control;
  words: ReturnType<typeof searchWords>;
  /** The question that has its own button to edit it. */
  editable?: string;
  hasConversation: boolean;
  fillQuery: (query: string) => void;
}) {
  const m = useMessages();
  const titleOf = useAgentTitle();
  const { access, agent, setAgent } = search;
  const alternate = textBehind(search, editable);
  const agents = access.info?.agents;
  const asked = agents?.find(({ name }) => name === agent);
  const { examples, label } = words;
  const isRunning = search.sending === "running";
  function prompt() {
    if (isRunning) return "";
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
        {alternate && (
          <button
            type="button"
            className="pill switch-question"
            onClick={() => {
              fillQuery(search.swap());
            }}
          >
            <span>
              {(alternate.isDraft ? m.editDraft : m.editPreviousQuestion)(
                alternate.text,
              )}
            </span>
          </button>
        )}
        <SearchComposer
          search={search}
          control={composer}
          label={label}
          placeholder={prompt()}
        />
        {agents && (
          <AgentChoice
            agents={agents}
            chosen={agent}
            disabled={isRunning}
            onChoose={(name) => {
              search.setPressed(undefined);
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
