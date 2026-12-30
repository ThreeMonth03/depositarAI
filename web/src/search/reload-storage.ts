import { useEffect, useEffectEvent, useLayoutEffect, useRef } from "react";

import type { useConversation } from "./conversation";
import type { SearchMessage } from "./messages";
import {
  type Handle,
  readReload,
  rememberForReload,
} from "./resume-after-reload";
import type { useRunningRequest } from "./running-request";

/** The POST and pagehide can both precede the next React render. */
export function useReloadStorage(
  reload: Handle | undefined,
  history: ReturnType<typeof useConversation>,
  mustReset: boolean,
  work: ReturnType<typeof useRunningRequest>,
  stopped: boolean,
) {
  const leaving = useRef(false);
  const pending = useRef(reload);
  const { runningRequest } = work;
  const { opened, versions, messages } = history.conversation;
  const { overview, searchVersion }: Partial<SearchMessage> =
    messages.at(-1) ?? {};
  const canSaveHistory =
    versions.length > 0 && !mustReset && !history.trace.isBlocked;

  function saveHandle(saved?: Handle) {
    pending.current = saved;
    rememberForReload(saved);
  }

  function returning() {
    const saved = leaving.current ? readReload(true) : undefined;
    leaving.current = false;
    return saved;
  }

  function saveHistory(away: boolean) {
    if (away && opened && canSaveHistory && !work.current()) {
      rememberForReload({
        token: opened.session.token,
        expiresAt: opened.expiresAt,
      });
    } else {
      rememberForReload();
    }
  }

  function saveLookup(saved: Handle) {
    if (opened?.session.token === saved.token)
      saved.expiresAt = opened.expiresAt;
    // Until its answer comes, a repeat leaves the old list last.
    const isAnswer = searchVersion === Number(saved.lookup?.version) + 1;
    const latest = isAnswer ? overview : undefined;
    if (latest?.state === "offered") saved.summary = "offered";
    if (latest?.state !== "loading") {
      rememberForReload(saved);
      return;
    }
    const summary = latest.manual ? "manual" : "auto";
    rememberForReload({ ...saved, summary });
  }

  const keepLookup =
    runningRequest ||
    stopped ||
    reload ||
    overview?.state === "loading" ||
    overview?.state === "offered";

  const save = useEffectEvent((away: boolean) => {
    if (leaving.current && work.current()?.kind === "resume") work.cancel();
    if (!away && !keepLookup) pending.current = undefined;
    if (!away && reload && reload.expiresAt <= Date.now()) rememberForReload();
    else if (pending.current) saveLookup(pending.current);
    else saveHistory(away);
  });

  // While a summary can still arrive, the lookup lets the server check
  // the cards again on reload. The tab keeps only the handle and request mode.
  useLayoutEffect(() => {
    if (leaving.current) return;
    save(document.hidden);
  }, [runningRequest, stopped, reload, opened, canSaveHistory, overview]);

  useEffect(() => {
    function onVisibility() {
      if (leaving.current) return;
      save(document.hidden);
    }
    function onHide() {
      leaving.current = true;
      save(true);
    }
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", onHide);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onHide);
    };
  }, []);

  return {
    saveHandle,
    clear: () => {
      saveHandle();
    },
    returning,
  };
}
