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
      "搜尋已結束或無法取回時，請將紀錄編號寄到 privacy@example.test，由我們刪除。編號顯示在同一個位置，請在第一次提問後記下。",
    "summary-record":
      "請求、搜尋和回合的編號，用來對應摘要和搜尋；摘要的結果；保留、改用資料集資訊和捨棄的句數，以及各自的原因",
    "records-without-account":
      "我們會記錄你的提問、調整的條件、AI 摘要的處理情形、點選的資料集和回饋，用來改善搜尋品質。紀錄不包含帳號或 IP 位址。",
    "only-masked-kept":
      "提問和條件中，符合電子郵件、電話號碼、臺灣身分證字號或居留證號格式的內容會先遮蔽，網站只保存遮蔽後的版本。其他內容不會遮蔽，仍可能讓人認出你。不保存的提問列於「重點摘要」。",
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
      "If the search has expired or is no longer on the page, email the record ID to privacy@example.test, and we will delete the record. The ID is shown in the same place, so please note it down after your first question.",
    "summary-record":
      "The IDs of the request, the search and the turn, which link the summary to your search; the outcome; how many sentences were kept, replaced with facts about the dataset or dropped, and why",
    "records-without-account":
      "We record your questions, the filters that you change, what happened to the AI summary, the datasets that you open and your feedback, in order to improve the search. These records contain no account and no IP address.",
    "only-masked-kept":
      "Text in a question or filter that looks like an email address, a phone number, or the number of a Taiwanese ID or residence permit is masked first, and only the masked version is kept. Other text isn’t masked and may still identify you. “Key points” says which questions are not kept.",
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

const sentInChinese =
  "提問的原文；目前搜尋的主題、條件和列出的資料集標題，以及之前幾次搜尋的主題；找到的資料集的公開資訊，包括部分檔案內容";
const sentInEnglish =
  "The original words of your question; the subject, filters and listed titles of your current search, and the subjects of the searches before it; public information about the datasets found, including parts of their files";

/** For each work of a service, the first and the last cell of its row. */
export const wordsOfWork = {
  "zh-TW": {
    answer: ["理解提問並撰寫 AI 摘要", sentInChinese],
    question: ["理解提問", sentInChinese],
    summary: [
      "撰寫 AI 摘要",
      "提問的原文，或目前搜尋的主題和條件；找到的資料集的公開資訊，包括部分檔案內容",
    ],
    scope: [
      "判斷提問是否與資料有關",
      "提問的原文；目前搜尋的主題；資料集的公開資訊",
    ],
  },
  en: {
    answer: [
      "Understanding your question and writing the AI summary",
      sentInEnglish,
    ],
    question: ["Understanding your question", sentInEnglish],
    summary: [
      "Writing the AI summary",
      "The original words of your question, or the subject and filters of your search so far; public information about the datasets found, including parts of their files",
    ],
    scope: [
      "Checking whether your question is about data",
      "The original words of your question; the subject of your search so far; public information about datasets",
    ],
  },
};

/**
 * The words for a site that uses a service outside, by who runs it. The rows
 * say who does which work, in the order of the table, and "total" is the row in
 * the table of all data.
 */
