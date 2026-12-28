# 以電子郵件接收告警

本頁供設定監控的維運人員使用。收到告警時的處理方式，詳見[告警](alarms.zh-TW.md)。

Grafana 將告警回報給 Healthchecks，再由 Healthchecks 寄信給你。Healthchecks 已有[四項從外部進行的檢查](open-to-visitors.md#set-up-the-checks-from-outside)。完成下列設定之前，告警只會顯示在 Grafana 中。

每個告警都有自己的檢查項目，因為 Healthchecks 只在狀態改變時寄信。如果所有告警共用一個項目，30 天後才到期的憑證就會遮蓋後續的其他告警。免費帳號可以建立 20 個項目。14 個告警、Grafana 的定期回報和測試告警各占一個，共 16 個。外部檢查占 4 個。

如果你使用完整的程式碼並設定 `EDGE_TLS_VM_DIR`，網站檢查也會查看[前置機器上的憑證](machine-in-front.md#renew-the-certificates)（英文）是否即將到期，警告會寫在回報紀錄中。若這個項目已經是 `DOWN`，之後再發生其他故障時不會另外寄信。

每晚更新帳號的權杖剩下 30 天或更短時，會回報 `refresh_token_expiring`。如果回報紀錄出現 `warning:refresh_token_expiry_unknown` 或 `warning:refresh_token_unsafe_mode`，檢查項目仍為正常。請[確認到期日或檔案權限](alarms.zh-TW.md#depositar-refresh-certificate)。

<a id="set-it-up"></a>

## 設定步驟

請先設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並將 `OBS_SITE_VALUES` 設為監控設定檔的路徑。

**你使用的是[小型監控](monitoring.zh-TW.md)嗎？** 請將第 5 步的 `values-observability.yaml` 改成 `values-metrics.yaml`，因為前者還會收集紀錄。

**你已經會收到告警信了嗎？** 請保留原本的 Secret 和設定檔中的名稱，繼續使用現有的 ping key。完成步驟 2 後，直接跳到步驟 5。

建立模型告警的項目之前，請確認主機上的 `depositar-disk` 已經回報。必要時請先[設定磁碟檢查的排程](open-to-visitors.md#set-up-the-checks-from-outside)（英文）。如果 Healthchecks 中還有 `depositar-image-filesystem-warning` 和 `depositar-image-filesystem-critical`，請刪除這兩個項目。設定檔中若有 `imageFilesystem`，也請移除。

1. 在 Healthchecks 開啟包含上述四項檢查的專案，再開啟 **Settings**，並在 **API Access** 建立 **API key**。如果是新網站，也請建立 **ping key**。API key 可以變更所有檢查項目，只有下一步需要使用。ping key 只能用來回報狀態。
2. 建立檢查項目。先單獨輸入下列一行，貼上 API key，再按 Enter。貼上的內容不會顯示：

    ```bash
    read -rs api_key && export api_key
    ```

    接著在準備安裝的版本的程式碼資料夾中執行：

    ```bash
    make_check() {
      jq -n --arg slug "$1" --argjson timeout "$2" --argjson grace "$3" --arg name "$4" \
        '{$slug, $name, $timeout, $grace, channels: "*", unique: ["slug"], api_key: env.api_key}' |
        curl --fail --silent --show-error --max-time 20 --output /dev/null \
          --write-out "%{http_code} $4\n" --data @- https://healthchecks.io/api/v3/checks/
    }
    awk '$2 == "uid:" {slug = $3} $1 == "title:" {sub(/^ *title: /, ""); print slug, $0}' \
      deploy/charts/observability/files/*alert*.yaml |
      while read -r slug name; do make_check "$slug" 31536000 3600 "$name"; done
    make_check depositar-grafana 300 600 Grafana
    make_check depositar-test 31536000 3600 "Test alarm"
    unset api_key
    ```

    畫面應顯示 16 行 201。已經存在的項目會顯示 200。指令中的數字是檢查項目可以沒有回報的秒數：告警為一年，Grafana 的定期回報為 5 分鐘，另有 10 分鐘的寬限。完成後，在 Healthchecks 撤銷 API key。

3. 將 ping key 存入 Secret。執行指令後，貼上 ping key，按 Enter，再按 Ctrl+D：

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
      --from-file=ping-key=/dev/stdin
    ```

4. 將 Secret 的名稱寫入設定檔：

    ```yaml
    grafana:
      healthchecks:
        secret: depositarai-healthchecks
    ```

5. [取得站台鎖](release.md#show-the-maintenance-page)（英文），再更新監控。監控的 Pod 會重新啟動，網站不受影響：

    ```sh
    helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES" \
      --set-string "productNamespace=$SITE_NAMESPACE"
    ```

    最後幾行會說明告警的傳送對象。如果你曾在 Grafana 的頁面上變更傳送對象，這個步驟會以 chart 的設定取代。如果 Grafana 無法啟動，請[退回前一個版本](monitoring.zh-TW.md#update-it)。

6. 幾分鐘後，Healthchecks 的 **Grafana** 項目應顯示為正常。如果一直顯示為新項目，處理方式見 [Grafana](alarms.zh-TW.md#grafana)。接著傳送測試告警。

如果日後的版本新增告警，請再執行一次第 2 步。如果省略，第一次告警會自動建立項目，但告警解除一天後，會多收到一封不必要的 `DOWN`。

<a id="send-a-test-alarm"></a>

## 傳送測試告警

1. 建立通往 Grafana 的連線，並讓指令持續執行：

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-grafana" 3000
    ```

2. 開啟 `http://127.0.0.1:3000` 並登入。依序開啟 **Alerting**、**Notification configuration**、**Contact points**。在 **Healthchecks** 按 **View**，再按 **Test** 和 **Send test notification**。
3. 一到兩分鐘內，你會收到 `DOWN | Test alarm`。
4. 在 Healthchecks 開啟 **Test alarm** 項目，並按 **Ping Now!**。你會收到 `UP | Test alarm`。這個步驟不可省略，因為項目仍為 `DOWN` 時，下一次測試不會寄信。

<a id="what-leaves-the-site"></a>

## 傳送到外部的內容

回報的內容包括告警名稱、告警是否仍在發生、[告警](alarms.zh-TW.md)頁面中對應段落的連結，以及名稱為 `edge`、`key`、`rule`、`secret` 或 `workload` 的標籤。若無法讀取憑證，信中也會列出 Secret 或入口的名稱。模型告警會列出模型的用途（`role`）。如果是只顯示字面結果的告警，還有原因 `queue` 或 `planner`。其中不包含訪客的提問或位址。

k3s 的告警會列出最早到期的憑證主體、用途和更新方式。

NetworkPolicy 無法指定網域名稱。因此 chart 只允許 Grafana 的 Pod 連線到 `hc-ping.com` 的四個位址的 443 連接埠。如果這些位址上還有其他網站，Grafana 的 Pod 也能連線到那些網站。如果 Healthchecks 更換位址，回報會中斷，並由 [Grafana](alarms.zh-TW.md#grafana) 這項檢查通知你。

<a id="change-the-ping-key"></a>

## 更換 ping key

Grafana 也會將 ping key 存放在自己的資料庫中，它的管理者可以讀取。取得 ping key 的人可以傳送不實的回報，但無法讀取或變更檢查項目。更換時，請在 Healthchecks 撤銷舊的 ping key，建立新的，再取代 Secret。最後一個指令會重新啟動 Grafana，讓它讀取新的 ping key：

```sh
kubectl --namespace "$OBS_NAMESPACE" delete secret depositarai-healthchecks
kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
  --from-file=ping-key=/dev/stdin
kubectl --namespace "$OBS_NAMESPACE" delete pod --selector \
  "app.kubernetes.io/instance=$OBS_RELEASE,app.kubernetes.io/component=grafana"
```

如果要停止寄信，請清空 `grafana.healthchecks.secret`，更新監控，撤銷 ping key，再暫停檢查項目。

<!-- English: 7e5eb9ebd90a -->
