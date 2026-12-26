import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { overviewSources } from "../src/api/turn";
import { getLocale, getMessages, setLocale } from "../src/locale";
import { conditionChanges, resultChips } from "../src/result-conditions";
import { noticeLabels } from "../src/search/notices";
import {
  missingDatasetLink,
  questionForSearch,
  resultSections,
  selectTurns,
  withShownChanges,
} from "../src/search/summary";
import { results, sampleCards } from "./english-fixture";

test("the question follows its search through edits and restores", () => {
  const first = "Could you find measurements of river pollution?";
  const second = "How warm was the river yesterday?";
  const searches = [
    {
      id: "1",
      text: "",
      role: "assistant" as const,
      searchVersion: 1,
      question: first,
      result: results(),
    },
    {
      id: "2",
      text: "",
      role: "assistant" as const,
      searchVersion: 2,
      question: second,
      result: results(),
    },
  ];
  expect(questionForSearch(searches, { text: "Only in May" })).toBe(
    "Only in May",
  );
  expect(
    questionForSearch(searches, {
      text: "Remove CSV",
      edit: { op: "remove", id: "id" },
    }),
  ).toBe(second);
  expect(
    questionForSearch(searches, {
      text: "Load more",
      edit: { op: "repeat" },
    }),
  ).toBe(second);
  const restore = {
    text: "Go back",
    edit: { op: "restore" as const, version: 1 },
  };
  expect(questionForSearch(searches, restore)).toBe(first);
  expect(questionForSearch([searches[1]], restore)).toBeUndefined();
});

test("an empty unscored list makes no claim about relevance", () => {
  const search = results({
    cards: [],
    relevant_count: null,
    applied_conditions: null,
  }).search!;
  expect(resultSections(search).label).toBe(
    getMessages().resultCountGeneral(0),
  );
  expect(resultSections({ ...search, relevant_count: 0 }).label).toBe(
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
      expect(sections.checkFailed).toBe(true);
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

test("a missing dataset report carries only the catalog version", () => {
  const data_version = "data-" + "a".repeat(24);
  const email = ["help+data", "example.test"].join("@");
  const weak = { ...results({ data_version, relevant_count: 0 }).search! };
  const empty = { ...weak, cards: [], relevant_count: null };
  for (const list of [empty, weak]) {
    const link = missingDatasetLink(list, email);
    expect(link).toBeDefined();
    const url = new URL(link!);
    expect(url.protocol).toBe("mailto:");
    expect(decodeURIComponent(url.pathname)).toBe(email);
    expect([...url.searchParams]).toEqual([
      ["subject", getMessages().missingDatasetSubject],
      ["body", getMessages().catalogVersion(data_version)],
    ]);
  }
  expect(missingDatasetLink(weak, undefined)).toBeUndefined();
  for (const warning of [
    "file_browse_verification_unavailable",
    "condition_filter_unavailable",
  ] as const) {
    expect(
      missingDatasetLink({ ...empty, warnings: [warning] }, email),
    ).toBeUndefined();
  }
  expect(
    missingDatasetLink(weak, ["a", "example.test?bcc=x"].join("@")),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, data_version: undefined }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, data_version: "private" }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, relevant_count: 1 }, email),
  ).toBeUndefined();
  expect(
    missingDatasetLink({ ...weak, relevant_count: null }, email),
  ).toBeUndefined();
});

