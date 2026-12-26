import { expect, test } from "@playwright/test";

import type { TurnResult } from "../src/api/endpoints";
import { getMessages } from "../src/locale";
import {
  questionForSearch,
  selectTurns,
  withShownChanges,
} from "../src/search/turn-views";
import { results, sampleCards } from "./english-fixture";

test("only the newest typed question can be edited", () => {
  const first = { id: "1", role: "user" as const, text: "River" };
  const next = { ...first, id: "2", text: "Lake" };
  const filter = {
    ...first,
    id: "3",
    text: "Remove CSV",
    localizedText: () => "Remove CSV",
  };
  const answer = {
    id: "4",
    role: "assistant" as const,
    text: "",
    result: results(),
  };
  const messages = [first, next, filter, answer];
  expect(selectTurns(messages).latestQuestion).toBe(next);
  expect(selectTurns([filter, answer]).latestQuestion).toBeUndefined();
  const refused = {
    ...answer,
    result: { ...answer.result, status: "rejected" as const },
  };
  expect(selectTurns([first, refused]).latestQuestion).toBeUndefined();
});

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

test("views share one grouping and keep distinct newest turns", () => {
  const locale = "en" as const;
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
    overview: { state: "ready" as const, locale, sentences: [] },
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
  expect(sections.shortCount).toBe("2 " + getMessages().resultCountGeneral(2));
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

test("summary links belong to visible turns and only their cited ranks", () => {
  const first = {
    id: "first",
    role: "assistant" as const,
    text: "",
    result: results(),
    overview: {
      state: "ready" as const,
      locale: "en" as const,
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
