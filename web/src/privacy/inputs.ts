import inputs from "./inputs.json" with { type: "json" };

const words: Record<"en" | "zh-TW", Record<string, string>> = {
  "zh-TW": {
    question: "提問的原文",
    previous: "前一則訊息",
    topic: "搜尋的主題",
    "question or topic": "提問的原文，或搜尋的主題和你提到的地點",
    filter: "篩選條件",
    dataset: "資料集的公開資訊，包括標題、檔案說明和部分檔案內容",
    earlier: "之前幾次搜尋的主題和篩選條件",
    "open question": "網站詢問你指的是哪個資料集時，你原來的提問",
    date: "你當地的日期",
    identifier: "提問中出現的資料集代碼",
  },
  en: {
    question: "the original words of your question",
    previous: "the message before it",
    topic: "the subject of your search",
    "question or topic":
      "the original words of your question, or the subject of your search with a place that you named",
    filter: "its filters",
    dataset:
      "public information about datasets, including titles, file descriptions and parts of their files",
    earlier: "the subjects and filters of your earlier searches",
    "open question":
      "your earlier question, if the site then asked which dataset you meant",
    date: "the date where you are",
    identifier: "dataset IDs found in your question",
  },
};

/** What a service gets for its work. test_model_privacy.py compares the same
 * file with what the program really sends. */
export const sent = (
  work: keyof typeof inputs,
  locale: keyof typeof words,
  separator: string,
) =>
  [...new Set(Object.values(inputs[work]).flat())]
    .map((input) => words[locale][input])
    .join(separator);

/** The same as the text of a table cell. */
export const sentCell = (work: keyof typeof inputs, locale: "en" | "zh-TW") => {
  const text = sent(work, locale, locale === "en" ? "; " : "；");
  return text.charAt(0).toUpperCase() + text.slice(1);
};
