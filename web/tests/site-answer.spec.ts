import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { Access } from "../src/api/endpoints";
import limits from "../src/generated/limits";
import schema from "../src/generated/public-schema.json" with { type: "json" };
import type { AboutSite } from "../src/generated/public-types";
import english from "../src/locale-en";
import chinese from "../src/locale-zh-tw";
import { type Facts, readFacts, type Service } from "../src/privacy/facts";
import { catalogAccess, privateAccess, rejectedReply } from "./access-fixture";
import { ask, submit } from "./ask";
import { fixture, reply, results } from "./english-fixture";
import { serveAccess } from "./fixture-replies";

const parts = schema.$defs.PublicTurnResult.properties.about_site
  .enum as AboutSite[];
const token = "a".repeat(64);
const languages = { en: english, "zh-TW": chinese };
const operator = { name: "River Lab", email: "lab@example.org" };

/** Answer each question with the next section. */
async function answering(page: Page, about: AboutSite[], access: Access) {
  let sent = 0;
  await fixture(page, (route) =>
    reply(route, {
      ...results(),
      status: "rejected",
      search: null,
      message: { code: "off_topic", params: {} },
      about_site: about[sent++],
      search_anyway: token,
    }),
  );
  await serveAccess(page, access);
  await page.route("**/api/trace-policy", (route) =>
    route.fulfill({ json: access.trace_policy }),
  );
}

const complete = (): Access => {
  const access = catalogAccess(true);
  return { ...access, trace_policy: { ...access.trace_policy!, operator } };
};
const last = (page: Page) => page.locator(".message.assistant").last();

for (const [locale, texts] of Object.entries(languages))
  test(`every answer about the site leads to its section in ${locale}`, async ({
    page,
    context,
  }) => {
    test.slow();
    const access = complete();
    await answering(page, parts, access);
    await page.goto(`/?lang=${locale}`);
    const m = texts("depositar", "depositar AI");
    const answers = m.siteAnswers(readFacts(access.trace_policy!));
    for (const part of parts) {
      await ask(page, "How does it work?");
      const text = last(page).locator(".message-text");
      await expect(text).toContainText(answers[part]);
      const id = part.split("#")[1];
      const link = text.getByRole("link");
      if (part.startsWith("help")) {
        await expect(link).toHaveAccessibleName(m.help);
        await link.click();
        await expect(page.locator(`h2#${id}`)).toBeFocused();
        await page.goBack();
        await expect(text).toBeVisible();
      } else {
        await expect(link).toHaveAccessibleName(m.privacyTitle);
        const opened = context.waitForEvent("page");
        await link.click();
        const privacy = await opened;
        await expect(privacy.locator(`h2#${id}`)).toBeFocused();
        await privacy.close();
      }
    }
  });

test("the answers follow the logs and the services of the site", () => {
  const facts = readFacts(complete().trace_policy!);
  const days = { questions: 30, access: 30, metrics: 395 };
  const outside = (work: Service["work"]) => [{ work, provider: "Acme" }];
  const words = {
    en: ["log files", "AI", "Only the people who maintain", "outside"],
    "zh-TW": ["紀錄檔", "AI", "只有網站維護者", "外部"],
  };
  for (const [locale, texts] of Object.entries(languages)) {
    const { siteAnswers } = texts("depositar", "depositar AI");
    const [copy, ai, readers, away] = words[locale as keyof typeof words];
    expect(siteAnswers({ ...facts, days })["privacy#deletion"]).toContain(copy);
    const period = locale === "en" ? "1 month" : "1 個月";
    expect(siteAnswers({ ...facts, days })["privacy#deletion"]).toContain(
      period,
    );
    for (const kept of [days, undefined])
      expect(
        siteAnswers({ ...facts, days: kept })["privacy#deletion"],
      ).toContain(readers);
    const processing = (services: Facts["services"]) =>
      siteAnswers({ ...facts, services })["privacy#processing"];
    expect(processing(outside("answer"))).toContain(ai);
    // An agent can use a service without AI.
    expect(processing(outside("agents"))).not.toContain(ai);
    // Only the summary leaves the site, and the question stays on it.
    const [here] = processing(null).split(/[.，]/);
    expect(processing(outside("summary"))).toContain(here);
    expect(processing(outside("answer"))).not.toContain(here);
    // Nobody knows yet whether there is a service.
    expect(processing(undefined)).not.toContain(away);
    expect(processing(undefined)).not.toContain(here);
  }
});

