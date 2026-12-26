import { expect, test } from "@playwright/test";

import { makeTopicHighlighter } from "../src/highlight-topic";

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
