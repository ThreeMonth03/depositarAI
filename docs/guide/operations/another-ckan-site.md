# Use another CKAN site

The address and the names of the site stand in `src/depositarai/site.json`. For
another site, write a file like this one. All five keys are required. To see your site
searched, [try it on one machine](trial.md).

```json
{
  "address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"},
  "filter": "organization:parks",
  "types": ["info"],
  "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}
}
```

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Only `https` with a host name, and a path if the site has one |
| `name` | The name on the Chinese and the English page. Texts for the models use the English one |
| `filter` | A CKAN filter with one field and one value, for a part of the site. `""` takes everything. The catalog takes at most 10,000 datasets |
| `types` | Other values of the site's `type` field that count as a dataset. `[]` for none |
| `fields` | Our field, and the path to the site's field with the same meaning. A path can go through objects, lists and `extras` |

These fields can be named: `title`, `notes`, `remarks`, `keywords`, `language`,
`data_type`, `start_time`, `end_time`, `created_time` and `spatial`. A person has
to check that the meaning fits. Three rules apply to a named field, even if the
site uses the same name:

- One text counts as a list with one entry, and an empty text as no value.
- A date keeps the year, month and day.
- The year 1 means that there is no date.

Give the file to the chart with `--set-file site=site.json`. Commands on the
host read its content from the variable `DEPOSITAR_SITE`:

```sh
DEPOSITAR_SITE=$(cat site.json) python3.13 -B scripts/depositarai.py sync ...
```

Both must get the same file. The API refuses a catalog whose links belong to
another address. A wrong file stops every program at the start, and the message
names each wrong key and what it should be. After any change in the file, give
`sync` a new, empty cache folder. It refuses the old one, because the records in
it were read with the old file.

The nightly refresh and the hourly visibility check run as systemd units, and
they need the variable too. `make release` writes these units without it, and
replaces changes made by hand. So don't turn on these two timers for another site.
This is open work in
[#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

A record that the catalog can't read is skipped, for example because it is too
large or has too many tags. The
[receipt](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#what-you-get)
counts such records and says why. If there are more than 5 and more than 2 % of
all records, the download stops, because the table probably misses a field. A
record that isn't public always stops it. CKAN doesn't show such records to
anonymous readers, so something is wrong at the source.

## Known limits

- Places are known only for Taiwan, and the example searches on the home page
  are written for depositar.
- The page is built with the name depositar, so visitors of another site see it
  for a moment while the page loads.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same.
  The site's own value is then gone, also from the file at `/catalog.sqlite.gz`.
