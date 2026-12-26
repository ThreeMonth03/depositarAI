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
    "你離開、重新整理搜尋頁，或切換到其他畫面時，" +
    "分頁可能會保留搜尋憑證和到期時間。送出搜尋前，" +
    "分頁也會存放請求編號、搜尋版本和結果筆數上限，方便取回回覆。",
  en:
    "When you leave or reload the search page, or switch away from it, the " +
    "tab may keep the search key and expiry time. Before sending a search, " +
    "it also saves request IDs, the search version and the result limit " +
    "to recover the reply.",
};

export const clearSearchStorage = {
  zh:
    "顯示回覆、你開始新搜尋、放棄載入或搜尋到期時，分頁會清除請求資料。" +
    "回到搜尋頁並完成載入後，也會清除憑證和到期時間。",
  en:
    "The tab clears request details when it shows the reply, you start a " +
    "new search, you give up loading it or the search expires. It also " +
    "clears the key and expiry time once you return and loading finishes.",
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
    " If loading fails, the tab keeps these details so you can " +
    "try again. " +
    clearSearchStorage.en +
    " Closing the tab deletes them too.",
  "Until you clear it or close the tab",
  "You",
);
