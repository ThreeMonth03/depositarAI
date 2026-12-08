# 既有前端監控收據與告警

現行站台排程見[外部心跳監控](../guide/operations.md#external-heartbeat)。
即時唯讀檢查沿用此觀察器的首次故障與恢復轉移，每次由當下的探測結果判讀。
既有前端監控收據仍可由下方的觀察器判讀。資料集可見性檢查見[排程安裝](DATA_FRESHNESS.md#安裝排程)。

## 告警狀態與事件欄位

[`observe_cron`](../../search/operations/deployment/frontend/alert.py) 接收同一次擷取的
`last-run.json` 與 `last-check.json` 位元組，缺檔傳入 `None`。呼叫端提供帶時區的觀察
時間、正整數秒數 TTL、該監控對象專用的本機 0700 狀態目錄，以及 sink。觀察點負責驗證
收據與輸出的來源。讀取正在更新的 cron 檔案時，`retry_snapshot` 須能有界地重新擷取兩檔。
遇到缺檔或摘要不符時，每隔 50 毫秒重讀，最多兩次。重讀後仍缺檔或摘要不符會開啟故障。
已確認完整或離線的快照可直接傳入。前端與 API revision 分別透過
`verified_revisions` 提供，值取自獨立驗證的部署身分。

| 判讀 | 狀態轉移 |
| --- | --- |
| `heartbeat_missing`、`heartbeat_invalid`、`digest_mismatch` | 缺少檔案、收據不合法或摘要不配對，開啟一次故障 |
| `stale` | 自完成時間起已達 TTL，開啟一次故障 |
| `checker_failed`、`checker_output_invalid` | 新配對的非零退出，或退出 0 但未符合成功契約，開啟一次故障 |
| `lock_skipped` | 已另行確認當次鎖略過，且仍有新鮮配對。保留現有故障狀態 |
| `awaiting_update` | 已判讀該次完成、已經收到更高序號、該次成功曾在鎖略過時看到，或已無法確認新舊順序。保留現有故障狀態 |
| `ok` | 新鮮配對的 checker 成功結果符合現行 schema、對話契約、首頁、資產與 TLS 身分驗證。有進行中的故障時發出一次恢復 |

封存版本的 cron 在略過鎖時沒有新的收據或日誌。呼叫端只有在另知該次略過時才傳入
`lock_skipped=True`。先判斷缺檔、摘要與過期，避免略過掩蓋失聯。
在略過時看到的失敗收據，之後正常讀到仍可判為故障。
收據在相同 `run_epoch` 內依序號判讀，UTC 完成時間用於 TTL。尚未收到有序號的收據時，舊收據沿用
完成時間與執行識別，恢復須有較晚的完成時間。觀察點記住序號後，缺少序號的收據仍可
報告故障，但無法解除告警。
封存版本的 cron 在計數與收據序號同時遺失時仍可發布新配對。已記住序號的觀察點看到新的
`run_epoch` 後會保留已開啟的告警，等待操作者驗證新來源並建立獨立的觀察器狀態目錄。
一次故障持續期間只發首個事件，即使原因改變也沿用同一次故障。收到較新的成功證據後，
下一次故障可再次告警。CPU 範例使用 900 秒 TTL。

事件與 INFO 日誌共用下列 JSON 欄位。失敗與過期時，服務與版本欄位為 `unknown`。

| 欄位 | 內容 |
| --- | --- |
| `schema_version`, `event_id` | 事件版本 `1` 與穩定的事件 ID |
| `kind`, `status` | `fault` 與故障原因，或 `recovered` 與 `ok` |
| `observed_at`, `checked_at`, `exit_code` | UTC 觀察時間、已配對收據的 UTC 完成時間與退出碼。後兩項缺觀測為 `null` |
| `frontend_revision`, `api_revision` | 與對應已驗證部署 revision 相同的完整 Git revision，其餘為 `unknown`。重送時再次比對 |
| `frontend`, `upstream_tls` | 首頁與上游 TLS 版本身分據 checker 對應證據標為 `ok` 或 `unknown` |
| `gpu`, `storage` | 此 checker 未觀測，固定為 `unknown` |

私有 `alert-state.json` 與 `alert-state-backup.json`（皆為 0600）各保存最近的執行順序、
判讀狀態、故障與待交付事件。目錄鎖協調同時執行的程序，主檔與副本都使用原子取代。
主檔缺檔或內容無效時使用有效的副本。主檔有效時由主檔重建受損的副本。兩份都就緒後才送出事件，
sink 成功返回後才清除待交付事件。若偵測到毀損且無有效副本，觀察器須重新建立觀察基準後
才能採用成功結果。兩份都遺失時，先前的判讀與事件 ID 已無法還原。
若在送出後、確認前中斷，下一次呼叫先以同一事件 ID 重送，再以時序判斷是否接納新觀察。
sink 依 ID 去重。CPU fixture 使用記憶體 mock sink。
