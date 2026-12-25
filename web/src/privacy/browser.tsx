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

export const chinese = about(
  "瀏覽器記住的資料",
  "你的瀏覽器會存放你選擇的語言，到你清除為止。已關閉的公告和自動重新載入的時間會存放到你關閉分頁為止，用來避免重複顯示公告或重複載入頁面。離開或重新整理搜尋頁時，瀏覽器會存放這次搜尋的憑證和到期時間，讓你重新整理後能接著提問。再次開啟本站或關閉分頁時，這些資料就會刪除。",
  "到你清除或關閉分頁為止",
  "你自己",
);

export const english = about(
  "What your browser remembers",
  "Your browser stores the language that you chose until you clear it. Until you close the tab, it also stores the notices that you have dismissed and the time of the last automatic reload. This keeps a notice from coming back, and the page from reloading again and again. When you leave or reload the search page, it stores the key to your current search and the time when that ends, so that you can go on after a reload. It deletes both when you open this site again in the tab, or close the tab.",
  "Until you clear it or close the tab",
  "You",
);
