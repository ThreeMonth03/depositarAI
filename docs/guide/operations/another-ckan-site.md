# Use another CKAN site

Without a setting, the site searches data.depositar.io. For another catalog, write its address and
the names of its fields into the part `site` of your [settings](install.md#write-the-settings).
Only `title` can be left out:

```yaml
site:
  address: https://ckan.example.org/data
  name: {zh: 開放資料, en: Open Data}
  title: Open Data Search
  filter: "organization:parks"
  types: [info]
  fields: {keywords: keywords.en, start_time: coverage_start}
```

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Only `https` with a host name, and a path if the site has one |
| `name` | The name of the catalog on the Chinese and the English page, for example in **Explore Open Data**. Texts for the models use the English one. If your catalog has only one name, write it twice |
| `title` | The name of the search itself, with at most 40 characters. Visitors read it at the top of each page and in the tab of the browser. Left out: `depositar AI` |
| `filter` | A CKAN filter with one field and one value, for a part of the site. `""` takes everything. The catalog takes at most 10,000 datasets |
| `types` | Other values of the site's `type` field that count as a dataset. `[]` for none |
| `fields` | Our field, and the path to the site's field with the same meaning. A path can go through objects, lists and `extras` |

If a key is wrong, `install` stops before it changes anything. The message names the
key and what it should be. After a change of these keys, [make the catalog
anew](install.md#make-the-catalog-anew). Only another `title` doesn't need that.

The nightly refresh and the hourly check for withdrawn datasets use the same keys.

## The fields of your site

To see which fields your site has, open this address in a browser, with your own
address at the beginning. It shows two datasets as the catalog gets them:

```text
https://ckan.example.org/data/api/3/action/package_search?rows=2
```

If several offices fill your catalog, their datasets can have different fields. Open the same
address with `rows=100`, save the page as `datasets.json`, and count the fields of these hundred
datasets:

```sh
jq -r '.result.results[] | (to_entries[] | select(.value | . != null and . != "" and . != []) | .key),
  (.extras[]? | "extras.\(.key)")' datasets.json | sort | uniq -c | sort -rn
```

The search reads these ten fields. Without a setting, it takes the field with the
same name, and only if it stands directly in the dataset, not in `extras`:

| Our field | What it holds |
| --- | --- |
| `title`, `notes` | The title and the description. CKAN itself has both. |
| `keywords` | Words for the subject. The search also reads the `tags` of CKAN itself, so a site that has only tags needs no setting. |
| `remarks` | More text about the dataset |
| `language` | The languages of the data, for the condition **Language**. The page knows the names of codes such as `zho` and `eng`, and shows other values as they are. |
| `data_type` | The kind of data, for the condition **Data type** |
| `start_time`, `end_time` | The first and the last day that the data is about, not the day of the upload |
| `created_time` | The day on which somebody made the data. No search uses it yet. |
| `spatial` | The area, as GeoJSON. Many CKAN sites have it in `extras`, so their path is `extras.spatial`. |

If your site has such a value under another name, write it into `fields`. For example, this
site has its descriptions and its areas in `extras`, and a list `themes` directly in the
dataset:

```yaml
fields: {notes: extras.abstract, spatial: extras.spatial, keywords: themes}
```

Without such a line, the search still works, but knows less. For example, without `start_time`,
it takes the years from the title. A person has to check that the meaning fits.
Three rules apply to a named field, even if the site uses the same name:

- One text counts as a list with one entry, and an empty text as no value.
- A date keeps the year, month and day.
- The year 1 means that there is no date.

`install` can't know whether a path is right. So it says after the copy how many
datasets have a description and a value in each named field. A `WARNING` means none.

A record that the catalog can't read is skipped, for example because it is too
large or has too many tags. The
[receipt](../reference/catalog.md#build-one-yourself)
counts such records and says why. If there are more than 5 and more than 2 % of
all records, the download stops, because the table probably misses a field. A
record that isn't public always stops it. CKAN doesn't show such records to
anonymous readers, so something is wrong at the source.

### Give the keys to another command

Commands such as [`sync`](../reference/catalog.md#build-one-yourself) read the same
keys as JSON from the variable `DEPOSITAR_SITE`. After any change of the keys, give
`sync` a new, empty folder. It refuses the old one, because the records in it were read
with the old keys.

```sh
export DEPOSITAR_SITE='{"address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"}, "filter": "organization:parks",
  "types": ["info"], "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}}'
```

## Known limits

- Places are known only for Taiwan, and the example searches on the home page
  are written for depositar.
- The page is built for depositar, so visitors of another site see this name and
  `depositar AI` for a moment while the page loads. **Help** also shows the AI
  summary and the catalog file for this moment, if the site has none.
- Three things keep the name `depositar AI`, also with a `title`: the preview of a
  link in a chat, the page for a wrong address, and the page during maintenance.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same.
  The site's own value is then gone, also from the file at `/catalog.sqlite.gz`.
