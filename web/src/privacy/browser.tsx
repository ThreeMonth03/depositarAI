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
    "分頁可能會存放最近一次完成的搜尋的憑證和到期時間，" +
    "讓你重新整理後能接著提問。",
  en:
    "When you leave or reload the search page, or switch away from it, the " +
    "tab may save the key to your last completed search and the time when " +
    "that ends, so that you can go on after a reload.",
};

export const clearSearchStorage = {
  zh:
    "你回到搜尋頁、搜尋載入完成、你放棄載入，" +
    "或搜尋頁發現搜尋已到期時，就會刪除這兩項資料。",
  en:
    "The search page deletes both when you come back to it, when the search " +
    "has loaded, when you give up loading it, or when it finds that the " +
    "search has ended.",
};

export const chinese = about(
  "瀏覽器記住的資料",
  "你的瀏覽器會存放你選擇的語言，到你清除為止。" +
    "已關閉的公告和自動重新載入的時間會存放到你關閉分頁為止，" +
    "用來避免重複顯示公告或重複載入頁面。" +
    searchStorage.zh +
    "如果一時無法載入搜尋，分頁會保留這兩項資料，讓你再試一次。" +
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
    " If the search can’t be loaded, the tab keeps both, so that you can " +
    "try again. " +
    clearSearchStorage.en +
    " Closing the tab deletes them too.",
  "Until you clear it or close the tab",
  "You",
);