export const wordsWithService = {
  "zh-TW": [
    {
      answer: "Example Models",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問和撰寫 AI 摘要時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
        ],
        "outside-service-rules":
          "提問不會先遮蔽，請避免輸入個人資料。對方如何使用這些內容，以及保存多久，依 Example Models 的規定辦理。詳見外部的 AI 服務。",
        "sent-outside-anyway":
          "在這兩種情況下，你的提問都會傳送給外部的 AI 服務。撤回或刪除紀錄時，不會一併刪除對方保存的內容。",
        "outside-without-address":
          "傳送的內容不包含你的 IP 位址、Cookie 和瀏覽器的版本資訊。提問不會先遮蔽，其中的電子郵件、電話號碼等內容也會一併傳送。",
      },
      rows: [["answer", "Example Models"]],
      total: [
        "傳送給外部 AI 服務的內容",
        "由 Example Models 決定",
        "Example Models",
      ],
    },
    {
      // The space in the name stays, but none stands beside the name.
      scope: "範例 大學",
      words: {
        "outside-service": [
          "搜尋和 AI 摘要都在我們管理的伺服器上執行。判斷提問是否與資料有關時，會使用範例 大學的 AI 服務。對方會收到你的提問原文、搜尋的主題，以及資料集的公開資訊。",
        ],
        "rules-of-the-service":
          "對方如何使用這些內容，以及保存多久，依範例 大學的規定辦理。刪除網站上的紀錄時，不會一併刪除對方保存的內容。",
      },
      rows: [["scope", "範例 大學"]],
      total: ["傳送給外部 AI 服務的內容", "由範例 大學決定", "範例 大學"],
    },
    {
      answer: "Example Models",
      scope: "範例 大學",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問和撰寫 AI 摘要時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
          "判斷提問是否與資料有關時，會使用範例 大學的 AI 服務。對方會收到你的提問原文、搜尋的主題，以及資料集的公開資訊。",
        ],
        "rules-of-the-service":
          "對方如何使用這些內容，以及保存多久，依 Example Models 和範例 大學的規定辦理。刪除網站上的紀錄時，不會一併刪除對方保存的內容。",
      },
      rows: [
        ["answer", "Example Models"],
        ["scope", "範例 大學"],
      ],
      total: [
        "傳送給外部 AI 服務的內容",
        "由 Example Models 和範例 大學決定",
        "Example Models 和範例 大學",
      ],
    },
    {
      answer: "範例 大學",
      scope: "範例 大學",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問和撰寫 AI 摘要時，會使用範例 大學的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
        ],
      },
      rows: [
        ["answer", "範例 大學"],
        ["scope", "範例 大學"],
      ],
      total: ["傳送給外部 AI 服務的內容", "由範例 大學決定", "範例 大學"],
    },
    {
      summary: "範例 大學",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。撰寫 AI 摘要時，會使用範例 大學的 AI 服務。對方會收到你的提問原文，或搜尋的主題和條件，以及資料集的公開資訊。",
        ],
      },
      rows: [["summary", "範例 大學"]],
      total: ["傳送給外部 AI 服務的內容", "由範例 大學決定", "範例 大學"],
    },
    {
      // The site's own machines write the summary.
      answer: "Example Models",
      summary: null,
      words: {
        "outside-service": [
          "搜尋和 AI 摘要都在我們管理的伺服器上執行。理解提問時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
        ],
      },
      rows: [["question", "Example Models"]],
      total: [
        "傳送給外部 AI 服務的內容",
        "由 Example Models 決定",
        "Example Models",
      ],
    },
    {
      answer: "Example Models",
      summary: "範例 大學",
      scope: "範例 大學",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
          "撰寫 AI 摘要時，會使用範例 大學的 AI 服務。對方會收到你的提問原文，或搜尋的主題和條件，以及資料集的公開資訊。",
          "判斷提問是否與資料有關時，會使用範例 大學的 AI 服務。對方會收到你的提問原文、搜尋的主題，以及資料集的公開資訊。",
        ],
        "rules-of-the-service":
          "對方如何使用這些內容，以及保存多久，依 Example Models 和範例 大學的規定辦理。刪除網站上的紀錄時，不會一併刪除對方保存的內容。",
      },
      rows: [
        ["question", "Example Models"],
        ["summary", "範例 大學"],
        ["scope", "範例 大學"],
      ],
      total: [
        "傳送給外部 AI 服務的內容",
        "由 Example Models 和範例 大學決定",
        "Example Models 和範例 大學",
      ],
    },
    {
      // One service with two models. The words are those for one model.
      answer: "Example Models",
      summary: "Example Models",
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問和撰寫 AI 摘要時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
        ],
      },
      rows: [["answer", "Example Models"]],
      total: [
        "傳送給外部 AI 服務的內容",
        "由 Example Models 決定",
        "Example Models",
      ],
    },
  ],
  en: [
    {
      answer: "Example Models",
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example Models to understand your question and to write the AI summary. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
        ],
        "outside-service-rules":
          "The question isn’t masked first, so please don’t enter personal data. The rules of Example Models decide how this content is used there and how long it is kept. See Outside AI services.",
        "sent-outside-anyway":
          "In both cases, your questions are sent to outside AI services. If a record is withdrawn or deleted here, that deletes nothing there.",
        "outside-without-address":
          "Your IP address, your cookies and the version of your browser are not sent. The question isn’t masked first, so any email address or phone number in it is sent too.",
      },
      rows: [["answer", "Example Models"]],
      total: [
        "Content sent to outside AI services",
        "Decided by Example Models",
        "Example Models",
      ],
    },
    {
      scope: "Example University",
      words: {
        "outside-service": [
          "The search and the AI summary run on servers that we manage. The site also uses the AI service of Example University to check whether your question is about data. This service gets the original words of your question, the subject of your search, and public information about datasets.",
        ],
      },
      rows: [["scope", "Example University"]],
      total: [
        "Content sent to outside AI services",
        "Decided by Example University",
        "Example University",
      ],
    },
    {
      answer: "Example Models",
      scope: "Example University",
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example Models to understand your question and to write the AI summary. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
          "The site also uses the AI service of Example University to check whether your question is about data. This service gets the original words of your question, the subject of your search, and public information about datasets.",
        ],
        "rules-of-the-service":
          "The rules of Example Models and Example University decide how this content is used there and how long it is kept. If a record of this site is deleted, that deletes nothing there.",
      },
      rows: [
        ["answer", "Example Models"],
        ["scope", "Example University"],
      ],
      total: [
        "Content sent to outside AI services",
        "Decided by Example Models and Example University",
        "Example Models and Example University",
      ],
    },
    {
      answer: "Example Models",
      scope: "Example Models",
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example Models to understand your question and to write the AI summary. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
        ],
      },
      rows: [
        ["answer", "Example Models"],
        ["scope", "Example Models"],
      ],
      total: [
        "Content sent to outside AI services",
        "Decided by Example Models",
        "Example Models",
      ],
    },
    {
      summary: "Example University",
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example University to write the AI summary. This service gets the original words of your question, or the subject and filters of your search, and public information about datasets.",
        ],
      },
      rows: [["summary", "Example University"]],
      total: [
        "Content sent to outside AI services",
        "Decided by Example University",
        "Example University",
      ],
    },
    {
      // The site's own machines write the summary.
      answer: "Example Models",
      summary: null,
      words: {
        "outside-service": [
          "The search and the AI summary run on servers that we manage. The site also uses the AI service of Example Models to understand your question. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
        ],
      },
      rows: [["question", "Example Models"]],
      total: [
        "Content sent to outside AI services",
        "Decided by Example Models",
        "Example Models",
      ],
    },
    {
      answer: "Example Models",
      summary: "Example University",
      scope: "Example Models",
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example Models to understand your question. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
          "The site also uses the AI service of Example University to write the AI summary. This service gets the original words of your question, or the subject and filters of your search, and public information about datasets.",
        ],
        "rules-of-the-service":
          "The rules of Example Models and Example University decide how this content is used there and how long it is kept. If a record of this site is deleted, that deletes nothing there.",
      },
      rows: [
        ["question", "Example Models"],
        ["summary", "Example University"],
        ["scope", "Example Models"],
      ],
      total: [
        "Content sent to outside AI services",
        "Decided by Example Models and Example University",
        "Example Models and Example University",
      ],
    },
  ],
};