test("only loading more keeps the changes from the last search", () => {
  const empty = { time: null, formats: null };
  const changes = {
    added: { ...empty, time: { start: "2024", end: "2024" } },
    kept: empty,
    removed: empty,
  };
  const result: TurnResult = {
    status: "ok",
    state: { ...empty, topic: "rain" },
    message: { text: "" },
    timing_ms: { total: 1 },
    notices: [],
    search: { cards: [], relevant_count: null, warnings: [] },
  };
  const messages = [
    { result: { ...result, changes } },
    { result: { ...result, status: "rejected" as const, search: null } },
  ];
  expect(withShownChanges(result, messages, { op: "repeat" }).changes).toEqual(
    changes,
  );
  expect(withShownChanges(result, messages).changes).toBeUndefined();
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
    expect(resultSummary(search)).toBe(
      "No results match these filters. Try removing a filter.",
    );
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

test("the disclosure counts groups across hidden sections", () => {
  const cards = sampleCards(5);
  cards[1].condition_status = "unknown";
  cards[2].presentation = cards[3].presentation = {
    duplicate_key: "a".repeat(64),
  };
  const search = results({ cards, relevant_count: 2 }).search!;
  const sections = resultSections(search);
  expect(sections.primary).toEqual([0]);
  expect(sections.pending).toEqual([1]);
  expect(sections.weaker).toEqual([2, 4]);
  expect(sections.moreCount).toBe(3);
});

test("views share one grouping and keep distinct newest turns", () => {
  const cards = sampleCards(3);
  let visits = 0;
  const presentation = cards[0].presentation;
  Object.defineProperty(cards[0], "presentation", {
    get() {
      visits++;
      return presentation;
    },
  });
  const result = results({ cards, relevant_count: 1 });
  result.comparison_visible_count = 2;
  const first = {
    id: "1",
    text: "",
    role: "assistant" as const,
    result,
    overview: { state: "ready" as const, sentences: [] },
  };
  const second = {
    ...first,
    id: "2",
    result: results({ cards, relevant_count: 1 }),
    overview: { state: "loading" as const },
  };
  const reply = { id: "3", text: "Reply", role: "assistant" as const };
  const latest = { id: "4", text: "Next", role: "user" as const };
  const messages = [first, second, reply, latest];
  const view = selectTurns(messages, new Set(["1"]));
  expect(visits).toBe(2);
  expect(view.latest).toBe(latest);
  expect(view.conditionTurn).toBe(reply);
  expect(view.latestResult).toBe(second);
  expect(view.results.get("1")).toMatchObject({
    showNote: true,
    announce: false,
    canRetry: false,
  });
  expect(view.results.get("2")).toMatchObject({
    showNote: false,
    announce: false,
    canRetry: false,
  });
  const sections = view.results.get("1")!.sections;
  expect(sections.primary).toEqual([0, 1]);
  expect(sections.countLabel).toBe("2 " + getMessages().resultCountGeneral(2));
  expect(view.results.get("2")!.sections.primary).toEqual([0]);
  const expanded = { ...second, expandedResults: "added" as const };
  expect(
    selectTurns([first, expanded], new Set(["1"])).results.get("1"),
  ).toMatchObject({ replaced: true, showNote: false });
  expect(selectTurns(messages).results.get("1")?.showNote).toBe(false);
  const ready = { ...second, overview: first.overview };
  const both = selectTurns([first, ready], new Set(["1"]));
  expect(both.results.get("1")?.showNote).toBe(false);
  expect(both.results.get("2")).toMatchObject({
    showNote: true,
    announce: true,
  });
});

test("only the current version can retry a failed summary", () => {
  const first = {
    id: "1",
    role: "assistant" as const,
    text: "",
    result: results(),
    overview: { state: "failed" as const, retry: true, message: "" },
  };
  const second = { ...first, id: "2" };
  const user = { id: "3", role: "user" as const, text: "Next" };
  const view = selectTurns([first, second, user], new Set(["1"]));
  expect(view.results.get("1")?.canRetry).toBe(false);
  expect(view.results.get("2")).toMatchObject({
    canRetry: true,
    announce: false,
    showNote: false,
  });
  expect(selectTurns([first, second]).results.get("2")?.announce).toBe(true);
});

test("only the current list offers a manual summary", () => {
  const first = {
    id: "1",
    role: "assistant" as const,
    text: "",
    result: results(),
    overview: { state: "offered" as const },
  };
  const view = selectTurns([first, { ...first, id: "2" }]);
  expect(view.results.get("1")?.canRetry).toBe(false);
  expect(view.results.get("2")?.canRetry).toBe(true);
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

test("a failed county stays named and removable beside CSV", async () => {
  const place = "county:10002";
  const formats = { mode: "any" as const, include: ["CSV"], exclude: [] };
  const state = { topic: "", place, formats, time: null };
  const result: TurnResult = {
    status: "ok",
    state,
    message: { text: "" },
    timing_ms: {},
    changes: {
      kept: state,
      added: { time: null, formats: null },
      removed: { time: null, formats: null },
    },
    search: {
      cards: [],
      relevant_count: null,
      warnings: ["condition_filter_unavailable"],
      parsed_conditions: state,
      applied_conditions: { time: null, place: null, formats },
    },
  };
  const previous = getLocale();
  try {
    for (const [locale, name] of [
      ["en", "Yilan County"],
      ["zh-TW", "宜蘭縣"],
    ] as const) {
      await setLocale(locale);
      const { chips, appliedCount } = resultChips(result, { place: "p" });
      expect(appliedCount).toBe(1);
      const county = chips.find((chip) => chip.group === "place");
      expect(county?.id).toBe("p");
      const messages = getMessages();
      const label = messages.filtersOmitted(name);
      expect(county?.label()).toBe(label);
      expect(county?.descriptions).toEqual([label]);
      expect(conditionChanges(result)).toContain(label);
      expect(
        noticeLabels(
          [{ kind: "category", value: "place county:10002" }],
          messages,
        ),
      ).toEqual([name]);
    }
  } finally {
    await setLocale(previous);
  }
});

test("summary links belong to visible turns and only their cited ranks", () => {
  const first = {
    id: "first",
    role: "assistant" as const,
    text: "",
    result: results(),
    overview: {
      state: "ready" as const,
      sentences: [
        { text: "Rivers.", sources: [1, 3] },
        { text: "Stations.", sources: [1] },
      ],
    },
  };
  const second = { ...first, id: "second" };
  const closed = selectTurns([first, second]).results;
  expect(closed.get("first")?.summaryLink).toBeUndefined();
  const open = selectTurns([first, second], new Set([first.id])).results;
  expect(open.get("first")?.summaryLink).toEqual({
    href: "#overview-first",
    ranks: new Set([1, 3]),
  });
  expect(open.get("second")?.summaryLink?.href).toBe("#overview-second");
  const waiting = { ...second, overview: { state: "loading" as const } };
  expect(
    selectTurns([waiting]).results.get("second")?.summaryLink,
  ).toBeUndefined();
});
