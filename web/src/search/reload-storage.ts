import { useEffect, useEffectEvent, useLayoutEffect, useRef } from "react";

import type { TurnLookup } from "../api/turn";
import type { useConversation } from "./conversation";
import { readReload, rememberForReload } from "./resume-after-reload";
import type { useRunningRequest } from "./running-request";

type Handle = NonNullable<ReturnType<typeof readReload>>;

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
  const overview = messages.at(-1)?.overview;
  const canSaveHistory =
    versions.length > 0 && !mustReset && !history.trace.isBlocked;

  function clear(saved?: Handle) {
    pending.current = saved;
    rememberForReload(saved);
  }

  function beforePost(handle: Handle, lookup: TurnLookup) {
    pending.current = { ...handle, lookup };
    rememberForReload(pending.current);
  }

  function extending(count?: number) {
    const current = history.current();
    if (!current) return;
    const { session, expiresAt } = current;
    clear({
      ...pending.current,
      token: session.token,
      expiresAt,
      extending: count,
    });
  }

  function restored() {
    if (pending.current?.extending !== undefined) extending();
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
    if (overview?.state === "offered") saved.summary = "offered";
    if (runningRequest || overview?.state !== "loading") {
      rememberForReload(saved);
      return;
    }
    const summary = overview.manual ? "manual" : "auto";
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
    if (!away && !keepLookup && pending.current?.extending === undefined)
      pending.current = undefined;
    if (pending.current) saveLookup(pending.current);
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

  return { clear, beforePost, returning, extending, restored };
}