const sentByAgents = {
  "zh-TW":
    "可能包括這則訊息、前一則訊息和目前搜尋的主題的全部或部分文字；你當地的日期、時間和時區；為同一次回答先查詢的內容和結果。沒有得到回答時，也可能已經傳送",
  en: "Possibly your message, the message before it and the subject of your search so far, or parts of them; the day, the time and the time zone where you are; what was looked up before for the same answer, and the results. Also if you get no answer",
};

/**
 * The words for a site whose agents get data from tools. "providers" says for
 * each of the two agents who runs the services outside.
 */
export const wordsWithAgents = {
  "zh-TW": [
    {
      answer: null,
      providers: [[], []],
      words: {
        "answers-of-agents":
          "由「單位換算」或「郵遞區號」回答時，搜尋紀錄不包含回答的內容，伺服器只在搜尋進行時暫存。如果你自願提供紀錄，其中會包含回答的文字，但不包含下方的表格或清單。",
        "no-outside-service":
          "搜尋、AI 摘要，以及「單位換算」和「郵遞區號」，都在我們管理的伺服器上執行，提問不會傳送給外部的服務。網站沒有廣告，也不使用第三方分析服務。",
      },
      rows: [],
    },
    {
      answer: null,
      providers: [["Example Maps", "範例 大學"], ["範例 大學"]],
      words: {
        "outside-service": [
          "搜尋和 AI 摘要都在我們管理的伺服器上執行。「單位換算」可能會使用 Example Maps 的服務。對方可能收到你這則訊息、前一則訊息和搜尋主題的全部或部分文字，以及你當地的日期、時間和時區，即使你最後沒有得到回答也一樣。",
          "「單位換算」和「郵遞區號」可能會使用範例 大學的服務。對方可能收到你這則訊息、前一則訊息和搜尋主題的全部或部分文字，以及你當地的日期、時間和時區，即使你最後沒有得到回答也一樣。",
        ],
        "sent-outside-anyway":
          "在這兩種情況下，你的提問都可能傳送給外部的服務。撤回或刪除紀錄時，不會一併刪除對方保存的內容。",
        "outside-service-rules":
          "提問不會先遮蔽，請避免輸入個人資料。對方如何使用這些內容，以及保存多久，依 Example Maps 和範例 大學的規定辦理。詳見外部的服務。",
      },
      rows: [
        ["由「單位換算」回答", "Example Maps", sentByAgents["zh-TW"]],
        [
          "由「單位換算」和「郵遞區號」回答",
          "範例 大學",
          sentByAgents["zh-TW"],
        ],
      ],
    },
    {
      // The website doesn't know who runs the models.
      answer: undefined,
      providers: [["Example Maps"], []],
      words: {
        "outside-service":
          "「單位換算」可能會使用 Example Maps 的服務。對方可能收到你這則訊息、前一則訊息和搜尋主題的全部或部分文字，以及你當地的日期、時間和時區，即使你最後沒有得到回答也一樣。",
        "outside-without-address":
          "傳送的內容不包含你的 IP 位址、Cookie 和瀏覽器的版本資訊。提問不會先遮蔽，其中的電子郵件、電話號碼等內容也可能一併傳送。",
      },
      rows: [["由「單位換算」回答", "Example Maps", sentByAgents["zh-TW"]]],
    },
    {
      // The answer model outside also does the work of the agents.
      answer: "Example Models",
      providers: [["Example Models"], ["Example Models"]],
      words: {
        "outside-service": [
          "搜尋在我們管理的伺服器上執行。理解提問和撰寫 AI 摘要時，會使用 Example Models 的 AI 服務。對方會收到你的提問原文、搜尋的主題和條件，以及資料集的公開資訊。",
          "「單位換算」和「郵遞區號」可能會使用 Example Models 的服務。對方可能收到你這則訊息、前一則訊息和搜尋主題的全部或部分文字，以及你當地的日期、時間和時區，即使你最後沒有得到回答也一樣。",
        ],
      },
      rows: [
        [...wordsOfWork["zh-TW"].answer.toSpliced(1, 0, "Example Models")],
        [
          "由「單位換算」和「郵遞區號」回答",
          "Example Models",
          sentByAgents["zh-TW"],
        ],
      ],
    },
  ],
  en: [
    {
      answer: null,
      providers: [[], []],
      words: {
        "answers-of-agents":
          "If “Unit converter” or “Postcodes” answers you, the search records don’t contain the answer. The server only holds it with the active search. If you share a record, it contains the words of the answer, but not the table or list below it.",
        "no-outside-service":
          "The search, the AI summary and the answers of “Unit converter” and “Postcodes” run on servers that we manage, and no question is sent to an outside service. The site has no advertising and uses no third-party analytics service.",
      },
      rows: [],
    },
    {
      answer: null,
      providers: [
        ["Example Maps", "Example University"],
        ["Example University"],
      ],
      words: {
        "outside-service": [
          "The search and the AI summary run on servers that we manage. “Unit converter” can use the service of Example Maps, which can get your message, the message before it and the subject of your search, or parts of them, and also the day, the time and the time zone where you are, even if you get no answer.",
          "“Unit converter” and “Postcodes” can use the service of Example University, which can get your message, the message before it and the subject of your search, or parts of them, and also the day, the time and the time zone where you are, even if you get no answer.",
        ],
        "sent-outside-anyway":
          "In both cases, your questions can be sent to outside services. If a record is withdrawn or deleted here, that deletes nothing there.",
        "outside-service-rules":
          "The question isn’t masked first, so please don’t enter personal data. The rules of Example Maps and Example University decide how this content is used there and how long it is kept. See Outside services.",
      },
      rows: [
        ["Answering with “Unit converter”", "Example Maps", sentByAgents.en],
        [
          "Answering with “Unit converter” and “Postcodes”",
          "Example University",
          sentByAgents.en,
        ],
      ],
    },
    {
      // The website doesn't know who runs the models.
      answer: undefined,
      providers: [["Example Maps"], []],
      words: {
        "outside-service":
          "“Unit converter” can use the service of Example Maps, which can get your message, the message before it and the subject of your search, or parts of them, and also the day, the time and the time zone where you are, even if you get no answer.",
        "outside-without-address":
          "Your IP address, your cookies and the version of your browser are not sent. The question isn’t masked first, so any email address or phone number in it can be sent too.",
      },
      rows: [
        ["Answering with “Unit converter”", "Example Maps", sentByAgents.en],
      ],
    },
    {
      // The answer model outside also does the work of the agents.
      answer: "Example Models",
      providers: [["Example Models"], ["Example Models"]],
      words: {
        "outside-service": [
          "The search runs on servers that we manage. The site also uses the AI service of Example Models to understand your question and to write the AI summary. This service gets the original words of your question, the subject and the filters of your search, and public information about datasets.",
          "“Unit converter” and “Postcodes” can use the service of Example Models, which can get your message, the message before it and the subject of your search, or parts of them, and also the day, the time and the time zone where you are, even if you get no answer.",
        ],
      },
      rows: [
        [...wordsOfWork.en.answer.toSpliced(1, 0, "Example Models")],
        [
          "Answering with “Unit converter” and “Postcodes”",
          "Example Models",
          sentByAgents.en,
        ],
      ],
    },
  ],
};
