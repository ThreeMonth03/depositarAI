import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import type { TracePolicy } from "../src/api/endpoints";
import { periodOfDays } from "../src/privacy/facts";
import {
  promisedWords,
  wordsOfWork,
  wordsWithAgents,
  wordsWithService,
} from "./privacy-promises";
import { tracePolicy } from "./trace-fixture";

const operator = { name: "Example Operator", email: "privacy@example.test" };
const monitoring = {
  questions_days: 365,
  access_days: 180,
  metrics_days: 395,
  countries: true,
};
const records = { raw_questions: false, addresses: false, monitoring };
const policy: TracePolicy = {
  ...tracePolicy,
  operator,
  records,
  ai_services: { answer: null, scope: null },
};
const locales = ["zh-TW", "en"] as const;
const features = {
  ai_summary: true,
  catalog_file: true,
  public_entry: true,
  sharing: true,
};
const withoutSummary = { features: { ...features, ai_summary: false } };
const withoutEntry = { features: { ...features, public_entry: false } };
const withoutSharing = {
  features: { ...features, sharing: false },
  available: false,
  unavailable_reason: "unavailable" as const,
};

// Each name is a sentence that visitors can rely on, in either language. If
// one goes or moves, this list has to say so. privacy-promises.ts has the words
// of the most important ones.
const promises = [
  "essentials operator",
  "records records-without-account",
  "records masked-before-saving",
  "records distress-left-out",
  "deletion deleted-when-over",
  "deletion deletion-on-request",
  "deletion shared-record-can-go",
  "connection address-not-kept",
  "connection cookies-for-access",
  "processing no-outside-service",
  "test-records ordinary-record-anyway",
  "test-records one-shared-search",
  "test-records shared-record-deleted-when-over",
  "test-records delete-while-active",
  "test-records delete-by-mail",
  "all-data deleted-early",
  "search-events only-masked-kept",
  "sessions new-search-clears",
  "sessions search-expires",
  "search-links link-leaves-no-question",
  "cookies check-only-in-memory",
  "quotas counters-without-address",
  "access-logs logs-without-address",
  "abuse-audit blocks-only-in-memory",
  "source-logs log-files-by-size",
  "source-logs last-log-file",
  "metrics metrics-without-persons",
  "country-counts country-totals-only",
];

const originalsKept = {
  "records masked-before-saving": "records originals-kept",
  "search-events only-masked-kept": "search-events masked-and-original-kept",
};
const addressesKept = {
  "records records-without-account": "records records-can-lead-to-address",
  "connection address-not-kept": "connection address-kept",
  "access-logs logs-without-address": "access-logs logs-without-questions",
  "country-counts country-totals-only":
    "country-counts country-totals-beside-addresses",
};
const countriesUnknown = {
  "country-counts country-totals-only": "country-counts country-counts-unknown",
};
const servicesUnknown = {
  "processing no-outside-service":
    "processing outside-service-unknown,processing no-advertising",
  "sessions search-expires":
    "sessions search-expires,ai-services outside-service-unknown",
};
const outsideService = {
  "processing no-outside-service":
    "processing outside-service,processing outside-service-rules,processing no-advertising",
  "test-records ordinary-record-anyway":
    "test-records ordinary-record-anyway,test-records sent-outside-anyway",
  "sessions search-expires": [
    "sessions search-expires",
    "ai-services what-goes-outside",
    "ai-services outside-without-address",
    "ai-services rules-of-the-service",
  ].join(),
};
const entryMissing = {
  // Without the check of visitors there is no cookie.
  "connection cookies-for-access": "",
  "test-records one-shared-search": "",
  "cookies check-only-in-memory": "cookies kept-in-the-browser",
  "quotas counters-without-address": "",
  "abuse-audit blocks-only-in-memory": "",
  "country-counts country-totals-only": "",
};
const units = { zh: "單位換算", en: "Unit converter" };
const places = { zh: "郵遞區號", en: "Postcodes" };
const answersOfAgents = {
  "records masked-before-saving":
    "records masked-before-saving,records answers-of-agents",
};
const nothingKnown = {
  instead: {
    ...originalsKept,
    ...addressesKept,
    ...countriesUnknown,
    ...servicesUnknown,
    "essentials operator": "",
    "deletion deletion-on-request": "",
    "test-records delete-by-mail": "test-records delete-without-address",
  },
  unknown: 4,
};