test("the short answers name the right subject and the site's features", () => {
  const facts = readFacts(complete().trace_policy!);
  const other = readFacts(catalogAccess(false).trace_policy!);
  other.features.ai_summary = false;
  for (const [locale, texts] of Object.entries(languages)) {
    const { siteAnswers } = texts("River Archive", "Search");
    const answers = siteAnswers(facts);
    const en = locale === "en";
    expect(answers["help#usage"]).toContain("River Archive");
    expect(answers["help#usage"]).toContain(en ? "English" : "英文");
    expect(answers["help#conditions"]).toContain("2020");
    expect(answers["help#contents"]).toContain("PDF");
    expect(answers["help#terms"]).toContain(en ? "free" : "免費");
    expect(answers["help#results"]).toContain(en ? "share" : "分享");
    expect(answers["help#limits"]).toContain(String(limits.searchQuestions));
    expect(answers["privacy#records"]).toContain(en ? "records" : "記錄");
    expect(answers["privacy#essentials"]).toContain(operator.name);
    const download = en ? "download" : "下載";
    expect(answers["help#catalog"]).toContain(download);
    expect(siteAnswers(other)["help#catalog"]).not.toContain(download);
    const absent = en ? "no AI summary" : "沒有 AI 摘要";
    expect(answers["help#summary"]).not.toContain(absent);
    expect(siteAnswers(other)["help#summary"]).toContain(absent);
  }
});

const questions = {
  en: "Is searching here free?",
  "zh-TW": "這裡查資料要付費嗎",
};

for (const [locale, question] of Object.entries(questions))
  test(`the answer survives a reload and fits a phone in ${locale}`, async ({
    page,
  }) => {
    await page.goto(`/?lang=${locale}`);
    const answered = Promise.withResolvers<void>();
    await page.route(
      "**/api/turn",
      async (route) => {
        expect((await route.fetch()).status()).toBe(200);
        answered.resolve();
      },
      { times: 1 },
    );
    await submit(page, question);
    await answered.promise;
    await page.reload();
    const m = languages[locale as keyof typeof languages];
    const { policy } = await page.evaluate(async () => ({
      policy: await (await fetch("/api/trace-policy")).json(),
    }));
    const text = m("depositar", "depositar AI").siteAnswers(readFacts(policy))[
      "help#terms"
    ];
    await expect(last(page).locator(".message-text")).toContainText(text);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(last(page).locator(".message-text")).toBeInViewport();
      expect(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <=
            document.documentElement.clientWidth,
        ),
      ).toBe(true);
      await page.screenshot({
        path: `test-results/ui-preview/site-answer-${locale}-${width}.png`,
        animations: "disabled",
      });
    }
  });

test("a question about the site can be searched all the same", async ({
  page,
}) => {
  await answering(page, ["help#usage"], complete());
  await page.goto("/?lang=en");
  await ask(page, "What is this?");
  const buttons = last(page).locator(".notice-actions").getByRole("button");
  await expect(buttons).toHaveText(["Search for “What is this?” anyway"]);
  const [request] = await Promise.all([
    page.waitForRequest("**/api/turn"),
    buttons.click(),
  ]);
  expect(request.postDataJSON()).toMatchObject({
    query: "What is this?",
    search_anyway: token,
  });
});

test("no answer links to a part that the site doesn’t have", async ({
  page,
}) => {
  const access = catalogAccess(false);
  access.trace_policy!.features!.ai_summary = false;
  const about: AboutSite[] = [
    "help#summary",
    "help#catalog",
    "privacy#essentials",
  ];
  await answering(page, about, access);
  await page.goto("/?lang=en");
  for (const text of [
    "This site has no AI summary.",
    // Without the file, nothing says that a refresh runs at night.
    /^Publishers update .* at its last update\.$/,
    "This site doesn’t name who runs it.",
  ]) {
    await ask(page, "Is that right?");
    await expect(last(page).locator(".message-text")).toHaveText(text);
    await expect(last(page).getByRole("link")).toHaveCount(0);
  }
});

test("a page shows the usual refusal for a section that it doesn’t know", async ({
  page,
}) => {
  await answering(page, ["help#usage"], privateAccess);
  await page.route("**/api/turn", (route) =>
    route.fulfill({
      json: {
        ...rejectedReply,
        result: {
          ...rejectedReply.result,
          message: { code: "off_topic", params: {} },
          about_site: "help#newer",
        },
      },
    }),
  );
  await page.goto("/?lang=en");
  await ask(page, "Is that right?");
  await expect(last(page)).toContainText("We didn’t search, because");
  await expect(last(page).getByRole("link")).toHaveCount(0);
});
