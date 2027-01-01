import { readFile } from "node:fs/promises";

import type { Page } from "@playwright/test";
import { expect, test } from "@playwright/test";

import { decodeReply } from "../src/api/decode-replies";
import type { TurnResult } from "../src/api/endpoints";
import { getMessages, getSiteAddress } from "../src/locale";
import { createResultExport } from "../src/search/export";
import {
  manualEdit,
  originalQuestion,
  repeatResult,
  selectTurns,
  undoTarget,
} from "../src/search/turn-views";
import { newSession } from "./access-fixture";
import { searchEnded } from "./ask";
import {
  advance,
  fixture,
  results,
  sampleCards,
  search,
  turnBody,
} from "./english-fixture";
import { sendOverview, sendTurn } from "./fixture-replies";

function listMessage(version: number) {
  return {
    id: String(version),
    role: "assistant" as const,
    text: "",
    result: results(),
    searchVersion: version,
  };
}

test("the question of a restored search has its filters after reload", () => {
  const result = results({
    cards: [],
    filter_suggestions: [],
    applied_conditions: {
      time: null,
      place: null,
      formats: { mode: "any", include: ["CSV"], exclude: [] },
    },
  });
  result.state.topic = '"rain"';
  result.search_words = {
    your_words: "rain",
    translation: null,
    translation_unavailable: false,
    also_looked_for: [],
    preferred_place: [],
    missing_phrases: ["rain"],
  };
  const saved = {
    id: "1",
    role: "assistant" as const,
    text: "",
    searchVersion: 1,
    savedSearch: { state: result.state, version: 1 },
  };
  const edit = { op: "restore" as const, version: 1 };
  const restored = {
    ...listMessage(2),
    result,
    question: originalQuestion([saved], { text: "", edit }),
    editedFilters: manualEdit([saved], edit),
  };
  const view = selectTurns([saved, restored]).results.get("2");
  const { separator } = getMessages().searchWording;
  expect(view?.editQuestion).toBe(`"rain"${separator}CSV`);
  expect(view?.unquotedQuestion).toBe(
    `rain${getMessages().searchWording.separator}CSV`,
  );
});

test("only the typed question can make the topic redundant", () => {
  const named = { ...listMessage(1), question: "ＲＩＶＥＲ water QUALITY" };
  const format = {
    ...listMessage(2),
    question: "CSV only",
    editedFilters: true,
  };
  const edit = { op: "restore" as const, version: 2 };
  const restored = {
    ...listMessage(3),
    question: originalQuestion([named, format], { text: "Go back", edit }),
    editedFilters: manualEdit([named, format], edit),
  };
  const { results: views } = selectTurns([named, format, restored]);
  expect(views.get("1")?.filters.topic).toBe("");
  expect(views.get("3")?.editQuestion).toContain("River water quality");
  expect(views.get("3")?.filters.topic).toBe("River water quality");
});

test("viewing steps through openable messages, even after a version drops", () => {
  const first = listMessage(1);
  const expanded = { ...listMessage(2), expandedResults: "added" as const };
  const empty = { ...listMessage(3), result: results({ cards: [] }) };
  const saved = {
    id: "4",
    role: "assistant" as const,
    text: "",
    searchVersion: 4,
    savedSearch: { state: first.result.state, version: 4 },
  };
  const messages = [
    first,
    expanded,
    empty,
    saved,
    listMessage(5),
    listMessage(6),
  ];
  const closed = selectTurns(messages);
  expect(
    selectTurns([empty, saved, listMessage(6)]).results.get("6")?.previousId,
  ).toBeUndefined();
  expect(closed.results.get("6")?.previousId).toBe("5");
  expect(closed.results.get("5")?.previousId).toBeUndefined();
  const opened = selectTurns(messages, new Set(["1", "2", "5"]));
  expect(opened.results.get("5")).toMatchObject({
    previousId: "2",
    nextId: "6",
  });
  expect(opened.results.get("2")?.nextId).toBe("5");
  expect(opened.results.get("2")?.previousId).toBeUndefined();
  expect(opened.results.get("1")?.nextId).toBeUndefined();
  expect(opened.latestResult).toBe(messages[5]);
});

