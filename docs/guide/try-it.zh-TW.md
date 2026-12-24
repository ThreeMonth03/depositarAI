# 在自己的電腦上試用

你可以在幾分鐘內，於自己的電腦上開啟網頁。不需要顯示卡、帳號或 Kubernetes。資料集是虛構的，因此你可以了解如何操作網頁，但無法得知搜尋真實資料的效果。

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

<!-- English: 45d60215c4ba -->
