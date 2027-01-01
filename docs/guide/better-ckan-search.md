# Improve the search of CKAN itself

This page is for people who run a CKAN site and want its own search box to find more, without AI.
You change two files of Solr, the search engine behind CKAN. CKAN needs no change and no plugin. In
our test, the right dataset was among the first ten results for 91 of 120 questions, before for 27.

## What changes

A visitor types `臺北市的公園有哪些樹種`. CKAN takes this for one long word and finds nothing. With the
new settings it also searches for the parts. The first two settings bring most of the gain:

| Setting | Effect | Found so far, of 150 earlier questions |
| --- | --- | ---: |
| CKAN as it comes | Most of the typed words must match | 12 |
| 1. One word is enough | Datasets with more of the words usually come first | 54 |
| 2. Pairs of Chinese characters | 公園樹種 is also searched as 公園, 園樹 and 樹種 | 122 |
| 3. Smaller changes | "The" doesn't count, 臺 equals 台, one or three characters count too | 133 |

**The price is longer lists.** A typical whole question matched 2,700 of our 3,699 datasets, instead
of none, so the numbers beside results and filters say little. The index grew by about 60 %.

## Change the settings

1. Write down 20 searches of your visitors, each with the dataset that it should find: keywords,
   whole questions and exact titles. Search for them now, and note the place of each dataset.
2. Work on a test copy of your site first. As the user of Solr, open the folder `conf` of your core,
   for example `/var/solr/data/ckan/conf`, and run this. It keeps the old files in `before`:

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

    `Stopped` and `Already here` mean that nothing has changed. After `Not finished`, first do what it
    says, and then step 3.

3. Load the settings, and let CKAN fill the index again, with your own address and paths. If Solr
   refuses them, you see an error, and the old settings stay. Until the end, results are partial:

    ```sh
    curl -sSf -o /dev/null "http://localhost:8983/solr/admin/cores?action=RELOAD&core=ckan" &&
      ckan -c /etc/ckan/default/ckan.ini search-index rebuild
    ```

4. Repeat your 20 searches. Keep the settings if more datasets are found and no important one fell.

The word `invariants` matters. CKAN sends its own `mm` and `qf` with a normal search, so values
under `defaults` do nothing. An extension or a program that sends others is overruled, too. An empty
search, a search for an ID and the suggestions while typing send neither, so they work as before.

## What we measured

This wasn't a running CKAN site: we rebuilt the index and the requests of CKAN 2.11 with Solr 9.11,
on one catalog, mostly in Chinese, and tried all steps except `ckan … rebuild`. A language model
wrote the questions. Of 50 more whole ones in Chinese, the new settings found 50, the old ones 3.
Of 40 that use other words than the record, they found only 12. We didn't count results that don't
fit. [All 24 settings](https://github.com/ThreeMonth03/depositarAI/issues/1457) are on GitHub.

## Go back

In the folder `conf`, run `cp -p before/* .` as the user of Solr, and repeat step 3. If `before` has
a `schema.xml`, first delete `managed-schema.xml`, which Solr has made from the new one. To try the
settings again later, delete `before` and `mapping-tai.txt`.