type Site = {
  answer: Partial<TracePolicy> | null;
  /** What stands in the place of a promise, or "" if nothing does. */
  instead?: Record<string, string>;
  unknown?: number;
};
const sites: Record<string, Site> = {
  "with the usual settings": { answer: {} },
  "that keeps the original words": {
    answer: { records: { ...records, raw_questions: true } },
    instead: originalsKept,
  },
  "that keeps addresses": {
    answer: { records: { ...records, addresses: true } },
    instead: addressesKept,
  },
  "that counts no countries": {
    answer: {
      records: { ...records, monitoring: { ...monitoring, countries: false } },
    },
    instead: { "country-counts country-totals-only": "" },
  },
  "that keeps addresses and counts no countries": {
    answer: {
      records: {
        ...records,
        addresses: true,
        monitoring: { ...monitoring, countries: false },
      },
    },
    instead: { ...addressesKept, "country-counts country-totals-only": "" },
  },
  "without monitoring": {
    answer: { records: { ...records, monitoring: null } },
    instead: {
      "metrics metrics-without-persons": "",
      "country-counts country-totals-only": "",
    },
  },
  "whose monitoring wrote a wrong number": {
    answer: {
      records: { ...records, monitoring: { ...monitoring, access_days: 0 } },
    },
    ...nothingKnown,
  },
  "that doesn’t know its monitoring": {
    answer: { records: { ...records, monitoring: undefined } },
    instead: countriesUnknown,
    unknown: 2,
  },
  "without an operator": {
    answer: {
      operator: undefined,
      available: false,
      unavailable_reason: "deletion_contact_missing",
    },
    instead: {
      "essentials operator": "",
      "test-records ordinary-record-anyway":
        "test-records sharing-is-off,test-records ordinary-record-anyway",
      "test-records delete-by-mail": "test-records delete-without-address",
    },
  },
  "whose answers come from outside": {
    answer: { ai_services: { answer: "Example Models", scope: null } },
    instead: outsideService,
  },
  "whose summary comes from outside": {
    answer: {
      ai_services: { answer: null, scope: null, summary: "Example Models" },
    },
    instead: outsideService,
  },
  "whose questions are checked outside": {
    answer: { ai_services: { answer: null, scope: "Example Models" } },
    instead: outsideService,
  },
  "that has all features": { answer: { features } },
  "without a summary": { answer: withoutSummary },
  "without a public entry": {
    answer: withoutEntry,
    instead: {
      ...entryMissing,
      "connection address-not-kept": "",
    },
  },
  "that has closed its public entry": {
    answer: { ...withoutEntry, records: { ...records, addresses: true } },
    instead: { ...addressesKept, ...entryMissing },
  },
  "where nobody can share a search": {
    answer: withoutSharing,
    instead: {
      "deletion shared-record-can-go": "",
      "test-records ordinary-record-anyway": "",
      "test-records one-shared-search": "",
      "test-records shared-record-deleted-when-over": "",
      "test-records delete-while-active": "",
      "test-records delete-by-mail": "",
    },
  },
  "that can’t offer to share a search now": {
    answer: { ...withoutSharing, features },
    instead: {
      "test-records ordinary-record-anyway":
        "test-records sharing-is-off,test-records ordinary-record-anyway",
    },
  },
  "whose agents use only services of its own": {
    answer: { agents: [{ title: units, providers: [] }] },
    instead: answersOfAgents,
  },
  "whose agents use a service outside": {
    answer: { agents: [{ title: units, providers: ["Example Maps"] }] },
    instead: { ...outsideService, ...answersOfAgents },
  },
  "that knows only the services of its agents": {
    answer: {
      ai_services: undefined,
      agents: [{ title: units, providers: ["Example Maps"] }],
    },
    instead: {
      ...outsideService,
      ...answersOfAgents,
      "processing no-outside-service": `processing outside-service-unknown,${outsideService["processing no-outside-service"]}`,
      "sessions search-expires": outsideService[
        "sessions search-expires"
      ].replace(
        "search-expires",
        "search-expires,ai-services outside-service-unknown",
      ),
    },
    unknown: 2,
  },
  "that doesn’t know who answers": {
    answer: { ai_services: undefined },
    instead: servicesUnknown,
    unknown: 2,
  },
  "that doesn’t answer": {
    answer: null,
    ...nothingKnown,
  },
};

