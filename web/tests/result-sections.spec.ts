import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { overviewSources } from "../src/api/turn";
import { getLocale, getMessages, setLocale } from "../src/locale";
import { missingDatasetLink } from "../src/search/missing-dataset-link";
import { mapCounts, resultSections } from "../src/search/result-sections";
import { results, sampleCards } from "./english-fixture";

test("the count describes the folded groups in both languages", async () => {
  const previous = getLocale();
  const count = (relevant_count: number) =>
    resultSections(results({ relevant_count }).search!).countLabel;
  try {
    await setLocale("en");
    expect(count(0)).toBe("0 good matches");
    expect(count(2)).toBe("2 good matches, plus 3 that may be related");
    expect(count(4)).toBe("4 good matches, plus 1 that may be related");
    expect(count(5)).toBe("5 good matches");
    await setLocale("zh-TW");
    expect(count(0)).toBe("0 筆相關資料");
    expect(count(2)).toBe("2 筆相關資料，另有 3 筆可能相關");
  } finally {
    await setLocale(previous);
  }
});

test("a district selection counts only confirmed intersections", async () => {
  const previous = getLocale();
  const cards = sampleCards(2);
  cards[0].condition_parts.place = "match";
  cards[1].condition_parts.place = "unknown";
  const search = results({
    cards,
    applied_conditions: {
      time: null,
      formats: null,
      place: "county:65000100",
    },
  }).search!;
  try {
    for (const language of ["en", "zh-TW"] as const) {
      await setLocale(language);
      const text = mapCounts(search, resultSections(search));
      expect(text).toContain("淡水區");
      expect(text).not.toContain("selected city or county");
      expect(text).not.toContain("這個縣市");
    }
  } finally {
    await setLocale(previous);
  }
});

test("reranking alone can leave an empty search incomplete", () => {
  const search = results({
    cards: [],
    warnings: ["rerank_fallback"],
    relevant_count: null,
  }).search!;
  expect(resultSections(search).checkFailed).toBe(true);
  expect(resultSections(search).emptyMessage).toBe(
    getMessages().incompleteSearch,
  );
});

test("a weaker dataset can also have unconfirmed conditions", async () => {
  const cards = sampleCards(3);
  cards[1].condition_status = "unknown";
  cards[1].condition_parts.time = "unknown";
  const search = results({ cards, relevant_count: 1 }).search!;
  const previous = getLocale();
  try {
    await setLocale("en");
    const sections = resultSections(search);
    expect(sections.moreCount).toBe(2);
    expect(sections.moreLabel).toBe("Show 2 more, 1 of which may not match");
    expect(sections.countLabel).toContain("1 of which may not match");
    await setLocale("zh-TW");
    expect(resultSections(search).moreLabel).toBe(
      "看另外 2 筆，其中 1 筆不確定是否符合",
    );
    expect(resultSections(search).countLabel).toContain(
      "其中 1 筆不確定是否符合",
    );
  } finally {
    await setLocale(previous);
  }
});

test("an empty unscored list makes no claim about relevance", () => {
  const search = results({
    cards: [],
    relevant_count: null,
    applied_conditions: null,
  }).search!;
  expect(resultSections(search).suffix).toBe(
    getMessages().resultCountGeneral(0),
  );
  expect(resultSections({ ...search, relevant_count: 0 }).suffix).toBe(
    getMessages().resultCountRelevant(0),
  );
});

test("an empty keyword fallback can be retried with or without filters", async () => {
  const previous = getLocale();
  try {
    await setLocale("en");
    const search = results({
      cards: [],
      relevant_count: null,
      warnings: ["vector_recall_unavailable"],
      data_version: "data-" + "a".repeat(24),
    }).search!;
    const email = ["help", "example.test"].join("@");
    for (const applied_conditions of [search.applied_conditions, null]) {
      const empty = { ...search, applied_conditions };
      const sections = resultSections(empty);
      expect(sections.emptyMessage).toBe(
        "Only the search for words worked this time, and it found nothing. Please try again in a moment.",
      );
      expect(missingDatasetLink(empty, email)).toBeUndefined();
    }
    await setLocale("zh-TW");
    expect(resultSections(search).emptyMessage).toBe(
      "這次只能比對你輸入的字詞，沒有找到資料。請稍後再試一次。",
    );
  } finally {
    await setLocale(previous);
  }
});

