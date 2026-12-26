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
  const { opened, versions } = history.conversation;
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

  const save = useEffectEvent((away: boolean) => {
    if (leaving.current && work.current()?.kind === "resume") work.cancel();
    if (!away && !runningRequest && !stopped && !reload)
      pending.current = undefined;
    if (pending.current) {
      rememberForReload(pending.current);
      return;
    }
    saveHistory(away);
  });

  // Retire the attempt only after the reply has reached the page. A hidden
  // page can still need the ordinary handle for its earlier searches.
  useLayoutEffect(() => {
    if (leaving.current) return;
    save(document.hidden);
  }, [runningRequest, stopped, reload, opened, canSaveHistory]);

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

  return { clear, beforePost, returning };
}
