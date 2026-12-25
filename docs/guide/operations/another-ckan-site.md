# Use another CKAN site

Without a setting, the site searches data.depositar.io and shows our example searches. For another
catalog, write its address and the names of its fields into the part `site` of your
[settings](install.md#write-the-settings). All keys but `examples` are required. Without it, the
pages show no example:

```yaml
site:
  address: https://ckan.example.org/data
  name: {zh: 開放資料, en: Open Data}
  filter: "organization:parks"
  types: [info]
  fields: {keywords: keywords.en, start_time: coverage_start}
  examples:
    - label: {zh: 步道, en: Trails}
      query: {zh: 找 2024 年的步道資料, en: Find data about trails from 2024}
```

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Only `https` with a host name, and a path if the site has one |
| `name` | The name on the Chinese and the English page. Texts for the models use the English one |
| `filter` | A CKAN filter with one field and one value, for a part of the site. `""` takes everything. The catalog takes at most 10,000 datasets |
| `types` | Other values of the site's `type` field that count as a dataset. `[]` for none |
| `fields` | Our field, and the path to the site's field with the same meaning. A path can go through objects, lists and `extras` |
| `examples` | Up to three searches for the home page: the `label` of a button, at most 60 characters, and the `query` that it writes into the search box, at most 512. **Help** shows the second one, or the only one |

These fields can be named: `title`, `notes`, `remarks`, `keywords`, `language`,
`data_type`, `start_time`, `end_time`, `created_time` and `spatial`. A person has
to check that the meaning fits. Three rules apply to a named field, even if the
site uses the same name:

- One text counts as a list with one entry, and an empty text as no value.
- A date keeps the year, month and day.
- The year 1 means that there is no date.

If a key is wrong, `install` stops before it changes anything. The message names the
key and what it should be. It can't know whether a path is right. So it says after the
copy how many datasets have a value in each named field, and a `WARNING` means none.
After a change of these keys, `install` copies all metadata again and computes the
vectors again. A change of `examples` alone copies and computes nothing.

The nightly refresh and the hourly check for withdrawn datasets don't know these keys
yet. So don't turn on their two timers for another site. This is open work in
[#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

A record that the catalog can't read is skipped, for example because it is too
large or has too many tags. The
[receipt](../reference/catalog.md#build-one-yourself)
counts such records and says why. If there are more than 5 and more than 2 % of
all records, the download stops, because the table probably misses a field. A
record that isn't public always stops it. CKAN doesn't show such records to
anonymous readers, so something is wrong at the source.

### Give the keys to another command

Commands such as [`sync`](../reference/catalog.md#build-one-yourself) read the same
keys as JSON from the variable `DEPOSITAR_SITE`. After a change of any key but `examples`, give
`sync` a new, empty folder. It refuses the old one, because the records in it were read
with the old keys.

```sh
export DEPOSITAR_SITE='{"address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"}, "filter": "organization:parks",
  "types": ["info"], "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}}'
```

## Known limits

- Places are known only for Taiwan.
- The page is built with the name and the examples of depositar, so visitors of another
  site see them for a moment while the page loads. **Help** also shows the AI summary and the
  catalog file for this moment, if the site has none.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same.
  The site's own value is then gone, also from the file at `/catalog.sqlite.gz`.
