# Files for running a site

[Install the site](../docs/guide/operations/install.md) has the steps. This page says what is
where.

| Folder | What is in it |
| --- | --- |
| [k3s/](k3s/) | The Helm chart of the site, the settings of the machine and its GPUs, and example values |
| [charts/observability/](charts/observability/README.md) | The Helm chart of the monitoring |
| [docker/](docker/) | One folder for each image that we build. [How to change one](../docs/development/BUILD.md#images) |
| [config/](config/) | Settings of Nginx, OpenSearch, Redis and the public entry |
| [edge-tls/](edge-tls/) | The proxy on [the machine in front of the site](../docs/guide/operations/machine-in-front.md), and its counterpart on the machine of the site |
| [models/](models/README.md) | Source, licence and digests of the models, and how to get their files |
| [systemd/](systemd/) | The timers of the machine |

`k3s/my-site/site.yaml` has the settings that a new site needs. Copy the folder, change the file in
your copy, and give it to the command [`install`](../docs/guide/operations/install.md#install).

**Addresses in the pages.** `web/index.html` and `web/public/.well-known/security.txt` contain an example address. Nginx
replaces it with the address of the site. When you change the contact in `security.txt`, also look
at its date `Expires`.

Values, passwords, models and the search index of your site don't belong in this repository.
