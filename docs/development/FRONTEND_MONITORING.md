# 私有前端定時健康檢查

> **退役路線。** 此頁的 VM BFF 配對檢查已由辦公室 HTTPS 邊緣入口取代，不再支援。
> 現行部署與回復見[辦公室 HTTPS 邊緣入口](../guide/operations.md#office-edge-tls)。以下內容供歷史部署查閱。

這個方案以 systemd user timer 或既有 cron 定時執行
[`check_search_web.py`](../../scripts/check_search_web.py)，不增加監控服務或資料庫。
範例檔不會自行安裝、啟用或修改現役部署。它沿用 schema3 profile 明確選擇
`private` 或 `intranet-http`，從前端 VM 連到已驗證 Compose 的綁定位址，不需要筆電 SSH tunnel。
內網模式也會核對 CIDR 規則與容器實際掛載內容。
公眾 APISIX／Anubis 入口有不同的拓樸，不能直接拿這個 checker 當作其完整驗收。

檢查核對容器的 image／revision、安全設定與網路邊界、首頁及 JS／CSS，再從現役
BFF 內驗證上游 HTTPS：匿名 `/v1/version` 須回 401，使用既有服務 key 後須回 200，
且 API revision、catalog manifest、contract4 與平台映像身分符合指定部署收據。key 只在 BFF 內讀取，
不放入 unit、命令列或 journal。詳細邊界見[唯讀檢查說明](FRONTEND_CHECK.md)。

這些檢查不送搜尋 query、不建立搜尋 session、不呼叫 `/readyz` 或模型，也不重啟、
重建或更新服務。通過只能證明當下私有前端與 TLS version 路徑正常，不能證明 GPU 推論、
模型常駐 VRAM、搜尋品質、OIDC、實際防爬挑戰或外部使用者的網路路徑正常。
它也不檢查磁碟容量或 quota。已經排程但出現異常時，先看下方的[結果判讀](#判讀結果)，
不需重新安裝排程。

## 先手動核對

操作帳號需要既有 Docker 權限。將 checker 放在已檢閱、固定 Git revision 的 operator
source 目錄；不要讓 unit 指向會被其他開發流程改寫的 checkout，也不要排程 `git pull`。
operator source 的 revision 可以與現役前端不同；受檢版本與 image IDs 仍須來自已驗證的
部署收據，不能從當下服務回應反過來接受新身分。

依[設定範例](../../deploy/env/frontend-check.example.json)建立 Git 外的 check 設定。
設定檔與既有 frontend env file 應由操作帳號擁有，權限使用 0400／0600，直接父目錄 0700。
先替換下列絕對路徑，手動執行：

```bash
/usr/bin/python3 -I -S -B /absolute/pinned/operator-source/scripts/check_search_web.py \
  --config /absolute/private/frontend/check.json
```

成功會輸出固定結構的 JSON，`status` 為 `frontend_checked`，退出碼為 0；失敗退出碼為 1，
並回固定錯誤 JSON。先處理失敗原因，再排程；不要修改預期 revision、image 或 manifest
來消除警示。此步只執行唯讀 checker，不會送 query。

## 判讀結果

先確認這是一次新執行，再判斷結果。Cron 依 `last-run.json` 的 UTC `checked_at`、
`exit_code` 及私有的 `last-check.json` 輸出查核；systemd 直接執行 checker，
不經 cron wrapper，也不產生這兩份檔案，須核對本次 unit 執行結果與 journal 時間。

| 觀察 | 意義 | 下一步 |
| --- | --- | --- |
| 已確認本次 checker 退出 0，輸出 `frontend_checked` | 當次前端與 TLS version 路徑通過 | 保留時間與版本；其他健康範圍仍未驗證 |
| 結果不存在或時間已過期 | 沒有目前健康證據；尚不知是排程、主機或連線問題 | 查看原有 cron／timer 與主機可達性 |
| Checker 退出 1，回 `frontend_check_failed` | 檢查失敗，沒有細分根因 | 依[checker 故障說明](FRONTEND_CHECK.md#檢查失敗時)核對部署配對 |
| Cron wrapper 退出 124／137 | 124 為逾時；137 可能被強制終止 | 查該次時間與結果；不據此重啟服務或 GPU |
| Cron wrapper 退出 74 | 暫存或結果寫入失敗；checker 可能尚未執行 | 核對私有結果目錄的空間、權限與可用性 |
| Cron wrapper 退出 78 | 私有結果目錄不符要求，checker 尚未執行 | 核對指定目錄的擁有者、0700 與非 symlink；不直接修改不明目錄 |
| Wrapper 退出 0，但沒有新檢查完成 | 可能因鎖已占用而略過 | 查既有執行與最近結果；不能送出健康 heartbeat |
| `last-run.json` 沒有 `output_sha256`，或與 `last-check.json` 的 SHA-256 不符 | 未確認：舊版收據、更新中或曾中斷，不能視為完整成功 | 保留原檔與時間，核對該次執行，不拿舊成功補齊 |

`last-check.json` 先替換，`last-run.json` 隨後替換。`last-run.json` 記錄該次完成的
`run_id`、單調遞增的 `run_sequence` 與私有輸出的 `output_sha256`。讀者以摘要核對輸出
位元組，以序號判斷各次完成的順序，包括同一秒內完成的檢查。
鎖占用時 wrapper 直接退出 0，不跑 checker、不更新結果；這也不是一次成功檢查。
systemd timer 為 active 或歷史 `Result=success` 同樣不足以證明目前健康。
Checker 已非零退出時，後續結果寫入失敗仍保留原退出碼，不一定會看到 74。
成功的 checker 若遇到摘要或結果寫入失敗，wrapper 退出 74，且不發布新收據。

相同輸出位元組在不同次執行會有相同摘要，所以摘要只證明配對，不證明新鮮；
仍須檢查 `checked_at` 沒有過期。摘要也不使通知通道或外部告警成為已實作。

讀取時只取一次快照，再只驗證快照，不要對仍會被替換的檔案重複讀取、分別解析：

```bash
(
    umask 077
    monitor=/absolute/private/frontend-monitor
    snapshot=
    cleanup() { [ -z "$snapshot" ] || rm -rf -- "$snapshot"; }
    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    snapshot=$(mktemp -d) || exit 1
    [ -n "$snapshot" ] && [ -d "$snapshot" ] || exit 1
    chmod 700 -- "$snapshot" || exit 1
    cp -- "$monitor/last-run.json" "$snapshot/run.json" || exit 1
    cp -- "$monitor/last-check.json" "$snapshot/check.json" || exit 1
    actual=$(sha256sum <"$snapshot/check.json") || exit 1
    actual=${actual%% *}
    expected=$(python3 -I -S -B -c 'import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    value = json.load(stream)["output_sha256"]
if not isinstance(value, str):
    raise SystemExit(1)
print(value)' "$snapshot/run.json" 2>/dev/null) || exit 1
    [ "${#actual}" -eq 64 ] && [ "$actual" = "$expected" ] || exit 1
    cat -- "$snapshot/run.json" "$snapshot/check.json" || exit 1
) || echo '快照未確認：不採用健康結論' >&2
```

每個步驟都以明確的 `|| exit 1` 結束，不依賴 `set -e`（它在 `||` 之後的子 shell 內不生效），
所以任何一步失敗，包含 `mktemp` 或 `chmod`，都會在複製前離開，不會因快照路徑為空而讀寫
`/run.json`、`/check.json`。子 shell 無論成功、失敗或收到 HUP／INT／TERM，結束時都移除
私有快照目錄。

只有當 `run.json` 的 `output_sha256` 與 `check.json` 的 SHA-256 相同，才會印出
`run.json` 與 `check.json`；再以其中的 `exit_code`、`checked_at` 判讀，並檢查 `checked_at`
未過期。缺少欄位、格式不符、複製或摘要失敗、兩者不相同，或印出未確認訊息，一律視為未確認，
不採用健康結論；可稍後重新取一次快照，但不要用舊收據配新輸出。未升級 wrapper 前留下的舊收據沒有摘要，
同樣是未確認：不要手動補寫摘要或修改收據，等待升級後 wrapper 完成下一次檢查，以其新的
`checked_at` 與相符摘要取代。

過期門檻須由維護者約定。例如每五分鐘執行一次，以十五分鐘未更新為失聯門檻時：

```text
最後結果：12:00 UTC，exit_code=0
現在時間：12:20 UTC
判讀：已過期；不能視為目前健康
```

分享診斷時只提供排程方式、本次 UTC 時間、退出碼與 source revision；原始輸出、
私有路徑、設定及憑證留在受保護位置。無法確認身分、權限或中斷狀態時，停止後續變更，
依[部署故障處理](../guide/operations.md#失敗時先看什麼)交接診斷；不要刪鎖、改收據、
放寬權限或自行重啟 GPU 來恢復綠燈。

## 選擇排程方式

先確認目前 SSH shell 與 user manager 的群組是否一致：

```bash
id
systemd-run --user --wait --pipe --collect /usr/bin/id
```

若 SSH 的 `id` 有 `docker` 群組，user manager 的輸出卻沒有，代表它可能仍保留加入群組前的
身分。新登入的 shell 能使用 Docker，不能證明 user service 也有同樣權限。不建議為了這項
監控重啟整個 user manager，以免中斷其他 user services。若 user manager 群組未更新，或
`Linger=no` 而機構政策不允許自行啟用，可用下方 cron 方案，並實際驗證 cron 的執行結果。
同一個 checker 選一種排程即可，避免 timer 與 cron 重複執行。
現役入口只保留一份 canonical profile；替換入口時先保存舊設定，再更新這個排程的
operator source／profile 路徑。已退役 demo 的排程須一併移除，不能以它的成功紀錄代表新入口。

## 使用既有 cron

此方案需要主機既有的 cron daemon 正常運作，以及操作帳號已有 Docker 權限；不需要
更改系統權限或 user manager。採用
[`depositarai-frontend-check.sh.example`](../../deploy/cron/depositarai-frontend-check.sh.example)，
只執行既有 checker，不呼叫產品 `status`、`doctor`、模型或搜尋 API。

先確認私有目錄位置；若目錄尚不存在，由操作帳號建立，權限 0700。若已存在，先核對其擁有者、
權限及用途，不要直接修改不明目錄。wrapper 要求目錄已存在、屬於執行帳號、權限恰為 0700，
且本身不是 symlink；它不會自行建立目錄。

```bash
mkdir -m 700 /absolute/private/frontend-monitor
stat -c '%U %a %F' /absolute/private/frontend-monitor
install -m 700 \
  /absolute/pinned/operator-source/deploy/cron/depositarai-frontend-check.sh.example \
  /absolute/private/frontend-monitor/check-frontend.sh
```

編輯剛複製的 wrapper，只替換三個固定絕對路徑：`operator_source`、`frontend_config`、
`monitor_root`。operator source 必須固定在已檢閱的 revision，private config 必須是前面
手動驗證成功的設定。不要加入 API key、env 內容或通知憑證。

```bash
sh -n /absolute/private/frontend-monitor/check-frontend.sh
/absolute/private/frontend-monitor/check-frontend.sh
cat /absolute/private/frontend-monitor/last-run.json
cat /absolute/private/frontend-monitor/last-check.json
```

wrapper 使用 `umask 077` 與非阻塞 `flock`（fd 9）避免重疊。每次 checker 最長執行 120 秒，
逾時先送 TERM，另給 10 秒後才強制結束。正常逾時退出碼為 124；若必須強制 KILL，可能是 137，
會保留實際非零退出碼。stdout／stderr 僅存私有暫存檔，完成後以同目錄 `mv` 取代
`last-check.json`；輸出就位後，另一份原子更新的 `last-run.json` 才記錄 UTC `checked_at`、
`exit_code`、該輸出的 `output_sha256`、Linux 產生的 `run_id`、`run_sequence` 與
`run_epoch`。wrapper 在既有鎖內配置序號，先更新私有的 `.run-sequence` 再發布新配對。
計數或收據缺檔、內容無效或版本不符時，由有效的一份續接原本的序號與 `run_epoch`。
既有純數字計數與無版本收據的序號會接續，`run_epoch` 記為 `null`。兩份都無法提供序號時，
從 1 開始並寫入新的 `run_epoch`。發布失敗可能留下序號間隔。
重新啟動時保留整個監控目錄，更新時讓 wrapper 與觀察器使用相同的收據契約。
兩份檔案分開更新，檢查途中或寫入失敗時可能暫時不同步，此時摘要不符即為未確認。
兩個正式檔名都以 `mv -fT --` 當成檔案路徑目標；若該名稱已是目錄，發布失敗（成功的 checker
得 74，非零 checker 碼保留），不會把暫存檔移進目錄，也不發布新收據。須由操作者查明該目錄，不要讓 wrapper 代為刪除。
wrapper 退出時清除自己的暫存檔。
`last-check.json` 保留原始輸出；逾時或程序異常時可能是空檔或不完整 JSON，不能只靠它解析健康。

排程前先備份目前 crontab，備份也須放在私有目錄，因為其他 jobs 可能含機敏參數：

```bash
umask 077
cron_backup=/absolute/private/frontend-monitor/crontab.before.$(date -u +%Y%m%dT%H%M%SZ).txt
crontab -l > "$cron_backup"
```

確認備份成功後才編輯。若原本沒有 crontab，`crontab -l` 會回報沒有排程並退出 1，備份可為空；
若是其他錯誤，先處理，不能直接覆蓋。用 `crontab -e` 保留所有原有內容，只新增這一條：

```cron
*/5 * * * * /absolute/private/frontend-monitor/check-frontend.sh
```

再以 `crontab -l` 確認只新增一次。wrapper 已將其他 stdout／stderr 丟棄以避免 cron 寄信，
只透過 `logger` 寫固定摘要、退出碼及收據替換訊息；checker 輸出、環境變數及私有路徑留在主機私有範圍。
這不是外部通知通道。

等下一個五分鐘刻度後驗證：

```bash
date -u '+%Y-%m-%dT%H:%M:%SZ'
cat /absolute/private/frontend-monitor/last-run.json
cat /absolute/private/frontend-monitor/last-check.json
stat -c '%a %n' /absolute/private/frontend-monitor/last-run.json \
  /absolute/private/frontend-monitor/last-check.json
journalctl -t depositarai-frontend-check --no-pager -n 10
```

正常時 `exit_code` 為 0、`output_sha256` 與 `last-check.json` 相符（見上方快照步驟）、
兩份結果權限為 600，`checked_at` 必須是排程新增後的新時間；
視排程刻度與檢查時間，最多先等一個五分鐘週期加約 130 秒。能讀到舊成功檔案不能證明 cron
正在運作。日誌讀取權限及 `logger` 的儲存位置由主機政策決定；以私有結果檔及時間作為本機驗證依據。
本方案不另外輪替歷史 checker 輸出，只保留最近一次結果。

VM 關機或 cron 停止時，不會產生新的 `last-run.json`。需要另一台主機或機構監控檢查
`checked_at` 是否超過容許時間，例如 15 分鐘；本機檔案本身無法對失聯發出告警。
停用時用 `crontab -e` **只移除這一條 job**，再用 `crontab -l` 確認，勿使用 `crontab -r`
或覆蓋其他人的排程。若已有一次 checker 正在執行，移除 job 不會中止該次執行，也不影響應用容器。

## 使用 user timer

使用範例前先確認 VM 有可用的 user service manager：

```bash
systemctl --user is-system-running
loginctl show-user "$(id -u)" --property=Linger
```

`is-system-running` 若回 `degraded`，先確認既有失敗服務是否影響這次檢查；若無法連線到
user manager，先處理 session／主機支援，勿略過錯誤宣稱 timer 已運作。user manager 通常
在登入後啟動；未啟用 linger 時，登出後可能停止。啟用 linger 才能讓 user manager 在開機時
啟動並在登出後繼續執行，實際權限由主機管理政策決定。需要管理員協助時，請由管理員設定；
此方案不修改系統設定，也不保證目前環境重開後一定執行。
參考 [systemd timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)
及 [loginctl linger](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html)。

複製兩個範例到自己的 user units 目錄：

```bash
install -d -m 700 "$HOME/.config/systemd/user"
install -m 600 \
  /absolute/pinned/operator-source/deploy/systemd/depositarai-frontend-check.service.example \
  "$HOME/.config/systemd/user/depositarai-frontend-check.service"
install -m 600 \
  /absolute/pinned/operator-source/deploy/systemd/depositarai-frontend-check.timer.example \
  "$HOME/.config/systemd/user/depositarai-frontend-check.timer"
```

編輯剛複製的 `.service`，將 `WorkingDirectory`、`ExecStart` 中的 operator source 與
private config 路徑改為前一步手動驗證成功的絕對路徑。不要填入 API key、env 內容或通知憑證。
保留 `Type=oneshot`、`TimeoutStartSec=120`、`UMask=0077` 與 `NoNewPrivileges=yes`。
`RuntimeMaxSec` 對 oneshot 不提供執行時限；不能用它取代 `TimeoutStartSec`。
不要加入 `RemainAfterExit=yes`，否則服務成功後維持 active，timer 不會再次執行。
這些行為見 [systemd service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)。

驗證檔案，再只執行一次 service：

```bash
systemd-analyze --user verify \
  "$HOME/.config/systemd/user/depositarai-frontend-check.service" \
  "$HOME/.config/systemd/user/depositarai-frontend-check.timer"
systemctl --user daemon-reload
systemctl --user start depositarai-frontend-check.service
systemctl --user show depositarai-frontend-check.service \
  --property=Result --property=ExecMainCode --property=ExecMainStatus
journalctl --user -u depositarai-frontend-check.service --no-pager -n 20
```

確認結果成功後再啟用 timer：

```bash
systemctl --user enable --now depositarai-frontend-check.timer
systemctl --user list-timers --all depositarai-frontend-check.timer
```

timer 在 user manager 啟動約兩分鐘後可執行，之後約每五分鐘一次，另有最多 30 秒的隨機延遲。
若第一次啟用時啟動時間已經過去，可能立即執行。相同 service 尚未結束時不會疊加新實例；
service 的 120 秒時限限制這次檢查，逾時屬失敗，不代表應重新啟動應用服務。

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

Cron 鎖略過沒有新的收據或日誌。呼叫端只有在另知該次略過時才傳入
`lock_skipped=True`。先判斷缺檔、摘要與過期，避免略過掩蓋失聯。
在略過時看到的失敗收據，之後正常讀到仍可判為故障。
收據在相同 `run_epoch` 內依序號判讀，UTC 完成時間用於 TTL。尚未收到有序號的收據時，舊收據沿用
完成時間與執行識別，恢復須有較晚的完成時間。觀察點記住序號後，缺少序號的收據仍可
報告故障，但無法解除告警。
計數與收據序號同時遺失時，cron 仍可發布新配對。已記住序號的觀察點看到新的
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

| 持久化檔案 | 缺檔或內容無效時的行為 |
| --- | --- |
| `last-check.json` | 用新 checker 輸出替換。觀察器在新配對發布前依缺檔、摘要和成功契約判讀 |
| `last-run.json` | 可由計數檔取得下一序號並發布含新摘要的收據 |
| `.run-sequence` | 可由最近的有效收據重建計數 |
| `alert-state.json` | 從副本還原告警、已判讀的執行與待送事件 |
| `alert-state-backup.json` | 從主檔重建同一份狀態 |

首次建立或因缺檔、格式及版本問題重建資料時，每個檔案各記一筆
`frontend_monitor_reset file=<檔名> reason=<missing|invalid|version>`。序號用盡時原因為
`exhausted`。日誌只使用固定檔名與原因。`.check.lock` 僅供 `flock` 使用，無內容契約。
checker 的設定另由 checker 驗證，必須有效才能完成成功檢查。

## 外部告警與失聯

systemd 的 checker JSON 與執行結果記入 journal；用前述 `show` 指令區分
`Result=success`、`exit-code` 或 `timeout`，再依[結果判讀](#判讀結果)核對新鮮度。
journal 的保留期限與重開後是否保留，依主機 journald 設定；本方案未另建長期儲存或遠端備份。

**這裡沒有外部通知通道，寫入 journal 不等於已發出告警。**
若機構已有監控，可由它接收這個 user unit 的 failed 狀態，另檢查是否長時間沒有新結果。
若之後要使用 email 或 webhook，需另行指定接收對象、通道與授權，並規劃重複失敗抑制及恢復通知；
不要把通知 secret 放入 unit 或 Git。本方案未寄信、傳送訊息或安裝通知工具。

VM 關機、user manager 停止、timer 被停用或主機網路完全中斷時，本機 checker 不能自行
通知外界；需要其他主機或機構監控觀察這種失聯。Docker 內建 healthcheck 與產品 CLI
`status` 也不能替代這個檢查：後者是本地部署紀錄，固定回報 `runtime_verified=false`。

## 停用

```bash
systemctl --user disable --now depositarai-frontend-check.timer
systemctl --user stop depositarai-frontend-check.service
systemctl --user list-timers --all depositarai-frontend-check.timer
```

停用只影響排程與正在執行的 checker，不會停止應用容器或刪除部署資料。
後續更換 operator source 或部署身分時，先停用、手動驗證新組合，再更新路徑與設定、
`daemon-reload` 並重新啟用；不要自動改寫原部署收據。
