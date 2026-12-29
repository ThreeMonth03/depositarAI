# Use another CKAN site

This page is for you if your site should search your own CKAN catalog. Without a setting, it
searches data.depositar.io. For another catalog, write its address and the names of its fields into
the part `site` of your [settings](install.md#write-the-settings). What the page itself shows, such as
its title, has [a part of its own](#the-title-the-logo-and-the-examples).

```yaml
site:
  address: https://ckan.example.org/data
  name: {zh: 開放資料, en: Open Data}
  filter: "organization:parks"
  types: [info]
  fields: {keywords: keywords.en, start_time: coverage_start}
```

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Use `https` with a host name and an optional path. Install accepts capital letters in the host and a final slash |
| `name` | The name of the catalog on the Chinese and the English page, for example in **Explore Open Data**. Texts for the models use the English one. If your catalog has only one name, write it twice |
| `filter` | One field and one value, as in `organization:parks`. Use lowercase letters and underscores in the field. The value can also use capitals, digits and hyphens. Leave it out to take everything. A larger site [needs a filter](#the-size-of-your-site) |
| `types` | Other values of the site's `type` field that count as a dataset, besides `dataset` itself. Leave it out for none |
| `fields` | Our field, and the path to the site's field with the same meaning, or a list of such paths. A path can go through objects, lists and `extras` |

If a key is wrong, `install` stops before it changes anything. The message names the
key and what it should be. After a change of these keys, [make the catalog
anew](update-the-site.md#make-the-catalog-anew). The nightly refresh and the hourly check for
withdrawn datasets use the same keys. The refresh starts at night in Taiwan, so [choose another
time](nightly-refresh.md#choose-when-it-starts) if your visitors live elsewhere.

## The title, the logo and the examples

The part `page` says what visitors see, and `operator` who runs the site:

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

| Key | Meaning | If you leave it out |
| --- | --- | --- |
| `page.title` | The name of the search, up to 40 characters | The English name of the catalog |
| `page.description` | The sentence below the title in a shared link, up to 300 characters. One text also counts for both languages. | A sentence of ours |
| `page.logo` | A square PNG beside the settings file, with 192 to 1024 pixels on each side and at most 300 kB. It stands at the top, in the tab and in shared links. | Our pictures |
| `page.language` | `zh-TW` or `en`, for the preview of a shared link and for the page before it has loaded. After that, a browser in Chinese gets Chinese and every other one English, until the visitor chooses. | `zh-TW` |
| `page.examples` | Up to three searches on the home page | No examples |
| `page.map` | What the map shows first, in degrees: west, south, east and north | The whole world |
| `page.help_lines` | Up to six telephone numbers for people in distress. Put each number in quotation marks. | The page asks people in danger to call their local emergency number. |
| `operator.name`, `operator.email` | Who runs the site, and where people write to about their data. Give both or none. | The page names nobody. A site that is [open to visitors](open-to-visitors.md) needs both. |
| `operator.security` | A web address where people report security problems | They write to `operator.email`. |

After a change here, start `install` again. A [machine in front of the
site](machine-in-front.md#change-the-settings-of-the-machine-in-front) shows the title on its
maintenance page, so make its settings anew with the option `--site` and a copy of `site.yaml`. The
title used to be `site.title`, and this name still works until March 31, 2027.

## A link from your CKAN site

CKAN looks for the words that somebody typed. A link below its results can take the same words to
this search. For this, your CKAN theme needs a file `templates/package/search.html`:

```jinja
{% ckan_extends %}

{% block package_search_results_api %}
  <p>
    <a href="https://search.example.org/#q={{ q | urlencode }}">Ask in your own words</a>
  </p>
  {{ super() }}
{% endblock %}
```

Put the address of your own site at its beginning. The link opens the page with the words in the
search box. The search starts only when the visitor sends it, so they can write a whole question
first. A browser keeps the part of an address after `#` to itself, so no server log contains it.

The page of a dataset can have a link, too. It opens [how complete its description
is](../using-search.md#see-how-complete-a-description-is). In `templates/package/read.html`:

```jinja
{% ckan_extends %}

{% block package_additional_info %}
  {{ super() }}
  <p><a href="https://search.example.org/dataset/{{ pkg.id }}">Check this description</a></p>
{% endblock %}
```

The address needs the ID of the dataset, not its name. A dataset that the search doesn't have yet
gets the page **Dataset not found**, usually until the next day.

## The size of your site

The copy waits ten seconds between requests, as for depositar. Check that your site allows this rate.

The catalog takes at most 10,000 datasets after filtering. To count them, open this address with
your own address at the beginning and look at `count`:

```text
https://ckan.example.org/data/api/3/action/package_search?rows=0
```

If it is more, choose a part of the site, such as one organization. This is the same address for the
filter `organization:parks`. Write the filter into `filter` when its `count` fits:

```text
https://ckan.example.org/data/api/3/action/package_search?rows=0&fq=organization:parks
```

The hourly check reads the names of all public datasets of the site, also with a filter, and at most
100,000. `install` tries this before the first copy, and warns if it doesn't work or if there are
more. Then a dataset that is no longer public stays in the search until the night.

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

Count the values of `type` as well. Every value that is a dataset for you, such as `info`, belongs
into `types`, because the copy skips all others:

```sh
jq -r '.result.results[].type' datasets.json | sort | uniq -c
```

Only these ten names work in `fields`. A new search condition needs code. Leave out `fields`
to read the same names directly from the dataset. For a value in `extras`, give its path.

| Our field | What it holds |
| --- | --- |
| `title`, `notes` | The title and the description. CKAN itself has both. |
| `keywords` | Words for the subject. The search also reads the `tags` of CKAN itself, so a site that has only tags needs no setting. |
| `remarks` | More text about the dataset |
| `language` | The languages of the data, for the condition **Language**. The page knows the names of codes such as `zho` and `eng`, and shows other values as they are. If each file has its own language, the path is `resources.language`. |
| `data_type` | The kind of data, for the condition **Data type** |
| `start_time`, `end_time` | The first and the last day that the data is about, not the day of the upload |
| `created_time` | The day on which somebody made the data. No search uses it yet. |
| `spatial` | The area, as GeoJSON. Many CKAN sites have it in `extras`, so their path is `extras.spatial`. |

If your site has such a value under another name, write it into `fields`. For example, this
site has its descriptions and its areas in `extras`, and a list `themes` directly in the
dataset:

```yaml
fields:
  title: [title_translated.en, title]
  notes: extras.abstract
  spatial: extras.spatial
  keywords: themes
```

Here the search takes the English title if there is one. For a dataset with only a Chinese
title, it takes the original `title`. Both the first copy and the nightly refresh try the paths
in order and take the first value. Each path has one to five names separated by dots, so a name with
a space or a dot in it can't be used. A misspelled name counts as a field without a value. Compare
the paths with the names that you have just counted. In `extras`, don't use a field that is itself
called `key`, `value`, `id` or `state`. CKAN has a part with this name in every entry, so the path
would take all of them.

Without such a line, the search still works, but knows less. Without `start_time` and `end_time`, it
takes the years from the title, such as 1980–2017, and the result says so. Such a year can also be
the year of publication. Without `language`, it guesses Chinese or English from the text, so it takes
some Japanese titles for Chinese. A person has to check that the meaning fits.
Three rules apply to a named field, even if the site uses the same name:

- For keywords, languages and data types, a list can also come as JSON text, such as
  `["水", "water"]`. Other text counts as one entry. Blank text and empty lists have no value.
  For `language`, this holds without a line in `fields`, too.
- A date is a year, a month or a day: `2021`, `2021-05` or `2021-05-12`. A time after the day is left
  out. The search can't read other forms, such as `12/05/2021`.
- The year 1 means that there is no date.

After the copy, `install` says how many datasets have a description, and a value in each named field.
If datasets had a value before and have none now, it warns, counts them and names one of them. If more
than half of the datasets have lost their title, it stops. To keep the original values, put the
site's own field at the end of the list.

A record that the catalog can't read is skipped, for example because it is larger than 1 MiB, or has
more than 128 tags or 256 files. The [report of the
download](../reference/catalog.md#build-one-yourself) counts such records and says why. If there are
more than 5 and more than 2 % of all records, the download stops, because the table probably misses
a field. A record that isn't public always stops it. CKAN doesn't show such records to anonymous
readers, so something is wrong at the source.

### Give the keys to another command

Commands such as [`stage-catalog`](../reference/catalog.md#build-one-yourself) read the same
keys as JSON from the variable `DEPOSITAR_SITE`. After any change of the keys, give
`stage-catalog` a new, empty folder. It refuses the old one, because the records in it were read
with the old keys.

```sh
export DEPOSITAR_SITE='{"address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"}, "filter": "organization:parks",
  "types": ["info"], "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}}'
```

## Known limits

- The site recognizes place names only for Taiwan.
- Until the page has loaded completely, **Help** may mention the AI summary and the catalog file on a
  site that doesn't have them.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same, also in the file at
  `/catalog.sqlite.gz`. If none of its paths has a value, the field is empty.
