import { useEffect, useRef, useState } from "react";

import { inDistress, overviewSources } from "../api/decode-replies";
import type { ReportInteraction, Session } from "../api/endpoints";
import { reportInteraction } from "../api/endpoints";
import type {
  PublicSavedSearch,
  PublicTurnReply as Reply,
} from "../generated/public-types";
import type { LocalizedText } from "../locale";
import type { Attempt, NewAttempt } from "./attempt";
import type { ResultExportSnapshot } from "./export";
import { createResultExport } from "./export";
import { lastSearchReply, type SearchMessage } from "./messages";
import { isValueSearch } from "./notices";
import { useOverviews } from "./overview";
import type { ResumedSearch } from "./resume-after-reload";
import { useSharedSearch } from "./shared-search";
import {
  manualEdit,
  originalQuestion,
  repeatResult,
  searchNeedsHelp,
} from "./turn-views";

// Keep a removed box only through edits to the same search. Restoring an
// earlier search or starting a new topic must not borrow its predecessor's box.
function removedBox(
  messages: SearchMessage[],
  attempt: Pick<Attempt, "edit">,
  result: Reply["result"],
) {
  if (
    !attempt.edit ||
    attempt.edit.op === "restore" ||
    attempt.edit.op === "topic_only" ||
    result.state.place
  )
    return undefined;
  const previous = lastSearchReply(messages);
  if (previous?.result?.state.topic !== result.state.topic) return undefined;
  // The reply to an edit in the filter bar doesn't list what it changed.
  const { place } = previous.result.state;
  return place?.startsWith("bbox:") ? place : previous.removedBox;
}

type OpenSession = {
  session: Session;
  expiresAt: number;
  extensions?: number;
};
type ReplySource = Pick<Attempt, "topK" | "traceGeneration"> &
  Partial<Pick<Attempt, "text" | "edit">> & {
    recovery?: "auto" | "manual";
    requestId?: string;
  };

type Conversation = {
  messages: SearchMessage[];
  versions: number[];
  clock: string;
  opened: OpenSession | null;
  epoch: number;
};

function expired(opened: OpenSession) {
  return Date.now() >= opened.expiresAt;
}

function emptyConversation(epoch: number): Conversation {
  return { messages: [], versions: [], clock: "", opened: null, epoch };
}

