/**
 * The words that visitors agree to, beside those of the search page. The site
 * keeps the version that a person has read with each record, so other words
 * need another version. See tests/consent.spec.ts.
 */
export const consent = {
  "zh-TW": {
    purpose:
      "勾選後，維護者會私下保存你這次搜尋的提問和網站的處理過程，用來找出搜尋哪裡答錯或不夠好，並改進網站。不勾選也能照常搜尋。",
    contents:
      "網站會原樣保存你的提問，只統一全形半形等字元寫法，並刪去多餘空白。任何內容都不會遮掉，包括你輸入的地址或認證資料。請勿輸入密碼或其他機密資料。紀錄以隨機編號標示，但內容仍可能讓人認出你。",
    included: [
      "你的搜尋：搜尋用的說法和譯文、搜尋時間和時區、搜尋前後的條件，以及實際執行的條件和計畫",
      "處理過程：各處理步驟和耗時、使用的程式和資料版本，以及用來重現這次搜尋的雜湊值（由原始資料算出的代碼）",
      "網站的回應：請你補充說明的文字、回覆訊息和狀態，以及警告訊息",
      "有 AI 摘要時：引用資料與驗證資訊，包括引用了哪些資料集，以及保留了哪些引用",
      "搜尋結果：每個步驟曾考慮的資料集和分數，最後列出的資料集、順序和分數，以及結果卡片的標題、格式和涵蓋期間",
      "結果的重新排序：實際用來排序的搜尋文字（包括譯文），以及用來重現當時排序的版本資料",
    ],
    leftOut: [
      "提到想傷害自己的訊息，以及網站無法判斷的訊息。出現無法判斷的訊息之後，這段搜尋後面的提問可能也不會保存。",
      "你的連線 IP 位址、Cookie、存取權杖（瀏覽器用來取用這段對話的憑證），以及模型沒有顯示出來的推理內容",
    ],
  },
  en: {
    purpose:
      "If you opt in, the maintainers privately save your questions and how the site handled them. They use this to find where search goes wrong or falls short, and to improve the site. You can search without sharing.",
    contents:
      "The site saves your questions as you typed them. It only standardizes character forms, such as full-width letters, and removes extra spaces. Nothing is redacted, including any addresses or credentials you type. Don’t enter passwords or other secrets. The record is labeled with a random ID, but its contents may still identify you.",
    included: [
      "Your search: the wording used to search and its translations, the time and time zone, the filters before and after the search, and the filters and plan that ran",
      "Processing: each step and its timing, software and data versions, and hashes (codes calculated from the original data) used to replay the search",
      "The site’s side: clarification text, replies and their status, and warnings",
      "For an AI summary: citations and validation metadata, including which datasets were cited and which citations were kept",
      "Results: the datasets and scores considered at each step, the datasets returned with their order and scores, and card titles, formats and date coverage",
      "Reordering of the results: the search text actually used to rank them, including translations, and the version information used to reproduce that order",
    ],
    leftOut: [
      "Messages about hurting yourself, and messages that the site couldn’t check. After a message that it couldn’t check, your later questions in that search may not be saved either.",
      "Your connection’s IP address, cookies, access tokens (the credentials your browser uses to reach its session) or the model’s hidden reasoning",
    ],
  },
};
