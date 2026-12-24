# depositar AI 手冊

depositar AI 幫你找公開資料集。用自己的話寫下需要什麼資料，中文或英文都可以，它會列出符合的資料集，簡單說明裡面有什麼，並附上每個資料集的連結。這些資料集來自 [depositar](https://data.depositar.io)，一個公開的研究資料目錄。

![搜尋「臺南的歷史地圖與老照片」之後的頁面，有摘要、篩選條件和第一個資料集](images/results.png)

搜尋網頁有中文和英文，圖裡是中文。

**目前還沒有公開的搜尋網頁。** 網站還在內部測試。你可以花五分鐘[在自己的電腦上打開它](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#look-at-it-in-five-minutes)（英文說明），裡面有幾個虛構的資料集。

## 怎麼搜尋

1. 寫一個主題，例如「找都市樹木調查的資料」。
2. 看列出的資料集。再寫「只要 CSV」或「年份改成 2024」，就能縮小範圍。
3. 打開一個資料集。它在 depositar 的頁面有檔案，也寫了可以怎麼使用。

其他的說明在[搜尋資料集](using-search.md)（英文）。

## 它能做什麼，不能做什麼

- **主要搜尋資料集的說明，不是檔案本身。** 它知道每個資料集的標題、說明文字、發布者和檔案格式。有些資料集它還知道 CSV 的欄位名稱，或 PDF 的一部分內容，這時會寫出是哪個檔案。詢問畫面上某個資料集的內容時，它會引用這些文字。
- **它不會計算。** 要比較數字或查某一列，請自己打開檔案。
- **之後不能回到同一次搜尋。** 過了 30 分鐘，或是重新載入網頁，就要重新開始。需要的連結請先存下來。

## 找到你要的頁面

| 你想 | 頁面 |
| --- | --- |
| 找資料、縮小範圍、看懂結果 | [搜尋資料集](using-search.md)（英文） |
| 自己架一個網站 | [安裝](operations/install.md)（英文） |
| 照顧正在執行的網站 | [網站的日常維運](operations.zh-TW.md) |
| 了解系統有哪些部分，為什麼這樣設計 | [系統架構](architecture.zh-TW.md) |
| 會 FastAPI，想看懂這裡的程式 | [讀程式碼](reading-the-code.zh-TW.md) |
| 修改程式或這份手冊 | [Development](development.md)（英文） |

depositar AI 是獨立的專案，不是 depositar 經營的，depositar 也沒有替它背書。程式碼在 [GitHub](https://github.com/ThreeMonth03/depositarAI) 上，可以在那裡[發問或回報問題](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml)。它[還沒有授權條款](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#licence)，所以你可以讀程式碼，但不能拿去使用。

<!-- English: baee75c01af1 -->
