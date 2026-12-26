import type { ReactNode } from "react";

import { Limit, Table, Value } from "../page-parts";
import { siteHref } from "../site-chrome";
import { chinese as ofAgents } from "./agents";
import {
  chinese as browser,
  clearSearchStorage,
  searchStorage,
} from "./browser";
import { consent as consents } from "./consent";
import { chinese as countries } from "./countries";
import type { Facts, Service } from "./facts";
import {
  atEntry,
  counted,
  ifShared,
  ifSummarized,
  maySend,
  mixed,
  providers,
} from "./facts";
import { sentCell } from "./inputs";
import { chinese as searchLinks } from "./links";
import { withNames } from "./names";
import type { Texts } from "./outline";
import type { Work } from "./parts";
import {
  DeletionOnRequest,
  Details,
  List,
  Mail,
  monitoringPeriods,
  NoSharing,
  OutsideInShort,
  Period,
  SentOutside,
  SharedDays,
} from "./parts";

const logFileLink = <a href="#source-logs">服務的紀錄檔</a>;

const operator = ({ name, email }: { name: string; email: string }) => ({
  id: "essentials",
  heading: "網站經營者",
  content: (
    <p data-promise="operator">
      {withNames`本網站由 ${name} 經營。`}
      如有資料或隱私方面的問題，請來信 <Mail address={email} />。
    </p>
  ),
});

const records = (facts: Facts) => ({
  id: "records",
  heading: "搜尋紀錄",
  content: (
    <>
      {account(facts)}
      {!facts.features.literal_search && maskedInShort(facts.keepsOriginals)}
      {!facts.features.literal_search && (
        <p>
          搜尋進行時，伺服器會另外暫存提問的原文，
          <Limit name="searchMinutes" />
          後到期。
        </p>
      )}
      {ofAgents.answers(facts)}
      {facts.features.literal_search ? (
        <p>搜尋紀錄不會保存你輸入的搜尋詞，但可能包含你設定的條件。</p>
      ) : (
        <p data-promise="distress-left-out">
          網站判斷你提到想傷害自己時，不會留下這次提問的搜尋紀錄。判斷可能有誤。無法判斷時，仍會留下紀錄，但不包含提問的內容。
        </p>
      )}
    </>
  ),
});

function account({ keepsAddresses, features }: Facts) {
  const recorded = `我們會記錄你的${features.literal_search ? "搜尋" : "提問"}、調整的條件、${features.ai_summary ? "AI 摘要的處理情形、" : ""}點選的資料集和回饋，用來改善搜尋品質。`;
  if (keepsAddresses === false)
    return (
      <p data-promise="records-without-account">
        {recorded}紀錄不包含帳號或 IP 位址。
      </p>
    );
  return (
    <p data-promise="records-can-lead-to-address">
      {recorded}
      {keepsAddresses && (
        <>
          紀錄不包含帳號，但可以透過連線紀錄查到 IP 位址，請參閱
          <a href="#connection">IP 位址與 Cookie</a>。
        </>
      )}
    </p>
  );
}

function maskedInShort(keepsOriginals: Facts["keepsOriginals"]) {
  if (keepsOriginals === false)
    return (
      <p data-promise="masked-before-saving">
        符合常見格式的電子郵件、電話號碼、臺灣身分證字號和居留證號，會在儲存前遮蔽。姓名、地址等其他內容不會遮蔽，請避免輸入。
      </p>
    );
  return (
    <p data-promise="originals-kept">
      {keepsOriginals && "我們也會保存提問的原文，不會遮蔽任何內容。"}
      請避免輸入姓名、地址、電話號碼等個人資料。
    </p>
  );
}

