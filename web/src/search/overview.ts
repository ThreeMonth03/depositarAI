import { useRef } from "react";

import type { Session } from "../api/endpoints";
import {
  ApiError,
  isPublicEntryMaintenance,
  maintenanceMessage,
} from "../api/errors";
import { request } from "../api/http";
import {
  BUSY_RETRY_ATTEMPTS,
  decodeOverview,
  retryWhileBusy,
} from "../api/turn";
import type { LocalizedText } from "../locale";
import { getLocale } from "../locale";
import type { OverviewView } from "./messages";

type OverviewTarget = { session: Session; version: number; cited: number };

/** Only a request the website did not accept can be sent again. */
function failureOf(err: unknown) {
  const maintenance = isPublicEntryMaintenance(err);
  const isBusy = err instanceof ApiError && err.status === 429;
  const message: LocalizedText = maintenance
    ? maintenanceMessage(err)
    : isBusy
      ? (m) => m.overviewBusy
      : (m) => m.overviewUnavailable;
  return { state: "failed" as const, message, retry: maintenance || isBusy };
}

/** Ask for the AI summary of a reply, and offer to ask again if it fails. */
export function useOverviews(
  isOpen: (session: Session) => boolean,
  show: (id: string, overview: OverviewView) => void,
) {
  // The replies whose summary the visitor can still get.
  const targets = useRef(new Map<string, OverviewTarget>());

  // The website allows one overview per turn. It runs beside the next turn,
  // so it never sets the turn's busy flag; a reset or expiry discards it.
  async function load(id: string) {
    const target = targets.current.get(id);
    if (!target) return;
    const locale = getLocale();
    const isCurrent = () => isOpen(target.session);
    show(id, { state: "loading" });
    try {
      const sent = await retryWhileBusy(
        () => {
          // A newer version ends the offer of a summary for this one.
          if (target.session.version !== target.version)
            throw new Error("overview_superseded");
          return request<unknown>(
            "/api/overview",
            { version: target.version, locale },
            target.session.token,
            "POST",
            55_000,
          );
        },
        isCurrent,
        BUSY_RETRY_ATTEMPTS,
      );
      if (sent === null || !isCurrent()) return;
      const overview = decodeOverview(sent, target.version, target.cited);
      targets.current.delete(id);
      show(
        id,
        overview.status === "ok"
          ? { state: "ready", sentences: overview.sentences }
          : {
              state: "failed",
              message: (m) => m.overviewUnavailable,
              retry: false,
            },
      );
    } catch (err) {
      if (!isCurrent()) return;
      const failure = failureOf(err);
      if (!failure.retry) targets.current.delete(id);
      show(id, failure);
    }
  }

  return {
    request(id: string, target: OverviewTarget) {
      targets.current.set(id, target);
      void load(id);
    },
    retry: (id: string) => void load(id),
    forget: () => {
      targets.current.clear();
    },
  };
}
