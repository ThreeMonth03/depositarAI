import { expect, type Locator, type Page, test } from "@playwright/test";

import { searchEnded } from "./ask";
import { advance, fixture, reply, results, search } from "./english-fixture";

async function openResults(page: Page) {
  await search(page);
  await searchEnded(page, 1);
}

function selectWord(text: Locator) {
  return text.dblclick({ position: { x: 12, y: 12 } });
}

const panels = [
  { name: "Help improve search", panel: ".trace-choice", text: "p" },
  { name: "Search words", panel: ".search-words", text: "dd" },
  // The page can't save this list, so the menu says why.
  { name: "Download", panel: ".result-export", text: "[role=alert]" },
];

for (const { name, panel: selector, text } of panels) {
  const open = async (page: Page) => {
    await fixture(page, (route) =>
      reply(route, {
        ...results(),
        search_words: {
          your_words: "river study",
          translation: "河川調查",
          also_looked_for: ["stream survey"],
          preferred_place: [],
          translation_unavailable: false,
          missing_phrases: [],
        },
      }),
    );
    await page.goto("/?lang=en");
    if (selector !== ".trace-choice") await openResults(page);
    const panel = page.locator(selector);
    const trigger = panel.locator(":scope > summary");
    return { panel, trigger };
  };

  test(`${name}: a visitor can select the text of the open panel`, async ({
    page,
  }) => {
    const { panel, trigger } = await open(page);
    await trigger.click();
    await selectWord(panel.locator(text).first());
    await expect(panel).toHaveJSProperty("open", true);
    expect(
      await page.evaluate(() => getSelection()!.toString().trim()),
    ).not.toBe("");
    await page.keyboard.press("Escape");
    await expect(panel).toHaveJSProperty("open", false);
    await expect(trigger).toBeFocused();
  });

  test(`${name}: the Tab key leaves the panel after a selection`, async ({
    page,
  }) => {
    const { panel, trigger } = await open(page);
    await trigger.click();
    await selectWord(panel.locator(text).first());
    const hasFocus = (control: Element) =>
      control.contains(document.activeElement);
    do await page.keyboard.press("Tab");
    while (await panel.evaluate(hasFocus));
    await expect(panel).toHaveJSProperty("open", false);
    await expect(page.locator(":focus")).toBeVisible();
  });

  test(`${name}: the panel closes when the visitor leaves it`, async ({
    page,
  }) => {
    const { panel, trigger } = await open(page);
    await trigger.press("Enter");
    await expect(panel).toHaveJSProperty("open", true);
    await page.keyboard.press("Shift+Tab");
    await expect(panel).toHaveJSProperty("open", false);
    await expect(trigger).not.toBeFocused();

    // Beside the controls, nothing takes the focus.
    await trigger.click();
    await page.mouse.click(2, 300);
    await expect(panel).toHaveJSProperty("open", false);
    await expect(trigger).toBeFocused();

    await trigger.click();
    await advance(page).click();
    await expect(panel).toHaveJSProperty("open", false);
    await expect(advance(page)).toBeFocused();
  });
}
