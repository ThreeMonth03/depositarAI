# Install the site

This page is for you if you want to try the search with your own CKAN catalog. It leads from an
empty machine to the first search. You need no experience with Kubernetes. Afterwards, only this
machine can open the site.

The code is [free software](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#data-source-and-licence).
If you change it, your visitors must be able to get your source code. The setting
[`page.source_code`](another-ckan-site.md) tells them where it is.

Some things don't work yet, so this site is for trying and not for visitors:

- **No visitors.** [Open the site to visitors](open-to-visitors.md) says what is missing for that.
  For example, visitors have to come through a second machine.
- **Only some contents of files.** On the first day, the search knows the titles and descriptions.
  Every night adds [the texts of some CSV and PDF files](nightly-refresh.md#files-of-new-datasets),
  but only of files that are on the CKAN site itself.
- **Only a slow AI summary without a graphics card.** The reranker chooses the datasets for it. You
  can [run it on the CPU](models.md#the-reranker-on-the-cpu), but 20 datasets took it half a minute.
- **Places only in Taiwan.** The search doesn't know the towns and regions of other countries, so it
  looks for their names only as text.
- **Quality that we know only in part.** Most of [our numbers](../is-it-for-you.md#how-good-the-results-are)
  are from our own site, with our own models and the datasets of depositar. There are also small
  trials with four other catalogs, of 300 datasets each, and
  [30 questions to the models of two services](models.md#how-good-the-models-of-two-services-were).
  They say little about your catalog, and nothing about a search without the reranker. Nobody has
  measured how well one model alone recognizes messages that don't ask for data. [The test of the
  models](models.md#test-the-models) gives a first impression.

## What you need

| Part | Amount |
| --- | --- |
| Machine | Linux on x86-64, with 4 cores and 16 GB of memory. This is enough if the language models run elsewhere or you leave them out. We test the steps on Ubuntu 24.04. Nothing else should run on it. |
| Kubernetes | None yet. The steps install k3s with Kubernetes 1.36. The site doesn't work in a cluster of several machines or with another version. |
| Disk | 60 GB free for the folder of the site at the first `install`, which refuses less. The images of the programs take 12 GB on the disk of k3s, which must stay less than 80% full with them. If this is the same disk, they are part of the 60 GB. |
| Rights | An ordinary account that may use `sudo` |
| Language models | The address, the model name and the key of a service in the format of the OpenAI API. The search sends the full text of every question there, without masking anything. You can also run [models of your own](models.md), or [do without a language model](models.md#search-without-a-language-model). |
| Catalog | A CKAN site with at most 10,000 public datasets after filtering, reachable over `https`. [One command](another-ckan-site.md#the-fields-of-your-site) shows before you install what the search would take from a sample of it. |

For [two cards](models.md#use-two-cards-in-one-machine), 4 cores and 16 GB of memory are too few,
because the site alone reserves 3.45 cores and 15,232 MiB. We guess that 8 cores and 32 GB are enough,
but nobody has tried it. Leave 74 GB free on the disk after you get the reranker. With
[one card](models.md#use-your-own-card-for-the-reranker) you can run the reranker and show an
AI summary.

Your own work takes about an hour. Then one command does the rest. For about 100 datasets, it took 4
to 10 minutes. Most of the time for a larger catalog goes into the vectors that find descriptions
with the same meaning. Most datasets need one to three. Machines with four cores computed between
0.8 and 2 vectors in a second. For 5,000 datasets with two vectors each, that would be one and a
half to three and a half hours. Later, look at the [room on the
disk](nightly-refresh.md#make-room-on-the-disk) once a month, and [renew the
certificates](update-the-site.md#renew-the-certificates) twice a year.

### Tested

In December 2026, we installed the site with this page on a machine from GitHub. The datasets were
invented, and a small program played the language models.

| What | Measured |
| --- | --- |
| Machine | 4 cores, 16 GB of memory, no graphics card |
| Datasets | 3,024, with two vectors each |
| Memory | At most 5.7 GB in use, by everything on the machine, during the refresh |
| Disk | 2 GB for Kubernetes and the tools, and 13 GB for the site |
| First `install` | 91 minutes, 85 of them for the vectors |
| `install` again, without a change | 10 seconds |
| One refresh, without its waits | 11 minutes, 5 of them for reading 30 files |

A real refresh also waits for the [scheduled switch](#the-refresh-at-night).

We haven't tested smaller machines, or other graphics cards than [our
own](../is-it-for-you.md#what-it-needs).

### Keep on another machine

The site makes no backup. If its disk fails, you can [make almost everything
again](recovery.md#rebuild-from-empty-storage), but not this:

| What | When to copy it | How |
| --- | --- | --- |
| `~/my-site/` with your settings, logo, [agents and tools](your-own-agents.md), and the commit that the site runs | After the installation, each change of a setting and each new version | [Keep what runs now](update-the-site.md#keep-what-runs-now) puts both into a new folder. |
| The list of withdrawn datasets | After each dataset that you take out or bring back by hand | [Save the list](withdraw-a-dataset.md#save-the-list) writes it into a file. |
| The key of the model service, or where you get a new one | When you get it | Put it into a password manager. |
| Models of your own | When the site begins to use them | Copy their files. |

The first two commands print the path of the copy. Fetch it from the other machine, for example with
`scp -r my-machine:my-site-before.AbCd1234 .`

A site with visitors has [more to keep](recovery.md#what-to-keep-elsewhere).

## Prepare the machine

### Close the ports

Kubernetes opens the ports 6443 and 10250 (TCP) and 8472 (UDP) of the machine to the network. If
others can reach this machine, close them with `ufw`, the firewall of Ubuntu.

**If your SSH server has another port than 22,** first allow that one, for example with `sudo ufw
allow 2222/tcp`. Otherwise the last of these commands locks you out:

```sh
sudo ufw allow OpenSSH
sudo ufw allow from 10.42.0.0/16
sudo ufw allow from 10.43.0.0/16
sudo ufw enable
```

- The first line keeps your own way in open.
- The next two let the parts of the site talk to each other. The documentation of k3s has them for
  [`firewalld`](https://docs.k3s.io/installation/requirements#operating-systems) too.
- The last line closes every other port, also after a restart. If it asks whether to go on, answer
  `y`.

If you want to open the site to visitors later, [list the ports on which programs
listen](open-to-visitors.md#check-the-listening-ports) now and keep the list to compare.

### Install the programs

```sh
sudo apt-get update
sudo apt-get install --yes apache2-utils curl git jq openssl tmux
```

### Get the code and the tools

Choose a version with published, signed images. These commands take the newest release, for
example `v0.1.0`, or `main` before the first release. Before you take `main`, see on GitHub that
[**Container image security**](https://github.com/ThreeMonth03/depositarAI/actions/workflows/container-images.yml?query=branch%3Amain)
is green for its newest commit, because the installation needs the images of exactly this one. The
last command gets Python, Helm and the GitHub program. Use its folder for nothing else, because it
deletes older tools there:

```sh
git clone https://github.com/ThreeMonth03/depositarAI.git ~/depositarAI
cd ~/depositarAI
version=$(git for-each-ref --sort=-version:refname \
  --format='%(refname)' refs/tags |
  sed -nE '/^refs\/tags\/v[0-9]+\.[0-9]+\.[0-9]+$/p' | sed -n '1p')
git switch --detach "${version:-refs/remotes/origin/main}"
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
```

### Install Kubernetes

k3s is a small Kubernetes for one machine. The first command downloads it and compares it with
the checksum in this repository. With `--secrets-encryption`, k3s encrypts the Secrets in its
database. The last five commands give your account the access to Kubernetes, a folder for all data
of the site and one for the result of each night, and let its timers run while you aren't logged in.

**Does k3s already run on this machine?** Then first [encrypt the Secrets of that
cluster](k3s-update.md#encrypt-the-secrets-of-an-existing-cluster).

```sh
bash scripts/ci/install/install-tool.sh k3s ~/depositarai-tools/k3s
sudo install ~/depositarai-tools/k3s/k3s /usr/local/bin/
sudo INSTALL_K3S_SKIP_DOWNLOAD=true ~/depositarai-tools/k3s/install-k3s.sh \
  --disable servicelb,local-storage,traefik --secrets-encryption
mkdir -p ~/.kube
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config
sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai
sudo install -d -m 0755 -o "$(id -un)" /var/lib/depositarai-refresh-status
sudo loginctl enable-linger "$(id -un)"
```

After half a minute, see whether Kubernetes works. The program `kubectl` came with k3s, so it is
there already. **It worked if** the `STATUS` is `Ready`. If it is `NotReady`, wait a little and try
again:

```sh
KUBECONFIG=~/.kube/config kubectl get nodes
```

To see whether k3s encrypts the Secrets, type `sudo "$(command -v k3s)" secrets-encrypt status`. It
must say `Encryption Status: Enabled`.

If you have closed the ports, try it now from another computer, with the address of your machine in
place of `my-machine.example`. **It worked if** the answer is `Connection timed out`:

```sh
curl --max-time 5 --output /dev/null https://my-machine.example:6443
```

### Set the names

Do this now, and again in every new shell. The pages for operators use all of these names:

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH KUBECONFIG=~/.kube/config
export SITE_NAMESPACE=depositarai HELM_RELEASE=depositarai
export REFRESH_ROOT=/srv/depositarai    # the folder of the site, storage.folder in your settings
REFRESH_CONFIG=$REFRESH_ROOT/refresh-settings.json
export SITE_LEASE=/var/lib/depositarai-site.lock    # the lock file of the site lease
[ -e "$SITE_LEASE" ] || sudo install -m 0644 /dev/null "$SITE_LEASE"
as_refresh() { (cd ~/depositarAI && "$@"); }    # runs a command in the folder of the code
OBS_NAMESPACE= OBS_RELEASE=    # empty until you install the monitoring
```

- If your site has another folder or [another
  namespace](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#the-settings-of-a-new-site),
  write it here. The namespace can't change later.
- Only one person at a time may change the site, the one who has the [site
  lease](release.md#show-the-maintenance-page). So everybody must use the same lock file.

## Write the settings

One file has all settings of your site:

1. Copy the example, and open the copy in an editor. Leave the copy outside `~/depositarAI`, because
    `install` refuses a checkout with files of your own. Each part of the example says what it is
    for. It already fits a machine without a graphics card. Edit `site`, `page` and `models.answer`.
    To show a contact, fill in `operator`. For two cards, replace `models` and add two requests in
    step 3.

    ```sh
    cp -a ~/depositarAI/deploy/k3s/my-site ~/my-site
    nano ~/my-site/site.yaml
    ```

    If the file names another file, such as your logo, put that one into `~/my-site` too.

2. Under `site`, write the address and the names of your catalog.
   [Use another CKAN site](another-ckan-site.md) explains the keys, also those of `page`.
   **[See which fields your site has](another-ckan-site.md#the-fields-of-your-site), too.** If the
   descriptions of your datasets aren't in `notes`, and you don't say where they are, the search
   knows almost only the titles.
3. **To do without a language model,** replace the whole `models` section with
   `models: {answer: null}`, and go straight to [Install](#install). You need no service and no key.
   [Search without a language model](models.md#search-without-a-language-model) says what your site
   then can't do.

    **To use a service,** write its address, the name of the model and who runs it under `models`.
    [Use a service on the internet](models.md#use-a-service-on-the-internet) says which addresses are
    allowed. [The table of the services](models.md#what-we-know-about-each-service) has examples, and
    what we know about `effort` and `temperature`. You need nothing else from that page now. The model
    must be able to reply in a JSON schema. It does all the work of a language model here, and the
    comments in the file say which other entries there are. The page **Data and privacy** of your site
    names the service and says what it gets.

    **To run the answer model and reranker here**, follow [Use two cards in one
    machine](models.md#use-two-cards-in-one-machine) and go straight to [Install](#install).

    **If the model runs on [your own Ollama](models.md#use-a-model-on-your-own-ollama),** write
    `answer` as in the example there, without `keySecret`. Then leave out step 4 and [Store the
    key](#store-the-key), and go on with [Install](#install). The command makes the namespace
    itself.

4. Write the key of the service into a file that only you can read. A line break at the end does no
   harm.

    ```sh
    install -m 0600 /dev/null ~/model-key.txt
    nano ~/model-key.txt
    ```

    Then store it in Kubernetes, because the settings contain no secrets.

### Store the key

If your site runs already and has a key, [replace it](models.md#replace-the-key-of-a-model-service).
If it never had one, leave out the first line here, because the namespace exists.

```sh
kubectl create namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" create secret generic model-key \
  --from-file=key="$HOME/model-key.txt"
```

## Install

The computing of the vectors stops when your shell ends. `tmux` keeps a shell running without you:
`tmux new -A -s install` opens one, and later brings you back to it. [Set the names](#set-the-names)
there, and then start the installation.

### Check the settings first

```sh
cd ~/depositarAI
python3 scripts/depositarai.py install --check ~/my-site
```

Give the folder or its `site.yaml`. The command needs Helm on your path, but no cluster, keys or
models, unless you have [chosen r07](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#use-r07-instead).
It checks only the form of a field path. To see where the paths lead, [try them on a page of your
catalog](another-ckan-site.md#the-fields-of-your-site).

The preview shows who can open the site, where questions go, which model runs on which card and when
the catalog changes. It has the title of the page, the name and address of the catalog, the
operator, the limits for visitors, and who runs each model service. It doesn't show the address or
the name of a model, and never a password, key or token. Compare the CPU and memory requests with
your machine. For the disks, it measures the folders that it names, so start it on the machine of
the site. If a line surprises you, change the settings before you install.

If it stops, correct the named settings and try again. [Messages and codes](messages.md)
explains the errors. The installation repeats these checks before it changes the site.

### Start the installation

The command says what it is doing. Two things need you:

- **It stops**, for any reason: start it again. It goes on where it was.
- **It says `WARNING: 0 of 3,024 datasets`** after the line `Copying the metadata of all datasets.`:
  no dataset has a value at this path of `site.yaml`. Look at [some of your
  datasets](another-ckan-site.md#the-fields-of-your-site). If they have no such value, go on. If it is
  somewhere else, stop the command with Ctrl+C, correct the path, and [make the catalog
  anew](update-the-site.md#make-the-catalog-anew). To start `install` again isn't enough here,
  because it keeps the first copy.

```sh
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

After that, `Computing` shows how far the vectors have come. If nothing new appears for some
minutes, the last line says what the command waits for.

The first time, and after you change a service or its key, the command says where the questions of
visitors will go, and asks that service invented questions about rain. It asks from a Pod that it
starts for this and removes again. The Pod has the same network rules as the search, so a service
that passes this test can also be reached by your site. The answer model gets at most seven
questions, which are samples of what a search asks, and each other model [one or
two](models.md#use-a-service-on-the-internet).

If the test fails, a site that already runs keeps its settings. [Messages and
codes](messages.md#the-installation-stops) says what to do. If a language model runs on [your own
card](models.md), `install` asks it one question after each release. If this one fails, the new
version still runs.

Then it makes the passwords and certificates, downloads the models and programs, copies the metadata
of your catalog, computes the vectors and starts the site. If it stopped while it was changing a site
that ran, the next start tests the services again, goes back to the last good state, and then makes
the change anew. The list of images also names parts that your settings turn off. They don't start.

**It worked if** these are the last lines:

```text
The site reads its catalog again every day at 19:30 UTC.
Site: reachable (web and web-nginx ready)
Search: words, meaning
Summary: off (models.reranker.enabled=false)
To open it, keep this running:
  kubectl --namespace depositarai port-forward --address=127.0.0.1 deployment/web-nginx 18083:8080
Then go to http://127.0.0.1:18083 on this machine.
```

With two cards, look for `Search: words, meaning, reranker` and
`Summary: on (models.reranker.enabled=true)` instead. Without a language model, the lines are
`Search: words, meaning (literal search)` and `Summary: off (models.answer: null)`.

To see the status again later, run `python3 scripts/depositarai.py site`. [What works
now](messages.md#what-works-now) explains them.

## Open the site

### Open a way to the site

Only this machine can reach the site, and only while this command runs. Leave its window open:

```sh
kubectl --namespace "$SITE_NAMESPACE" port-forward --address=127.0.0.1 \
  deployment/web-nginx 18083:8080
```

If the machine has no browser, open the same way from your own computer. Write your name for the
machine in place of `my-machine`:

```sh
ssh -N -L 127.0.0.1:18083:127.0.0.1:18083 my-machine
```

This one has to run too. If a command says that the address is already in use, something has port
18083, often the same command in another window. Stop that one, because searches work only at the
address below.

### Search

1. Go to `http://127.0.0.1:18083`.
2. Ask in one sentence for something that your catalog has, for example
   `Which datasets are about street lights?`. Use the subject of a dataset that you know, and the
   language of its title. Without a language model, write only the subject, such as
   `street lights`, and choose a year or a format above the results.
3. The first answer can take a minute. You see how the site understood the question, and a list of
   datasets below. Yours should be among the first ten. The list always has some that don't fit.
   Without the reranker, nothing marks them.

If the results don't fit the questions, the models may be too weak.
[Test the models](models.md#test-the-models)
asks them eight invented questions and explains what the answers mean.

## The refresh at night

The catalog changes, and the site follows it. The first `install` starts three timers:

- Every day at 19:30 UTC (3:30 the next morning in Taiwan), the [nightly
  refresh](nightly-refresh.md) copies the metadata again and prepares a new catalog. If this has
  worked, the searches move to it at 20:40 UTC, without a break. If it is day in your country then,
  [choose another start](nightly-refresh.md#choose-when-it-starts). The other times move with it.
- Every hour, a check takes the datasets out of the search that are no longer public.
- Every day at 20:55 UTC, AI [looks for missing entries of the
  descriptions](nightly-refresh.md#let-ai-look-for-missing-entries). As long as you haven't turned
  this on, the program ends at once.

The next morning, `status` in this file must be `refreshed` or `unchanged`:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
```

[See whether it worked](nightly-refresh.md#see-whether-it-worked) explains the other results. After
a night that failed, the site normally goes on with the old catalog. Before you use the commands on
that page, [set the names](#set-the-names).

- The refresh runs the code in `~/depositarAI`, and refuses to start if this isn't the version of
  the site. So finish an [update](update-the-site.md#get-a-new-version) on the day that you begin it.
- While `install` works, no refresh starts. If it stops during an update, start it again, or the
  next night has no refresh.
- Nothing deletes the old catalogs in the folder `cache`. For 3,700 datasets, one has about 30 MB.
  [Make room](nightly-refresh.md#make-room-on-the-disk) before the disk is full.
- Only one site on a machine can have the refresh, because the timers and the file with the result
  are for the whole machine. `install` refuses a second one.

If you want an alarm when the hourly check or a model stops working, [monitor the
site](monitoring.md).

## If something goes wrong

The command changes nothing before its first checks have passed. Its last lines say why it stopped,
and [Messages and codes](messages.md#the-installation-stops) says what to do about it.

If the site says that it searched for your message as you typed it, or compared only the words you typed, a model didn't answer. This shows why:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs service/conversation-api --tail=50
```

<a id="change-a-setting-or-the-version"></a>
<a id="keep-what-runs-now"></a>
<a id="get-a-new-version"></a>
<a id="go-back-to-the-version-before"></a>
<a id="renew-the-certificates"></a>
<a id="make-the-catalog-anew"></a>
<a id="remove-the-site"></a>
<a id="see-that-the-names-are-right"></a>
<a id="delete-everything"></a>

## Update, change or remove the site

The same command changes a setting and brings a new version. [Update, change or remove the
site](update-the-site.md) says how, and also how you go back to the version before and renew the
certificates twice a year.
