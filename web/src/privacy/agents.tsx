import type { Facts, Title } from "./facts";
import { mixed } from "./facts";
import { withNames } from "./names";

/** Say in which records the answer of an agent stands. */
const answers = (
  { agents, features }: Facts,
  always: string,
  ifShared: string,
) =>
  agents.length > 0 && (
    <p data-promise="answers-of-agents">
      {always}
      {features.sharing && ifShared}
    </p>
  );

const listed = (
  agents: Title[],
  language: keyof Title,
  type: "conjunction" | "disjunction",
) =>
  new Intl.ListFormat(language === "zh" ? "zh-TW" : "en", { type }).format(
    agents.map(({ zh, en }) => (language === "zh" ? `「${zh}」` : `“${en}”`)),
  );
const chineseNames = (agents: Title[]) => listed(agents, "zh", "conjunction");
const englishNames = (agents: Title[]) => listed(agents, "en", "conjunction");

export const chinese = {
  answers: (facts: Facts) =>
    answers(
      facts,
      `由${listed(facts.agents, "zh", "disjunction")}回答時，搜尋紀錄不包含回答的內容，伺服器只在搜尋進行時暫存。`,
      "如果你自願提供紀錄，其中會包含回答的文字，但不包含下方的表格或清單。",
    ),
  /** For a site that uses no service outside. */
  allHere({ agents, features }: Facts) {
    const names = chineseNames(agents);
    if (!agents.length)
      return `${features.ai_summary ? "搜尋和 AI 摘要都" : "搜尋"}在我們管理的伺服器上執行，提問不會傳送給外部的 AI 服務。`;
    return `${features.ai_summary ? `搜尋、AI 摘要，以及${names}，` : `搜尋以及${names}`}都在我們管理的伺服器上執行，提問不會傳送給外部的服務。`;
  },
  outside: (services: Facts["services"]) =>
    mixed(services) ? "外部的服務" : "外部的 AI 服務",
  service: {
    inShort: (provider: string, agents: Title[]) =>
      withNames`${chineseNames(agents)}可能會使用 ${provider} 的服務。對方可能收到你這則訊息、前一則訊息和搜尋主題的全部或部分文字，以及你當地的日期、時間和時區，即使你最後沒有得到回答也一樣。`,
    purpose: (agents: Title[]) => `由${chineseNames(agents)}回答`,
    sent: "可能包括這則訊息、前一則訊息和目前搜尋的主題的全部或部分文字；你當地的日期、時間和時區；為同一次回答先查詢的內容和結果。沒有得到回答時，也可能已經傳送",
  },
};

export const english = {
  answers: (facts: Facts) =>
    answers(
      facts,
      `If ${listed(facts.agents, "en", "disjunction")} answers you, the search records don’t contain the answer. The server only holds it with the active search.`,
      " If you share a record, it contains the words of the answer, but not the table or list below it.",
    ),
  /** For a site that uses no service outside. */
  allHere({ agents, features }: Facts) {
    if (!agents.length)
      return `The search ${features.ai_summary ? "and the AI summary run" : "runs"} on servers that we manage, and no question is sent to an outside AI service. `;
    return `The search${features.ai_summary ? ", the AI summary" : ""} and the answers of ${englishNames(agents)} run on servers that we manage, and no question is sent to an outside service. `;
  },
  outside: (services: Facts["services"]) =>
    mixed(services) ? "outside services" : "outside AI services",
  service: {
    inShort: (provider: string, agents: Title[]) =>
      `${englishNames(agents)} can use the service of ${provider}, which can get your message, the message before it and the subject of your search, or parts of them, and also the day, the time and the time zone where you are, even if you get no answer.`,
    purpose: (agents: Title[]) => `Answering with ${englishNames(agents)}`,
    sent: "Possibly your message, the message before it and the subject of your search so far, or parts of them; the day, the time and the time zone where you are; what was looked up before for the same answer, and the results. Also if you get no answer",
  },
};