test("an earlier empty view keeps its own words and drops unavailable offers", () => {
  const first = listMessage(1);
  first.result = results({ cards: [], filter_suggestions: [] });
  first.result.search_words = {
    your_words: "river",
    translation: "河川",
    translation_unavailable: false,
    also_looked_for: [],
    preferred_place: [],
    missing_phrases: [],
  };
  const second = listMessage(2);
  second.result = results({ cards: [], filter_suggestions: [] });
  second.result.search_words = {
    ...first.result.search_words,
    your_words: "birds",
    translation: "鳥類",
  };
  const { results: views } = selectTurns([first, second], new Set(["1"]));
  expect(views.get("1")?.sections.emptyWords).toContain("river");
  expect(views.get("2")?.sections.emptyWords).toContain("birds");
  expect(views.get("2")?.sections.emptyMessage).toBe(
    getMessages().noHelpfulRemoval,
  );
  const restored = {
    ...listMessage(3),
    result: first.result,
    question: first.result.state.topic,
  };
  const again = selectTurns([first, second, restored]).results.get("3");
  expect(again?.sections.emptyWords).toContain("河川");
  expect(again?.sections.emptyMessage).toBe(getMessages().noHelpfulRemoval);
  expect(again?.filters.relaxChoices.choices).toEqual([]);
});

test("only a single reported pair in the original question can be removed", () => {
  const view = (
    question: string,
    missing_phrases: string[],
    result = results({ cards: [], filter_suggestions: [] }),
  ) => {
    const message = {
      ...listMessage(1),
      question,
      result,
    };
    message.result.search_words = {
      your_words: "river study",
      translation: null,
      translation_unavailable: false,
      also_looked_for: [],
      preferred_place: [],
      missing_phrases,
    };
    return selectTurns([message]).results.get("1")?.unquotedQuestion;
  };
  const question = 'Find “river study” from "Water Office" in "CSV"';
  expect(view(question, ["river study"])).toBe(
    'Find river study from "Water Office" in "CSV"',
  );
  expect(view("找「水質」和『河川』", ["河川"])).toBe("找「水質」和河川");
  expect(view('2024"water quality"data', ["water quality"])).toBe(
    "2024 water quality data",
  );
  expect(view("找「水質」資料", ["水質"])).toBe("找水質資料");
  expect(view('Find " rain " data', ["rain"])).toBe("Find  rain  data");
  expect(view(question, [])).toBeUndefined();
  expect(view(question, ["river study", "water"])).toBeUndefined();
  expect(view(question, ["river"])).toBeUndefined();
  expect(
    view('Find "river study" or "river study"', ["river study"]),
  ).toBeUndefined();
  expect(view("Find river study in 'CSV'", ["river study"])).toBeUndefined();
  expect(
    view(question, ["river study"], results({ relevant_count: 0 })),
  ).toBeUndefined();
  const partial = results({ cards: [], warnings: ["rerank_fallback"] });
  expect(view(question, ["river study"], partial)).toBeUndefined();
});

test("undo uses only the preceding committed search across intervening replies", () => {
  const first = listMessage(1);
  const second = listMessage(2);
  const answer = { ...listMessage(3), result: { ...results(), search: null } };
  const changed = listMessage(4);
  changed.result.changes = {
    added: { time: null, formats: changed.result.state.formats },
    removed: { time: null, formats: null },
    kept: { time: null, formats: null },
  };
  const turns = selectTurns([first, second, answer, changed]);
  expect(undoTarget(turns, [1, 2, 4])).toBe(second);
  expect(undoTarget(turns, [1, 4])).toBeUndefined();
  const saved = {
    id: "saved",
    role: "assistant" as const,
    text: "",
    searchVersion: 2,
    savedSearch: { state: second.result.state, version: 2 },
  };
  expect(undoTarget(selectTurns([saved, changed]), [2, 4])).toBe(saved);
  expect(
    undoTarget(selectTurns([...turns.messages, answer]), [1, 2, 4]),
  ).toBeUndefined();
  // The changes start from a search whose answer never reached the page.
  const lost = { id: "lost", role: "assistant" as const, text: "" };
  const gap = selectTurns([first, second, lost, changed]);
  expect(undoTarget(gap, [1, 2, 3, 4])).toBeUndefined();
  const expanded = { ...changed, expandedResults: "updated" as const };
  expect(undoTarget(selectTurns([second, expanded]), [2, 4])).toBeUndefined();
  const unchanged = listMessage(5);
  unchanged.result.changes = {
    ...changed.result.changes,
    added: changed.result.changes.removed,
  };
  expect(undoTarget(selectTurns([second, unchanged]), [2, 5])).toBeUndefined();
});

