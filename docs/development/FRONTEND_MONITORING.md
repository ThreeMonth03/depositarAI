# 離線判讀前端 cron 收據

現行排程見[外部心跳監控](../guide/operations.md#external-heartbeat)。
使用 [replay_cron_receipt](../../search/operations/deployment/frontend/alert.py) 判讀封存證據。
傳入同一次擷取的 `last-run.json` 和 `last-check.json` 位元組，缺檔傳 `None`。
指定帶時區的觀察時間、正整數秒數 TTL、獨立的 0700 判讀狀態目錄和 sink。
`lock_skipped` 須有獨立的略過證據，`verified_revisions` 須有已核對的部署身分。

缺檔、非法收據、摘要不符、逾期或 checker 失敗會開啟故障，較新的成功配對才會恢復。
版本化收據使用 epoch 與序號，舊收據依完成時間與執行識別判讀。
重複收據、跨 epoch 或兩份狀態都無法讀取時，無法據此判定已恢復。
失去順序基準時，核對來源後另開判讀狀態目錄。

使用封存證據和狀態的副本。0600 的 `alert-state.json` 與 `alert-state-backup.json`
保存順序、故障及待交付事件。主檔損壞時讀取副本。兩份狀態更新後才呼叫 sink，
成功返回後才清除待交付事件。中斷後會沿用事件 ID 重送，sink 依 ID 去重。
事件與 INFO 日誌只投影固定欄位，重送時重新核對 revision。
