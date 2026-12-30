import type { ReactNode, RefObject } from "react";
import { Component, useLayoutEffect, useState } from "react";

import type { OverviewView } from "./search/messages";

type SummarySpace = {
  overview?: OverviewView;
  reserved: boolean;
  panel: RefObject<HTMLDivElement | null>;
  children: ReactNode;
};

/** Any other state is one line, and nobody sees a heading above it. */
export const hasBox = (overview?: OverviewView) =>
  overview?.state === "ready" || overview?.state === "loading";

const canHover = () => window.matchMedia("(hover: hover)").matches;

// Read the place of the list before React removes the reserved space. A layout
// effect would already see the shorter panel, even without browser scroll
// anchoring. It would also not see who had the focus.
export class KeepListInPlace extends Component<SummarySpace> {
  getSnapshotBeforeUpdate(previous: SummarySpace) {
    const { activeElement } = document;
    const place = this.props.panel.current?.querySelector(summaryPlace);
    const isInside =
      hasBox(previous.overview) && place?.contains(activeElement);
    return {
      focused: isInside ? activeElement : null,
      top: this.topToKeep(previous),
    };
  }

  topToKeep(previous: SummarySpace) {
    const { overview, reserved, panel } = this.props;
    const gone = previous.overview && !overview;
    if (!gone && !(previous.reserved && !reserved)) return null;
    // Let someone who reads the summary, or that there is none, go on there.
    return overview && isRead(panel.current) ? null : this.top();
  }

  componentDidUpdate(
    _previous: SummarySpace,
    _state: unknown,
    { focused, top }: { focused: Element | null; top: number | null },
  ) {
    if (top !== null) window.scrollBy(0, this.top() - top);
    const { overview, panel } = this.props;
    const stays = hasBox(overview);
    if (!focused || (stays && focused.isConnected)) return;
    const heading = stays ? `${summaryPlace} .overview-title` : ".result-total";
    panel.current?.querySelector<HTMLElement>(heading)?.focus();
  }

  /** The line with the count is the first thing below the summary. */
  top() {
    const count = this.props.panel.current?.querySelector(".result-note");
    return count?.getBoundingClientRect().top ?? 0;
  }

  render() {
    return this.props.children;
  }
}

/** Whether something else would come under the pointer if the list moved. */
const isInUse = (list: Element, space: Element) =>
  // Nobody knows where a finger comes down next.
  !canHover() || (list.matches(":hover") && !space.matches(":hover"));

/** The files to look at stand in a box of the same class above the summary. */
const summaryPlace = ".overview[data-reserved]";

/** Whether the summary is on the screen, and nobody uses the list. */
function isRead(list: Element | null) {
  const space = list?.querySelector(summaryPlace);
  if (!list || !space) return false;
  return space.getBoundingClientRect().bottom > 0 && !isInUse(list, space);
}

/** How much of the place for the summary is empty below its text. */
function emptyPlace(space: Element) {
  const text = space.querySelector(".overview-preview");
  const footer = space.querySelector(".overview-footer");
  if (!text || !footer) return undefined;
  const { paddingBlockEnd } = getComputedStyle(space);
  const end =
    space.getBoundingClientRect().bottom - parseFloat(paddingBlockEnd);
  const height = end - footer.getBoundingClientRect().bottom;
  const line = text.querySelector(".overview-text") ?? text;
  const lines = height / parseFloat(getComputedStyle(line).lineHeight);
  return { height, lines };
}

type Wait = (space: Element, list: Element, done: () => void) => () => void;

const untilPointerLeaves: Wait = (space, list, done) => {
  list.addEventListener("pointerleave", done);
  space.addEventListener("pointerenter", done);
  return () => {
    list.removeEventListener("pointerleave", done);
    space.removeEventListener("pointerenter", done);
  };
};

const untilOutOfSight: Wait = (space, _list, done) => {
  const sight = new IntersectionObserver(([{ isIntersecting }]) => {
    if (!isIntersecting) done();
  });
  sight.observe(space);
  return () => {
    sight.disconnect();
  };
};

/** What the rest of this place has to wait for before it goes. */
function reasonToWait(
  space: Element,
  list: Element,
  empty: ReturnType<typeof emptyPlace>,
) {
  if (!isInUse(list, space)) return undefined;
  // What is above the list can come down instead.
  if (empty && window.scrollY >= empty.height) return undefined;
  if (canHover()) return untilPointerLeaves;
  // An empty place is worse than a list that moves once.
  return empty && untilOutOfSight;
}

/**
 * Keep the place of a summary that is being written. When it is shorter than
 * its place, or there is none, give the rest back.
 */
export function useSummarySpace(
  overview: OverviewView | undefined,
  panel: RefObject<HTMLDivElement | null>,
) {
  const loading = overview?.state === "loading";
  const [reserved, setReserved] = useState(loading);
  if (loading && !reserved) setReserved(true);
  useLayoutEffect(() => {
    const list = panel.current;
    const space = list?.querySelector(summaryPlace);
    if (loading || !reserved || !list || !space) return undefined;
    const empty = emptyPlace(space);
    if (empty && empty.lines <= 1.1) return undefined;
    const release = () => {
      setReserved(false);
    };
    const wait = reasonToWait(space, list, empty);
    if (wait) return wait(space, list, release);
    release();
    return undefined;
  }, [loading, reserved, panel]);
  return reserved;
}