async function openPage(
  page: Page,
  answer: Partial<TracePolicy> | null,
  locale: string,
) {
  await page.route("**/trace-policy.json", (route) =>
    answer
      ? route.fulfill({ json: { ...policy, ...answer } })
      : route.fulfill({ status: 503, json: {} }),
  );
  // In print, each part of the page is visible.
  await page.emulateMedia({ media: "print" });
  await page.goto(`/privacy?lang=${locale}`);
  await expect(page.locator("h2#all-data")).toBeVisible();
}

for (const locale of locales)
  test(`literal searches stay on the site in ${locale}`, async ({ page }) => {
    await openPage(
      page,
      {
        ...withoutSharing,
        ai_services: undefined,
        features: {
          ...withoutSharing.features,
          literal_search: true,
          ai_summary: false,
        },
      },
      locale,
    );
    await expect(
      page.locator('[data-promise="no-outside-service"]'),
    ).toBeVisible();
    await expect(
      page.locator('[data-promise="distress-left-out"]'),
    ).toHaveCount(0);
    await expect(page.locator("h2#ai-services")).toHaveCount(0);
    // The record leaves out the typed words, and so an address among them.
    await expect(
      page.locator('[data-promise="records-without-account"]'),
    ).not.toContainText(/type an IP address|輸入 IP 位址/);
  });

/** Read the rows of the only table in a section. */
const cells = (page: Page, section: string) =>
  page
    .locator(`section[aria-labelledby="${section}"] tbody tr`)
    .evaluateAll((rows) =>
      rows.map((row) => [...row.children].map((cell) => cell.textContent)),
    );

for (const [site, { answer, instead = {}, unknown = 0 }] of Object.entries(
  sites,
))
  for (const locale of locales)
    test(`the promises are right for a site ${site} in ${locale}`, async ({
      page,
    }) => {
      await openPage(page, answer, locale);
      const shown = await page
        .locator("[data-promise]:visible")
        .evaluateAll((elements) =>
          elements.map((element) => {
            const section = element.closest("section");
            const place = section?.getAttribute("aria-labelledby");
            return `${place} ${element.getAttribute("data-promise")}`;
          }),
        );
      const expected = promises
        .flatMap((promise) => (instead[promise] ?? promise).split(","))
        .filter(Boolean);
      expect(shown).toEqual(expected);
      await expect(page.locator('[data-value="unknown"]')).toHaveCount(unknown);
      const mails = expected.includes("test-records delete-by-mail") ? 3 : 2;
      await expect(page.locator('a[href^="mailto:"]')).toHaveCount(
        expected.includes("essentials operator") ? mails : 0,
      );
      const lost = await page
        .locator('main a[href^="#"]')
        .evaluateAll((links) =>
          links
            .map((link) => link.getAttribute("href") ?? "")
            .filter((address) => !document.querySelector(address)),
        );
      expect(lost).toEqual([]);
    });