test("empty filtered searches distinguish unavailable catalog verification", async () => {
  const search: NonNullable<TurnResult["search"]> = {
    cards: [],
    warnings: [],
    relevant_count: null,
    applied_conditions: {
      place: null,
      time: null,
      formats: { mode: "any", include: ["PDF"], exclude: [] },
    },
  };
  const resultSummary = (value: typeof search) =>
    resultSections(value).emptyMessage;
  const previous = getLocale();
  try {
    await setLocale("en");
    expect(resultSummary(search)).toBe("No results match these filters.");
    expect(resultSummary({ ...search, filter_suggestions: [] })).toBe(
      "No results match these filters. Try other search words.",
    );
    expect(
      resultSummary({
        ...search,
        filter_suggestions: [{ group: "formats_include", count: 3 }],
      }),
    ).toBe("No results match these filters. Try removing a filter.");
    expect(
      resultSummary({
        ...search,
        applied_conditions: {
          place: null,
          time: null,
          formats: null,
          extensions: { mode: "any", include: ["pdf"], exclude: [] },
        },
      }),
    ).toBe(resultSummary(search));
    const unverified = {
      ...search,
      warnings: ["file_browse_verification_unavailable"] as NonNullable<
        TurnResult["search"]
      >["warnings"],
    };
    expect(resultSummary(unverified)).toBe(
      "The catalog check couldn’t finish. Try again in a moment.",
    );
    expect(
      resultSummary({
        ...unverified,
        applied_conditions: null,
        warnings: [...unverified.warnings, "condition_filter_unavailable"],
      }),
    ).toBe(resultSummary(unverified));
    expect(
      resultSummary({
        ...unverified,
        warnings: ["rerank_fallback", ...unverified.warnings],
      }),
    ).toBe(resultSummary(unverified));
    await setLocale("zh-TW");
    expect(resultSummary(unverified)).toBe(
      "暫時無法完成目錄查核，請稍後再試。",
    );
  } finally {
    await setLocale(previous);
  }
});

test("only a complete empty list shows distinct search words", async () => {
  const previous = getLocale();
  const words = {
    your_words: "river study",
    translation: "河川調查",
    translation_unavailable: false,
    also_looked_for: ["stream survey"],
    preferred_place: [],
    missing_phrases: ["river study"],
  };
  const result = results({ cards: [], relevant_count: null });
  const sections = (search_words: typeof words) =>
    resultSections(result.search!, 0, { ...result, search_words });
  try {
    await setLocale("en");
    expect(sections(words).emptyWords).toBe(
      "Searched for “river study” and “河川調查”",
    );
    await setLocale("zh-TW");
    expect(sections(words).emptyWords).toBe(
      "搜尋了「river study」和「河川調查」",
    );
    expect(
      sections({ ...words, translation: words.your_words }).emptyWords,
    ).toBeUndefined();
    expect(
      sections({ ...words, translation_unavailable: true }).emptyWords,
    ).toBeUndefined();
    const folded = results({ relevant_count: 0 });
    expect(
      resultSections(folded.search!, 0, {
        ...folded,
        search_words: words,
      }).emptyWords,
    ).toBeUndefined();
  } finally {
    await setLocale(previous);
  }
});

test("an empty page with uncertain candidates does not rule them out", async () => {
  const previous = getLocale();
  const search = results({
    cards: [],
    relevant_count: null,
    condition_counts: { match: 0, unknown: 1, outside: 0, not_checked: 0 },
  }).search!;
  try {
    await setLocale("en");
    expect(resultSections(search).emptyMessage).toBe(
      "No confirmed matches. 1 dataset may match your filters.",
    );
    await setLocale("zh-TW");
    expect(resultSections(search).emptyMessage).toBe(
      "沒有確認符合條件的資料集，但有 1 筆可能符合。",
    );
    expect(resultSections(search).checkFailed).toBe(false);
    expect(resultSections(search).uncertainEmpty).toBe(true);
    const older = {
      ...search,
      condition_counts: undefined,
      warnings: ["unknown_condition_results_retained" as const],
    };
    expect(resultSections(older).emptyMessage).toBe(
      "沒有確認符合條件的資料集，但有些資料集可能符合。",
    );
    const incomplete = {
      ...search,
      warnings: ["condition_filter_unavailable" as const],
    };
    expect(resultSections(incomplete).emptyMessage).toBe(
      getMessages().incompleteSearch,
    );
  } finally {
    await setLocale(previous);
  }
});

test("the disclosure counts groups across hidden sections", async () => {
  const cards = sampleCards(5);
  cards[1].condition_status = "unknown";
  cards[2].presentation = cards[3].presentation = {
    duplicate_key: "a".repeat(64),
  };
  const search = results({ cards, relevant_count: 2 }).search!;
  const previous = getLocale();
  try {
    await setLocale("zh-TW");
    const sections = resultSections(search);
    expect(sections.primary).toEqual([0]);
    expect(sections.pending).toEqual([1]);
    expect(sections.weaker).toEqual([2, 4]);
    expect(sections.moreCount).toBe(3);
    expect(sections.countLabel).toBe(
      "1 筆相關資料，另有 1 筆不確定是否符合、2 筆與主題較不相關",
    );
    expect(sections.moreLabel).toBe("看另外 3 筆，其中 1 筆不確定是否符合");
  } finally {
    await setLocale(previous);
  }
});

