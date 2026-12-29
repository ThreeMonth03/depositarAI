/** The section about links that open a search. */
import type { Facts } from "./facts";

export const chinese = ({ features }: Facts) => ({
  id: "search-links",
  heading: "分享搜尋的連結",
  content: (
    <>
      <p>
        {features.literal_search
          ? "「複製搜尋連結」會把你輸入的搜尋詞放入連結。取得連結的人和你用來傳送連結的服務都可能讀到這些文字。"
          : "「複製搜尋連結」會把依主題和篩選條件寫成的問題放入連結。取得連結的人，以及你用來傳送連結的服務，都可能讀到這個問題。"}
        連結不含搜尋結果。
      </p>
      <p data-promise="link-leaves-no-question">
        {features.literal_search ? "搜尋詞" : "問題"}
        位於網址的「#」之後，瀏覽器不會將這個部分傳送給網站。有人開啟連結時，連線紀錄可能會記下這次連線，但不包含這段文字。對方送出搜尋後，才會和其他搜尋一樣留下搜尋紀錄。連結開啟後，文字會從網址列移除，但仍可能留在瀏覽器的瀏覽紀錄中。
      </p>
    </>
  ),
});

export const english = ({ features }: Facts) => ({
  id: "search-links",
  heading: "Links to a search",
  content: (
    <>
      <p>
        {features.literal_search
          ? "“Copy link to this search” puts your search words into the link. Whoever has the link can read them, and so may the service that you send it with."
          : "“Copy link to this search” puts a question into the link, written from your topic and filters. Whoever has the link can read the question, and so may the service that you send it with."}{" "}
        The link contains no results.
      </p>
      <p data-promise="link-leaves-no-question">
        The {features.literal_search ? "search text" : "question"} stands behind
        the “#” in the address, and browsers don’t send this part to the site.
        If somebody opens the link, the connection logs can show that a page was
        opened, but not this text. As for any other search, a search record is
        made only when somebody sends it. After the link is opened, the text
        disappears from the address bar, but it may stay in the history of the
        browser.
      </p>
    </>
  ),
});
