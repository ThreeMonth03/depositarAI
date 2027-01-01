import { inUnit } from "../duration";
import {
  ExampleLink,
  Limit,
  SearchDuration,
  Table,
  Value,
} from "../page-parts";
import type { HelpFacts } from "./facts";
import { address, choiceTexts, largestUnit } from "./facts";

export const labels = { find: "搜尋資料", catalog: "下載完整目錄" };

// Only a browser knows the address that the link needs.
export const usage = ({ example, literal, hasSearch }: HelpFacts) => ({
  id: "usage",
  heading: "搜尋資料",
  content: (
    <>
      {literal ? (
        <p>請輸入想找的主題{example ? "，例如：" : "。"}</p>
      ) : (
        <p>
          請直接輸入想找的資料。主題、時間、地區和檔案格式可以寫在同一句話裡
          {example ? "，例如：" : "。"}
        </p>
      )}
      <ExampleLink question={example} hasSearch={hasSearch} />
      {literal ? (
        <p>
          搜尋後，你可以在結果上方選擇期間，或在地圖上框選地區。重新搜尋時，這些條件會清除。這個網站不會翻譯你輸入的文字，也不會回答問題。
        </p>
      ) : (
        <p>
          網站會辨識句子中的條件，並同時搜尋以中文和英文撰寫的資料集。看到結果後，可以繼續輸入條件，例如「只看
          2022
          年」，也可以使用結果上方的篩選條件。需要更換主題時，請按「新搜尋」。
        </p>
      )}
      <p>點選資料集的標題，即可前往原始資料頁，並下載其中提供的檔案。</p>
    </>
  ),
});

export const conditions = (usesTaiwan: boolean, clock?: string) => ({
  id: "conditions",
  heading: "條件的寫法",
  content: (
    <>
      <Table
        head={["條件", "寫法舉例"]}
        rows={[
          ["時間", "2010 到 2015 年、民國 111 年、去年"],
          ...(usesTaiwan ? [["地區", "宜蘭縣、花蓮縣附近、北部"]] : []),
          ["格式", "只要 CSV、CSV 或 JSON、不要 PDF"],
          ...choiceTexts.zh.examples,
        ]}
      />
      <p>
        時間是指資料記錄的期間，不是上傳的日期。「去年」等說法以
        {clock ? (
          <>
            {" "}
            <Value name="clock">{clock}</Value>
          </>
        ) : (
          "今天"
        )}
        為準計算，農曆日期請先換算成國曆。
      </p>
      {usesTaiwan && (
        <p>
          只寫縣市名稱時，當地的資料集會排在前面，其他地方的資料集仍會列出。如果只需要當地的資料，請寫成「只看宜蘭縣」。要找某個鄉鎮市區附近的資料時，請寫出全名，例如「淡水區附近」。部分地名也可以用英文拼法，例如「near
          Tamsui District」或「near
          Danshui」。臺灣以外的地名不會當成條件，網站只會在資料集的說明中尋找。
        </p>
      )}
      <p>
        結果上方也可以依{choiceTexts.zh.names}
        篩選，或在地圖上框選地區。地圖無法載入時，可以改為輸入座標。目前無法排除某個地區，也無法用地名指定距離
        {usesTaiwan &&
          "，例如「淡水區五公里內」。請改用座標，例如「座標 25.05, 121.5 半徑 5 公里內」"}
        。
      </p>
    </>
  ),
});

export const noResults = (site: string, literal?: boolean) => ({
  id: "no-results",
  heading: "找不到合適的結果",
  content: (
    <>
      <p>
        請減少條件，或改用範圍較大的詞。例如找不到「葉綠素
        a」時，可以改找「水質」。
      </p>
      <p>
        有些資料集會註明「資料沒有標示時間，無法確定是否有 2022
        年的資料。」這些資料集仍可能符合需求，請開啟原始資料頁確認。地區、格式等條件也可能有同樣的說明。
      </p>
      <p data-promise="searches-only-this-catalog">
        本網站只搜尋 {site}{" "}
        上公開的資料集，依據是目錄中的標題和說明，以及部分檔案的欄位名稱和開頭文字。
        {!literal &&
          "因此可以詢問「哪裡有水溫資料」，但無法詢問「昨天的水溫是幾度」。"}
      </p>
    </>
  ),
});

export const contents = {
  id: "contents",
  heading: "詢問資料集的內容",
  content: (
    <>
      <p>
        搜尋結果出現後，可以直接詢問資料集的內容，例如「第二筆有水溫嗎？怎麼量的？」網站會列出目錄中的相關說明。如果檔案裡有更多內容，也會引用原文，並附上該檔案的連結。
      </p>
      <p>
        也可以詢問資料集本身的資訊，例如「第二筆是誰發布的？何時更新？」答案來自資料集目錄。
      </p>
      <p data-promise="files-read-in-part">
        網站只讀取了部分 PDF 的開頭和部分 CSV
        的欄位名稱。沒有找到答案，不表示檔案裡沒有，請開啟檔案確認。
      </p>
    </>
  ),
};

export const summary = {
  id: "summary",
  heading: "AI 摘要的可信度",
  content: (
    <>
      <p data-promise="summary-can-be-wrong">
        AI 摘要可能有遺漏或錯誤。引用資料前，請以原始資料頁的內容為準。
      </p>
      <p>
        摘要由 AI
        模型根據目錄中的標題、說明、標籤和檔名撰寫。部分檔案還會提供欄位名稱或一小段內容，但不會提供完整檔案。每句後面的編號對應下方的資料集，可以用來核對。
      </p>
      <p>如果搜尋結果上方出現「產生 AI 摘要」，按下後才會產生摘要。</p>
    </>
  ),
};

