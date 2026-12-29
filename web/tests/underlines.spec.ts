import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { ask, openDetails, openDownloads } from "./ask";
import { fixture, reply } from "./english-fixture";

/**
 * Underlined text is text that can be clicked. A control with a shape of its
 * own needs no line, and a name that is a link has one only under a pointer.
 * Return the words on the page that break this rule.
 */
async function wrongUnderlines(page: Page) {
  // Under a pointer, a name has a line too.
  await page.mouse.move(0, 0);
  return page.locator("body").evaluate((body) => {
    const names = ".brand-mark, :is(h1, h2, h3, h4) a";
    const off = ":disabled, [aria-disabled=true]";
    const noText = "[aria-hidden=true], script, style, noscript";
    const clear = (color: string) => /^transparent$|, 0\)$/.test(color);

    // A link for the keyboard shows only while it has the focus, and some words
    // are only for a screen reader.
    const isCutAway = (element: Element | null): boolean =>
      !!element &&
      (getComputedStyle(element).clipPath !== "none" ||
        isCutAway(element.parentElement));

    function hasShape(control: Element) {
      // The name and the cross of a filter share one shape. So do the rows of
      // an open menu.
      const shape = control.closest(".condition-control, .menu-item");
      const style = getComputedStyle(shape ?? control);
      return (
        shape?.matches(".menu-item") ||
        !clear(style.backgroundColor) ||
        (style.borderTopWidth !== "0px" && !clear(style.borderTopColor))
      );
    }

    function isUnderlined(element: Element | null): boolean {
      if (!element || element === body) return false;
      const { display, position, textDecorationLine } =
        getComputedStyle(element);
      if (textDecorationLine.includes("underline")) return true;
      // The line of a parent doesn't reach into such a box.
      const apart = /^inline-/.test(display) || /absolute|fixed/.test(position);
      return !apart && isUnderlined(element.parentElement);
    }

    const wrong = new Set<string>();
    const texts = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const words = texts.currentNode.textContent!.trim();
      const element = texts.currentNode.parentElement!;
      const isShown = element.checkVisibility() && !isCutAway(element);
      if (!words || element.closest(noText) || !isShown) continue;
      const control = element.closest("a[href], button, summary");
      const needed =
        control && !control.matches(`${names}, ${off}`) && !hasShape(control);
      if (Boolean(needed) !== isUnderlined(element))
        wrong.add(`${needed ? "no line" : "line"}: ${words.slice(0, 40)}`);
    }
    return [...wrong];
  });
}

/**
 * A link to another site opens a new tab, and an arrow says so. A page of this
 * site stays in the tab, unless a search is open, which would end with it.
 * Return the links that break this rule.
 */
const wrongLinks = (page: Page, hasSearch = false) =>
  page.locator("a[href]").evaluateAll(
    (links, isOpen) =>
      (links as HTMLAnchorElement[])
        .filter((link) => {
          const isOutside = link.host !== location.host;
          if (link.protocol === "tel:" || link.protocol === "mailto:")
            return link.target !== "";
          const isNew =
            link.target === "_blank" && link.relList.contains("noopener");
          const hasArrow = link.textContent.trim().endsWith("↗");
          if (isNew !== hasArrow || (link.target !== "" && !isNew)) return true;
          return isOutside ? !isNew : isNew && !isOpen;
        })
        .map((link) => link.outerHTML.slice(0, 160)),
    hasSearch,
  );

for (const lang of ["zh-TW", "en"]) {
  test(`what can be clicked is underlined on each page (${lang})`, async ({
    page,
  }) => {
    for (const path of [
      "/",
      "/help",
      "/help#catalog",
      "/privacy",
      "/dataset/00000000-0000-0000-0000-000000000002",
    ]) {
      const [address, part = ""] = path.split("#");
      await page.goto(`${address}?lang=${lang}#${part}`);
      await expect(page.locator("h1:visible")).toHaveCount(1);
      const tabs = await page.locator(".page-tabs a").count();
      // The groups of a page are one after the other in the same place.
      for (let index = 0; index < Math.max(tabs, 1); index++) {
        if (tabs) await page.locator(".page-tabs a").nth(index).click();
        expect.soft(await wrongUnderlines(page), path).toEqual([]);
      }
      expect.soft(await wrongLinks(page), path).toEqual([]);
    }
  });
}

test("what can be clicked is underlined in a result", async ({ page }) => {
  await fixture(page, (route) => reply(route));
  await page.goto("/?lang=en");
  await ask(page, "Find river monitoring data");
  await expect(page.locator(".overview-text a").first()).toBeVisible();
  await expect(page.locator(".condition-control").first()).toBeVisible();
  await openDetails(page.locator(".result-card").first());
  await page.locator(".more-results-toggle").press("Enter");
  expect.soft(await wrongUnderlines(page)).toEqual([]);
  await openDownloads(page);
  expect.soft(await wrongUnderlines(page)).toEqual([]);
  expect.soft(await wrongLinks(page, true)).toEqual([]);

  // The rule notices a control that lost its line, and a line without a use.
  await page.locator("body").evaluate((body) => {
    const style = (selector: string, line: string) => {
      const element = body.querySelector<HTMLElement>(selector)!;
      element.style.textDecoration = line;
    };
    style(".help-link", "none");
    style(".card-toggle", "none");
    style(".card-facts span", "underline");
    style(".pill", "underline");
  });
  expect(await wrongUnderlines(page)).toEqual([
    "no line: Help",
    "line: Download and share",
    "line: River Monitoring Center",
    "no line: Details",
  ]);
});
