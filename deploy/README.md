# Files for running a site

[Install the site](../docs/guide/operations/install.md) has the steps. This page says what is
where.

| Folder | What is in it |
| --- | --- |
| [k3s/](k3s/) | The Helm chart of the site, the settings of the machine and its GPUs, and example values |
| [charts/observability/](charts/observability/README.md) | The Helm chart of the monitoring |
| [docker/](docker/) | One folder for each image that we build. [How to change one](../docs/development/BUILD.md#images) |
| [config/](config/) | Settings of Nginx, OpenSearch, Redis and the public entry |
| [edge-tls/](edge-tls/) | The proxy on the office VM in front of [our own site](../docs/development/OUR_SITE.md), and its counterpart on the machine of the site |
| [models/](models/README.md) | Source, licence and digests of the models, and how to get their files |
| [systemd/](systemd/) | The timers of the machine |

`k3s/my-site.yaml` has the settings that a new site needs. Copy it, and give the copy to the command
[`install`](../docs/guide/operations/install.md#install).

**Addresses in the pages.** `web/index.html` and `security.txt` contain an example address. Nginx
replaces it with the address of the site. It also writes `operator.email` of the settings into
`security.txt`, as the first contact. The second one is the form of this project. When you change it,
also look at the date `Expires`.

Values, passwords, models and the search index of your site don't belong in this repository.
