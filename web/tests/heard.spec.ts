import { expect, test } from "@playwright/test";

import { listen } from "./heard";

test("the tests hear each sentence as often as a screen reader reads it", async ({
  page,
}) => {
  await page.setContent(
    "<p role=alert id=note></p><p tabindex=-1 id=line>Not sent.</p>",
  );
  const heard = await listen(page);
  const change = (script: string) => page.evaluate(script);
  await change("note.innerHTML = '<b>Not sent.</b>'");
  expect(await heard("Not sent.")).toHaveLength(1);
  // The same sentence twice in one step.
  await change("note.append('Not sent.')");
  expect(await heard("Not sent.")).toHaveLength(2);
  // Two steps, and nothing for what goes away.
  await change("note.textContent = 'Not sent.'");
  await change("note.textContent = ''");
  await change("note.textContent = 'Not sent.'");
  expect(await heard("Not sent.")).toHaveLength(2);
  // An alert and the focus at once.
  await change("note.innerHTML = '<i>Not sent.</i>'; line.focus()");
  expect(await heard("Not sent.")).toHaveLength(2);
});
