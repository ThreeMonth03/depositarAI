import { useEffect, useEffectEvent, useState } from "react";

const warningMs = 2 * 60_000;

/** Share the first question's deadline across all its results and edits. */
export function useSearchExpiry(
  opened: { expiresAt: number } | null,
  reloading: boolean,
  expire: () => void,
) {
  const deadline = reloading ? undefined : opened?.expiresAt;
  const [warnedAt, setWarnedAt] = useState<number>();
  const onExpiry = useEffectEvent(expire);

  useEffect(() => {
    if (deadline === undefined) return undefined;
    let timer: ReturnType<typeof setTimeout>;
    let warned = false;

    const schedule = () => {
      clearTimeout(timer);
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        onExpiry();
        return;
      }
      if (!warned && remaining <= warningMs) {
        warned = true;
        setWarnedAt(deadline);
      }
      timer = setTimeout(schedule, warned ? remaining : remaining - warningMs);
    };

    // A page that is being left keeps its search, so that a reload can say
    // why it has ended.
    const onVisibility = () => {
      if (!document.hidden) schedule();
    };

    // A sleeping computer advances the wall clock without running timers.
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pageshow", schedule);
    window.addEventListener("focus", schedule);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pageshow", schedule);
      window.removeEventListener("focus", schedule);
    };
  }, [deadline]);

  return deadline !== undefined && warnedAt === deadline;
}
