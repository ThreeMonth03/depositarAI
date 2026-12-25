/** The section about links that open a search. */

export const chinese = {
  id: "search-links",
  heading: "分享搜尋的連結",
  content: (
    <>
      <p>
        按「複製連結」時，瀏覽器會將你的第一個問題以原文放入連結，不包含後續的提問、條件和結果。取得連結的人，以及你用來傳送連結的服務，都可能讀到這個問題。
      </p>
      <p data-promise="link-leaves-no-record">
        問題位於網址的「#」之後，瀏覽器不會將這個部分傳送給網站，因此製作或開啟連結都不會在網站留下紀錄。對方送出問題後，才會和其他搜尋一樣留下紀錄。連結開啟後，問題會從網址列移除，但仍可能留在瀏覽器的瀏覽紀錄中。
      </p>
    </>
  ),
};

export const english = {
  id: "search-links",
  heading: "Links to a search",
  content: (
    <>
      <p>
        When you select “Copy link”, your browser puts the original words of
        your first question into the link, but no later questions, filters or
        results. Whoever has the link can read the question, and so may the
        service that you send it with.
      </p>
      <p data-promise="link-leaves-no-record">
        The question stands behind the “#” in the address. Browsers don’t send
        this part to the site, so neither making nor opening a link leaves a
        record here. There is a record, as of any other search, once somebody
        sends the question. After the link is opened, the question disappears
        from the address bar, but it may stay in the history of the browser.
      </p>
    </>
  ),
};
