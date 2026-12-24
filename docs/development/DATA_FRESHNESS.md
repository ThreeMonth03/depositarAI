# How fresh the results are

The site searches a copy of the metadata, not the source itself. This page says how old the copy can be,
and how a dataset disappears that is no longer public.

| What changes at the source | When the search shows it |
| --- | --- |
| A new dataset, or another title, description or file | After the next [nightly refresh](../guide/operations/nightly-refresh.md) |
| A dataset is deleted or made private | After the next [hourly check](#the-hourly-check) |
| The columns of a CSV file, or the text of a PDF file | Not by itself. See [Summaries of CSV and PDF files](RESOURCE_PROFILES.md). |

If you can't wait for the check, [withdraw the dataset by hand](../guide/operations/nightly-refresh.md#withdraw-a-dataset).
It is gone about a minute later, when the changed list has reached the search API.

Datasets are told apart by their ID. A new name or address is only a change of the same dataset.

## The hourly check

1. It asks the source for the names of all public datasets.
2. If a dataset of the catalog is missing there, it asks for this one by its ID, because it may only have
   a new name.
3. If the answer is clear, it changes the [list of withdrawn datasets](#the-list-of-withdrawn-datasets):

| Answer | What happens |
| --- | --- |
| Not found, deleted, or private | The dataset goes on the list. |
| Public | It comes off the list, if the check has put it there. What a person has withdrawn stays. |
| Anything else, such as an error or a timeout | The check stops and changes nothing. |

It takes at most 20 minutes and asks for at most 100 datasets, with ten seconds before each,
because the `robots.txt` of the source asks for that.

A dataset can only come off the list while it is in the catalog. If it became public again, the next
nightly refresh brings it back first, and the check after that takes it off.

### If the check fails

Look at the [log](../guide/operations/alarms.md#dataset-visibility-check-stale). The check prints one line:

| `status` | Exit code | Meaning |
| --- | ---: | --- |
| `checked` | 0 | All was checked. Only this counts for the alarm, which comes after three hours without it. |
| `incomplete` | 1 | There were too many to ask, or the time was over. The clear answers count, and the next check goes on. |
| `anomaly` | 1 | More datasets are missing than 20 or 2% of the catalog, whichever is more. This looks like a fault at the source, so nothing was changed. |
| `failed` | 1 | `withdrawal_source_unavailable`: the source didn't answer properly. `k3s_visibility_blocked`: the cluster or the settings aren't as expected. |
| `skipped` | 0 | The nightly refresh or another check is running. A withdrawal by hand gets the exit code 1 here. Try it again later. |

After `anomaly`, look at the source. If the datasets are really gone, the
[nightly refresh pauses](../guide/operations/nightly-refresh.md#see-whether-it-worked) too, and needs
a decision. It has a limit of its own: more than 20 missing datasets, however big the catalog is.
The check works again once a new catalog is without them.

## The list of withdrawn datasets

`withdrawn.json` is in the ConfigMap that `inputs.eligibility` names. All versions of the search API read
the same one, so a release or a way back doesn't change it. The API reads it at each request. After a
change, it takes about a minute until Kubernetes shows the new file to the API.

A dataset on the list

- isn't found, by words or by meaning, and takes no place away from others,
- isn't on a card, in an excerpt or in an AI overview. If an overview is asked for a search that had
  shown it, the answer is `unavailable`,
- stays in the index and in the copy as long as the source shows it, but nobody can see it there.
  If the source no longer has it, the next nightly refresh leaves it out. A dataset that you withdraw
  by hand is often still public there. Then only the list hides it.

**Without a readable list, there are no results.** The search then answers `unavailable`, and
`/v1/version` answers 503. This is on purpose: it is better to find nothing than to show what was
withdrawn. So a new site starts with an
[empty list](../guide/operations/nightly-refresh.md#prepare-the-list), and not without one.

`/v1/version` shows the version of the list, its digest and the number of datasets. The list holds up to
10,000.

## Limits

- What a visitor has open, copied or downloaded stays with the visitor.
- [Shared searches](SEARCH_TRACES.md) keep the IDs of the datasets that they had shown, until they are
  deleted.
- Between two checks, the search can show a dataset that is no longer public.
