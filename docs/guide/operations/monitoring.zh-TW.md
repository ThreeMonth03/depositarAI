# 監控小型網站

[網站開始運作](install.md)後，你可以再安裝兩個程式來監控它。Prometheus 每 15 秒讀取一次搜尋 API 的數據。遇到下列情況時，Grafana 會發出告警：

- 每小時的[資料集撤下檢查](withdraw-a-dataset.zh-TW.md)已有三小時沒有成功
- 語言模型沒有在時限內回應
- 在你的機器上執行的語言模型沒有使用顯示卡

這是小型的監控，不會儲存訪客的問題或其他紀錄，告警只顯示在 Grafana 的頁面上。你需要 6 GiB 的磁碟空間，另外還要預留三個映像檔的空間。如果想收到告警信，請[設定電子郵件](alarms-by-e-mail.zh-TW.md)。

小型監控看不到網頁和網站入口，因此訪客遇到錯誤時，這三項告警都不會通知你。請另外[從外部檢查網站](open-to-visitors.md#set-up-the-checks-from-outside)（英文）。如果需要紀錄和圖表，請改用[完整的監控](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md)（英文）。

請在執行網站的主機上操作，並先進入 `~/depositarAI`。每次開啟新的 shell，都要先[設定網站的名稱](install.md#set-the-names)（英文），再設定以下名稱：

```bash
OBS_NAMESPACE=metrics OBS_RELEASE=metrics
OBS_SITE_VALUES=~/my-site/monitoring.yaml    # the settings of the monitoring
```

## 1. 開放讀取數據

在監控的設定檔中開啟告警。如果你已經有這個檔案，例如剛換了一台主機，請略過這個指令，因為它會覆寫檔案：

```bash
echo 'scrapeSearchApi: true' > "$OBS_SITE_VALUES"
```

在 `~/my-site/site.yaml` 加入以下設定，再[執行一次 `install`](install.md#start-the-installation)（英文）。這樣只有這個 Prometheus 可以讀取搜尋 API 的數據：

```yaml
monitoringAccess: {namespace: metrics, release: metrics}
```

## 2. 產生 Grafana 的密碼

```bash
kubectl create namespace "$OBS_NAMESPACE"
openssl rand -hex 32 | tr -d '\n' |
  kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-metrics-grafana \
    --from-file=admin-password=/dev/stdin
```

## 3. 為兩個程式各準備一個磁碟

監控用完自己的磁碟空間時，網站仍要能繼續運作。因此每個程式各有一個固定大小的檔案，由 Linux 當成磁碟使用，重新開機後也會自動掛載。最後一個指令會將它登記到 Kubernetes：

```bash
node=$(kubectl get nodes --output json |
  jq -er '.items[0].metadata.labels["kubernetes.io/hostname"]')
for pair in metrics=4 grafana=2; do
  part=${pair%=*} size=${pair#*=}
  folder=/srv/monitoring/$part
  sudo mkdir -p "$folder"
  sudo fallocate --length "${size}GiB" "$folder.img"
  sudo mkfs.ext4 -q "$folder.img"
  echo "$folder.img $folder ext4 loop,nofail 0 0" | sudo tee -a /etc/fstab
  sudo mount "$folder"
  sudo chown 65532:65532 "$folder"
  kubectl apply -f - <<EOF
apiVersion: v1
kind: PersistentVolume
metadata:
  name: $OBS_RELEASE-obs-$part
spec:
  storageClassName: observability-quota
  persistentVolumeReclaimPolicy: Retain
  capacity: {storage: ${size}Gi}
  accessModes: [ReadWriteOnce]
  claimRef:
    namespace: $OBS_NAMESPACE
    name: data-$OBS_RELEASE-obs-$part-0
  local: {path: $folder}
  nodeAffinity:
    required:
      nodeSelectorTerms:
        - matchExpressions:
            - key: kubernetes.io/hostname
              operator: In
              values: ["$node"]
EOF
done
```

## 4. 下載映像檔

Kubernetes 不會自動下載這些映像檔。請先確認[存放映像檔的磁碟](recovery.zh-TW.md#the-disk-with-the-images)還有空間：

```bash
helm template "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" \
  -f deploy/k3s/values-metrics.yaml -f "$OBS_SITE_VALUES" \
  --set-string "productNamespace=$SITE_NAMESPACE" |
  sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
  xargs -n 1 sudo "$(command -v k3s)" crictl pull
```

## 5. 安裝

```bash
helm upgrade --install "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  -f deploy/k3s/values-metrics.yaml -f "$OBS_SITE_VALUES" \
  --set-string "productNamespace=$SITE_NAMESPACE" --wait --timeout 3m
```

看到 `STATUS: deployed` 就表示**安裝成功**。如果失敗，請執行以下指令，查看兩個程式的訊息。其中 `metrics` 是 Prometheus：

```bash
for part in metrics grafana; do
  kubectl --namespace "$OBS_NAMESPACE" logs "$OBS_RELEASE-obs-$part-0" \
    --all-containers --prefix --tail 20
done
```

<a id="see-that-it-works"></a>

## 確認監控正常運作

1. 建立通往兩個程式的連線。如果主機上沒有瀏覽器，請[從你的電腦連到這兩個連接埠](install.md#open-a-way-to-the-site)（英文）。

    ```bash
    kubectl --namespace "$OBS_NAMESPACE" port-forward --address=127.0.0.1 \
      "service/$OBS_RELEASE-obs-metrics" 9090 &
    prometheus_way=$!
    kubectl --namespace "$OBS_NAMESPACE" port-forward --address=127.0.0.1 \
      "service/$OBS_RELEASE-obs-grafana" 3000 &
    grafana_way=$!
    ```

    看到 `Forwarding from 127.0.0.1:9090` 和 `Forwarding from 127.0.0.1:3000` 後再繼續。如果出現 `address already in use`，代表連接埠已被其他程式占用，你的密碼會傳到那個程式。請關閉該程式，執行第 5 步，再從頭開始。

2. 開啟 `http://127.0.0.1:9090/targets`。Prometheus、Grafana 和搜尋 API 都應顯示 **UP**。
3. 顯示密碼，再開啟 `http://127.0.0.1:3000`，以 `admin` 登入：

    ```bash
    kubectl --namespace "$OBS_NAMESPACE" get secret depositarai-metrics-grafana \
      --output jsonpath='{.data.admin-password}' | base64 -d
    ```

4. 依序開啟 **Alerting** 和 **Alert rules**，你會看到三項告警。新網站第一次檢查撤下的資料集之前，*Dataset visibility check stale* 會是觸發狀態。以下指令會立刻檢查一次，幾分鐘後三項告警都應顯示 **Normal**：

    ```bash
    as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" check
    ```

5. 關閉連線：

    ```bash
    kill "$prometheus_way" "$grafana_way"
    ```

收到告警時的處理方式，請見[告警](alarms.zh-TW.md)。

<a id="update-it"></a>

## 更新

網站[更新到新版本](update-the-site.md#get-a-new-version)（英文）後，請下載新的映像檔並安裝。設定、密碼和磁碟都會保留：

```bash
helm get values "$OBS_RELEASE" --namespace "$OBS_NAMESPACE" --output yaml |
  helm template "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" -f - \
    --kube-version "$(kubectl version --output json | jq -r .serverVersion.gitVersion)" |
  sed -n 's/^ *image: "\(.*\)"$/\1/p' | sort -u |
  xargs -n 1 sudo "$(command -v k3s)" crictl pull &&
helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
  --reset-then-reuse-values --wait --timeout 3m
```

**如果新版本的程式無法啟動，** 請退回最後一個正常運作的版本。在以下清單中，它的狀態是 `deployed`：

```bash
helm history "$OBS_RELEASE" --namespace "$OBS_NAMESPACE"
```

請將以下指令中的 `1` 改成該版本的 revision 編號。Kubernetes 會留下從未就緒的 Pod，即使已經退回舊版本也一樣。請刪除這個 Pod，Kubernetes 就會重新建立。如果無法啟動的是 Prometheus，請將 `grafana` 改成 `metrics`：

```bash
helm rollback "$OBS_RELEASE" 1 --namespace "$OBS_NAMESPACE"
kubectl --namespace "$OBS_NAMESPACE" delete pod "$OBS_RELEASE-obs-grafana-0"
kubectl --namespace "$OBS_NAMESPACE" rollout status "statefulset/$OBS_RELEASE-obs-grafana" \
  --timeout=3m
```

最後一行出現 `complete`，就表示舊版本已恢復運作。

<!-- English: 1ffa3e1924b2 -->
