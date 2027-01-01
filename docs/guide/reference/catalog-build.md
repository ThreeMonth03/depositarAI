# Change how the catalog is built

This page is for developers. It says what you do after a change of the program that builds [the
catalog](catalog.md), and how you add a field or a filter.

## After every change

Suppose you change how a period is read from a title. The search compares each result
from the index with the rules of its own code, so an index that was built with the old
rule no longer fits. Therefore:

1. Raise `RECIPE_VERSION` in [identity.py], and `NEWEST_RECIPE` in `catalog/policy.py` to the same
   number. An older version then refuses the new catalog.
2. Print the new digest of the sample, look at what has changed in the output, and then
   replace `SAMPLE_SHA256`:

    ```sh
    PYTHONPATH=src python3 -B -m scripts.ci.source.catalog_recipe_output
    ```

3. Say in the pull request what is different for visitors, and that the refresh [waits for
   approval](../operations/nightly-refresh.md#it-has-paused) before it deletes the last slot with
   the old recipe. This also belongs in the notes of the [next
   version](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/MAINTAINING.md#publish-a-version).

The next refresh then builds a new catalog, even if nothing changed at the source. The
same goes for the data files of the build, such as the table of places, and for the
settings of the index. A change that only affects how a question is read needs no new
version. CI compares the sample and fails if you forget it.

## Add a field of your own

Suppose you want to know the scale of a map, and your source has no field for it. Then
add a *step*. This is a small class in [steps.py], which reads a record and fills one
field:

```python
import re  # at the top of the file


class Scale(Step):
    """The scale of a map, such as 1:25000."""

    field = "inferred_scale"
    since = 8  # the new RECIPE_VERSION

    def given(self, catalog):
        return False

    def find(self, record):
        found = re.search(r"1:(\d+)", record.catalog["title"])
        return found and found[0]
```

- `since` is the `RECIPE_VERSION` after you have raised it. A site that runs already keeps
  its old catalog until the next refresh, and nobody expects the field there.
- `given` says whether the publisher has filled this in. Then the step doesn't run,
  because the publisher knows it better.
- `find` returns the value, or `None` if the text leaves a doubt. All texts that it gets
  are cleaned: without HTML and without control characters. `record.files` has the texts of
  the files.
- If `find` leaves something out, it can call `self.refuse(record, "too_many")`. The
  manifest of the catalog then counts these datasets. List such words in `reasons`.

Put `Scale()` into the list `STEPS` at the end of the file, and raise `RECIPE_VERSION` as
above. The rest works by itself. The build saves the value with the record, the check of a
finished bundle computes it again, and the search finds it in `condition_metadata`.

If the new field fills more than 200 datasets, the refresh stops once and [waits for
you](../operations/nightly-refresh.md#after-a-version-that-fills-a-new-field).

## Let visitors choose by a field

If your CKAN site has the language or the kind of data in a field with another name, you don't need
this. [One line in `fields`](../operations/another-ckan-site.md#the-fields-of-your-site) brings the
values to the filters **Language** and **Data type**.

The conditions of the search are a table in [choices.py]. One entry makes a filter out of a
field, whether it comes from CKAN or from a step:

```python
Choice(
    "map_scale",
    Text("比例尺", "Scale"),
    derived="inferred_scale",
    unknown_if_missing=True,
)
```

Each filter checks the whole dataset, so one file may match the format and another
may provide the download link.

Also add `map_scale` to the two types at the top of the file, run `make format`, which writes the
table for the page, and add it to the lists in `web/tests/condition-row.spec.ts`. The button, the
list with its counts, the search, the notices, the help page and the downloaded list read the table,
so none of them needs a change. The other fields of an entry are optional:

| Field | What it does |
| --- | --- |
| `source` | The field in CKAN. If it is empty, only the step gives a value. |
| `common` | The button is always in the row. All others are behind **More**, until a search uses them. |
| `value_labels` | What people read in place of a value |
| `catalog_labels` | The same, for values that the answer model isn't told if a filter has them |
| `on_card` | What a result says if it has this value, such as "No files provided." |
| `ask_publisher` | For these values, the result also has a link to the page of the publisher. |
| `words` | What people write for a value. The answer model still decides whether a search should include it. |
| `examples` | Some of these words, for the help page |

[File access](results.md#files-that-you-cant-download) uses all of them except `source`. A new
condition changes what the website and the search API send each other, so
[raise the contract](api.md#when-the-format-changes) too.

As long as no dataset in the catalog has a value, the page doesn't show the button. If a
question asks for the condition, a notice says that it wasn't applied. This is so until the
first refresh after a new step, and for good on a CKAN site that never fills the field.

## What a refresh reuses

The refresh copies the vectors of all datasets with the same title and
text, if the embedding model, the template and the settings for the pieces are the same
too. It stops if more than 50 datasets need new vectors and these are more than 5% of the
catalog. After a change of the embedding model or the template, [make the catalog
anew](../operations/update-the-site.md#make-the-catalog-anew).

[identity.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/build/identity.py
[steps.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/steps.py
[choices.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/choices.py
