# Catalog analyzer dictionaries

You need this page only if you change how the index splits a text into words.

The dictionary files are resources from Fess 15.8.0
(commit `219f3b5071697bd98e8efa3d174d21c78d883dff`), under
`src/main/resources/fess_indices/fess/`. The release and its Apache License
2.0 are available in the [pinned source tree](https://github.com/codelibs/fess/tree/219f3b5071697bd98e8efa3d174d21c78d883dff)
and [license](https://github.com/codelibs/fess/blob/219f3b5071697bd98e8efa3d174d21c78d883dff/LICENSE).
Copyright CodeLibs Project. We have changed one file: `en/stopwords.txt` lists the
words that the search leaves out, and we took `as`, `in` and `no` off this list,
because As, In and NO are also symbols in chemistry. Fess has this list from
[Apache Lucene](https://github.com/apache/lucene), Copyright The Apache Software
Foundation, which has the same license.

The root and English files serve the scored analyzers. The Japanese mapping serves the
unscored MinHash analyzer reached by the original `content.copy_to` setting.
`SHA256SUMS` lists the checksum of each file.