test("the page decodes a count with cards in both languages", () => {
  for (const text of [
    "58 datasets match: title or description contains “water”.",
    "有 58 筆資料集符合：標題或描述包含「水質」。",
  ]) {
    const result = {
      ...results({
        cards: sampleCards(10),
        relevant_count: null,
        more_relevant: true,
      }),
      followup_notice: { text },
    };
    const reply = decodeReply(turnBody(0, result), newSession);
    expect(reply.result.followup_notice).toEqual({ text });
    expect(reply.result.search?.cards).toHaveLength(10);
    expect(reply.result.search?.more_relevant).toBe(true);
  }
});

test("a count with cards becomes the current list and can be undone", () => {
  const previous = listMessage(1);
  const counted = listMessage(2);
  counted.result = results({ relevant_count: null, more_relevant: true });
  counted.result.followup_notice = { text: "58 datasets match." };
  counted.result.changes = {
    added: { time: null, formats: counted.result.state.formats },
    removed: { time: null, formats: null },
    kept: { time: null, formats: null },
  };
  const turns = selectTurns([previous, counted]);
  expect(turns.results.get(counted.id)?.current).toBe(true);
  expect(turns.results.get(previous.id)?.current).toBe(false);
  expect(undoTarget(turns, [1, 2])).toBe(previous);
  const text = {
    ...listMessage(3),
    result: {
      ...counted.result,
      catalog_count: true as const,
      search: null,
    },
  };
  expect(selectTurns([previous, counted, text]).latestResult).toBe(counted);
});

test("a text count or a dataset answer never offers undo", () => {
  const changed = listMessage(2);
  changed.result.changes = {
    added: { time: null, formats: changed.result.state.formats },
    removed: { time: null, formats: null },
    kept: { time: null, formats: null },
  };
  for (const reply of [
    { catalog_count: true as const, search: null },
    { search: null },
    { comparison_visible_count: 2 },
    { notices: [{ code: "value_not_answered" as const, params: {} }] },
  ]) {
    const message = { ...changed, result: { ...changed.result, ...reply } };
    expect(
      undoTarget(selectTurns([listMessage(1), message]), [1, 2]),
    ).toBeUndefined();
  }
});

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
  expect(originalQuestion(searches, { text: "Only in May" })).toBe(
    "Only in May",
  );
  expect(
    originalQuestion(searches, {
      text: "Remove CSV",
      edit: { op: "remove", id: "id" },
    }),
  ).toBe(second);
  expect(
    originalQuestion(searches, {
      text: "Load more",
      edit: { op: "repeat" },
    }),
  ).toBe(second);
  const restore = {
    text: "Go back",
    edit: { op: "restore" as const, version: 1 },
  };
  expect(originalQuestion(searches, restore)).toBe(first);
  expect(originalQuestion([searches[1]], restore)).toBeUndefined();

  const typed = { id: "typed", role: "user" as const, text: second };
  const removal = { ...listMessage(3), question: second, editedFilters: true };
  removal.result = results({ cards: [], applied_conditions: null });
  const views = selectTurns([...searches, typed, removal]).results;
  expect(views.get("1")?.editQuestion).toBe(first);
  // "Edit" beside the typed question does the same.
  expect(views.get("2")?.editQuestion).toBeUndefined();
  expect(views.get("3")?.editQuestion).toBe("River water quality");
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
  const repeated = repeatResult(messages, result, { op: "repeat" });
  expect(repeated.result.changes).toEqual(changes);
  expect(repeated.expandedResults).toBe("updated");
  expect(result.changes).toBeUndefined();
  expect(repeatResult(messages, result).result).toBe(result);
  const newer = { ...result, changes: { ...changes, added: empty } };
  expect(repeatResult(messages, newer, { op: "repeat" }).result).toEqual(newer);
  expect(repeated.result.changes).toEqual(changes);
  const failed = { ...result, status: "rejected" as const, search: null };
  expect(
    repeatResult(messages, failed, { op: "repeat" }).expandedResults,
  ).toBeUndefined();
});

