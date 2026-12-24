import { withName } from "./names";

/**
 * The words that visitors agree to, beside those of the panel on the search
 * page. The site keeps the version that a person has read with each record, so
 * other words need another version. See tests/consent.spec.ts.
 */
export const consent = {
  "zh-TW": (operator = "本站維護者") => ({
    purpose: withName(
      `勾選後，${operator} 會另外保存你這次搜尋的提問和網站的處理過程，用來找出搜尋出錯或不足的地方，並改進網站。只有獲准的維護者可以查看。不勾選也能照常搜尋。`,
    ),
    contents:
      "提問會以原文保存。網站只統一全形、半形等字元寫法，並刪去多餘的空白，不會遮蔽任何內容，包括地址和認證資料。請勿輸入密碼或其他機密資料。紀錄以隨機編號標示，但內容仍可能讓人認出你。",
    included: [
      "搜尋：你的提問、實際搜尋的文字和譯文、時間和時區，以及搜尋前後和實際執行的條件與計畫",
      "處理過程：各步驟和所需時間、程式和資料的版本，以及用來重現這次搜尋的檢查碼",
      "網站的回覆：回覆和請你補充說明的文字、狀態，以及警告訊息",
      "AI 摘要：引用的資料集、檢查引用的結果，以及保留的引用",
      "搜尋結果：每個步驟考慮過的資料集和分數，最後列出的資料集、順序和分數，以及顯示的標題、格式和涵蓋期間",
      "排序：實際用來排序的文字和譯文，以及重現排序所需的版本資料",
    ],
    leftOut: [
      "提到想傷害自己的訊息，以及網站無法判斷的訊息。出現無法判斷的訊息之後，這段搜尋後面的提問可能也不會保存。",
      "你的 IP 位址、Cookie 和瀏覽器的存取憑證，以及 AI 模型未顯示的推理內容",
    ],
  }),
  en: (operator = "the operator of this site") => ({
    purpose: `If you opt in, ${operator} also saves the original words of your questions and how the site handled them, to find where the search goes wrong or falls short, and to improve the site. Only maintainers with permission can read the record. You can search without sharing.`,
    contents:
      "The site saves your questions as you typed them. It only standardizes character forms, such as full-width letters, and removes extra spaces. Nothing is masked, including any addresses or credentials you type. Don’t enter passwords or other secrets. The record is labeled with a random ID, but its contents may still identify you.",
    included: [
      "Your search: your questions, the wording used to search and its translations, the time and time zone, the filters before and after the search, and the filters and plan that ran",
      "Processing: each step and its timing, software and data versions, and check codes used to replay the search",
      "The site’s side: clarification text, replies and their status, and warnings",
      "For an AI summary: citations and validation metadata, including which datasets were cited and which citations were kept",
      "Results: the datasets and scores considered at each step, the datasets returned with their order and scores, and card titles, formats and date coverage",
      "Reordering of the results: the search text actually used to rank them, including translations, and the version information used to reproduce that order",
    ],
    leftOut: [
      "Messages about hurting yourself, and messages that the site couldn’t check. After a message that it couldn’t check, your later questions in that search may not be saved either.",
      "Your connection’s IP address, cookies, the access tokens of your browser or the model’s hidden reasoning",
    ],
  }),
};
