/**
 * What the browser stores for a site without the human check. With it, the
 * section about cookies says the same and more.
 */
const about = (heading: string, text: string, ...cells: string[]) => ({
  row: [<a href="#cookies">{heading}</a>, ...cells],
  section: {
    id: "cookies",
    heading,
    content: <p data-promise="kept-in-the-browser">{text}</p>,
  },
});

export const searchStorage = {
  zh:
    "你送出問題時，分頁會存放這次搜尋的憑證和到期時間，" +
    "以及請求的資料：請求編號、搜尋版本、結果筆數上限和處理進度。" +
    "如果你重新整理頁面，網站會停止還在進行的搜尋。" +
    "如果網站已經存下結果，分頁就能取回。" +
    "你離開、重新整理搜尋頁，或切換到其他畫面時，" +
    "分頁也會存放憑證和到期時間。" +
    "你延長搜尋時，分頁會存放這兩項和已延長的次數，" +
    "到網站確認延長或搜尋結束為止。",
  en:
    "When you send a question, the tab saves the key to your search and " +
    "the time when it ends, together with details of the request: the " +
    "request IDs, the version of the search, the result limit, and what is " +
    "still to come. If you reload the page, the site stops a search that " +
    "is still running. If it has already saved the results, the tab can " +
    "get them. When you leave or reload the search page, or switch away " +
    "from it, the tab also saves the key and the time. When you keep a " +
    "search for longer, the tab saves them with the number of times that " +
    "you have done so, until the site confirms it or the search ends.",
};

export const clearSearchStorage = {
  zh:
    "顯示完整的回覆、你開始新搜尋、你放棄載入，或搜尋到期時，" +
    "分頁會刪除請求的資料。" +
    "你回到搜尋頁並載入搜尋後，" +
    "也會刪除憑證和到期時間。",
  en:
    "The tab deletes the details of the request when it shows the complete " +
    "reply, when you start a new search, when you give up loading, or when " +
    "the search has ended. It deletes the key and the time once you are " +
    "back and the search has loaded.",
};

export const chinese = about(
  "瀏覽器記住的資料",
  "你的瀏覽器會存放你選擇的語言，到你清除為止。" +
    "已關閉的公告和自動重新載入的時間會存放到你關閉分頁為止，" +
    "用來避免重複顯示公告或重複載入頁面。" +
    searchStorage.zh +
    "如果一時無法載入搜尋，分頁會保留這些資料，讓你再試一次。" +
    clearSearchStorage.zh +
    "關閉分頁時也會刪除。",
  "到你清除或關閉分頁為止",
  "你自己",
);

export const english = about(
  "What your browser remembers",
  "Your browser stores the language that you chose until you clear it. " +
    "Until you close the tab, it also stores the notices that you have " +
    "dismissed and the time of the last automatic reload. This keeps a " +
    "notice from coming back, and the page from reloading again and again. " +
    searchStorage.en +
    " If the search can’t be loaded, the tab keeps all of this, so that " +
    "you can try again. " +
    clearSearchStorage.en +
    " Closing the tab deletes them too.",
  "Until you clear it or close the tab",
  "You",
);
