# 評估搜尋品質

你怎麼知道改版後的搜尋有沒有變差？可以從兩個問題來看。

| 問題 | 做法 |
| --- | --- |
| 搜尋有沒有遵守條件？卡片上的資訊和資料集目錄一致嗎？ | 用程式[檢查回覆](#check-replies)。 |
| 排在前面的資料集能回答問題嗎？ | 請人或模型[判斷結果](#judge-results)。 |

持續整合環境沒有模型，所以這兩項評估都要由你準備符合自己資料集目錄的問題。

<a id="check-replies"></a>

## 檢查回覆

先寫一份計畫，列出你要問的問題和預期結果。這個例子先找 2020 到 2025 年的氣候資料，再限定只要 CSV 檔。

```json
{
  "schema_version": 1,
  "cases": [{
    "id": "climate-then-csv",
    "turns": [
      {"query": "找2020到2025年的氣候資料",
       "expected": {"time": {"start": "2020", "end": "2025"}, "formats": null,
                    "retain_topic": false}},
      {"query": "只要CSV",
       "expected": {"time": {"start": "2020", "end": "2025"},
                    "formats": {"mode": "any", "include": ["CSV"], "exclude": []},
                    "retain_topic": true}}
    ]
  }]
}
```

每一輪都要填 `time`、`formats` 和 `retain_topic`。`retain_topic` 表示是否延續原本的主題，模型可以換個說法。預期網站會追問或拒絕時，再填 `status` 和 `reason`。其他條件如 `organizations` 的寫法和 `formats` 一樣。

把計畫存成 `plan.json`，放在儲存庫外、只有你能讀取的資料夾。以下用 `private_dir` 代表這個資料夾的路徑。[設定好 Python](../development.md#set-up-the-python-checkout)後，先檢查計畫。

```sh
python3 scripts/depositarai.py check-search-quality --plan "$private_dir/plan.json"
```

看到 `plan_valid` 後，你可以用[分享的搜尋](logs.md#shared-searches)取得紀錄。計畫裡只留一個案例，在同一段對話中依序提問，分享這段對話，等紀錄完整後再執行以下指令。請用[網站伺服器的帳號](logs.md#read-a-record)執行，因為紀錄和資料集目錄都屬於這個帳號。

```sh
python3 scripts/depositarai.py search-traces quality --root "$trace_root" \
  --session "$record_id" --output "$private_dir/quality" \
  --plan "$private_dir/plan.json" --case climate-then-csv \
  --bundle "$bundle_dir" --expected-manifest-sha256 "$manifest_sha256"
```

| 參數 | 到哪裡找 |
| --- | --- |
| `trace_root` | Helm 設定 `trace.hostPath` 下的 `records` 資料夾 |
| `record_id` | 分享搜尋時畫面上的編號，或用 [`inspect`](logs.md#read-a-record) 查 `shared_search_id`。 |
| `manifest_sha256` | 用 [`export`](logs.md#read-a-record) 匯出紀錄，查看每個 `turn-….json` 裡的 `catalog_manifest_sha256`。 |
| `bundle_dir` | 這次搜尋使用的 `sha256-…` 資料夾。每晚更新的版本放在[更新根目錄](../operations/nightly-refresh.md#the-settings)下的 `cache/bundles`。初次安裝的版本可查[安裝資料夾](../operations/install.md)中 `catalog.json` 的 `bundle_path`。 |

如果有多個版本，你可以用下列指令找出對應的資料集目錄。`refresh_root` 是更新根目錄的路徑。

```sh
sha256sum "$refresh_root"/cache/bundles/*/bundle-manifest.json | grep "$manifest_sha256"
```

| 結束碼 | 意義 |
| ---: | --- |
| 0 | 檢查通過（`passed`），或計畫格式正確（`plan_valid`）。 |
| 1 | 檢查失敗（`failed`）或資料不足（`incomplete`）。讀取分享紀錄的指令遇到 `incomplete` 時會傳回 0。 |
| 2 | 無法讀取檔案（`invalid_input`）。 |

報告會核對每輪的條件、卡片內容、筆數、順序和警告。它無法判斷搜尋應該找到哪些資料集。如果出現 `failed`，也請檢查你的預期和搜尋使用的資料集目錄。

比較兩個版本時，請用同一份計畫和資料集目錄。修改預期後，兩個版本都要重新取得紀錄。你也可以自行製作紀錄，用 `check-search-quality --input` 檢查，欄位說明在 [contract.py]。

<a id="judge-results"></a>

## 判斷結果

每個問題都要逐筆判斷資料集是否有用。

1. **先寫下判斷標準。** 例如你要找臺南的歷史地圖，同時涵蓋臺南和花蓮的地圖符合需求，只涵蓋花蓮的地圖就不符合。
2. **合併各版本的結果並去除重複項目。** 只看舊版的結果會漏掉新版找到的資料集。
3. **隱藏版本和排名。** 請兩個人或兩個模型分別判斷每筆資料是否相關，或無法判斷。只需要討論意見不同的項目。
4. **比較兩份紀錄。** 執行 `check-search-quality --plan plan.json --input old.json --compare new.json`，查看 `verdict`。結束碼 0 表示勝出或平手，1 表示落敗或無法判定，2 表示輸入有誤。

假設池塘的資料只記錄溶氧量，沒有酸鹼值。你分別查詢這兩項，兩個版本都把溶氧量的資料集列在酸鹼值的搜尋結果裡，分數都是零。只有把這筆資料當成高度相關結果顯示的版本，才會在 `strong_matches` 裡多一筆 `false_positive`。

舊版（`baseline`）和新版（`candidate`）各有兩項問題數。

- 在沒有相關資料集的問題（`no_relevant`）中，`false_positive` 計算至少顯示一張高度相關卡片的問題數。
- 在有相關資料集的問題（`has_relevant`）中，`false_negative` 計算沒有把任何相關資料集顯示為高度相關的問題數。搜尋完全漏掉相關資料集也算。

請判斷兩份清單中的所有卡片，包括收合的卡片和第十名以後的卡片。你知道的其他相關資料集也要加進 `relevance_review`。只要有一筆漏判或無法判斷，這個問題就列為 `unknown`，兩個版本都不計入上面的數字。

即使兩份清單都是空的，你確認沒有符合的資料集後，仍要提交一份 `judgments` 為空的審查紀錄。`changed` 列出結果不同的案例、輪次和兩個版本的判斷結果。

高度相關的卡片是你還沒展開任何內容時，在第一區看到的卡片。網站先取前 `relevant_count` 張，沒有這個數字時就取全部。比較資料集時，`comparison_visible_count` 可以擴大範圍。關聯較弱、條件未確認的卡片，以及每組重複項目中第一張以外的卡片都會收合。

這兩項數字和排名結果一起列出。如果新版把最後一張可見的相關卡片收合，`visible_loss` 就是 `true`，即使排名相同也算落敗。缺少的判斷若可能改變勝負，結果就無法判定。

例如 `next_judgment` 指向新版第一輪的第二名，你可以先判斷這張卡片，更新 `relevance_review` 後再比較。程式會先問對排名權重影響最大的項目，確定勝負後就停止。

兩份清單都用同一個理想順序算分（nDCG@10）。每個資料集只算一次，越前面的權重越高。報告會列出前十名中有多少筆還沒判斷，並以整段對話為單位重複抽樣，估計分數的不確定性。

[範例計畫]用十二個虛構資料集設計中英文問題。你可以只改一個條件，例如河川名稱，再確認資料集目錄裡找不到第二個問題的答案。也請準備一些和搜尋資料無關的問題。

如果只有模型做判斷，請在每次公布數字時都說明這一點。

分享搜尋的報告也可以讀取紀錄中的 `relevance_review`，計算相關卻被收合的卡片數（`false_negative_count`）和不相關卻顯示為相關的卡片數（`false_positive_count`）。

<a id="how-we-decide-on-a-change"></a>

## 決定是否採用改版

1. 把問題分成兩組。開發時可以反覆使用第一組。
2. 第二組先保密，等到要做決定時才用一次。這樣才能看出改版對陌生問題的效果。
3. 一起看搜尋時間、`strong_matches` 的兩項數字和 nDCG@10。
4. 每個版本都問兩遍，因為模型的回答可能不同。先逐一看變差的問題，再確認兩輪都沒有變差。這裡沒有固定門檻。
5. 在拉取請求中寫下測量項目、版本、資料集目錄、硬體和未測量的部分。

換了重新排序模型，分數也會變。請用第一組問題重新設定[兩個相關程度門檻](results.md#what-counts-as-relevant)。

<a id="change-the-check"></a>

## 修改檢查程式

在 `src/depositarai/quality/` 裡，[contract.py] 檢查計畫，[evaluator.py] 檢查回覆，[comparison.py] 比較兩份紀錄。

```sh
make test TESTS="tests/quality tests/trace"
```

[contract.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/contract.py
[evaluator.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/evaluator.py
[comparison.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/comparison.py
[範例計畫]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/fixtures/search-quality.json

<!-- English: b2ae3c5f3a83 -->
