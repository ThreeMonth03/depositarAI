/** The section about links that open a search. */
import type { Facts } from "./facts";

export const chinese = ({ features }: Facts) => ({
  id: "search-links",
  heading: "分享搜尋的連結",
  content: (
    <>
      <p>
        {features.literal_search
          ? "「複製連結」會把你輸入的搜尋詞放入連結。取得連結的人和你用來傳送連結的服務都可能讀到這些文字。"
          : "「複製連結」會把你的第一個問題放入連結。「複製目前搜尋」會放入依主題和篩選條件寫成的新問題。取得連結的人，以及你用來傳送連結的服務，都可能讀到這個問題。"}
        連結不含搜尋結果。
      </p>
      <p data-promise="link-leaves-no-record">
        {features.literal_search ? "搜尋詞" : "問題"}
        位於網址的「#」之後，瀏覽器不會將這個部分傳送給網站，因此製作或開啟連結都不會在網站留下紀錄。對方送出搜尋後，才會和其他搜尋一樣留下紀錄。連結開啟後，文字會從網址列移除，但仍可能留在瀏覽器的瀏覽紀錄中。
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
          ? "“Copy link” puts your search words into the link. Whoever has the link can read them, and so may the service that you send it with."
          : "“Copy link” puts your first question into the link. “Copy current search” puts in a new question based on your topic and filters. Whoever has the link can read the question, and so may the service that you send it with."}{" "}
        The link contains no results.
      </p>
      <p data-promise="link-leaves-no-record">
        The {features.literal_search ? "search text" : "question"} stands behind
        the “#” in the address. Browsers don’t send this part to the site, so
        neither making nor opening a link leaves a record here. There is a
        record, as of any other search, once somebody sends it. After the link
        is opened, the text disappears from the address bar, but it may stay in
        the history of the browser.
      </p>
    </>
  ),
});
