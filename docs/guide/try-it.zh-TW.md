# 在自己的電腦上試用

準備好[下列工具](#what-you-need)後，幾分鐘就能在自己的電腦上開啟網頁。不需要顯示卡、帳號或 Kubernetes。資料集是虛構的，因此你可以了解如何操作網頁，但無法得知搜尋真實資料的效果。如果只有 Git 和 Python，可以改為[試用工具](#try-the-tools-without-a-website)。

<a id="what-you-need"></a>

## 事前準備

- 使用 x86-64 處理器的 Linux 電腦。我們沒有試過其他系統。
- Git
- [Node.js 24](https://nodejs.org/en/download)
- [uv](https://docs.astral.sh/uv/getting-started/installation/)，它也會取得正確版本的 Python

## 啟動網站

1. 取得程式碼：

    ```sh
    git clone https://github.com/ThreeMonth03/depositarAI.git
    cd depositarAI
    ```

2. 建置網頁：

    ```sh
    bash scripts/ci/install/install-npm.sh web
    npm --prefix web run build
    ```

    最後一行會顯示 `built in` 和所花的時間。

3. 啟動：

    ```sh
    uv run --project dependencies --only-group checkout npm --prefix web run dev
    ```

    一分鐘內會出現 `Listening on` 和一個網址。請用瀏覽器開啟這個網址。

要停止網站時，請按 Ctrl+C。

## 開始搜尋

1. 搜尋「找海岸侵蝕資料，2024 年，只要 CSV」。你應該會看到 4 筆確認符合的結果，上方有「2024 年」和「CSV」兩個條件。
2. 在結果下方輸入「改成 2022 年」。時間會改變，網頁也會說明保留了哪些條件。
3. 按「新搜尋」，再搜尋「颱風路徑」。這次結果上方會出現摘要。

網頁會使用瀏覽器設定的語言，你也可以用上方的按鈕切換。資料集的標題一律是中文。

## 試用時看不到的部分

試用時沒有執行任何模型，而是由一個小程式提供預先準備的回答。因此輸入其他問題時，結果可能不合理，而且每次搜尋都很快。真正的網站如何運作，請見[運作方式](architecture.zh-TW.md)。需要哪些設備，請見[適合你的單位嗎？](is-it-for-you.zh-TW.md)。

<a id="try-the-tools-without-a-website"></a>

## 不架設網站，只試用工具

本專案有兩個程式不需要網站。一個顯示搜尋會從 CKAN 網站取得哪些內容，另一個用來搜尋下載的資料集目錄。只需要 Python 3.12 或更新的版本，不必安裝其他套件，也不需要網路。

請依照前面的第一個步驟取得程式碼，再將範例寫入新的資料夾：

```sh
python3 scripts/depositarai.py try-fields --example ../example
```

指令會顯示搜尋能從一個虛構的 CKAN 網站取得哪些內容（節錄）：

```text
The search would take 8 of 9 datasets.
...
  1             every dataset must have type=dataset. Add their type to
                site.types if you want them: info (1).
...
  title         8 from title
  start_time    6 from start_time
...
```

從結果可以看出，有 1 筆不是資料集，另外有 2 個資料集沒有開始日期。要查看自己的網站，請見[你的網站有哪些欄位](operations/another-ckan-site.zh-TW.md#the-fields-of-your-site)。

新的資料夾裡還有 `catalog.sqlite`。訪客可以從網站下載這樣的檔案，在自己的電腦上搜尋：

```sh
cd ../example
python3 ../depositarAI/skills/ckan-catalog/catalog.py overview
python3 ../depositarAI/skills/ckan-catalog/catalog.py search \
  --terms 海岸侵蝕 "coastal erosion" --year 2024 --format CSV
```

第一個指令依發布者、主題、格式和年代統計資料集的數量。第二個指令找到 2 個資料集，中文和英文各一個：

```text
Matches 2 Uncertain 3
...
  header_missing 3
  dates_missing 2
...
  hits {'title': ['海岸侵蝕']}
...
  hits {'title': ['coastal erosion']}
...
```

另外 3 個無法確定，因為還沒有讀取 CSV 檔的欄位名稱，其中 2 個也沒有日期。

其他指令請見[這個程式的說明](https://github.com/ThreeMonth03/depositarAI/blob/main/skills/ckan-catalog/SKILL.md)（英文）。

<!-- English: 554c545c5baa -->