const deletion = (facts: Facts) => ({
  id: "deletion",
  heading: "保存與刪除",
  content: (
    <>
      <p data-promise="deleted-when-over">
        {keptFor(facts)}只有網站維護者和系統管理人員可以查看。
        {facts.days !== null && (
          <>
            產生紀錄的服務另有一份紀錄檔，沒有固定的保存天數，詳見{logFileLink}
            。
          </>
        )}
      </p>
      <DeletionOnRequest
        facts={facts}
        reason="由於紀錄不包含帳號或 IP 位址，我們通常無法確認哪些紀錄屬於你，因此一般不提供個別刪除。"
        request={(address) =>
          facts.features.literal_search ? (
            <>
              如果你想刪除某筆紀錄，可以寄信到 {address}{" "}
              申請，並說明大約時間和你設定的條件。我們會在 30 天內回覆是否刪除。
            </>
          ) : (
            <>
              如果你的提問包含可以辨識身分的內容，可以寄信到 {address}{" "}
              申請刪除，並說明提問的內容和大約時間。我們會在 30
              天內回覆是否刪除。
            </>
          )
        }
      />
      {facts.features.sharing && (
        <p data-promise="shared-record-can-go">
          如果你同意「協助改進搜尋」，我們會另外保存該次搜尋的原文
          {facts.sharing && (
            <>
              ，最長 <SharedDays days={facts.sharing.days} />
            </>
          )}
          。這份紀錄可以要求刪除。
        </p>
      )}
    </>
  ),
});

function keptFor({ days, operator: contact }: Facts) {
  if (days)
    return (
      <>
        紀錄保存 <Period of="questions" days={days.questions} />
        ，期滿後自動刪除，
      </>
    );
  if (days === null)
    return <>紀錄只留在產生紀錄的服務中，保存規則見{logFileLink}，</>;
  return <>{unknownPeriod(contact)}紀錄期滿後自動刪除，</>;
}

const unknown = (what: string, contact: Facts["operator"]) => (
  <Value name="unknown">
    目前無法顯示{what}，請稍後重新整理頁面
    {contact && "，或來信詢問"}。
  </Value>
);

const unknownPeriod = (contact: Facts["operator"]) =>
  unknown("保存期限", contact);

const unknownService = ({ operator: contact }: Pick<Facts, "operator">) =>
  unknown("提問是否會傳送給外部的 AI 服務", contact);

const connection = (facts: Facts) => ({
  id: "connection",
  heading: "IP 位址與 Cookie",
  content: (
    <>
      {addressUse(facts)}
      <p data-promise="cookies-only-for-access">
        Cookie 只用於排除自動程式和計算提問次數，最長保留{" "}
        <Limit name="passHours" />。
      </p>
    </>
  ),
});

function addressUse({ keepsAddresses, days }: Facts) {
  if (keepsAddresses === false)
    return (
      <p data-promise="address-not-kept">
        網站會暫時使用你的 IP
        位址，用來排除自動程式、計算提問次數和防止濫用。連線紀錄不保存 IP
        位址，只保存由 IP 位址換算的代碼。
      </p>
    );
  return (
    <p data-promise="address-kept">
      網站會使用你的 IP 位址，用來排除自動程式、計算提問次數和防止濫用。
      {keepsAddresses && (
        <>
          連線紀錄也會保存 IP 位址、瀏覽器的版本資訊和請求編號
          {days && (
            <>
              ，期限為 <Period of="access" days={days.access} />
            </>
          )}
          {days === null && <>，保存規則見{logFileLink}</>}
          。搜尋紀錄有相同的編號，因此在這段期間，可以查出某次搜尋來自哪個 IP
          位址。
        </>
      )}
    </p>
  );
}

const processing = (facts: Facts) => ({
  id: "processing",
  heading: "處理資料的地點",
  content:
    facts.services === null ? (
      <p data-promise="no-outside-service">
        {ofAgents.allHere(facts)}
        網站沒有廣告，也不使用第三方分析服務。
      </p>
    ) : (
      <>
        {!facts.modelsKnown && (
          <p data-promise="outside-service-unknown">
            {unknownService(facts)}在此之前，請避免輸入個人資料。
          </p>
        )}
        {facts.services && outsideInShort(facts.services, facts)}
        <p data-promise="no-advertising">
          網站沒有廣告，也不使用第三方分析服務。
        </p>
      </>
    ),
});

