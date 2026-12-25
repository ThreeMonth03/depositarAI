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
  "你的瀏覽器會存放你選擇的語言，到你清除為止。已關閉的公告和自動重新載入的時間會存放到你關閉分頁為止，用來避免重複顯示公告或重複載入頁面。離開搜尋頁時，瀏覽器會暫存搜尋憑證和到期時間，供重新整理後取回先前的搜尋。返回搜尋頁或關閉分頁時會清除。",
  "到你清除或關閉分頁為止",
  "你自己",
);

export const english = about(
  "What your browser remembers",
  "Your browser stores the language that you chose until you clear it. Until you close the tab, it also stores the notices that you have dismissed and the time of the last automatic reload. This keeps a notice from coming back, and the page from reloading again and again. When you leave the search page, the tab holds the search token and expiry time to recover earlier searches after a reload. It clears them when you return to the search page or close the tab.",
  "Until you clear it or close the tab",
  "You",
);