export const results = (literal?: boolean) => ({
  id: "results",
  heading: "下載與分享",
  content: (
    <>
      <p>
        按「下載與分享」，可以將清單存成 CSV 或 JSON，或將引用資料存成
        RIS，收合的結果也包含在內。「詳細資料」裡的「下載引用」只存下那一筆的引用資料，格式是
        JSON。兩種檔案都可以匯入 Zotero
        等書目管理軟體，但沒有出版年份，請到原始資料頁查詢。
      </p>
      {literal ? (
        <p>同一個選單的「複製搜尋連結」會分享你搜尋的文字，不包含篩選條件。</p>
      ) : (
        <p>
          同一個選單的「複製搜尋連結」會把主題和篩選條件寫成一個問題。複製後，頁面會顯示這個問題，並列出沒有寫入問題的條件。對方開啟連結後，可以先修改問題再送出，搜尋結果也可能不同。
        </p>
      )}
    </>
  ),
});

export const page = {
  id: "page",
  heading: "頁面操作",
  content: (
    <Table
      head={["想做的事", "做法"]}
      rows={[
        [
          "回到先前的清單",
          "往上捲動，按「先前的結果」查看清單。「回到這個搜尋」會重新搜尋，算一次提問，重新載入頁面後也可以用。按「新搜尋」之後，先前的清單就不再保留。",
        ],
        [
          "分享這次搜尋",
          "按「下載與分享」，再按「複製搜尋連結」。瀏覽器網址列的網址不包含你的搜尋。",
        ],
        ["儲存清單", "按「下載與分享」，再選擇 CSV 或 JSON。"],
        [
          "列印",
          "使用瀏覽器的列印功能。收合的結果不會印出，請先按「看更多」。",
        ],
        [
          "放大文字",
          "使用瀏覽器的縮放功能，例如按 Ctrl 和 +，Mac 請按 ⌘ 和 +。",
        ],
        ["離線使用", "沒有網路時無法使用這個網站，請先下載或列印清單。"],
      ]}
    />
  ),
};

export const terms = (literal?: boolean) => ({
  id: "terms",
  heading: "費用與授權",
  content: (
    <>
      <p>搜尋免費，也不需要帳號。</p>
      <p>
        {!literal && "寫成「可以商用」時，網站會尋找採用開放授權的資料集。"}
        許多資料集沒有標示授權，個別檔案也可能另有條款，使用前請在原始資料頁確認。
      </p>
    </>
  ),
});

export const searchLimits = (allowance: HelpFacts["allowance"]) => ({
  id: "limits",
  heading: "使用限制",
  content: (
    <>
      <p>
        <SearchDuration />
        最多可以提問 <Limit name="searchQuestions" />{" "}
        次，調整條件也計入次數。重新整理頁面後，可以再執行一次先前的搜尋，這也算一次提問。要留存結果，請下載清單。
      </p>
      {allowance && (
        <p>
          <Value name="allowance">
            每位訪客每{period(allowance.seconds)}最多可以提問 {allowance.turns}{" "}
            次
          </Value>
          ，調整條件和「看更多結果」也計入次數。
        </p>
      )}
    </>
  ),
});

/** 「每小時」 for one hour, and 「每 2 小時」 for two. */
function period(seconds: number) {
  const { amount, unit } = largestUnit(seconds);
  const text = inUnit("zh-TW", amount, unit);
  return amount === 1 ? text.replace(/^1\s*/, "") : ` ${text}`;
}

export const catalog = (site: string) => ({
  id: "catalog",
  heading: "下載完整目錄",
  content: (
    <>
      <p>
        完整目錄收錄本站可以搜尋到的 {site}{" "}
        資料集，適合用於統計，或一次比較大量資料集。目錄以壓縮檔提供，內容有變更時會重新產生，通常在夜間進行。
      </p>
      <p>
        請將下列三個連結提供給 Claude Code 或 Codex 等 AI
        工具，再提出問題，例如「哪些單位發布最多水質資料？」熟悉 SQL
        的使用者也可以直接查詢目錄檔。
      </p>
      <ul>
        <li>
          <a href={address.catalog}>下載目錄（SQLite）</a>
        </li>
        <li>
          <a href={address.program} download>
            下載查詢程式（Python）
          </a>
        </li>
        <li>
          <a href={address.skill}>給 AI 工具的說明</a>
        </li>
      </ul>
      <h3>目錄的內容</h3>
      <p>
        目錄包含每個資料集的標題、說明、發布者和檔案清單，以及部分 CSV
        的欄位名稱和部分 PDF 的開頭文字。資料檔本身不在目錄內。
      </p>
      <h3>姓名與更正</h3>
      <p data-promise="catalog-without-contacts">
        我們已移除聯絡人、電子郵件和可辨識的電話號碼。說明和文件中的姓名會保留，因為作者也是資料的一部分。
      </p>
      <p>
        如需更正或移除內容，請聯絡該資料集的發布者。{site}{" "}
        上的內容更正後，目錄會在下次更新時一併更新。
      </p>
    </>
  ),
});
