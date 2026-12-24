# Run the site

These pages are for the person who looks after a site. For the daily work, there is a
short page in Chinese: [每天會用到的維運步驟](operations/daily.zh-TW.md).

| What you want to do | Page |
| --- | --- |
| See whether the site is well, or react to a message | [Alarms](operations/alarms.md) |
| Release a new version, or go back | [Release](operations/release.md) |
| See what happens at night, or withdraw a dataset | [Nightly refresh](operations/nightly-refresh.md) |
| Repair the site, or build it again | [Recovery](operations/recovery.md) |
| Renew a certificate | [Certificates](operations/certificates.md) |
| Announce planned work, or change the entry for visitors | [The office entry](operations/office-entry.md) |
| Know what is kept about visitors, and delete it | [Visitor data](operations/visitor-data.md) |
| Try the site on one machine with one graphics card | [Try the site](operations/trial.md) |
| Set up a new site | [Install the site](operations/install.md) |
| Use the product with another CKAN site than depositar | [Another CKAN site](operations/another-ckan-site.md) |
| Work on the machine of our own test site | [Only on our own machine](operations/depositar-site.md) |

## How the site is built

```text
visitor → office VM → host with k3s: entry → website server → search API → index and models
```

- The **office VM** is the only address that visitors open. It passes requests on to the
  host, and shows the maintenance page.
- The **host** runs everything else in k3s, a small Kubernetes. Each part is a Pod.
- **Helm** installs the parts and keeps the last ten versions of the installation, which
  it calls revisions.
- A **slot** is one copy of the catalog with its own index and its own search API. The
  nightly refresh builds a new one and then moves the searches to it. The first slot is
  called `seed`.
- **Healthchecks** writes to you when something is wrong. It hears from the office VM, from
  the host, and from **Grafana**, which watches the site from inside.

[System architecture](architecture.md)
explains the parts.

## Three rules

1. **One person at a time.** Take the site lease before you change anything. It is a lock
   file on the host, and your private notes say where it is.
2. **Not during the refresh.** It works from 19:25 to 20:48 UTC, which is 3:25 to 4:48 in
   the morning in Taiwan.
3. **The page first.** Show the maintenance page before a change, and take it off only
   after a search has shown results.

## Names in the commands

Many commands use the same names. Set them once in your shell:

| Name | What it is |
| --- | --- |
| `SITE_NAMESPACE` | The namespace of the site in k3s, `depositarai-shadow` |
| `HELM_RELEASE` | The name of the Helm release. `helm list --namespace "$SITE_NAMESPACE"` shows it. |
| `REFRESH_ROOT` | The folder with the record of the nightly refresh |
| `EDGE_TLS_VM_DIR` | On the office VM, the folder of the running proxy |

Run them on the host in a checkout of the running commit, if a page doesn't say otherwise.
`as_refresh` runs a command as the refresh account. [Release](operations/release.md#prepare)
defines it.
