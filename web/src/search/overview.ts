import { useRef } from "react";

import {
  busyRetryAfter,
  manualRetryUntil,
  retryWhileBusy,
} from "../api/busy-retry";
import { decodeOverview } from "../api/decode-replies";
import type { Session } from "../api/endpoints";
import {
  ApiError,
  classifySearchError,
  isPublicEntryMaintenance,
  maintenanceMessage,
} from "../api/errors";
import { currentPage, fetchApi } from "../api/http";
import type { LocalizedText } from "../locale";
import { getLocale } from "../locale";
import type { OverviewView } from "./messages";

type OverviewTarget = {
  session: Session;
  version: number;
  cited: number;
  recovery?: "auto" | "manual";
};
const overviewBudgetMs = 55_000;

/** The website has not asked the model for the summary yet. */
function isUnsent(error: unknown): error is ApiError {
  return (
    error instanceof ApiError &&
    error.status === 503 &&
    !error.charged &&
    !isPublicEntryMaintenance(error) &&
    error.code !== "upstream_unavailable"
  );
}

function retryAfter(error: unknown) {
  if (isUnsent(error)) return error.retryAfterSeconds ?? 2;
  return busyRetryAfter(error);
}

const empty = {
  state: "failed",
  message: (m) => m.overviewUnavailable,
  retry: false,
} satisfies OverviewView;
const lost = {
  ...empty,
  message: (m) => m.overviewLost,
} satisfies OverviewView;

function superseded(error: unknown) {
  return (
    error instanceof ApiError &&
    error.status === 409 &&
    error.code === "overview_unavailable"
  );
}

/** Only a request the website did not accept can be sent again. */
function failureOf(err: unknown) {
  if (
    err instanceof ApiError &&
    err.status === 429 &&
    err.code === "rate_limited"
  ) {
    return {
      state: "failed" as const,
      message: classifySearchError(err).message,
      retry: true,
      until: manualRetryUntil(err),
    };
  }
  const maintenance = isPublicEntryMaintenance(err);
  const isBusy = err instanceof ApiError && err.status === 429;
  const until = manualRetryUntil(err);
  const message: LocalizedText = maintenance
    ? maintenanceMessage(err)
    : isBusy
      ? (m) => {
          const left = until ? Math.ceil((until - Date.now()) / 1000) : 0;
          return m.overviewBusy + (left > 0 ? m.retryHint(left) : "");
        }
      : (m) => m.overviewFailed;
  return {
    state: "failed" as const,
    message,
    retry: maintenance || isBusy || isUnsent(err),
    until,
  };
}

/** Ask for the AI summary of a reply, and offer to ask again if it fails. */
export function useOverviews(
  isOpen: (session: Session) => boolean,
  show: (id: string, overview?: OverviewView) => void,
) {
  // Only the current version can offer a retry. Earlier requests can still
  // finish and attach a summary to their own cards.
  const offer = useRef<{
    id: string;
    target: OverviewTarget;
    action: "offer" | "retry";
    cancel?: () => void;
  } | null>(null);

  // The website allows one overview per turn. It runs beside the next turn,
  // so it never sets the turn's busy flag; a reset or expiry discards it.
  async function load(
    id: string,
    target: OverviewTarget,
    manual?: "offer" | "retry",
  ) {
    const locale = getLocale();
    const currentVersion = () => target.session.version === target.version;
    const manualRequest = manual ? true : undefined;
    const isCurrent = () => isOpen(target.session);
    const controller = new AbortController();
    const cancel = () => {
      controller.abort();
    };
    show(id, { state: "loading", manual });
    const deadline = performance.now() + overviewBudgetMs;
    try {
      const sent = await retryWhileBusy(
        () => {
          // A newer version ends the offer of a summary for this one.
          if (!currentVersion()) throw new Error("overview_superseded");
          return fetchApi(
            "/api/overview",
            {
              version: target.version,
              locale,
              manual: manualRequest,
            },
            target.session.token,
            "POST",
            Math.max(1, Math.ceil(deadline - performance.now())),
            currentPage,
          ).then((response): Promise<unknown> => response.json());
        },
        {
          isCurrent: () => isCurrent() && currentVersion(),
          onWait(wait) {
            const pending = { id, target, action: "offer" as const, cancel };
            offer.current = wait ? pending : null;
            const stop = wait ? cancel : undefined;
            show(id, { state: "loading", manual, stop });
          },
          signal: controller.signal,
          budgetMs: overviewBudgetMs,
          getRetryAfter: retryAfter,
        },
      );
      if (sent === null || !isCurrent()) return;
      const overview = decodeOverview(
        sent,
        target.version,
        target.cited,
        locale,
      );
      show(
        id,
        overview.status === "ok"
          ? {
              state: "ready",
              sentences: overview.sentences,
              locale: overview.locale,
            }
          : manual
            ? empty
            : { state: "none" },
      );
    } catch (err) {
      reportFailure(err);
    }

    function reportFailure(err: unknown) {
      if (!isCurrent()) return;
      if (!currentVersion()) {
        show(id);
        return;
      }
      if (controller.signal.aborted) {
        offer.current = { id, target, action: "offer" };
        show(id, { state: "offered" });
        return;
      }
      if (superseded(err)) {
        show(id, target.recovery ? lost : manual ? empty : undefined);
        return;
      }
      const failure = failureOf(err);
      if (failure.retry) offer.current = { id, target, action: "retry" };
      show(id, failure);
    }
  }

  return {
    request(id: string, target: OverviewTarget, onRequest: boolean) {
      if (target.recovery === "manual") {
        void load(id, target, "offer");
      } else if (onRequest) {
        offer.current = { id, target, action: "offer" };
        show(id, { state: "offered" });
      } else {
        void load(id, target);
      }
    },
    retry: (id: string) => {
      const pending = offer.current;
      if (pending?.id !== id || pending.cancel) return;
      offer.current = null;
      void load(id, pending.target, pending.action);
    },
    advance(version: number) {
      const pending = offer.current;
      if (!pending || pending.target.version === version) return;
      pending.cancel?.();
      offer.current = null;
      show(pending.id);
    },
    forget: () => {
      offer.current?.cancel?.();
      offer.current = null;
    },
  };
}