test("only conditioned results can be all unconfirmed", () => {
  const message = listMessage(1);
  const list = message.result.search!;
  for (const card of list.cards) card.condition_status = "unknown";
  const unconfirmed = () =>
    selectTurns([message]).results.get("1")?.filters.unconfirmed;
  expect(unconfirmed()).toBe(true);
  list.cards[0].condition_status = "match";
  expect(unconfirmed()).toBe(false);
  list.cards[0].condition_status = "unknown";
  list.applied_conditions = null;
  expect(unconfirmed()).toBe(false);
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
  expect(view.latestReply).toBe(reply);
  expect(view.latestResult).toBe(second);
  expect(view.results.get("1")).toMatchObject({
    announce: false,
    canRetry: false,
  });
  expect(view.results.get("2")).toMatchObject({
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
  ).toMatchObject({ replaced: true });
  const ready = { ...second, overview: first.overview };
  const both = selectTurns([first, ready], new Set(["1"]));
  expect(both.results.get("1")?.announce).toBe(false);
  expect(both.results.get("2")).toMatchObject({
    announce: true,
  });
});

test("a follow-up without cards retires Load more on the earlier list", () => {
  const first = {
    ...listMessage(1),
    requestedTopK: 10,
    result: results({ cards: sampleCards(10), more_relevant: true }),
  };
  expect(selectTurns([first]).results.get("1")?.showMore).toBe(true);
  const followUp = {
    ...listMessage(2),
    result: { ...results(), search: null },
  };
  const view = selectTurns([first, followUp]);
  expect(view.results.get("1")?.showMore).toBe(false);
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

test("summary links belong to visible turns with a finished summary", () => {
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
  expect(open.get("first")?.summaryLink).toBe("#overview-first");
  expect(open.get("second")?.summaryLink).toBe("#overview-second");
  const longer = { ...second, expandedResults: "added" as const };
  const replaced = selectTurns([first, longer], new Set([first.id]));
  expect(replaced.results.get(first.id)?.summaryLink).toBeUndefined();
  const waiting = { ...second, overview: { state: "loading" as const } };
  expect(
    selectTurns([waiting]).results.get("second")?.summaryLink,
  ).toBeUndefined();
});

const summary = "Go to AI summary";
const previous = "View previous results";
const next = "View next results";

function studyReply(version: number) {
  const topic = ["Rivers", "Lakes", "Streams"][version];
  const cards = sampleCards(3).map((card, index) => {
    const id = `${topic}-${index}`;
    return {
      ...card,
      rank: index + 1,
      metadata_modified: "2025-01-01T00:00:00Z",
      title: id,
      dataset_id: id,
      url: `${getSiteAddress()}/dataset/${id}`,
    };
  });
  const result = results({ cards, relevant_count: 3 });
  result.state.topic = topic;
  result.search!.parsed_conditions = result.search!.applied_conditions!;
  return {
    version: version + 1,
    search_versions: [1, 2, 3].slice(0, version + 1),
    context_used: {
      reference_date: "2026-12-25",
      reference_time: "2026-12-25T08:00:00+00:00",
      timezone: "UTC",
    },
    result,
  };
}

test("the study lists retain the dataset order and version in the export", () => {
  for (const version of [0, 1, 2]) {
    const reply = decodeReply(studyReply(version), {
      token: "english-fixture",
      version,
      expires_in: 1800,
      max_turns: 20,
    });
    const snapshot = createResultExport(reply, 10, "2026-12-25T08:00:01Z");
    expect(snapshot?.metadata.turn_version).toBe(version + 1);
    const topic = reply.result.state.topic;
    expect(snapshot?.items.map(({ dataset_id }) => dataset_id)).toEqual(
      [0, 1, 2].map((index) => `${topic}-${index}`),
    );
  }
});

async function threeLists(page: Page, wait: Promise<void>) {
  const turns: number[] = [];
  const summaries: number[] = [];
  await fixture(page, (route) => {
    const { version } = route.request().postDataJSON();
    turns.push(version);
    return sendTurn(route, studyReply(version));
  });
  await page.route("**/api/overview", async (route) => {
    const { version } = route.request().postDataJSON();
    summaries.push(version);
    if (version === 3) await wait;
    return sendOverview(route, {
      version,
      overview: {
        status: "ok",
        sentences: [{ text: `Summary ${version}.`, sources: [1, 2] }],
      },
    });
  });
  await page.goto("/?lang=en");
  for (const [index, topic] of ["Rivers", "Lakes", "Streams"].entries()) {
    await search(page, topic);
    await expect(page.locator(".results")).toHaveCount(index + 1);
    await searchEnded(page, index + 1);
    if (index < 2)
      await expect(page.locator(".overview-cite:visible")).toHaveCount(2);
  }
  return { turns, summaries };
}

async function listSnapshot(page: Page, index: number) {
  const list = page.locator(".results").nth(index);
  const cards = list.locator(".result-card");
  const links = cards.locator(".card-title a");
  const urls = await links.evaluateAll((items) =>
    items.map((item) => item.getAttribute("href")),
  );
  const topic = ["Rivers", "Lakes", "Streams"][index];
  expect(urls).toEqual(
    [0, 1, 2].map((rank) => `${getSiteAddress()}/dataset/${topic}-${rank}`),
  );
  const ids = await cards.evaluateAll((items) => items.map((item) => item.id));
  const citations = list.locator(".overview-cite");
  await expect(citations).toHaveText(["[1]", "[2]"]);
  const targets = await citations.evaluateAll((items) =>
    items.map((item) => item.getAttribute("href")),
  );
  expect(targets).toEqual(["#" + ids[0], "#" + ids[1]]);
  return { urls, ids, targets };
}

test("view twice, copy a dataset link and return while C finishes", async ({
  page,
  context,
}) => {
  const hold = Promise.withResolvers<void>();
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const calls = await threeLists(page, hold.promise);
  const replies = page.locator(".message.assistant");
  const draft = "What does number 2 measure?";
  await advance(page).fill(draft);
  // Tab goes through these links of a list. Enter follows the last one.
  const move = async (from: number, names: string[], to: number) => {
    const reply = replies.nth(from);
    const links = names.map((name) => reply.getByText(name, { exact: true }));
    await expect(links.at(-1)!).toBeAttached();
    await reply.locator(".turn-heading").focus();
    for (const link of links) {
      await page.keyboard.press("Tab");
      await expect(link).toBeFocused();
      await expect(link).toHaveCSS("clip-path", "none");
    }
    await page.keyboard.press("Enter");
    const target = replies.nth(to);
    await expect(target.locator(".turn-heading")).toBeFocused();
    await expect(target.locator(".result-card").first()).toBeVisible();
    await expect(advance(page)).toHaveValue(draft);
  };
  await expect(page.getByRole("button", { name: previous })).toHaveCount(1);
  await move(2, [previous], 1);
  const b = await listSnapshot(page, 1);
  await move(1, [summary, previous], 0);
  const a = await listSnapshot(page, 0);
  const link = replies.first().locator(".card-title a").nth(1);
  await link.evaluate((item: HTMLAnchorElement) =>
    navigator.clipboard.writeText(item.href),
  );
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    `${getSiteAddress()}/dataset/Rivers-1`,
  );
  hold.resolve();
  await expect(replies.last().locator(".overview-text")).toHaveText(
    /Summary 3\./,
  );
  await expect(replies.first().locator(".turn-heading")).toBeFocused();
  expect(await listSnapshot(page, 0)).toEqual(a);
  const c = await listSnapshot(page, 2);
  await move(0, [summary, next], 1);
  expect(await listSnapshot(page, 1)).toEqual(b);
  await move(1, [summary, previous, next], 2);
  expect(await listSnapshot(page, 2)).toEqual(c);
  await page.locator(".result-export > summary").click();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download list (JSON)" }).click();
  const saved = JSON.parse(
    await readFile(await (await download).path(), "utf8"),
  );
  expect(saved.metadata.turn_version).toBe(3);
  expect(
    saved.items.map((item: { dataset_id: string }) => item.dataset_id),
  ).toEqual(["Streams-0", "Streams-1", "Streams-2"]);
  expect(calls).toEqual({ turns: [0, 1, 2], summaries: [1, 2, 3] });
  await expect(advance(page)).toHaveValue(draft);
});
