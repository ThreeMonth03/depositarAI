import { expect, test } from "@playwright/test";

import { makeTopicHighlighter } from "../src/highlight-topic";

test("a hidden occurrence leaves the visible one available", () => {
  const match = makeTopicHighlighter("water");
  const text = "ＷＡＴＥＲ, water";
  expect(match(text, ({ start }) => start > 0)).toEqual({
    start: 7,
    end: 12,
  });
});

test("a topic marks one literal span in the original text", () => {
  const examples = [
    ["台北", "𠀀臺北市", "臺北"],
    ["臺灣", "台灣", "台灣"],
    ["water", "ＷＡＴＥＲ", "ＷＡＴＥＲ"],
    ["water", "ﬂow WATER", "WATER"],
    ["河川水質", "每月河川水質監測", "河川水質"],
    ["河川水質", "水質監測", "水質"],
    ["水質", "𠀀水質水質", "水質"],
    ["水質", "𠀀水質\u{E0100}監測", "水質\u{E0100}"],
    ["水質", "👩‍水質", "水質"],
    ["水質", "水質\u0301", "水質\u0301"],
    ["水質", "\u0600水質", "\u0600水質"],
    ["river water", "RIVER Water quality", "RIVER Water"],
    ["water quality", "Water and QUALITY", "QUALITY"],
    ["water", "groundwater, waters, WATER", "WATER"],
    ["水質 Water", "河川水質Water測站", "Water"],
    ["水質 Water", "水質 Water 測站", "水質 Water"],
    ["<b>rain</b>", "<b>rain</b> &amp; rain", "<b>rain</b>"],
    ["a.b", "axb a.b", "a.b"],
    ["rain rainfall", "rain then rainfall and rainfall", "rainfall"],
    ["水質 水質監測", "水質監測水質", "水質監測"],
    ["rain", "rain rain", "rain"],
  ];
  for (const [topic, text, expected] of examples) {
    const span = makeTopicHighlighter(topic)(text);
    expect(span && text.slice(span.start, span.end), topic).toBe(expected);
  }
  expect(makeTopicHighlighter("水質")("𠀀水質水質")).toEqual({
    start: 2,
    end: 4,
  });
  const rain = makeTopicHighlighter("rain");
  expect(rain("wet rain")).toEqual({ start: 4, end: 8 });
  expect(rain("rain rain")).toEqual({ start: 0, end: 4 });
});

test("no invented translations, partial words or isolated characters", () => {
  for (const [topic, text] of [
    ["", "rain"],
    ["   ", "rain"],
    ["[.*]", "rain"],
    ["rain", "rainfall"],
    ["air", "chair"],
    ["river", "River2"],
    ["water", "water\u0301"],
    ["降雨", "Rainfall"],
    ["river", "河川"],
    ["水質", "水溫"],
    ["台風", "颱風"],
    ["河川", "河，川"],
    ["rainfall", "precipitation"],
    ["rain and rivers", "wind and snow"],
    ["河川水質", "河水"],
    ["水", "水溫"],
    ["2024", "2024"],
  ]) {
    expect(makeTopicHighlighter(topic)(text), topic).toBeNull();
  }
  expect(makeTopicHighlighter(null)("rain")).toBeNull();
});

test("each field tries the whole original topic before its translation", () => {
  const match = makeTopicHighlighter("river water quality", "河川水質");
  const title = "河川水質監測 River";
  expect(match(title)).toEqual({ start: 7, end: 12 });
  expect(match("𠀀河川水質監測")).toEqual({ start: 2, end: 6 });
  expect(match("河川水質監測 River", ({ end }) => end <= 6)).toEqual({
    start: 0,
    end: 4,
  });
  expect(match("河川水質監測 River", ({ end }) => end <= 2)).toEqual({
    start: 0,
    end: 2,
  });
  expect(match("河川水質監測 River", ({ end }) => end <= 1)).toBeNull();
});

test("a translated word can match on its own, within the same limits", () => {
  const chinese = makeTopicHighlighter("river water quality", "河川水質");
  expect(chinese("湖泊水質監測")).toEqual({ start: 2, end: 4 });
  expect(chinese("河水溫度")).toBeNull();
  expect(chinese("水溫與土質")).toBeNull();

  const english = makeTopicHighlighter("河川水質", "river water quality");
  expect(english("Groundwater and rivers")).toBeNull();
  expect(english("Groundwater QUALITY")).toEqual({ start: 12, end: 19 });
  expect(english("river ＷＡＴＥＲ quality")).toEqual({ start: 0, end: 19 });
  expect(english("water quality 河川")).toEqual({ start: 14, end: 16 });
});

test("only a supplied translation can add a match", () => {
  for (const translation of [undefined, null, "", "   "]) {
    const match = makeTopicHighlighter("river", translation);
    expect(match("河川")).toBeNull();
    expect(match("River")).toEqual({ start: 0, end: 5 });
  }
  expect(makeTopicHighlighter(null, "台北")("臺北市")).toEqual({
    start: 0,
    end: 2,
  });
});