const named = (services: Service[]) =>
  providers(services).reduce((names, name) => withNames`${names} 和 ${name}`);

const outsideInShort = (services: Service[], facts: Facts) => (
  <>
    <OutsideInShort {...facts} services={services} words={outside} />
    <p data-promise="outside-service-rules">
      提問不會先遮蔽，請避免輸入個人資料。{rulesOf(services)}詳見
      <a href="#ai-services">{ofAgents.outside(services)}</a>。
    </p>
  </>
);

const forQuestions = {
  gets: "提問原文、搜尋的主題和條件，以及資料集的公開資訊",
  sent: sentCell("question", "zh-TW"),
};
const outside = {
  search: "搜尋在我們管理的伺服器上執行。",
  searchAndSummary: "搜尋和 AI 摘要都在我們管理的伺服器上執行。",
  inShort: (provider: string, { use, gets }: Work) =>
    withNames`${use}時，會使用 ${provider} 的 AI 服務。對方會收到你的${gets}。`,
  agents: ofAgents.service,
  works: {
    answer: {
      ...forQuestions,
      use: "理解提問和撰寫 AI 摘要",
      purpose: "理解提問並撰寫 AI 摘要",
    },
    question: { ...forQuestions, use: "理解提問", purpose: "理解提問" },
    summary: {
      use: "撰寫 AI 摘要",
      gets: "提問原文，或搜尋的主題和你提到的地點，以及資料集的公開資訊",
      purpose: "撰寫 AI 摘要",
      sent: sentCell("summary", "zh-TW"),
    },
    scope: {
      use: "判斷提問是否與資料有關",
      gets: "提問原文、搜尋的主題，以及提問中出現的資料集代碼",
      purpose: "判斷提問是否與資料有關",
      sent: sentCell("scope", "zh-TW"),
    },
  },
};

const rulesOf = (services: Service[]) =>
  withNames`對方如何使用這些內容，以及保存多久，依 ${named(services)} 的規定辦理。`;

