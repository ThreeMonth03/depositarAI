# Use another CKAN site

This page is for you if your site should search your own CKAN catalog. Write its address and the
names of its fields into the part `site` of your [settings](install.md#write-the-settings). What the
page itself shows, such as its title, has [a part of its own](#the-title-the-logo-and-the-examples).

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

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Use `https` with a host name and an optional path. Install accepts capital letters in the host and a final slash |
| `name` | The name of the catalog on the Chinese and the English page, for example in **Explore Open Data**. Texts for the models use the English one. If your catalog has only one name, write it twice |
| `country` | The English name of the country that your datasets are about, up to 60 characters. The language models read it, and get no examples from Taiwan. For Taiwan, write `Taiwan` or leave it out |
| `timezone` | A name that `timedatectl list-timezones` prints. Words such as "last year" follow the clock of the visitor. If a browser doesn't name its time zone, they follow this one. Leave it out for `Asia/Taipei` |
| `filter` | One field and one value, as in `organization:parks`. Use lowercase letters and underscores in the field. The value can also use capitals, digits and hyphens. Leave it out to take everything. A larger site [needs a filter](#the-size-of-your-site) |
| `types` | Other values of the site's `type` field that count as a dataset, besides `dataset` itself. Leave it out for none |
| `fields` | Our field, and the path to the site's field with the same meaning, or a list of such paths. A path can go through objects, lists and `extras` |

If a key is wrong, `install` stops and says what it should be. To correct one of
the names, the country or the time zone, [run `install`
again](install.md#start-the-installation). After a change to `address`, `filter`,
`types` or `fields`, [make the catalog
anew](update-the-site.md#make-the-catalog-anew). The refresh starts at night in Taiwan, so [choose
another time](nightly-refresh.md#choose-when-it-starts) if your visitors live elsewhere.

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
| `page.source_code` | The address of your source code, if you [changed the code](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#data-source-and-licence). The link "Source code" on each page leads there. If your visitors can't reach GitHub, give the address of a copy that they can reach. | The version of our code that you run |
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

The catalog takes at most 10,000 datasets. The page that you save in the next section says after
`count` how many your site has. If it has more, choose a part, such as one organization, write it
into `filter`, and add it to the address of the page, for example `&fq=organization:parks`. Then
`count` is the number of this part, not of the whole site.

The hourly check reads the names of all public datasets of the site, also with a filter, and at most
100,000. `install` tries this before the first copy, and warns if it doesn't work or if there are
more. Then a dataset that is no longer public stays in the search until a nightly refresh ends with
`refreshed`, or until you [take it out](withdraw-a-dataset.md).

## The fields of your site

Before you install, one command shows what the search would take from your site. First open this
address in a browser, with your own address at the beginning. If you use a `filter`, add it at the
end after `&fq=`, for example `&fq=organization:parks`. The command reads all datasets of the saved
page and doesn't apply the filter itself. The page has 300 datasets of all ages, because CKAN sorts
them by their random IDs. Save it as `datasets.json` in your home folder on the machine of the site:

```text
https://ckan.example.org/data/api/3/action/package_search?rows=300&sort=id+asc
```

You can [try the command](../try-it.md#try-the-tools-without-a-website) on an invented site first.
For your own site, the settings need only `address` and `name`. The command sends and stores nothing:

```sh
cd ~/depositarAI
python3 scripts/depositarai.py try-fields ~/my-site/site.yaml ~/datasets.json
```

For a page of 100 invented datasets, it says this, among other things:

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

So this site needs one more type and three paths in the part `site` of its settings:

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

With these lines, the same command takes all 100 datasets and says:

```text
  title         70 from title_translated.en, 30 from title
  notes         100 from extras.abstract
  start_time    55 from extras.valid_from. 5 others can't be read.
```

The five are dates such as `1/1/2010`. Go on until the copy would no longer stop, and the list at
the end names no field that you need. It shows the 60 most common fields, and counts the others. A
`0` is right if your site has no such field. Only you can see whether the meaning fits:

| Our field | What it holds |
| --- | --- |
| `title`, `notes` | The title and the description. CKAN itself has both. |
| `keywords` | Words for the subject. The search also reads the `tags` of CKAN itself, so a site that has only tags needs no setting. |
| `remarks` | More text about the dataset |
| `language` | The languages of the data, for the condition **Language**. The page knows the names of codes such as `zho` and `eng`, and shows other values as they are, but no links or HTML. If each file has its own language, the path is `resources.language`. Without a value, the search guesses Chinese or English from the text, and takes some Japanese titles for Chinese. |
| `data_type` | The kind of data, for the condition **Data type** |
| `start_time`, `end_time` | The first and the last day that the data is about, not the day of the upload. Without them, the search takes the years from the title, such as 1980–2017, and the result says so. |
| `created_time` | The day on which somebody made the data. No search uses it yet. |
| `spatial` | The area, as GeoJSON. Many CKAN sites have it in `extras`, so their path is `extras.spatial`. |

- No line means the field of the same name. A list of paths means the first one that has a value.
- A path has up to five names with dots between them. A name with a space or a dot can't be used,
  so the command doesn't show it.
- Keywords, languages and data types are lists. A list as JSON text, such as `["水", "water"]`, or a
  single text needs a line in `fields`, even with the same name. Only `language` doesn't. Other text
  counts as one entry: `eng, chi` is a single language, which the filter for `eng` doesn't find.
- A date is a year, a month or a day: `2021`, `2021-05` or `2021-05-12`. In a named field, a time
  after the day is left out, and the year 1 means that there is no date. If one date of a period
  can't be read, or the period ends before it starts, the search uses neither of its dates.

After the copy, `install` counts the values again, now for all datasets. It warns about dates in
these fields that the search can't read. It also warns if a path takes away values that were there
before, and stops if more than half of the datasets have lost their title. So put the site's own
field at the end of the list, such as `title` above.

The copy leaves out a dataset that the catalog can't read, for example with more than 1 MiB, 128
tags or 256 files. The [report of the download](../reference/catalog.md#build-one-yourself) counts
them and says why. If they are more than 5 and more than 2 % of all, the copy stops. It also stops
at any dataset that isn't public, because CKAN doesn't show one to anonymous readers.

### Give the keys to another command

Commands such as [`stage-catalog`](../reference/catalog.md#build-one-yourself) read the same
keys as JSON from the variable `DEPOSITAR_SITE`. After a change to `address`,
`filter`, `types` or `fields`, give `stage-catalog` a new, empty folder. After a
change of another key, you can reuse the folder.

```sh
export DEPOSITAR_SITE='{"address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"}, "country": "Canada",
  "timezone": "America/Toronto", "filter": "organization:parks", "types": ["info"],
  "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}}'
```

## Known limits

- **Places.** The site knows only the towns and regions of Taiwan, whatever `country` says. For "water
  quality in Toronto", it searches for the word Toronto. It doesn't filter by the place or show it on
  the map. If your datasets have an [area](#the-fields-of-your-site), visitors can draw a box on the
  map instead.
- **Languages.** The site reads questions in Chinese and English. In "last year, no PDF", it finds a
  period and a format. In another language, it recognizes only years such as 2020 and the names of
  formats, and searches for the other words. The page and the AI summary are in Chinese and English,
  too.
- Until the page has loaded completely, **Help** may mention the AI summary and the catalog file on a
  site that doesn't have them.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same, also in the file at
  `/catalog.sqlite.gz`. If none of its paths has a value, the field is empty.