test("a folded list distinguishes uncertain filters from a weak topic", async () => {
  const previous = getLocale();
  const cards = sampleCards(3);
  cards[0].condition_status = "unknown";
  cards[1].condition_status = "unknown";
  const search = results({
    cards,
    relevant_count: 2,
    condition_counts: { match: 1, unknown: 19, outside: 0, not_checked: 0 },
  }).search!;
  try {
    await setLocale("en");
    const mixed = resultSections(search);
    expect(mixed.emptyMessage).toBe("");
    expect(mixed.uncertainEmpty).toBe(false);
    expect(mixed).toMatchObject({ nothingClose: true, moreCount: 3 });
    expect(mixed.farLabel).toBe(getMessages().noCloseMatch(3));
    expect(mixed.pending).toEqual([0, 1]);
    expect(mixed.weaker).toEqual([2]);
    cards[1].condition_status = "match";
    expect(resultSections(search).moreLabel).toBe(
      "Show 2 more, 1 of which may not match",
    );
    cards[2].condition_status = "unknown";
    expect(resultSections(search).moreLabel).toBe(
      "Show 2 more that may not match",
    );
  } finally {
    await setLocale(previous);
  }
});

test("datasets that match every filter are only far from the topic", async () => {
  const previous = getLocale();
  const search = results({
    cards: sampleCards(2),
    relevant_count: 0,
  }).search!;
  try {
    for (const [locale, label, count] of [
      [
        "en",
        "These 2 match your filters, but are further from your topic.",
        "2 datasets match",
      ],
      ["zh-TW", "這 2 筆符合篩選條件，但和主題的關係較遠。", "2 筆符合條件"],
    ] as const) {
      await setLocale(locale);
      const sections = resultSections(search);
      expect(sections.farLabel).toBe(label);
      expect(sections.shortCount).toBe(count);
      // Without a filter, there is nothing that they match.
      const free = { ...search, applied_conditions: null };
      expect(resultSections(free).farLabel).toBe(getMessages().noCloseMatch(2));
    }
  } finally {
    await setLocale(previous);
  }
});

test("an incomplete check cannot claim no match or invite a report", async () => {
  const previous = getLocale();
  const email = ["help", "example.test"].join("@");
  const empty = results({
    cards: [],
    relevant_count: null,
    data_version: "data-" + "a".repeat(24),
  }).search!;
  try {
    for (const locale of ["en", "zh-TW"] as const) {
      await setLocale(locale);
      const m = getMessages();
      expect(resultSections(empty).emptyMessage).toBe(m.noFilteredResults);
      expect(missingDatasetLink(empty, email)).toBeDefined();
      const partial = {
        ...empty,
        warnings: ["condition_filter_unavailable" as const],
      };
      expect(resultSections(partial).emptyMessage).toBe(m.incompleteSearch);
      expect(resultSections(partial).checkFailed).toBe(true);
      const weak = {
        ...empty,
        cards: sampleCards(1),
        relevant_count: 0,
        warnings: ["vector_recall_unavailable" as const],
      };
      expect(missingDatasetLink(weak, email)).toBeUndefined();
      const original = results(empty);
      for (const result of [
        { ...original, status: "degraded" as const },
        {
          ...original,
          search_words: {
            your_words: "water",
            translation: null,
            translation_unavailable: true,
            also_looked_for: [],
            preferred_place: [],
            missing_phrases: [],
          },
        },
      ]) {
        const sections = resultSections(empty, 0, result);
        expect(sections.emptyMessage).toBe(m.incompleteSearch);
        expect(sections.incomplete).toBe(true);
      }
    }
  } finally {
    await setLocale(previous);
  }
});

test("a missing filter blocks overview and explains the browse", async () => {
  const search: NonNullable<TurnResult["search"]> = {
    cards: [],
    warnings: ["condition_filter_unavailable"],
    relevant_count: null,
    parsed_conditions: { time: null, formats: null, place: "county:10002" },
    applied_conditions: null,
  };
  expect(overviewSources({ ...search, relevant_count: 1 })).toBe(0);
  const previous = getLocale();
  try {
    await setLocale("en");
    expect(resultSections(search).emptyMessage).toBe(
      "We can’t apply this filter right now, so there are no results. Please try again.",
    );
    await setLocale("zh-TW");
    expect(resultSections(search).emptyMessage).toBe(
      "目前無法套用這項條件，因此沒有顯示任何結果。請再試一次。",
    );
  } finally {
    await setLocale(previous);
  }
});

test("only a complete or degraded empty search offers other words", () => {
  const empty = results({
    cards: [],
    applied_conditions: null,
    relevant_count: null,
  });
  const offer = (result: TurnResult) =>
    resultSections(result.search!, 0, result).canReword;
  expect(offer(empty)).toBe(true);
  expect(offer({ ...empty, status: "degraded" })).toBe(true);
  expect(
    offer(
      results({
        ...empty.search,
        warnings: ["vector_recall_unavailable"],
      }),
    ),
  ).toBe(false);
});
