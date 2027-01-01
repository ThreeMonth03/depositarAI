# 改善 CKAN 內建的搜尋

本頁寫給經營 CKAN 網站的人，說明如何不使用 AI，讓網站原有的搜尋框找到更多資料集。CKAN 的搜尋由 Solr 負責，你只需要修改 Solr 的兩個檔案，不必修改 CKAN，也不必安裝外掛。在 120 題的測試中，正確的資料集出現在前十筆的題數，從 27 題增加到 91 題。

## 會有什麼改變

訪客輸入「臺北市的公園有哪些樹種」時，CKAN 會將整句當成一個很長的詞，因此找不到任何結果。採用新的設定後，CKAN 也會搜尋句子裡的各個部分。改善主要來自前兩項設定：

| 設定 | 效果 | 先前的 150 題中，累計找到的題數 |
| --- | --- | ---: |
| CKAN 的預設值 | 輸入的詞大多必須符合 | 12 |
| 1. 符合一個詞即可 | 符合較多詞的資料集通常排在前面 | 54 |
| 2. 中文以兩個字為一組 | 輸入「公園樹種」時，也會搜尋「公園」、「園樹」和「樹種」 | 122 |
| 3. 其他調整 | 忽略英文的「the」，將「臺」和「台」視為相同，也比對單獨一個字和連續三個字 | 133 |

**代價是結果會變多。** 在有 3,699 個資料集的目錄裡，一個完整的問句過去通常沒有結果，現在則約有 2,700 筆符合。因此，結果和篩選條件旁的數字參考價值不大。索引也增加了約 60%。

## 修改設定

1. 寫下訪客常用的 20 個搜尋，以及每個搜尋應該找到的資料集。請包含關鍵字、完整的問句和完全相同的標題。先逐一搜尋，記下每個資料集目前的名次。
2. 請先在網站的測試副本上進行。以執行 Solr 的帳號開啟 core 的 `conf` 資料夾，例如 `/var/solr/data/ckan/conf`，再執行下列指令。原來的檔案會保存在 `before` 資料夾：

    ```sh
    ( set -eu
    schema=$(grep -ls '<schema name="ckan-' managed-schema* schema.xml || :)
    [ -f "$schema" ] || { echo "Stopped. Not exactly one schema of CKAN: $schema"; exit 1; }
    for f in before mapping-tai.txt; do [ ! -e $f ] || { echo "Already here: $f"; exit 1; }; done
    mkdir before
    cp -p "$schema" solrconfig.xml before
    echo '"臺" => "台"' > mapping-tai.txt
    stop='<filter name="stop" words="lang/stopwords_en.txt" ignoreCase="true"/>'
    sed -i "/<fieldType name=\"text\" /,/<\/fieldType>/s|<filter .*LowerCase.*/>|&$stop|" "$schema"
    for new in text_zh text_one text_three; do
      sed -i -E "s|<copyField (.*) dest=\"text\"/>|&<copyField \1 dest=\"$new\"/>|" "$schema"
    done
    sed -i '/<\/schema>/d' "$schema"
    cat >> "$schema" <<'END'
    <fieldType name="text_zh" class="solr.TextField" positionIncrementGap="100"><analyzer>
      <charFilter name="mapping" mapping="mapping-tai.txt"/><tokenizer name="standard"/>
      <filter name="cjkWidth"/><filter name="lowercase"/><filter name="cjkBigram"/>
      <filter name="stop" words="lang/stopwords_en.txt"/><filter name="snowballPorter"/>
      <filter name="asciiFolding"/></analyzer></fieldType>
    <fieldType name="text_one" class="solr.TextField" positionIncrementGap="100"><analyzer>
      <charFilter name="mapping" mapping="mapping-tai.txt"/><tokenizer name="standard"/>
      <filter name="cjkWidth"/><filter name="lowercase"/>
      <filter name="stop" words="lang/stopwords_en.txt"/><filter name="snowballPorter"/>
      <filter name="asciiFolding"/></analyzer></fieldType>
    <fieldType name="text_three" class="solr.TextField" positionIncrementGap="100"><analyzer>
      <charFilter name="mapping" mapping="mapping-tai.txt"/>
      <tokenizer name="nGram" minGramSize="3" maxGramSize="3"/>
      <filter name="cjkWidth"/><filter name="lowercase"/></analyzer></fieldType>
    <field name="title_zh" type="text_zh" indexed="true" stored="false"/>
    <field name="text_zh" type="text_zh" indexed="true" stored="false" multiValued="true"/>
    <field name="text_one" type="text_one" indexed="true" stored="false" multiValued="true"/>
    <field name="text_three" type="text_three" indexed="true" stored="false" multiValued="true"/>
    <copyField source="title" dest="title_zh"/>
    </schema>
    END
    sed -i '/<requestHandler name="\/select".*[^/]>/r /dev/stdin' solrconfig.xml <<'END'
    <lst name="invariants"><str name="mm">1</str>
      <str name="qf">name^4 title^2 tags^2 groups^2 text
        title_zh^2 text_zh text_one^0.2 text_three^0.5</str></lst>
    END
    grep -q '"invariants"><str name="mm">1' solrconfig.xml || {
      echo 'Not finished. Put the lines from <lst> to </lst> into your /select handler by hand.'
      exit 1; } )
    ```

    `Stopped`（找不到唯一的 CKAN schema）和 `Already here`（檔案已存在）代表沒有任何修改。如果顯示 `Not finished`，請先將 `<lst>` 到 `</lst>` 的內容手動加入 `/select`，再進行步驟 3。

3. 載入設定，並讓 CKAN 重新建立索引。請將網址和路徑換成你自己的。如果 Solr 不接受新的設定，指令會顯示錯誤，舊的設定則繼續使用。索引建立完成之前，搜尋結果並不完整：

    ```sh
    curl -sSf -o /dev/null "http://localhost:8983/solr/admin/cores?action=RELOAD&core=ckan" &&
      ckan -c /etc/ckan/default/ckan.ini search-index rebuild
    ```

4. 再執行一次那 20 個搜尋。如果找到的資料集變多，重要的資料集也沒有退步，就可以保留新的設定。

設定必須寫在 `invariants` 裡。一般的搜尋會附上 CKAN 自己的 `mm` 和 `qf`，因此寫在 `defaults` 裡的值沒有作用。擴充套件或其他程式附上的值也會被取代。空白的搜尋、以 ID 搜尋，以及輸入時的建議都不會附上這兩個值，因此不受影響。

## 測試方式

這項測試沒有使用實際運作的 CKAN 網站，而是以 Solr 9.11 重現 CKAN 2.11 的索引和查詢，並使用一份以中文為主的資料集目錄。除了 `ckan … rebuild`，所有步驟都實際執行過。問題由語言模型撰寫。另外測試的 50 個完整中文問句，新的設定全部找到，舊的設定只找到 3 題。如果問題的用詞與資料集不同，新的設定在 40 題中只找到 12 題。測試沒有統計不相關的結果。[全部 24 種設定](https://github.com/ThreeMonth03/depositarAI/issues/1457)公開在 GitHub（英文）。

## 還原設定

以執行 Solr 的帳號，在 `conf` 資料夾裡執行 `cp -p before/* .`，再重複步驟 3。如果 `before` 裡有 `schema.xml`，請先刪除 `managed-schema.xml`，因為它是 Solr 依新的設定產生的。日後要再試一次時，請先刪除 `before` 和 `mapping-tai.txt`。

<!-- English: 3bed2baf4e65 -->
