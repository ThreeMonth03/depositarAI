import { Limit, Table } from "../page-parts";
import { clearSearchStorage, searchStorage } from "./browser";

export const english = {
  id: "cookies",
  heading: "Human check and cookies",
  content: (
    <>
      <p>
        The site checks that its visitors are not automated programs. Cookies
        remember the result and recognize the same visitor. Your browser stores:
      </p>
      <Table
        head={["Data", "What it is for", "Kept for"]}
        rows={[
          [
            "Check ID cookie",
            "The check itself",
            <Limit name="checkMinutes" />,
          ],
          [
            "Pass cookie",
            "Shows that you have passed. It holds details of the check and a code that is calculated from your IP address.",
            <Limit name="passHours" />,
          ],
          [
            "Referrer cookie",
            "Restores, after the check, which page led you here",
            <>
              <Limit name="referrerMinutes" /> at most
            </>,
          ],
          [
            "Visitor cookie",
            "Counts your questions, and makes sure that nobody else can open your search. It holds a visitor code, a quota group and an expiry time, all encrypted.",
            <>
              <Limit name="passHours" /> at most
            </>,
          ],
          [
            "Language",
            "Shows the site in the language that you chose",
            "Until you clear it",
          ],
          [
            "The key to your search and when it ends, details of a running " +
              "request, dismissed notices, and the time of the last check and automatic reload",
            searchStorage.en +
              " The other entries keep a notice from coming back, and the page from leaving again and again.",
            "Until you close the tab. " + clearSearchStorage.en,
          ],
          [
            "A question from before the check with the choices that you made for it, and text that you haven’t sent",
            "Restored after the check, in the original words",
            "Until you return to the search page or close the tab",
          ],
          [
            "Resend marker",
            "Makes sure that a question is sent again only once. It holds an ID and a time.",
            <>
              Valid for <Limit name="resendMinutes" />. Removed when it is used,
              or when the next one is made.
            </>,
          ],
        ]}
      />
      <p>
        A question that you had already sent is sent again after the check. If
        more than <Limit name="resendMinutes" /> have passed, or it can’t be
        sent, it goes back into the search box and you decide.
      </p>
      <p data-promise="check-only-in-memory">
        During the check, the server holds the details of the check, your IP
        address, the version of your browser and the page that led you here. It
        holds them in memory for <Limit name="checkMinutes" />, which start
        again when you pass. They are never written to disk. They are deleted a
        few minutes after they expire, and all of them when the service of the
        check restarts.
      </p>
    </>
  ),
};

export const chinese = {
  id: "cookies",
  heading: "人機驗證與 Cookie",
  content: (
    <>
      <p>
        網站以人機驗證排除自動程式，並以 Cookie
        記住驗證結果和辨認同一位訪客。你的瀏覽器會存放下列資料：
      </p>
      <Table
        head={["資料", "用途", "保留期間"]}
        rows={[
          ["驗證編號 Cookie", "進行驗證", <Limit name="checkMinutes" />],
          [
            "通行 Cookie",
            "證明你已通過驗證，包含驗證資訊和由 IP 位址換算的代碼",
            <Limit name="passHours" />,
          ],
          [
            "來源頁面 Cookie",
            "驗證後還原你從哪一頁連到本網站",
            <>
              最長 <Limit name="referrerMinutes" />
            </>,
          ],
          [
            "訪客 Cookie",
            "計算提問次數並防止他人開啟你的搜尋，包含加密的訪客代碼、額度群組和到期時間",
            <>
              最長 <Limit name="passHours" />
            </>,
          ],
          ["語言偏好", "以你選擇的語言顯示網站", "到你清除為止"],
          [
            "搜尋的憑證和到期時間、進行中請求的資料、已關閉的公告、" +
              "上次前往驗證和自動重新載入的時間",
            searchStorage.zh + "其他項目用來避免重複顯示公告或重複離開頁面。",
            "到你關閉分頁為止。" + clearSearchStorage.zh,
          ],
          [
            "驗證前的提問和當時的選擇，以及尚未送出的文字",
            "驗證後還原，內容是未遮蔽的原文",
            "返回搜尋頁時清除，或到你關閉分頁為止",
          ],
          [
            "重送標記",
            "確保提問只自動重送一次，只有編號和時間",
            <>
              有效 <Limit name="resendMinutes" />
              ，在使用後或下次建立標記時移除
            </>,
          ],
        ]}
      />
      <p>
        驗證前已送出的提問，會在驗證後自動重送。如果已超過{" "}
        <Limit name="resendMinutes" />
        或無法重送，提問會放回搜尋框，由你決定是否送出。
      </p>
      <p data-promise="check-only-in-memory">
        驗證期間，伺服器會在記憶體中暫存驗證資料、你的 IP
        位址、瀏覽器的版本資訊和來源頁面，有效 <Limit name="checkMinutes" />
        ，通過驗證時重新起算。這些資料不會寫入磁碟，到期後數分鐘內刪除，驗證服務重新啟動時也會全部清除。
      </p>
    </>
  ),
};
