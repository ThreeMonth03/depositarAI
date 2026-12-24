// The exact words of the promises that a visitor relies on: how long the site
// keeps something, what can be deleted, what it doesn't keep, and that no
// question leaves it. Whoever changes one of these sentences changes it here
// too, and first checks that the site still does what the new words say.
export const promisedWords = {
  "zh-TW": {
    "deleted-when-over":
      "紀錄保存 1 年，期滿後自動刪除，只有網站維護者和系統管理人員可以查看。產生紀錄的服務另有一份紀錄檔，沒有固定的保存天數，詳見服務的紀錄檔。",
    "shared-record-deleted-when-over":
      "紀錄最多保存 3 天，從寫入第一筆紀錄時起算，期滿後自動刪除。",
    "search-expires":
      "保存期間從第一次提問起算，共 30 分鐘。已完成的回覆最多保留 10 分鐘，並且不會超過搜尋的保存期間。",
    "deletion-on-request":
      "由於紀錄不包含帳號或 IP 位址，我們通常無法確認哪些紀錄屬於你，因此一般不提供個別刪除。如果你的提問包含可以辨識身分的內容，可以寄信到 privacy@example.test 申請刪除，並說明提問的內容和大約時間。我們會在 30 天內回覆是否刪除。",
    "shared-record-can-go":
      "如果你同意「協助改進搜尋」，我們會另外保存該次搜尋的原文，最長 3 天。這份紀錄可以要求刪除。",
    "delete-while-active":
      "搜尋仍有效時，請開啟頁面上方的「已同意提供紀錄」，再按「撤回並刪除紀錄」。網站會停止記錄，並刪除已保存的內容，頁面隨後會顯示紀錄是否已刪除。",
    "delete-by-mail":
      "搜尋已結束或頁面已重新整理時，請將紀錄編號寄到 privacy@example.test，由我們刪除。編號顯示在同一個位置，請在第一次提問後記下。",
    "records-without-account":
      "我們會記錄你的提問、調整的條件、點選的資料集和回饋，用來改善搜尋品質。紀錄不包含帳號或 IP 位址。",
    "only-masked-kept":
      "提問和條件中，符合電子郵件、電話號碼或臺灣身分證字號格式的內容會先遮蔽，網站只保存遮蔽後的版本。其他內容不會遮蔽，仍可能讓人認出你。不保存的提問列於「重點」。",
    "distress-left-out":
      "網站判斷你提到想傷害自己時，不會留下這次提問的搜尋紀錄。判斷可能有誤。無法判斷時，仍會留下紀錄，但不包含提問的內容。",
    "address-not-kept":
      "網站會暫時使用你的 IP 位址，用來排除自動程式、計算提問次數和防止濫用。連線紀錄不保存 IP 位址，只保存由 IP 位址換算的代碼。",
    "logs-without-address":
      "紀錄不包含 IP 位址、瀏覽器的版本資訊、完整網址、提問和 Cookie。",
    "link-leaves-no-record":
      "問題位於網址的「#」之後，瀏覽器不會將這個部分傳送給網站，因此製作或開啟連結都不會在網站留下紀錄。對方送出問題後，才會和其他搜尋一樣留下紀錄。連結開啟後，問題會從網址列移除，但仍可能留在瀏覽器的瀏覽紀錄中。",
    "no-outside-service":
      "搜尋和 AI 摘要都在我們管理的伺服器上執行，提問不會傳送給外部的 AI 服務。網站沒有廣告，也不使用第三方分析服務。",
  },
  en: {
    "deleted-when-over":
      "We keep the records for 1 year, and then they are deleted automatically. Only the people who maintain the site and its servers can read them. The services that write the records also keep a copy in their log files, which have no fixed age limit. See Log files of the services.",
    "shared-record-deleted-when-over":
      "We keep the record for up to 3 days from the moment when its first part is saved, and then it is deleted automatically.",
    "search-expires":
      "It holds them for 30 minutes from your first question. A finished reply is held for up to 10 minutes, and never longer than the search.",
    "deletion-on-request":
      "Because the records contain no account and no IP address, we usually can’t confirm which of them are yours. For this reason, we don’t normally delete single records. If your question contains something that identifies you, you can write to privacy@example.test and ask us to delete it. Please give the words of the question and the approximate time. We will tell you within 30 days whether we delete it.",
    "shared-record-can-go":
      "If you agree to “Help improve search”, we also save the original words of that search, for up to 3 days. You can ask us to delete this record.",
    "delete-while-active":
      "While the search is active, open “Sharing is on” at the top of the page and select “Stop sharing and delete this record”. The site stops recording and deletes what it has saved. The page then says whether the record is deleted.",
    "delete-by-mail":
      "If the search has expired or you have reloaded the page, email the record ID to privacy@example.test, and we will delete the record. The ID is shown in the same place, so please note it down after your first question.",
    "records-without-account":
      "We record your questions, the filters that you change, the datasets that you open and your feedback, in order to improve the search. These records contain no account and no IP address.",
    "only-masked-kept":
      "Text in a question or filter that looks like an email address, a phone number or a Taiwan national ID number is masked first, and only the masked version is kept. Other text isn’t masked and may still identify you. “Essentials” says which questions are not kept.",
    "distress-left-out":
      "When the site recognizes that you write about hurting yourself, it keeps no search record of that message. It can miss this. If it can’t tell, it still keeps a record, but without the words of your message.",
    "address-not-kept":
      "The site uses your IP address for a short time, to keep out automated programs, count questions and prevent abuse. The connection logs don’t contain the address, only a code that is calculated from it.",
    "logs-without-address":
      "The logs contain no IP address, browser version, full address of a page, question or cookie.",
    "link-leaves-no-record":
      "The question stands behind the “#” in the address. Browsers don’t send this part to the site, so neither making nor opening a link leaves a record here. There is a record, as of any other search, once somebody sends the question. After the link is opened, the question disappears from the address bar, but it may stay in the history of the browser.",
    "no-outside-service":
      "The search and the AI summary run on servers that we manage, and no question is sent to an outside AI service. The site has no advertising and uses no third-party analytics service.",
  },
};
