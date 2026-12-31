import type { ReactNode } from "react";

import { inUnit } from "../duration";
import limits from "../generated/limits";
import {
  type Facts,
  mixed,
  onlySummarize,
  periodOfDays,
} from "../privacy/facts";
import { withNames } from "../privacy/names";
import type { SiteAnswers } from "../site-answer";

const keptFor = (days: number) => {
  const { amount, unit } = periodOfDays(days);
  return inUnit("zh-TW", amount, unit);
};

function processing(services: Facts["services"]) {
  if (services === null)
    return "提問在這個網站管理的伺服器上處理，不會傳送給外部的 AI 服務。";
  if (!services) return "目前無法顯示提問在哪裡處理，請避免輸入個人資料。";
  if (onlySummarize(services))
    return "提問在這個網站管理的伺服器上處理，只有 AI 摘要由外部的 AI 服務撰寫。該服務可能會收到你的提問，請避免輸入個人資料。";
  return `提問可能會傳送給外部的${mixed(services) ? "" : " AI "}服務，請避免輸入個人資料。`;
}

export const siteAnswers: SiteAnswers = (
  site,
  { features, operator, days, services },
) => ({
  "help#usage": withNames`這個網站可以搜尋 ${site} 上公開的資料集，中文或英文都可以。檔案請到各資料集的原始資料頁下載。`,
  "help#conditions":
    "時間、檔案格式等條件可以直接寫在句子裡，例如「2020 年以後，只要 CSV」。時間是指資料記錄的期間，不是上傳的日期。",
  "help#terms":
    "搜尋免費，也不需要帳號。資料的使用方式依各資料集和檔案的授權而定，使用前請到原始資料頁確認。",
  "help#no-results": withNames`網站只搜尋 ${site} 上公開的資料集。找不到合適的結果時，請減少條件，或改用範圍較大的詞。`,
  "help#contents":
    "搜尋結果出現後，可以直接詢問資料集的內容。搜尋只涵蓋部分 PDF 的開頭和部分 CSV 的欄位名稱，完整內容請開啟檔案確認。",
  "help#summary": features.ai_summary
    ? "AI 摘要可能有遺漏或錯誤。每句後面的編號對應下方的資料集，引用前請先核對。"
    : "這個網站沒有 AI 摘要。",
  "help#results":
    "搜尋結果出現後，按「下載與分享」，可以儲存清單、匯出引用資料，或複製搜尋連結。",
  "help#page":
    "按「先前的結果」可以再看那份清單。「回到這個搜尋」會重新搜尋，算一次提問。列印或放大文字時，請使用瀏覽器的功能。沒有網路時無法使用這個網站。",
  "help#limits": `一次搜尋最多可以提問 ${String(limits.searchQuestions)} 次，調整條件也算一次。`,
  "help#catalog": `${features.catalog_file ? "完整目錄可以下載，但不包含資料檔。內容有變更時會重新產生，通常在夜間進行。" : ""}資料集由發布者更新和更正，網站顯示的是目錄上次更新時的內容。`,
  "privacy#records":
    "網站會記錄你的提問，用來改善搜尋品質。請避免輸入個人資料。",
  "privacy#deletion": days
    ? `搜尋紀錄保存 ${keptFor(days.questions)}，期滿後自動刪除，只有網站維護者和系統管理人員可以查看。產生紀錄的服務另有一份紀錄檔，沒有固定的保存天數。`
    : "搜尋紀錄的保存期限依網站的設定而定，只有網站維護者和系統管理人員可以查看。",
  "privacy#processing": processing(services),
  "privacy#essentials": operator
    ? withNames`網站由 ${operator.name} 經營。`
    : "這個網站沒有公布經營者。",
});

export const seePage = (page: ReactNode) => <>詳見{page}。</>;
