import { expect, test } from "@playwright/test";

import {
  anonymousAccess,
  newSession,
  privateAccess,
  rejectedReply,
} from "./access-fixture";
import { tryOrders } from "./event-orders";
import { status } from "./trace-fixture";

const agents = [{ name: "units", title: { zh: "單位換算", en: "Units" } }];

test.describe.configure({ mode: "parallel" });

// One more step multiplies the time by about five. The human check opens another
// page, and a filter needs results, so question-box.spec.ts tries those two.
for (const { name, ...options } of [
  {
    name: "a question on its way",
    access: privateAccess,
    session: newSession,
    answered: false,
    steps: /./,
    length: 4,
  },
  {
    name: "the last question of a search",
    access: anonymousAccess,
    session: { ...newSession, max_turns: 2 },
    answered: true,
    steps: /./,
    length: 3,
  },
  {
    name: "two texts and one box",
    access: anonymousAccess,
    session: newSession,
    answered: false,
    steps: /^(Write|Ask|Send|Press)/,
    length: 7,
  },
  {
    name: "the texts while a search loads again",
    access: privateAccess,
    session: newSession,
    answered: true,
    steps:
      /^(Write|Ask|Press|Go|Reload)|^The website answers [^,]*(?<! first)\.$/,
    length: 4,
  },
  {
    name: "two texts for two places",
    access: { ...anonymousAccess, agents },
    session: newSession,
    answered: false,
    steps: /^(Write|Ask|Send|Press)/,
    length: 6,
  },
])
  test(`no order of events loses or repeats ${name}`, async ({
    page,
    request,
  }) => {
    test.setTimeout(600_000);
    const index = await (await request.get("/")).text();
    const [script] = /<script type="module".*<\/script>/.exec(index)!;
    // The copies need an empty page of the site around them. A route that
    // stays would switch off the cache, and each copy would load everything.
    await page.route(
      "/?lang=en",
      (route) =>
        route.fulfill({ contentType: "text/html", body: "<!doctype html>" }),
      { times: 1 },
    );
    await page.goto("/?lang=en");
    const { orders, fault } = await page.evaluate(tryOrders, {
      ...options,
      html: `<!doctype html><div id="root"></div>${script}`,
      reply: rejectedReply,
      trace: status(),
    });
    expect(fault, "A person can repeat these steps").toEqual([]);
    expect(orders).toBeGreaterThan(100);
  });
