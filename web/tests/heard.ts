import type { Page } from "@playwright/test";

/** What a screen reader says by itself: each live region with something new,
 * each element that gets the focus, and a new description of the focused one.
 */
export async function listen(page: Page) {
  await page.evaluate(() => {
    const said: string[] = [];
    Object.assign(window, { said });
    const live = "[role=alert], [role=status], [aria-live=polite]";
    const describe = (element: Element | null) =>
      (element?.getAttribute("aria-describedby") ?? "")
        .split(" ")
        .map((id) => document.getElementById(id)?.textContent ?? "")
        .join(" ");
    let description = describe(document.activeElement);
    document.addEventListener("focusin", ({ target }) => {
      if (!(target instanceof Element)) return;
      description = describe(target);
      said.push(`${target.textContent} ${description}`);
    });
    const changedRegions = ({ type, target, addedNodes }: MutationRecord) => {
      // Nobody hears what goes away.
      if (type === "childList" && !addedNodes.length) return [];
      const changed = target instanceof Element ? target : target.parentElement;
      const around = changed?.closest(live);
      const added = [...addedNodes]
        .filter((node) => node instanceof Element)
        .flatMap((node) => [node, ...node.querySelectorAll(live)])
        .filter((element) => element.matches(live));
      return around ? [around, ...added] : added;
    };
    new MutationObserver((changes) => {
      // A region is read once with all that changed in it at one moment.
      for (const region of new Set(changes.flatMap(changedRegions)))
        if (region.checkVisibility()) said.push(region.textContent);
      const now = describe(document.activeElement);
      if (now !== description) said.push(now);
      description = now;
    }).observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributeFilter: ["aria-describedby"],
    });
  });
  /** Take what was said about this since the last time, and words that name it
   * twice as two.
   */
  return (about: string) =>
    page.evaluate((text) => {
      const { said } = window as unknown as { said: string[] };
      return said
        .splice(0)
        .flatMap((words) => words.split(text).slice(1).fill(words));
    }, about);
}