for (const locale of locales) {
  test(`the page says which copies survive and who can link them in ${locale}`, async ({
    page,
  }) => {
    const words =
      locale === "en"
        ? {
            "originals-kept":
              "original words of your questions, without masking anything",
            "masked-and-original-kept":
              "also keeps the original words of the question",
            "records-can-lead-to-address":
              "connection logs can lead from them to an IP address",
            "address-kept": "a search can be traced back to an IP address",
            "logs-without-questions":
              "no full address of a page, question or cookie",
            "country-totals-beside-addresses":
              "the address itself stays in the connection logs",
            "deletion-on-request": "within 30 days",
            "sent-outside-anyway": "that deletes nothing there",
            "ordinary-record-anyway": "Whether you opt in or not",
            "one-shared-search": "one search every 24 hours",
            "deleted-early":
              "A second copy of the search records and connection logs",
            "last-log-file":
              "A file that is still in use has no fixed age limit",
            "log-files-by-size": "up to 3 files of 10 MiB",
            "metrics-without-persons":
              "no questions, IP addresses or visitor codes",
          }
        : {
            "originals-kept": "保存提問的原文，不會遮蔽任何內容",
            "masked-and-original-kept": "提問遮蔽前的原文也會保存",
            "records-can-lead-to-address": "可以透過連線紀錄查到 IP 位址",
            "address-kept": "可以查出某次搜尋來自哪個 IP 位址",
            "logs-without-questions": "不包含完整網址、提問和 Cookie",
            "country-totals-beside-addresses": "IP 位址仍保存在連線紀錄中",
            "deletion-on-request": "30 天內",
            "sent-outside-anyway": "不會一併刪除對方保存的內容",
            "ordinary-record-anyway":
              "不論是否勾選，網站都會保存一般的搜尋紀錄",
            "one-shared-search": "24 小時只能提供一次",
            "deleted-early": "搜尋紀錄和連線紀錄另有一份留在產生紀錄的服務中",
            "last-log-file": "使用中的檔案沒有固定的天數上限",
            "log-files-by-size": "最多保留 3 個檔案，每個 10 MiB",
            "metrics-without-persons": "不包含提問、IP 位址和訪客代碼",
          };
    await openPage(
      page,
      {
        records: { ...records, raw_questions: true, addresses: true },
        ai_services: { answer: "Example Models", scope: null },
      },
      locale,
    );
    for (const [name, text] of Object.entries(words))
      await expect
        .soft(page.locator(`[data-promise="${name}"]`))
        .toContainText(text);
    await expect(
      page.locator('[data-promise="deletion-on-request"]'),
    ).not.toContainText(/no IP address|不包含帳號或 IP/);
  });

  const expired = locale === "en" ? "the search has ended" : "搜尋到期時";
  const request = locale === "en" ? "request IDs" : "請求編號";
  const storage =
    locale === "en"
      ? {
          memory:
            "the website keeps it in memory until it expires " +
            "or the website restarts.",
          redis: "Your search is in a private database, called Redis.",
          cache:
            "The search API also keeps translations and scores " +
            "in memory for a while.",
        }
      : {
          memory:
            "網站會將這次搜尋暫存在記憶體中，直到搜尋到期或網站重新啟動。",
          redis: "你的搜尋暫存在不對外開放的 Redis 資料庫中。",
          cache: "搜尋 API 也會在記憶體中暫存譯文和評分。",
        };

  test(`the usual privacy promises and tables in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, {}, locale);
    await test.step("Entry limits and exclusions", async () => {
      const words =
        locale === "en"
          ? {
              "check-only-in-memory": "never written to disk",
              "counters-without-address":
                "first 24 bits for IPv4, and the first 48 bits for IPv6",
              "blocks-only-in-memory": "held only in memory",
              "country-totals-only": "then discards the address",
              "last-log-file": "until the container is replaced or removed",
            }
          : {
              "check-only-in-memory": "不會寫入磁碟",
              "counters-without-address":
                "IPv4 取前 24 位元，IPv6 取前 48 位元",
              "blocks-only-in-memory": "只存放在記憶體",
              "country-totals-only": "隨即丟棄 IP 位址",
              "last-log-file": "最後一個檔案會留到容器被替換或移除為止",
            };
      for (const [name, text] of Object.entries(words))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toContainText(text);
      for (const [name, amount] of Object.entries({
        checkMinutes: 30,
        sourceKeyHours: 24,
        abuseCountMinutes: 3,
        abuseSampleMinutes: 2,
        logFileHours: 24,
      }))
        await expect(
          page.locator(`[data-value="limits.${name}"]`).first(),
        ).toContainText(String(amount));
    });

    await test.step("Search records and shared searches", async () => {
      const events = await cells(page, "search-events");
      const contents =
        locale === "en"
          ? [
              "The masked question and the filters",
              "How many of its sentences",
              "Your earlier choice",
            ]
          : [
              "遮蔽後的提問和套用的條件",
              "保留、改用目錄資訊和刪去的句數",
              "原本的選項",
            ];
      expect(events).toHaveLength(contents.length);
      for (const [index, text] of contents.entries())
        expect(events[index][1]).toContain(text);
      const details =
        locale === "en"
          ? {
              sessions: [
                "at most five",
                "New search",
                "deleting a shared record",
              ],
              "test-records": [
                "Your results are the same",
                "only to the next search",
                "up to 100",
              ],
              "access-logs": [
                "the ID that the request had " + "in another service",
              ],
              "country-counts": ["can’t tell how many visitors"],
              "source-logs": ["separate machine", "replaced by size"],
            }
          : {
              sessions: ["最多五次", "新搜尋", "刪除自願提供的紀錄"],
              "test-records": [
                "搜尋結果都相同",
                "只適用於接下來的一次搜尋",
                "100",
              ],
              "access-logs": ["請求轉送到其他服務時的編號"],
              "country-counts": ["無法用來推算訪客人數"],
              "source-logs": ["另外的主機", "依大小更換"],
            };
      for (const [id, texts] of Object.entries(details))
        for (const text of texts)
          await expect
            .soft(page.locator(`section[aria-labelledby="${id}"]`))
            .toContainText(text);
    });

    await test.step("Readers of each copy", async () => {
      const rows = await cells(page, "all-data");
      const readers =
        locale === "en"
          ? [
              "People who maintain the site and its servers",
              "You, and maintainers with access to the storage of the server",
              "Whoever has the link",
              "Maintainers with permission",
              "You, and maintainers who manage the server",
              "Maintainers with access to the counters",
              "Maintainers and designated incident responders",
              "Maintainers and designated incident responders",
              "Maintainers with access to the monitoring",
              "Maintainers with access to the monitoring",
            ]
          : [
              "網站維護者和系統管理人員",
              "你自己，以及可以存取伺服器儲存空間的維護者",
              "取得連結的人",
              "獲准的維護者",
              "你自己，以及管理伺服器的維護者",
              "可以存取次數資料的維護者",
              "維護者和指定的事件處理人員",
              "維護者和指定的事件處理人員",
              "可以使用監控系統的維護者",
              "可以使用監控系統的維護者",
            ];
      expect(rows.map((row) => row[2])).toEqual(readers);
    });

    await test.step("Browser storage and the resend limit", async () => {
      const browser = await cells(page, "cookies");
      const expiry =
        locale === "en"
          ? [
              "30 minutes",
              "24 hours",
              "1 minute at most",
              "24 hours at most",
              "Until you clear it",
              "Until you close the tab. The tab deletes the details of the " +
                "request when it shows the complete reply, " +
                "when you start a new " +
                "search, when you give up loading, or when the search has " +
                "ended. It deletes the key and the time once you are back " +
                "and the search has loaded.",
              "Until you return to the search page or close the tab",
              "Valid for 2 minutes. Removed when it is used, " +
                "or when the next one is made.",
            ]
          : [
              "30 分鐘",
              "24 小時",
              "最長 1 分鐘",
              "最長 24 小時",
              "到你清除為止",
              "到你關閉分頁為止。顯示完整的回覆、你開始新搜尋、你放棄載入，或搜尋到期時，" +
                "分頁會刪除請求的資料。你回到搜尋頁並載入搜尋後，也會刪除憑證和到期時間。",
              "返回搜尋頁時清除，或到你關閉分頁為止",
              "有效 2 分鐘，在使用後或下次建立標記時移除",
            ];
      expect(browser.map((row) => row[2])).toEqual(expiry);
      expect(browser[5].join(" ")).toContain(
        locale === "en" ? "or switch away from it" : "切換到其他畫面",
      );
      expect(browser[5].join(" ")).toContain(request);
      expect(browser[5].join(" ")).toContain(
        locale === "en" ? "result limit" : "結果筆數上限",
      );
      expect(browser[5].join(" ")).toContain(expired);
    });

    await test.step("the default search storage", async () => {
      const details = page.locator('section[aria-labelledby="sessions"]');
      await expect(details).toContainText(storage.memory);
      await expect(details).toContainText(storage.cache);
    });

    await test.step("Exact wording of the promises", async () => {
      for (const [name, words] of Object.entries(promisedWords[locale]))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toHaveText(words);
    });
  });

  test(`unknown settings do not promise protection in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, null, locale);
    await expect(
      page.locator('[data-promise="originals-kept"]'),
    ).not.toContainText(/also keep|也會保存/);
    await expect(
      page.locator('[data-promise="address-kept"]'),
    ).not.toContainText(/also keep|也會保存/);
    await expect(
      page.locator('[data-promise="country-counts-unknown"]'),
    ).toContainText(locale === "en" ? "can’t show" : "無法顯示");
    await expect(
      page.locator('[data-promise="outside-service-unknown"]').first(),
    ).toContainText(locale === "en" ? "can’t show" : "無法顯示");
    await expect(
      page.locator('[data-promise="delete-without-address"]'),
    ).toContainText(locale === "en" ? "record ID" : "紀錄編號");
  });

  test(`a service outside is named with what it gets in ${locale}`, async ({
    page,
  }) => {
    for (const site of wordsWithService[locale]) {
      const { answer = null, scope = null, words, rows, total } = site;
      const summary = "summary" in site ? { summary: site.summary } : {};
      const asked = { answer, scope, ...summary };
      await openPage(page, { ai_services: asked }, locale);
      for (const [name, text] of Object.entries(words))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toHaveText(text);
      const expected = rows.map(([work, provider]) => {
        const [purpose, sent] =
          wordsOfWork[locale][work as keyof (typeof wordsOfWork)["en"]];
        return [purpose, provider, sent];
      });
      expect.soft(await cells(page, "ai-services")).toEqual(expected);
      expect.soft(await cells(page, "all-data")).toContainEqual(total);
    }
  });

  test(`the page says who gets data from which agent in ${locale}`, async ({
    page,
  }) => {
    for (const site of wordsWithAgents[locale]) {
      const { answer, providers, words, rows } = site;
      const models = answer === undefined ? answer : { answer, scope: null };
      const agents = [units, places].map((title, index) => ({
        title,
        providers: providers[index],
      }));
      await openPage(page, { ai_services: models, agents }, locale);
      for (const [name, text] of Object.entries(words))
        await expect
          .soft(page.locator(`[data-promise="${name}"]`))
          .toHaveText(text);
      expect.soft(await cells(page, "ai-services")).toEqual(rows);
    }
  });

  test(`a site without monitoring claims nothing about it in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, { records: { ...records, monitoring: null } }, locale);
    await expect(page.locator('[data-value^="days."]')).toHaveCount(0);
    await expect(page.locator("main")).not.toContainText(
      /Loki|Prometheus|monitoring|dashboard|statistics|get a notice|監控|統計|集中保存|通知維護者/i,
    );
  });

  test(`a site without a summary doesn’t speak of one in ${locale}`, async ({
    page,
  }) => {
    // The consent stays as people read it: its words have a version.
    const others = page.locator(
      'section:not([aria-labelledby="test-records"])',
    );
    for (const [answer, summary] of [
      [null, null],
      ["Example Models", "Example Models"],
      ["Example Models", "Other Models"],
      [null, "Other Models"],
    ]) {
      const services = { answer, scope: null, summary };
      await openPage(
        page,
        { ...withoutSummary, ai_services: services },
        locale,
      );
      const texts = (await others.allInnerTexts()).join();
      expect(texts).not.toMatch(/AI summary|AI 摘要|Other Models/);
      const { question } = wordsOfWork[locale];
      expect(await cells(page, "ai-services")).toEqual(
        answer ? [[question[0], answer, question[1]]] : [],
      );
    }
  });

  test(`a site without shared searches doesn’t speak of them in ${locale}`, async ({
    page,
  }) => {
    await openPage(page, withoutSharing, locale);
    await test.step("only ordinary searches use Redis", async () => {
      const details = page.locator('section[aria-labelledby="sessions"]');
      await expect(details).toContainText(storage.redis);
      await expect(details).not.toContainText(storage.memory);
      await expect(details).toContainText(storage.cache);
    });
    const texts = [
      await page.locator("main").innerText(),
      ...(await page.locator(".page-card section").allTextContents()),
    ].join();
    expect(texts).toContain(locale === "en" ? "Redis" : "搜尋的編號。");
    expect(texts).not.toMatch(
      /Help improve search|shared? (a )?record|share (a|one) search|agree|opt in|協助改進|提供(搜尋)?紀錄|自願|同意/i,
    );
  });

  test(`without a public entry, the page speaks of no check in ${locale}`, async ({
    page,
  }) => {
    const unwatched = { records: { ...records, monitoring: null } };
    await openPage(page, { ...withoutEntry, ...unwatched }, locale);
    const others = page.locator(
      'section:not([aria-labelledby="test-records"])',
    );
    expect((await others.allInnerTexts()).join()).not.toMatch(
      /human|check|visitor code|network code|block|驗證|封鎖|訪客代碼|網路代碼|提問次數/i,
    );
  });

  test(`only a public entry keeps codes with a search in ${locale}`, async ({
    page,
  }) => {
    const words =
      locale === "en"
        ? "It adds a visitor code and a network code"
        : "另有訪客代碼和網路代碼";
    for (const [state, count] of [
      [{ features }, 1],
      [withoutEntry, 0],
    ] as const) {
      await openPage(page, state, locale);
      const stored = page.locator('section[aria-labelledby="sessions"]');
      await expect(stored).toContainText("Redis");
      await expect(stored.filter({ hasText: words })).toHaveCount(count);
    }
  });

  test(`agents bring no words about what the site lacks in ${locale}`, async ({
    page,
  }) => {
    const nothing = Object.fromEntries(
      Object.keys(features).map((name) => [name, false]),
    ) as typeof features;
    const here = { answer: null, scope: null };
    const outside = { answer: "Example Models", scope: null };
    for (const [ai_services, providers] of [
      [here, []],
      [here, ["Example Maps"]],
      [outside, ["Example Models", "Example Maps"]],
      [undefined, ["Example Maps"]],
    ] as const) {
      const agents = [{ title: units, providers: [...providers] }];
      const lacks = {
        features: nothing,
        records: { ...records, monitoring: null },
      };
      await openPage(page, { ...lacks, ai_services, agents }, locale);
      const text = (await page.locator("main").textContent()) ?? "";
      expect(text).toContain(units[locale === "en" ? "en" : "zh"]);
      expect(text).not.toMatch(
        /summary|share|agree|opt in|human|check|block|AI 摘要|提供紀錄|自願|同意|驗證|封鎖/i,
      );
    }
  });

  test(`only the public entry fills the central connection logs in ${locale}`, async ({
    page,
  }) => {
    const period = page.locator('[data-value="days.access"]');
    await openPage(page, withoutEntry, locale);
    await test.step("browser storage without a public entry", async () => {
      await expect(
        page.locator('[data-promise="kept-in-the-browser"]'),
      ).toContainText(expired);
      await expect(
        page.locator('[data-promise="kept-in-the-browser"]'),
      ).toContainText(request);
      await expect(
        page.locator('[data-promise="kept-in-the-browser"]'),
      ).toContainText(
        locale === "en"
          ? "When you leave or reload the search page"
          : "你離開、重新整理搜尋頁，或切換到其他畫面時",
      );
    });

    await expect(period).toHaveCount(0);
    const { row, words } = {
      en: { row: "Connection logs", words: "see Log files of the services" },
      "zh-TW": { row: "連線紀錄", words: "見服務的紀錄檔" },
    }[locale];
    const logs = (await cells(page, "all-data")).find(([name]) => name === row);
    expect(logs?.[1]).toBe(words);
    // Those with addresses stay for their time after the entry was closed.
    const before = { records: { ...records, addresses: true } };
    await openPage(page, { ...withoutEntry, ...before }, locale);
    await expect(period).toHaveCount(3);
  });

  test(`the periods are those of the site in ${locale}`, async ({ page }) => {
    const days = { questions_days: 200, access_days: 60, metrics_days: 730 };
    await openPage(
      page,
      { records: { ...records, monitoring: { ...monitoring, ...days } } },
      locale,
    );
    const texts = async (name: string) => [
      ...new Set(
        await page.locator(`[data-value="${name}"]`).allTextContents(),
      ),
    ];
    const expected =
      locale === "en"
        ? {
            "days.questions": ["200 days"],
            "days.access": ["2 months", "2 months (60 days)"],
            "days.metrics": ["2 years", "2 years (730 days)"],
            sharedRecordDays: ["3 days"],
          }
        : {
            "days.questions": ["200 天"],
            "days.access": ["2 個月", "2 個月，即 60 天"],
            "days.metrics": ["2 年", "2 年，即 730 天"],
            sharedRecordDays: ["3 天"],
          };
    for (const [name, values] of Object.entries(expected))
      expect(await texts(name), name).toEqual(values);
  });

  test(`an open page follows changes of provider in ${locale}`, async ({
    page,
  }) => {
    await page.clock.install();
    const outside = { answer: "Example Models", scope: null };
    let services: TracePolicy["ai_services"] = outside;
    await page.route("**/trace-policy.json", (route) =>
      route.fulfill({ json: { ...policy, ai_services: services } }),
    );
    await page.goto(`/privacy?lang=${locale}`);
    const provider = page.getByText("Example Models").first();
    await expect(provider).toBeAttached();
    services = { answer: null, scope: null };
    await page.clock.fastForward(60_000);
    await expect(provider).toHaveCount(0);
    services = outside;
    await page.evaluate(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    await expect(provider).toBeAttached();
  });

  test(`a late answer still fills in the page in ${locale}`, async ({
    page,
  }) => {
    let answer = () => {};
    const answered = new Promise<void>((resolve) => (answer = resolve));
    await page.route("**/trace-policy.json", async (route) => {
      await answered;
      await route.fulfill({ json: policy });
    });
    await page.goto(`/privacy?lang=${locale}`);
    await expect(page.locator('[data-value="unknown"]').first()).toBeVisible();
    answer();
    await expect(page.locator('[data-value="unknown"]')).toHaveCount(0);
    await expect(page.locator('[data-promise="operator"]')).toBeVisible();
  });
}

test("a number of days is named in the longest unit that fits", () => {
  const names = [30, 180, 200, 365, 395, 400, 730].map((days) => {
    const { amount, unit } = periodOfDays(days);
    return `${amount} ${unit}`;
  });
  expect(names).toEqual([
    "1 month",
    "6 month",
    "200 day",
    "1 year",
    "13 month",
    "400 day",
    "2 year",
  ]);
});
