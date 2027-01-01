import { Limit } from "../../page-parts";
import { chinese as ofAgents } from "../agents";
import { consent as consents } from "../consent";
import { type Facts, sentOnlySometimes } from "../facts";
import { List, Mail, NoSharing, SharedDays } from "../parts";

export function sharing(facts: Facts) {
  const consent = consents["zh-TW"](facts.operator?.name);
  return {
    id: "test-records",
    heading: "自願提供搜尋紀錄",
    content: (
      <>
        <NoSharing reason={facts.sharing?.unavailable} />
        <p>
          只看搜尋結果，往往無法得知哪個步驟出錯。如果你願意，可以提供一次搜尋的完整過程，協助我們改進網站。提供與否，搜尋結果都相同。
        </p>
        <p>{consent.purpose}</p>
        <p>{consent.contents}</p>
        <p data-promise="ordinary-record-anyway">
          不論是否勾選，網站都會保存一般的<a href="#records">搜尋紀錄</a>。
        </p>
        {facts.services && (
          <p data-promise="sent-outside-anyway">
            在這兩種情況下，你的提問都
            {sentOnlySometimes(facts.services) ? "可能" : "會"}傳送給
            <a href="#ai-services">{ofAgents.outside(facts.services)}</a>
            。撤回或刪除紀錄時，不會一併刪除對方保存的內容。
          </p>
        )}
        <h3>如何提供</h3>
        <p>
          搜尋頁上方出現「協助改進搜尋」時，請在開始搜尋前開啟，閱讀說明後再決定是否勾選。同意只適用於接下來的一次搜尋。
        </p>
        {facts.features.public_entry && (
          <p data-promise="one-shared-search">
            同一個網路的訪客，例如同一所學校或公司，每{" "}
            <Limit name="sharingHours" />
            只能提供一次搜尋的紀錄。次數以網路代碼計算，與紀錄分開存放。
          </p>
        )}
        <h3>保存期限</h3>
        <p data-promise="shared-record-deleted-when-over">
          {facts.sharing ? (
            <>
              紀錄最多保存 <SharedDays days={facts.sharing.days} />
              ，從寫入第一筆紀錄時起算，期滿後自動刪除。
            </>
          ) : (
            "目前無法顯示保存期限和聯絡信箱，請稍後重新整理頁面。"
          )}
        </p>
        <h3>撤回與刪除</h3>
        <p data-promise="delete-while-active">
          搜尋仍有效時，請開啟頁面上方的「已同意提供紀錄」，再按「撤回並刪除紀錄」。網站會停止記錄，並刪除已保存的內容，頁面隨後會顯示紀錄是否已刪除。一般的搜尋紀錄不會一併刪除。
        </p>
        {facts.operator ? (
          <p data-promise="delete-by-mail">
            搜尋已過期，或頁面上已經沒有那次搜尋時，請將紀錄編號寄到{" "}
            <Mail address={facts.operator.email} />
            ，由我們刪除。編號顯示在同一個位置，請在第一次提問後記下。
          </p>
        ) : (
          <p data-promise="delete-without-address">
            搜尋已過期，或頁面上已經沒有那次搜尋時，請向網站經營者提供紀錄編號，要求刪除。編號顯示在同一個位置，請在第一次提問後記下。
          </p>
        )}
        <h3>紀錄內容</h3>
        <List items={consent.included} />
        <h3>不會另外寫進紀錄的資料</h3>
        <List items={consent.leftOut} />
        <h3>存放方式</h3>
        <p>
          紀錄存放在伺服器的私有目錄，與其他紀錄分開，預設最多保存{" "}
          <Limit name="sharedRecords" />{" "}
          次搜尋。紀錄服務運作時，會定期檢查並刪除到期的紀錄。
        </p>
      </>
    ),
  };
}
