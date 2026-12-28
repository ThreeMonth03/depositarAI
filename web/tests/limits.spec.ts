import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { inUnit } from "../src/duration";
import limits from "../src/generated/limits";
import en from "../src/locale-en";
import zhTW from "../src/locale-zh-tw";

test("both expiry notices use the warning interval", () => {
  const original = limits.searchWarningSeconds;
  try {
    limits.searchWarningSeconds = 300;
    expect.soft(en("", "").resultsExpiring).toContain("5 minutes");
    expect(zhTW("", "").resultsExpiring).toContain("5 分鐘");
  } finally {
    limits.searchWarningSeconds = original;
  }
});

type Limit = keyof typeof limits;

const names = Object.keys(limits) as Limit[];
// No two limits have the same number, so each one is found where it belongs.
const changed = Object.fromEntries(
  names.map((name, index) => [name, 41 + index]),
) as Record<Limit, number>;

const shown: Record<string, Limit[]> = {
  "/help": ["searchMinutes", "searchExtensions", "searchQuestions"],
  "/privacy": [
    "searchExtensions",
    "searchMinutes",
    "replyMinutes",
    "resendMinutes",
    "passHours",
    "checkMinutes",
    "referrerMinutes",
    "sharingHours",
    "sharedRecords",
    "sourceKeyHours",
    "abuseSampleMinutes",
    "abuseCountMinutes",
    "abuseBlockMinutes",
    "logFiles",
    "logFileMebibytes",
    "logFileHours",
    "dashboardNoteDays",
    "alarmRecordDays",
  ],
};

/** Serve the program as a build with other numbers in limits.json has it. */
async function changeLimits(page: Page) {
  const found = new Set<string>();
  await page.route("**/assets/*.js", async (route) => {
    const response = await route.fetch();
    const program = await response.text();
    await route.fulfill({
      response,
      body: program.replace(
        new RegExp(`\\b(${names.join("|")}):\\d+`, "g"),
        (_, name: Limit) => {
          found.add(name);
          return `${name}:${changed[name]}`;
        },
      ),
    });
  });
  return found;
}

function written(locale: string, name: Limit) {
  const unit = /(Minute|Hour|Day)s$/.exec(name)?.[1].toLowerCase();
  const value = changed[name];
  if (name === "logFileMebibytes") return `${value} MiB`;
  return unit ? inUnit(locale, value, unit) : String(value);
}

for (const [path, visible] of Object.entries(shown))
  for (const locale of ["zh-TW", "en"])
    test(`${path} follows a changed file of limits in ${locale}`, async ({
      page,
    }) => {
      const found = await changeLimits(page);
      await page.goto(`${path}?lang=${locale}`);
      for (const name of visible) {
        const values = page.locator(`[data-value="limits.${name}"]`);
        await expect(values.first(), name).toBeAttached();
        for (const text of await values.allTextContents())
          expect(text, name).toBe(written(locale, name));
      }
      expect([...found].sort()).toEqual([...names].sort());
    });
