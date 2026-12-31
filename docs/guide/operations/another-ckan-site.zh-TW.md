# 連接其他 CKAN 網站

如果要讓網站搜尋你自己的 CKAN 資料集目錄，請將目錄的網址和欄位名稱寫入[設定檔](install.md#write-the-settings)（英文）的 `site` 部分。網頁上顯示的標題等內容，則寫在[另一個部分](#the-title-the-logo-and-the-examples)。

```yaml
site:
  address: https://ckan.example.org/data
  name: {zh: 開放資料, en: Open Data}
  country: Canada
  timezone: America/Toronto
  filter: "organization:parks"
  types: [info]
  fields: {keywords: keywords.en, start_time: coverage_start}
```

| 設定 | 意思 |
| --- | --- |
| `address` | 資料集網址中，`/dataset/` 之前的部分。請使用 `https` 和主機名稱，後面可以加上路徑。主機名稱可以有大寫字母，結尾也可以有斜線。 |
| `name` | 資料集目錄的中文和英文名稱，會顯示在網頁上，例如「探索 開放資料」。提供給模型的文字使用英文名稱。如果目錄只有一個名稱，兩處請填相同的內容。 |
| `country` | 資料集的內容是關於哪個國家，請填英文名稱，最多 60 個字元。語言模型會讀到這個名稱，而且不會收到臺灣的範例。如果是臺灣，請填 `Taiwan` 或省略這一項。 |
| `timezone` | `timedatectl list-timezones` 列出的時區名稱。「去年」等說法以訪客的時區為準。瀏覽器沒有提供時區時，才使用這項設定。如果是 `Asia/Taipei`，可以省略。 |
| `filter` | 只搜尋一部分資料集時使用，格式為一個欄位和一個值，例如 `organization:parks`。欄位名稱使用小寫字母和底線，值還可以使用大寫字母、數字和連字號。省略時會納入所有資料集，但規模較大的網站[必須篩選](#the-size-of-your-site)。 |
| `types` | 除了 `dataset` 以外，`type` 欄位還有哪些值也算是資料集。沒有就省略。 |
| `fields` | 左邊是本網站的欄位，右邊是 CKAN 網站上意思相同的欄位路徑，也可以列出多個路徑。路徑可以指向物件、清單和 `extras` 裡的內容。 |

如果有設定寫錯，`install` 會停止，並說明正確的寫法。要修改名稱、國家或時區時，請[再執行一次 `install`](install.md#start-the-installation)。修改 `address`、`filter`、`types` 或 `fields` 之後，則須[重新建立資料集目錄](update-the-site.md#make-the-catalog-anew)（英文）。每晚更新在臺灣的夜間進行。如果訪客在其他時區，請[改用其他時間](nightly-refresh.md#choose-when-it-starts)（英文）。

<a id="the-title-the-logo-and-the-examples"></a>

## 標題、標誌和範例

`page` 設定訪客看到的內容，`operator` 設定網站的經營者：

```yaml
page:
  title: Library Search
  logo: logo.png
  language: en
  examples: [{zh: 借閱統計, en: Library loans}]
  map: [2.2, 48.8, 2.5, 48.9]
  help_lines:
    - {number: "112", name: {zh: 緊急電話, en: Emergency}}
  description: {zh: 搜尋圖書館的研究資料, en: Find library research data}
operator:
  name: Example Library
  email: search@example.org
```

| 設定 | 意思 | 省略時 |
| --- | --- | --- |
| `page.title` | 網站的名稱，最多 40 個字元 | 使用資料集目錄的英文名稱 |
| `page.description` | 分享連結時，顯示在標題下方的句子，最多 300 個字元。如果只寫一段文字，兩種語言都會使用。 | 使用預設的句子 |
| `page.logo` | 正方形的 PNG 圖片，與設定檔放在同一個資料夾。邊長為 192 到 1024 像素，檔案不超過 300 kB。圖片會顯示在網頁上方、瀏覽器分頁和分享的連結中。 | 使用預設的圖片 |
| `page.language` | `zh-TW` 或 `en`，用於分享連結的預覽，以及網頁載入完成之前。載入之後，瀏覽器的語言是中文就顯示中文，其他語言則顯示英文，訪客也可以自行切換。 | `zh-TW` |
| `page.examples` | 首頁的搜尋範例，最多三個 | 沒有範例 |
| `page.map` | 地圖一開始顯示的範圍，依序為西、南、東、北的度數 | 整個世界 |
| `page.help_lines` | 提供給需要關懷的人的求助電話，最多六個。每個號碼都要加上引號。 | 網頁會請遇到危險的人撥打當地的緊急電話。 |
| `page.source_code` | 如果你[修改了程式碼](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#data-source-and-licence)（英文），請填寫原始碼的網址，每一頁的「原始碼」連結都會指向這裡。如果訪客無法連到 GitHub，請提供他們能開啟的副本網址。 | 你目前執行的官方版本 |
| `operator.name`、`operator.email` | 網站的經營者，以及訪客詢問個人資料時使用的信箱。兩項必須同時填寫，或同時省略。 | 網頁不顯示經營者。[開放給訪客](open-to-visitors.md)（英文）的網站必須填寫這兩項。 |
| `operator.security` | 回報資訊安全問題的網址 | 使用 `operator.email` |

修改之後，請再執行一次 `install`。[前置機器](machine-in-front.md#change-the-settings-of-the-machine-in-front)（英文）的維護頁也會顯示標題，因此請用 `--site` 選項和 `site.yaml` 的副本，重新產生前置機器的設定。標題過去寫在 `site.title`，這個舊名稱可以使用到 2027 年 3 月 31 日。

<a id="a-link-from-your-ckan-site"></a>

## 從你的 CKAN 網站連過來

CKAN 只尋找訪客輸入的詞。你可以在 CKAN 的搜尋結果下方加上連結，讓訪客帶著相同的文字來到這個網站。請在你的 CKAN 佈景主題中建立檔案 `templates/package/search.html`：

```jinja
{% ckan_extends %}

{% block package_search_results_api %}
  <p>
    <a href="https://search.example.org/#q={{ q | urlencode }}">Ask in your own words</a>
  </p>
  {{ super() }}
{% endblock %}
```

請將開頭的網址換成你自己的網站，連結的文字也可以改成中文。訪客按下連結後，文字會出現在搜尋框裡，送出後才開始搜尋，因此可以先改寫成完整的問句。瀏覽器不會傳送網址中 `#` 之後的內容，所以伺服器的紀錄裡不會有這段文字。

資料集的頁面也可以加上連結，開啟[描述的完整度說明](../using-search.zh-TW.md#see-how-complete-a-description-is)。請寫入 `templates/package/read.html`：

```jinja
{% ckan_extends %}

{% block package_additional_info %}
  {{ super() }}
  <p><a href="https://search.example.org/dataset/{{ pkg.id }}">Check this description</a></p>
{% endblock %}
```

網址裡要使用資料集的 ID，而不是名稱。如果網站的搜尋還沒有這個資料集，連結會開啟「找不到這個資料集」的頁面，通常隔天就能看到內容。

<a id="the-size-of-your-site"></a>

## 目錄的規模

複製資料時，每次請求之間會間隔十秒，與 depositar 相同。請先確認你的 CKAN 網站允許這樣的頻率。

資料集目錄最多容納 10,000 個資料集。依照下一節儲存的檔案，`count` 後面的數字就是你的網站有多少資料集。如果超過上限，請選擇其中一部分，例如某個組織，寫入 `filter`，並加在該頁的網址後面，例如 `&fq=organization:parks`。這時 `count` 顯示的是這個部分的數量，而不是整個網站的數量。

即使設定了 `filter`，每小時的檢查仍會讀取網站上所有公開資料集的名稱，最多 100,000 個。`install` 在第一次複製之前會先測試，如果無法讀取或超過上限，就會提出警告。這種情況下，不再公開的資料集會留在搜尋中，直到每晚更新的結果為 `refreshed`，或由你[自行移除](withdraw-a-dataset.zh-TW.md)。

<a id="the-fields-of-your-site"></a>

## 你的網站有哪些欄位

安裝之前，可以先用一個指令查看搜尋會從你的網站取得哪些內容。請先用瀏覽器開啟下列網址，將開頭換成你自己的網址。如果使用 `filter`，請在結尾加上 `&fq=` 和它的內容，例如 `&fq=organization:parks`，因為指令會讀取檔案裡的所有資料集，本身不會篩選。這一頁有 300 個新舊不一的資料集，因為 CKAN 依隨機產生的 ID 排序。接著將頁面存成 `datasets.json`，放在執行網站的機器上，你的家目錄裡：

```text
https://ckan.example.org/data/api/3/action/package_search?rows=300&sort=id+asc
```

你可以先[用虛構的網站試用這個指令](../try-it.zh-TW.md#try-the-tools-without-a-website)。查看自己的網站時，設定檔只需要 `address` 和 `name`。這個指令不會傳送或儲存任何內容：

```sh
cd ~/depositarAI
python3 scripts/depositarai.py try-fields ~/my-site/site.yaml ~/datasets.json
```

以 100 個虛構的資料集為例，指令會顯示下列內容（節錄）：

```text
The search would take 88 of 100 datasets.
...
  12            every dataset must have type=dataset. Add their type to
                site.types if you want them: info (12).
...
  title         88 from title
  notes         0 from notes
  start_time    0 from start_time
...
The search doesn't read the following fields. The number says how many of these
datasets have a value there. If a field means the same as one of the ten above,
write its path into site.fields:
  88            extras.abstract, themes
  62            title_translated.en
  53            extras.valid_from

The copy would stop with these settings. Too many invalid CKAN records. Check
site.types, site.fields and the refusal counts.
```

從結果可以看出，搜尋只會納入 100 個資料集中的 88 個，因為另外 12 個的 `type` 是 `info`。預設的欄位裡沒有描述，也沒有開始日期。下方列出其他有內容的欄位，以及有值的資料集數量。因此，這個網站需要在 `site` 部分加入一種 `type` 和三個路徑：

```yaml
site:
  address: https://ckan.example.org/data
  name: {zh: 開放資料, en: Open Data}
  types: [info]
  fields:
    title: [title_translated.en, title]
    notes: extras.abstract
    start_time: extras.valid_from
```

加入之後，同一個指令會納入全部 100 個資料集，並顯示：

```text
  title         70 from title_translated.en, 30 from title
  notes         100 from extras.abstract
  start_time    55 from extras.valid_from. 5 others can't be read.
```

無法讀取的五個日期採用 `1/1/2010` 之類的寫法。請繼續調整，直到複製不會中途停止，而且結尾的清單裡沒有你需要的欄位。清單會列出最常見的 60 個欄位，其餘只顯示數量。如果你的網站沒有某個欄位，顯示 `0` 是正常的。欄位的意思是否相符，只有你能判斷：

| 本網站的欄位 | 內容 |
| --- | --- |
| `title`、`notes` | 標題和描述。CKAN 本身就有這兩個欄位。 |
| `keywords` | 主題的關鍵字。搜尋也會讀取 CKAN 的標籤（`tags`），因此只有標籤的網站不需要設定。 |
| `remarks` | 資料集的其他說明 |
| `language` | 資料的語言，用於「語言」條件。網頁會顯示 `zho` 和 `eng` 等代碼的名稱，其他值則照原樣顯示，但不包括連結和 HTML。如果每個檔案各有語言，路徑是 `resources.language`。沒有填寫時，搜尋會依文字判斷是中文或英文，部分日文標題會被誤認為中文。 |
| `data_type` | 資料的種類，用於「資料類型」條件 |
| `start_time`、`end_time` | 資料記錄期間的第一天和最後一天，不是上傳的日期。沒有填寫時，搜尋會採用標題中的年份，例如 1980–2017，並在結果中說明。 |
| `created_time` | 資料製作的日期，目前的搜尋沒有使用。 |
| `spatial` | 以 GeoJSON 表示的範圍。許多 CKAN 網站將它放在 `extras` 裡，路徑是 `extras.spatial`。 |

- 沒有設定的欄位，會使用名稱相同的欄位。列出多個路徑時，採用第一個有值的路徑。
- 一個路徑最多有五個名稱，以句點分隔。名稱本身含有空格或句點時無法使用，因此指令不會列出這些欄位。
- 關鍵字、語言和資料類型都是清單。如果內容是 JSON 格式的文字，例如 `["水", "water"]`，或只是一段文字，即使欄位名稱相同，也必須寫入 `fields`。只有 `language` 不需要。其他文字會視為一個項目，例如 `eng, chi` 會視為一種語言，以 `eng` 篩選時就找不到。
- 日期可以是年、年月或年月日，例如 `2021`、`2021-05` 或 `2021-05-12`。寫入 `fields` 的欄位，日期後面的時間會省略，年份為 1 則代表沒有日期。如果起訖日期中有一個無法讀取，或結束早於開始，搜尋就不使用這兩個日期。

複製完成後，`install` 會再統計一次，這次包括所有資料集。如果有日期無法讀取，或某個路徑反而讓原有的內容消失，指令會提出警告。如果超過一半的資料集因此失去標題，指令就會停止。因此，請將網站原有的欄位放在清單的最後，例如上方的 `title`。

無法放入目錄的資料集不會複製，例如超過 1 MiB、有超過 128 個標籤或超過 256 個檔案。[下載報告](../reference/catalog.md#build-one-yourself)（英文）會列出數量和原因。如果超過 5 個，而且超過總數的 2%，複製就會停止。只要遇到不公開的資料集，複製也會停止，因為 CKAN 不會讓未登入的人看到這類資料集。

<a id="give-the-keys-to-another-command"></a>

### 將設定提供給其他指令

[`stage-catalog`](../reference/catalog.md#build-one-yourself) 等指令使用相同的設定，但會從環境變數 `DEPOSITAR_SITE` 讀取 JSON。修改 `address`、`filter`、`types` 或 `fields` 之後，請為 `stage-catalog` 指定新的空資料夾。修改其他設定時，可以沿用原來的資料夾。

```sh
export DEPOSITAR_SITE='{"address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"}, "country": "Canada",
  "timezone": "America/Toronto", "filter": "organization:parks", "types": ["info"],
  "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}}'
```

## 已知的限制

- **地區：** 無論 `country` 設定為何，網站都只認得臺灣的鄉鎮市區和區域。例如輸入「多倫多的水質」時，網站會搜尋「多倫多」這個詞，但不會以地區篩選，也不會在地圖上標示。如果資料集有[範圍](#the-fields-of-your-site)，訪客可以改在地圖上框選。
- **語言：** 網站能理解中文和英文的提問，例如從「去年的資料，不要 PDF」找出時間和格式。其他語言的提問，只能辨識 2020 之類的年份和格式名稱，其餘的詞則直接用來搜尋。網頁和 AI 摘要也只有中文和英文。
- 網頁載入完成之前，「使用說明」可能會提到 AI 摘要和目錄檔案，即使網站沒有提供這些功能。
- 資料集的 ID 必須是小寫，這也是 CKAN 產生的格式。網站以小寫的 ID 查詢資料集，因此不支援其他寫法。
- 寫入 `fields` 的欄位，會取代 CKAN 網站上名稱相同的欄位，`/catalog.sqlite.gz` 裡的內容也一樣。如果所有路徑都沒有值，這個欄位就是空的。

<!-- English: 0851fb87d405 -->