/** Keep a reply, its available searches and the clock on the same turn. */
export function useConversation() {
  const [conversation, setConversation] = useState(() => emptyConversation(0));
  // Requests check the handle immediately, including between React renders.
  const open = useRef<OpenSession | null>(null);
  const activeExport = useRef<ResultExportSnapshot | null>(null);
  const nextMessageId = useRef(0);

  useEffect(
    () => () => {
      activeExport.current = null;
      open.current = null;
    },
    [],
  );

  function changeMessages(change: (prev: SearchMessage[]) => SearchMessage[]) {
    setConversation((prev) => ({ ...prev, messages: change(prev.messages) }));
  }

  function changeMessage(id: string, change: Partial<SearchMessage>) {
    changeMessages((prev) =>
      prev.map((message) =>
        message.id === id ? { ...message, ...change } : message,
      ),
    );
  }

  const { trace, recording } = useSharedSearch(isOpen);
  const overviews = useOverviews(isOpen, (id, overview) => {
    changeMessage(id, { overview });
  });

  /** A session that ended never comes back, and the next one is a new object. */
  function isOpen(opened: Session) {
    return open.current?.session === opened;
  }

  function clear() {
    open.current = null;
    activeExport.current = null;
    recording.clear();
    overviews.forget();
    setConversation((prev) => emptyConversation(prev.epoch + 1));
  }

  function savedMessage(savedSearch: PublicSavedSearch): SearchMessage {
    return {
      id: String(++nextMessageId.current),
      role: "assistant",
      text: "",
      savedSearch,
      searchVersion: savedSearch.version,
    };
  }

  function restore(saved: ResumedSearch) {
    const { session, searches, expiresAt, reply, topK } = saved;
    const opened = { session, expiresAt, extensions: saved.extensions };
    activeExport.current = null;
    overviews.forget();
    open.current = opened;
    recording.restore(session.trace);
    const messages = searches.map(savedMessage);
    setConversation((prev) => ({
      ...prev,
      opened,
      clock: "",
      versions: searches.map(({ version }) => version),
      messages,
    }));
    if (reply && topK) {
      applyReply(
        {
          topK,
          traceGeneration: recording.generation(),
          recovery: saved.summary === "offered" ? undefined : saved.summary,
        },
        session,
        reply,
        saved.summaryOnRequest,
      );
    }
  }

  function setOpened(opened: OpenSession) {
    open.current = opened;
    setConversation((prev) => ({ ...prev, opened }));
  }

  function start(session: Session & { expiresAt: number }, capture: boolean) {
    const { expiresAt, extensions } = session;
    setOpened({ session, expiresAt, extensions });
    return recording.confirm(session.trace, capture);
  }

  function extend(
    previous: OpenSession,
    expiresAt: number,
    extensions?: number,
  ) {
    if (open.current !== previous) return;
    setOpened({ ...previous, expiresAt, extensions });
  }

  function ask(query: LocalizedText, attempt: NewAttempt) {
    const { edit, retry, text } = attempt;
    if (edit?.op === "repeat" || (retry && !retry.freshSession)) {
      // No new question separates the old reply from this attempt. Even a
      // cancellation must retire the earlier live messages.
      changeMessages((prev) =>
        prev.map((message, index) =>
          index === prev.length - 1
            ? { ...message, superseded: { overview: message.overview } }
            : message,
        ),
      );
      return null;
    }
    const id = String(++nextMessageId.current);
    changeMessages((prev) => [
      ...prev,
      {
        id,
        role: "user",
        text,
        afterDistress:
          !!attempt.searchAnyway && inDistress(prev.at(-1)?.result),
        localizedText: typeof query === "function" ? query : undefined,
      },
    ]);
    return id;
  }

  function advance(current: Session, version: number) {
    if (version > current.max_turns)
      throw new Error("invalid_committed_version");
    current.version = version;
    overviews.advance(version);
  }

  /** Only the answer is gone. The site tells which searches it still has. */
  function missing(
    current: Session,
    version: number,
    searches: PublicSavedSearch[] = [],
  ) {
    advance(current, version);
    activeExport.current = null;
    const saved = searches.map(savedMessage);
    const id = String(++nextMessageId.current);
    setConversation((prev) => ({
      ...prev,
      versions: searches.map((search) => search.version),
      messages: [
        ...prev.messages,
        ...saved.filter(
          ({ searchVersion }) =>
            !prev.messages.some((item) => item.searchVersion === searchVersion),
        ),
        {
          id,
          role: "assistant",
          text: "",
          localizedText: (m) => m.turnResultMissing,
        },
      ],
    }));
  }

  function replyMessage(
    id: string,
    attempt: ReplySource,
    current: Session,
    reply: Reply,
    cited: number,
  ): SearchMessage {
    const { result } = reply;
    return {
      id,
      role: "assistant",
      text: result.search ? "" : (result.message.text ?? ""),
      editedFilters: manualEdit(conversation.messages, attempt.edit),
      question:
        result.search && attempt.text !== undefined
          ? originalQuestion(conversation.messages, {
              text: attempt.text,
              edit: attempt.edit,
            })
          : undefined,
      ...repeatResult(conversation.messages, result, attempt.edit),
      requestId: attempt.requestId,
      reportInteraction: interactionReport(current, reply),
      searchVersion: result.search ? reply.version : undefined,
      requestedTopK: attempt.topK,
      conditionEditor: reply.condition_editor,
      removedBox: removedBox(conversation.messages, attempt, result),
      exportSnapshot: createResultExport(
        reply,
        attempt.topK,
        new Date().toISOString(),
      ),
      overview: cited ? { state: "loading" } : undefined,
    };
  }

  function applyReply(
    attempt: ReplySource,
    current: Session,
    reply: Reply,
    summaryOnRequest: boolean,
  ) {
    advance(current, reply.version);
    recording.update(current, reply.trace, attempt.traceGeneration);
    const id = String(++nextMessageId.current);
    const cited =
      reply.result.status === "ok" ? overviewSources(reply.result.search) : 0;
    const message = replyMessage(id, attempt, current, reply, cited);
    // A reply without a list leaves the list on the page, with its download.
    if (reply.result.search)
      activeExport.current = message.exportSnapshot ?? null;
    const versions =
      attempt.traceGeneration === recording.generation()
        ? (reply.search_versions ?? [])
        : [];
    setConversation((prev) => ({
      ...prev,
      messages: [
        ...prev.messages,
        {
          ...message,
          // The typed question is in the newest messages only.
          afterDistress:
            !!message.result?.search &&
            attempt.text !== undefined &&
            searchNeedsHelp(prev.messages, {
              text: attempt.text,
              edit: attempt.edit,
            }),
        },
      ],
      clock: reply.context_used.reference_date,
      versions,
    }));
    if (cited) {
      overviews.request(
        id,
        {
          session: current,
          version: reply.version,
          cited,
          recovery: attempt.recovery,
        },
        summaryOnRequest || isValueSearch(reply.result),
      );
    }
  }

  function interactionReport(
    current: Session,
    { version, interaction }: Reply,
  ): ReportInteraction | undefined {
    if (!interaction) return undefined;
    return (action) =>
      isOpen(current)
        ? reportInteraction(action, current.token, version, interaction)
        : Promise.reject(new Error("interaction_session_ended"));
  }

  function forgetVersion(removed: number) {
    setConversation((prev) => ({
      ...prev,
      versions: prev.versions.filter((version) => version !== removed),
    }));
  }

  function withdraw(current: Session) {
    setConversation((prev) => ({ ...prev, versions: [] }));
    return recording.withdraw(current);
  }

  return {
    conversation,
    current: () => open.current,
    extend,
    expired: () => open.current !== null && expired(open.current),
    clear,
    restore,
    start,
    ask,
    changeMessage,
    changeMessages,
    applyReply,
    missing,
    forgetVersion,
    withdraw,
    trace,
    recording,
    retryOverview: overviews.retry,
    canExportSnapshot: (snapshot: ResultExportSnapshot) =>
      open.current !== null &&
      !expired(open.current) &&
      activeExport.current === snapshot,
  };
}