function sharing(facts: Facts) {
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
            {maySend(facts.services) ? "可能" : "會"}傳送給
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
          搜尋仍有效時，請開啟頁面上方的「已同意提供紀錄」，再按「撤回並刪除紀錄」。網站會停止記錄，並刪除已保存的內容，頁面隨後會顯示紀錄是否已刪除。
        </p>
        {facts.operator ? (
          <p data-promise="delete-by-mail">
            搜尋已結束或無法取回時，請將紀錄編號寄到{" "}
            <Mail address={facts.operator.email} />
            ，由我們刪除。編號顯示在同一個位置，請在第一次提問後記下。
          </p>
        ) : (
          <p data-promise="delete-without-address">
            搜尋已結束或無法取回時，請向網站經營者提供紀錄編號，要求刪除。編號顯示在同一個位置，請在第一次提問後記下。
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

const allData = (facts: Facts) => ({
  id: "all-data",
  heading: "資料一覽",
  content: (
    <>
      <p>
        下表列出網站處理的所有資料。各項資料的欄位和處理方式，列於表格之後。
        {facts.days === undefined && unknownPeriod(facts.operator)}
      </p>
      <Table
        head={["資料", "保存期限", "可以查看的人"]}
        rows={dataRows(facts)}
      />
      <p data-promise="deleted-early">
        {facts.days === null
          ? "搜尋紀錄和連線紀錄只留在產生紀錄的服務中"
          : `儲存空間不足時，較舊的搜尋紀錄${facts.accessKept ? "、連線紀錄" : ""}和統計會提早刪除。搜尋紀錄${facts.accessKept ? "和連線紀錄" : ""}另有一份留在產生紀錄的服務中`}
        ，保存規則見{logFileLink}。
      </p>
    </>
  ),
});

function dataRows(facts: Facts): ReactNode[][] {
  const kept = monitoringPeriods(facts, <>見{logFileLink}</>, "目前無法顯示");
  const maintainers = "維護者和指定的事件處理人員";
  const watchers = "可以使用監控系統的維護者";
  return [
    [
      <a href="#search-events">搜尋、點選與回饋</a>,
      kept("questions"),
      "網站維護者和系統管理人員",
    ],
    [
      <a href="#sessions">進行中的搜尋</a>,
      <Limit name="searchMinutes" />,
      "你自己，以及可以存取伺服器儲存空間的維護者",
    ],
    ...(facts.services === null ? [] : [sentRow(facts)]),
    [
      <a href="#search-links">分享搜尋的連結</a>,
      "不保存在網站上",
      "取得連結的人",
    ],
    ...ifShared(facts, [
      <a href="#test-records">自願提供的搜尋紀錄</a>,
      facts.sharing ? <SharedDays days={facts.sharing.days} /> : "目前無法顯示",
      "獲准的維護者",
    ]),
    ...(facts.features.public_entry ? [] : [browser.row]),
    ...atEntry(facts, [
      <a href="#cookies">人機驗證與 Cookie</a>,
      <>
        最長 <Limit name="passHours" />
      </>,
      "你自己，以及管理伺服器的維護者",
    ]),
    ...atEntry(facts, [
      <a href="#quotas">提問次數</a>,
      "計算期間結束為止",
      "可以存取次數資料的維護者",
    ]),
    [<a href="#access-logs">連線紀錄</a>, kept("access"), maintainers],
    ...atEntry(facts, [
      <a href="#abuse-audit">異常流量與暫時封鎖</a>,
      <>
        計數最長 <Limit name="abuseCountMinutes" />
        ，紀錄
        {facts.days === null ? "" : " "}
        {kept("access")}
      </>,
      maintainers,
    ]),
    ...counted<ReactNode[]>(
      facts,
      [<a href="#metrics">用量與效能統計</a>, kept("metrics"), watchers],
      [
        <a href="#country-counts">國家或地區統計</a>,
        facts.countsCountries === undefined
          ? "如有統計，目前無法顯示期限"
          : kept("metrics"),
        watchers,
      ],
    ),
  ];
}

const sentRow = ({ services, modelsKnown }: Facts): ReactNode[] => [
  <a href="#ai-services">
    傳送給{mixed(services) ? "外部服務" : "外部 AI 服務"}的內容
  </a>,
  services
    ? withNames`由 ${named(services)} 決定${modelsKnown ? "" : othersHidden}`
    : "如有傳送，目前無法顯示期限",
  services
    ? `${named(services)}${modelsKnown ? "" : othersHidden}`
    : "如有傳送，目前無法顯示對象",
];
const othersHidden = "；其他服務目前無法顯示";

const searchEvents = ({ keepsOriginals, days, features }: Facts) => ({
  id: "search-events",
  heading: "搜尋、點選與回饋",
  content: (
    <>
      <p>
        你提問、調整條件、點選結果或給予回饋
        {features.ai_summary && "，以及頁面要求產生 AI 摘要"}
        時，網站會各新增一筆紀錄，用來分析搜尋品質。
      </p>
      {!features.literal_search && masked(keepsOriginals)}
      <Details label="記錄的欄位和存放方式">
        <Table
          head={["時機", "記錄的欄位"]}
          rows={[
            [
              features.literal_search ? "搜尋或調整條件" : "提問或調整條件",
              features.literal_search
                ? "時間、條件、結果、處理時間、狀態和編號"
                : "時間；輸入的是文字還是條件；遮蔽後的提問和套用的條件；提問是否在服務範圍內，以及你是否選擇仍要搜尋；網站的處理方式和原因；列出的資料集、順序和相關結果的筆數；各步驟和整次處理的時間；呼叫各模型的次數、等待時間，以及再次請模型規劃搜尋的原因；結果狀態、原因和 HTTP 狀態碼；請求、搜尋和回合的編號",
            ],
            ...ifSummarized({ features }, [
              "頁面要求產生 AI 摘要",
              "時間；請求、搜尋和回合的編號；是否顯示了摘要，以及沒有顯示的原因；摘要中保留、改用目錄資訊和刪去的句數，以及各自的原因",
            ]),
            [
              "點選結果或給予回饋",
              `時間；點選結果、評價${features.literal_search ? "結果" : "回答"}是否有幫助，或標示結果不相關；請求、搜尋和回合的編號；資料集和排名；變更回饋時，原本的選項`,
            ],
          ]}
        />
        <p>
          紀錄{days !== null && "先"}寫入{logFileLink}
          {days !== null && "，再集中保存在私有的日誌系統 Loki"}
          {days && (
            <>
              ，期限為 <Period of="questions" days={days.questions} exact />
            </>
          )}
          。未能寫入的紀錄只計算筆數。
        </p>
      </Details>
    </>
  ),
});

function masked(keepsOriginals: Facts["keepsOriginals"]) {
  const formats =
    "提問和條件中，符合電子郵件、電話號碼、臺灣身分證字號或居留證號格式的內容會先遮蔽";
  if (keepsOriginals === false)
    return (
      <p data-promise="only-masked-kept">
        {formats}
        ，網站只保存遮蔽後的版本。其他內容不會遮蔽，仍可能讓人認出你。不保存的提問列於「重點摘要」。
      </p>
    );
  return (
    <p data-promise="masked-and-original-kept">
      {formats}
      {keepsOriginals && "，但提問遮蔽前的原文也會保存"}
      。紀錄仍可能讓人認出你。不保存的提問列於「重點摘要」。
    </p>
  );
}

const activeSearch = ({ features }: Facts) => ({
  id: "sessions",
  heading: "進行中的搜尋",
  content: (
    <>
      {features.literal_search ? (
        <p>
          為了讓你在連線中斷後取回結果，伺服器會暫存這次搜尋的主題、條件、結果和最近一次的回覆。
        </p>
      ) : (
        <p>
          為了讓你繼續提問，並在連線中斷後取回結果，伺服器會暫存目前的條件、結果和最近一次的回覆，以及最近一次搜尋的提問原文。詢問個別資料集時，也可能包括該次提問。
        </p>
      )}
      <p>
        為了讓你回到先前的結果，伺服器也會暫存最近幾次搜尋的主題、條件
        {!features.literal_search && "和譯文"}，最多五次。按「新搜尋」
        {features.sharing && "或刪除自願提供的紀錄"}時，這些內容會一併清除。
      </p>
      <p data-promise="search-expires">
        保存期間從第一次提問起算，共 <Limit name="searchMinutes" />
        。已完成的回覆最多保留 <Limit name="replyMinutes" />
        ，並且不會超過搜尋的保存期間。
      </p>
      <Details label="伺服器的存放方式">
        <p>
          伺服器也會暫存搜尋的編號
          {features.sharing && "，以及你是否同意提供紀錄"}
          。只有你自己的瀏覽器可以取用你的搜尋。
        </p>
        <p>
          {features.sharing
            ? "如果你自願提供搜尋紀錄，網站會將這次搜尋暫存在記憶體中，直到搜尋到期或網站重新啟動。其他搜尋則暫存在不對外開放的 Redis 資料庫中。"
            : "你的搜尋暫存在不對外開放的 Redis 資料庫中。"}
          {!features.literal_search &&
            "負責搜尋的程式也會在記憶體中暫存譯文和評分，直到你的搜尋到期。"}
        </p>
        <p>
          Redis
          在磁碟上另有一份檔案，正常運作時每小時重寫一次，並清除已到期的資料。
        </p>
      </Details>
    </>
  ),
});

const services = ({ services: known, ...facts }: Facts) => ({
  id: "ai-services",
  heading: ofAgents.outside(known),
  content: known ? (
    <>
      {!facts.modelsKnown && (
        <p data-promise="outside-service-unknown">{unknownService(facts)}</p>
      )}
      <p data-promise="what-goes-outside">
        你提問或調整條件時，伺服器會視需要傳送下列內容。不會留下搜尋紀錄的提問，也同樣會傳送。
      </p>
      <SentOutside
        head={["用途", "服務的經營者", "傳送的內容"]}
        services={known}
        words={outside}
      />
      <p data-promise="outside-without-address">
        傳送的內容不包含你的 IP 位址、Cookie
        和瀏覽器的版本資訊。提問不會先遮蔽，其中的電子郵件、電話號碼等內容也
        {maySend(known) ? "可能" : "會"}一併傳送。
      </p>
      <p data-promise="rules-of-the-service">
        {rulesOf(known)}刪除網站上的紀錄時，不會一併刪除對方保存的內容。
      </p>
    </>
  ) : (
    <p data-promise="outside-service-unknown">{unknownService(facts)}</p>
  ),
});

const cookies = {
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
            "計算提問次數，包含加密的訪客代碼、額度群組和到期時間",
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
            "驗證前的提問和尚未送出的文字",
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

// The link carries the language of the moment.
const quotas = () => ({
  id: "quotas",
  heading: "提問次數",
  content: (
    <>
      <p>
        為了讓所有訪客都能使用，網站會分別計算每位訪客、每個網路和整個網站的提問次數，以及開始新搜尋的次數。每種次數有固定的計算期間，期間結束後隨即失效。你的上限列於
        <a href={siteHref("/help#limits")}>使用說明</a>。
      </p>
      <Details label="計算方式">
        <p data-promise="counters-without-address">
          網站以訪客 Cookie
          辨認同一位訪客。計數只使用訪客代碼、網路代碼和計算期間，不包含 IP
          位址。網路代碼由 IP 位址的前段和金鑰算出：IPv4 取前 24 位元，IPv6 取前
          48 位元。
        </p>
        <p>
          計數存放在入口專用的 Redis
          資料庫。它在磁碟上的檔案約每小時重寫一次，並清除已到期的計數。
        </p>
      </Details>
    </>
  ),
});

const accessLogs = ({ keepsAddresses, accessKept, days, features }: Facts) => ({
  id: "access-logs",
  heading: "連線紀錄",
  content: (
    <>
      <p>
        網站的服務會記錄每次連線的結果和處理時間，用來維護服務和調查異常情形。
      </p>
      {keepsAddresses === false ? (
        <p data-promise="logs-without-address">
          紀錄不包含 IP 位址、瀏覽器的版本資訊、完整網址、提問和 Cookie。
        </p>
      ) : (
        <p data-promise="logs-without-questions">
          {keepsAddresses &&
            "紀錄包含 IP 位址、瀏覽器的版本資訊和請求編號，可以和搜尋紀錄互相對照。"}
          紀錄不包含完整網址、提問和 Cookie。
        </p>
      )}
      <Details label="記錄的欄位和保存範圍">
        <p>
          所有紀錄都有請求編號、HTTP
          狀態碼和處理時間。依服務不同，還有事件類型和網站功能的類別，或 HTTP
          方法。
          {features.public_entry && (
            <>
              部分紀錄另有網路代碼、抽樣計數、封鎖標記，或請求轉送到其他服務時的編號。網路代碼的算法與提問次數相同，但金鑰每{" "}
              <Limit name="sourceKeyHours" />
              更換。
            </>
          )}
        </p>
        {accessKept && (
          <p>
            集中保存在 Loki
            的，只有請求速度過快、超過次數上限、驗證失敗、其他服務發生錯誤和異常流量的紀錄
            {keepsAddresses && "，以及上述包含 IP 位址的紀錄"}
            {days && (
              <>
                ，期限為 <Period of="access" days={days.access} exact />
              </>
            )}
            。
          </p>
        )}
      </Details>
    </>
  ),
});

const abuse = ({ days }: Facts) => ({
  id: "abuse-audit",
  heading: "異常流量與暫時封鎖",
  content: (
    <>
      <p>
        為了防止濫用，網站會短暫計算異常的請求。驗證失敗、超過個人的次數上限，或提出不安全的要求達到一定次數時，可能暫時封鎖{" "}
        <Limit name="abuseBlockMinutes" />。
        {days !== null && "重複送出相同的提問只會通知維護者，不會封鎖。"}
      </p>
      <Details label="辨識、計數和記錄方式">
        <p>
          網站的入口在記憶體中使用完整的 IP
          位址，限制同時連線數和請求速度。封鎖則以 IP 位址加上驗證編號或通行
          Cookie
          的雜湊值辨認，因此不影響同一個網路的其他訪客。比對重複的提問時，網站會先將提問整理成統一的寫法，再換算成有金鑰的短期代碼。
        </p>
        <p data-promise="blocks-only-in-memory">
          計數和封鎖狀態只存放在記憶體。異常計數最長{" "}
          <Limit name="abuseCountMinutes" />
          ，抽樣計數 <Limit name="abuseSampleMinutes" />。
        </p>
        <p>
          封鎖和重複的提問會留下紀錄，包含觸發的規則、請求編號、由完整 IP
          位址和金鑰算出的短期代碼，以及封鎖秒數。速度過快、超過上限或遭封鎖的請求只抽樣記錄。這些紀錄的期限與連線紀錄相同。
        </p>
      </Details>
    </>
  ),
});

const logFiles = ({ days, accessKept }: Facts) => ({
  id: "source-logs",
  heading: "服務的紀錄檔",
  content: (
    <>
      <p data-promise="log-files-by-size">
        {days === null
          ? "搜尋紀錄和連線紀錄只留在產生紀錄的服務中。"
          : `搜尋紀錄和連線紀錄${accessKept ? "除了集中保存，也" : ""}會留在產生紀錄的服務中。`}
        每個容器最多保留 <Limit name="logFiles" /> 個檔案，每個{" "}
        <Limit name="logFileMebibytes" />
        ，寫滿後換用新檔。
      </p>
      <p data-promise="last-log-file">
        系統每天刪除超過 <Limit name="logFileHours" />
        沒有寫入的舊檔。使用中的檔案沒有固定的天數上限。容器停止後，最後一個檔案會留到容器被替換或移除為止。如果對外入口使用另外的主機，該主機也有紀錄檔，同樣依大小更換。
      </p>
      <p>可以查看的人，是有權讀取伺服器紀錄檔的維護者和指定的事件處理人員。</p>
    </>
  ),
});

const metrics = ({ days, features }: Facts) => ({
  id: "metrics",
  heading: "用量與效能統計",
  content: (
    <>
      <p data-promise="metrics-without-persons">
        網站會統計提問次數、處理時間、點選和回饋等數字，用來掌握運作情形。統計不包含提問、IP
        位址和訪客代碼。
      </p>
      <Details label="統計項目和保存期限">
        <p>
          統計項目還有結果狀態、
          {!features.literal_search &&
            "各類拒絕、請你補充說明的次數、後續提問、"}
          沒有結果或只有較不相關結果的比例、套用的地理條件，以及未能寫入的紀錄。
          {features.ai_summary && "AI 摘要的次數會依結果統計。"}
          {!features.literal_search && "再次詢問語言模型的次數會依原因統計。"}
          {features.public_entry &&
            "人機驗證、入口拒絕、暫時封鎖、錯誤和異常流量，也各有請求和事件的總數。"}
        </p>
        <p>
          統計保存在私有的監控系統 Prometheus
          {days && (
            <>
              ，期限為 <Period of="metrics" days={days.metrics} exact />
            </>
          )}
          。監控儀表板上的事件註記最多保留 <Limit name="dashboardNoteDays" />
          ，警示通知紀錄保留 <Limit name="alarmRecordDays" />。
        </p>
      </Details>
    </>
  ),
});

export const chinese: Texts = {
  tabs: {
    essentials: "重點摘要",
    sharing: "協助改進搜尋",
    allData: "資料明細",
  },
  operator,
  records,
  deletion,
  connection,
  processing,
  sharing,
  allData,
  searchEvents,
  activeSearch,
  services,
  searchLinks,
  cookies,
  browser: browser.section,
  quotas,
  accessLogs,
  abuse,
  logFiles,
  metrics,
  countries,
};
