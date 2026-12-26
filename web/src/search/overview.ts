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
const unavailable = {
  state: "failed",
  message: (m) => m.overviewUnavailable,
  retry: false,
} satisfies OverviewView;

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
  // Only the current version can offer a retry. Earlier requests can still
  // finish and attach a summary to their own cards.
  const offer = useRef<{ id: string; target: OverviewTarget } | null>(null);

  // The website allows one overview per turn. It runs beside the next turn,
  // so it never sets the turn's busy flag; a reset or expiry discards it.
  async function load(id: string, target: OverviewTarget) {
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
      show(
        id,
        overview.status === "ok"
          ? { state: "ready", sentences: overview.sentences }
          : unavailable,
      );
    } catch (err) {
      if (!isCurrent()) return;
      const failure =
        target.session.version === target.version
          ? failureOf(err)
          : unavailable;
      if (failure.retry) offer.current = { id, target };
      show(id, failure);
    }
  }

  return {
    request(id: string, target: OverviewTarget) {
      void load(id, target);
    },
    retry: (id: string) => {
      const pending = offer.current;
      if (pending?.id !== id) return;
      offer.current = null;
      void load(id, pending.target);
    },
    advance(version: number) {
      const pending = offer.current;
      if (!pending || pending.target.version === version) return;
      offer.current = null;
      show(pending.id, unavailable);
    },
    forget: () => {
      offer.current = null;
    },
  };
}
