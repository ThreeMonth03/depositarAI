# Install the site

This page takes you from an empty machine to the first search in your own CKAN catalog. You
need no experience with Kubernetes. Afterwards, only this machine can open the site.

Some things don't work yet, so this site is for trying and not for visitors:

- **No visitors.** [Open the site to visitors](open-to-visitors.md) says what is missing for that.
  For example, visitors have to come through a second machine.
- **Only some contents of files.** On the first day, the search knows the titles and descriptions.
  Every night adds [the texts of some CSV and PDF files](nightly-refresh.md#files-of-new-datasets),
  but only of files that are on the CKAN site itself.
- **No AI summary without a graphics card.** The reranker chooses the datasets for it, and needs a
  card from NVIDIA.
- **Places only in Taiwan.** The search doesn't know the towns and regions of other countries, so it
  looks for their names only as text.
- **Unknown quality.** We have measured the search only with our own models and with depositar. We
  don't know how well it works with other models or without the reranker. Nobody has measured how
  well one model alone recognizes messages that don't ask for data.
  [The test of the models](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#test-the-models)
  gives a first impression.

## What you need

| Part | Amount |
| --- | --- |
| Machine | Linux on x86-64, with 4 cores and 16 GB of memory. We test the steps on Ubuntu 24.04. Nothing else should run on it. |
| Disk | 60 GB free. The programs take about 15 GB of it. |
| Rights | An ordinary account that may use `sudo` |
| Language models | The address, the model name and the key of a service in the format of the OpenAI API. The search sends every question there. You can also run [models of your own](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#use-a-model-on-your-own-ollama). |
| Catalog | A CKAN site with at most 10,000 public datasets, which this machine can reach over `https` |

You don't need a graphics card. With one from NVIDIA, you can
[run some models on this machine](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#choose-the-card-or-the-cpu).

Your own work takes about an hour. Then one command does the rest. For about 100 datasets, it took 4
to 10 minutes. Most of the time for a larger catalog goes into the vectors that find descriptions
with the same meaning. Most datasets need one to three. Machines with four cores computed between 0.8
and 2 vectors in a second. For 5,000 datasets with two vectors each, that would be one and a half to
three and a half hours. Later, the site needs you twice a year, when you [renew the
certificates](#renew-the-certificates).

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

A real refresh also waits, so that the searches move to the new catalog at 20:40 UTC.

We haven't tested smaller machines, or other graphics cards than [our
own](../is-it-for-you.md#what-it-needs).

### What you should keep somewhere else

The site makes no backup. Almost everything can be made again, but not this. Keep a copy on
another machine:

- `~/my-site.yaml`, with your settings
- the key of the model service, or where you get a new one
- a list of the datasets that you [took out by hand](nightly-refresh.md#withdraw-a-dataset).
  Without it, they come back into the search.
- your own agents and models, if you have any

[What can't come back](recovery.md#what-cant-come-back) has the whole list.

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

### Install the programs

```sh
sudo apt-get update
sudo apt-get install --yes apache2-utils curl git jq openssl tmux
```

### Get the code and the tools

The last command downloads the versions of Python, Helm and the GitHub program that the
installation uses:

```sh
git clone https://github.com/ThreeMonth03/depositarAI.git ~/depositarAI
cd ~/depositarAI
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
```

### Install Kubernetes

k3s is a small Kubernetes for one machine. The first command downloads it and compares it with
the checksum in this repository. The last five give your account the access to it, a folder
for all data of the site and one for the result of each night, and let its timers run while you
aren't logged in:

```sh
bash scripts/ci/install/install-tool.sh k3s ~/depositarai-tools/k3s
sudo install ~/depositarai-tools/k3s/k3s /usr/local/bin/
sudo INSTALL_K3S_SKIP_DOWNLOAD=true ~/depositarai-tools/k3s/install-k3s.sh \
  --disable servicelb,local-storage,traefik
mkdir -p ~/.kube
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config
sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai
sudo install -d -m 0755 -o "$(id -un)" /var/lib/depositarai-refresh-status
sudo loginctl enable-linger "$(id -un)"
```

After half a minute, see whether Kubernetes works. **It worked if** the `STATUS` is `Ready`. If it is
`NotReady`, wait a little and try again:

```sh
KUBECONFIG=~/.kube/config kubectl get nodes
```

If you have closed the ports, try it now from another computer, with the address of your machine in
place of `my-machine.example`. **It worked if** the answer is `Connection timed out`:

```sh
curl --max-time 5 --output /dev/null https://my-machine.example:6443
```

### Set the names

Do this now, and again in every new shell:

```sh
export PATH=~/depositarai-tools/tools/bin:$PATH
export KUBECONFIG=~/.kube/config
export SITE_NAMESPACE=depositarai HELM_RELEASE=depositarai
site_folder=/srv/depositarai
```

The last two lines name the site in Kubernetes and the folder with all its data. If your site has
another folder or [another namespace](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#the-settings-of-a-new-site),
write it here. The namespace can't change later.

## Write the settings

One file has all settings of your site:

1. Copy the example, and open the copy in an editor. Each part of it says what it is for.

    ```sh
    cp ~/depositarAI/deploy/k3s/my-site.yaml ~/my-site.yaml
    nano ~/my-site.yaml
    ```

2. Under `site`, write the address and the names of your catalog.
   [Use another CKAN site](another-ckan-site.md) explains the keys.
   **[See which fields your site has](another-ckan-site.md#the-fields-of-your-site), too.** If the
   descriptions of your datasets aren't in `notes`, and you don't say where they are, the search
   knows almost only the titles.
3. Under `models`, write the address, the name of the model and who runs the service. [Use a service
   on the internet](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#use-a-service-on-the-internet)
   says which addresses are allowed. You need nothing else from that page now. The model must be able
   to reply in a JSON schema. It does all the work of a language model here, and the comments in the
   file say which other entries there are. The page **Data and privacy** of your site names the
   service and says what it gets.
4. Write the key of the service into a file that only you can read. A line break at the end does no
   harm.

    ```sh
    install -m 0600 /dev/null ~/model-key.txt
    nano ~/model-key.txt
    ```

    Then store it in Kubernetes, because the settings contain no secrets.

### Store the key

For a site that runs already, [replace the key](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#replace-the-key-of-a-model-service).

```sh
kubectl create namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" create secret generic model-key \
  --from-file=key="$HOME/model-key.txt"
```

## Install

The computing of the vectors stops if you close the shell. So start the command in `tmux`, or
stay logged in:

### Start the installation

```sh
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site.yaml
```

First, the command says where the questions of visitors will go, and whether there will be an AI
summary. Then it asks the model one invented question. If the model doesn't reply in a JSON schema,
the command stops before it changes anything. It doesn't ask a model that runs in the cluster.

Then it makes the passwords and certificates, downloads the programs, copies the metadata of your
catalog, computes the vectors and starts the site. If it stops for any reason, start it again: it
goes on where it was. If it was changing a site that ran, it first goes back to the last good state,
and then makes the change anew. The list of images also names parts that your settings turn off. They
don't start.

After the copy, it says how many datasets have a description (`notes`), and a value in each field
that you named under `site`. A `WARNING` means that no dataset has one. Then stop it, correct the
path, and start it again.

**It worked if** these are the last lines:

```text
The site reads its catalog again every day at 19:30 UTC.
The site runs. To open it, keep this running:
  kubectl --namespace depositarai port-forward --address=127.0.0.1 deployment/web-nginx 18083:8080
Then go to http://127.0.0.1:18083 on this machine.
```

## Open the site

### Open a way to the site

Only this machine can reach the site, and only while this command runs:

```sh
kubectl --namespace "$SITE_NAMESPACE" port-forward --address=127.0.0.1 \
  deployment/web-nginx 18083:8080
```

If the machine has no browser, open the same way from your own computer. Write your name for the
machine in place of `my-machine`:

```sh
ssh -N -L 127.0.0.1:18083:127.0.0.1:18083 my-machine
```

### Search

1. Go to `http://127.0.0.1:18083`.
2. Ask in one sentence for something that your catalog has, for example
   `Which datasets are about street lights?`. Use the subject of a dataset that you know, and the
   language of its title.
3. The first answer can take a minute. You see how the site understood the question, and a list of
   datasets below. Yours should be among the first ten. The list always has some that don't fit.
   Without the reranker, nothing marks them.

If the results don't fit the questions, the models may be too weak.
[Test the models](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#test-the-models)
asks them eight invented questions and explains what the answers mean.

## The refresh at night

The catalog changes, and the site follows it. The first `install` starts two timers for that:

- Every day at 19:30 UTC, the [nightly refresh](nightly-refresh.md) copies the metadata again and
  prepares a new catalog. At 20:40, the searches move to it, without a break. The time is the same
  for every site.
- Every hour, a check takes the datasets out of the search that are no longer public.

The next morning, `status` in this file must be `refreshed` or `unchanged`:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
```

[See whether it worked](nightly-refresh.md#see-whether-it-worked) explains the other results. A
night that fails doesn't stop the site. Before you use the commands on that page, set the [names
for the refresh](../operations.md#on-a-site-from-install).

- The refresh runs the code in `~/depositarAI`, and refuses to start if this isn't the version of
  the site. So start `install` on the same day as `git pull`.
- While `install` works, no refresh starts. If it stops after a `git pull`, start it again, or the
  next night has no refresh.
- Nothing deletes the old catalogs in the folder `cache`. For 3,700 datasets, one has about 30 MB.
  [Make room](nightly-refresh.md#make-room-on-the-disk) before the disk is full.
- With `refresh: {enabled: false}` in your settings, `install` turns the timers off.
- The timers have fixed names, so only one site of a machine can have a refresh.

## Change a setting or the version

There is one command for everything. Change `~/my-site.yaml`, and start `install` again. It
changes only what is different and keeps the catalog. The site doesn't answer for a minute.

A new version can read the metadata in another way. The next refresh then makes the new catalog. If
you have more than 200 datasets, [you must agree
first](nightly-refresh.md#after-a-version-that-fills-a-new-field). After a change under `site`,
except of `title`, [make the catalog anew](#make-the-catalog-anew) yourself.

### Keep what runs now

Do this before each new version, so that you can go back:

```sh
git -C ~/depositarAI rev-parse HEAD > ~/my-site-before.txt
cp -p ~/my-site.yaml ~/my-site-before.yaml
```

### Get a new version

If the new version needs another setting, change `~/my-site.yaml` first.

```sh
cd ~/depositarAI
git switch main
git pull --ff-only
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
python3 scripts/depositarai.py install ~/my-site.yaml
```

### Go back to the version before

If the new version doesn't work, install the one that ran before, with its settings:

```sh
cd ~/depositarAI
git switch --detach "$(cat ~/my-site-before.txt)"
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
python3 scripts/depositarai.py install ~/my-site-before.yaml
```

- If a refresh has already made a catalog that the old version can't read, `install` fails, and the
  new version runs on. Then [make the catalog anew](#make-the-catalog-anew) with the old version.
- Don't use `helm rollback`. After a [certificate has ended](#renew-the-certificates), `install`
  removes the programs and starts them anew, and Helm then knows no earlier version.
- If the new version has brought a newer OpenSearch, the old one can't read the files of the index
  any more, and its Pod never gets ready. Then [build the index
  again](recovery.md#the-index-is-gone-or-damaged).

### Renew the certificates

**Do this twice a year.** The certificates of Kubernetes and of the parts of the site are valid for
one year. Without valid ones, the search finds nothing. These commands renew all of them, also if
they have already ended. The site doesn't answer for some minutes.

```sh
sudo systemctl stop k3s
sudo k3s certificate rotate
sudo systemctl start k3s
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site.yaml
```

### Make the catalog anew

You need this after a change under `site`, except of `title`, if the index is damaged, and if [the
refresh asks for it](nightly-refresh.md#when-the-index-must-be-built-again). These commands stop the refresh, remove
the programs and the index, copy the metadata, and compute all vectors again. Nobody can search
until they have ended. [Set the names](#set-the-names) first:

```sh
systemctl --user stop 'depositarai-k3s-*'
helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" delete deployments,pods --all
sudo rm -rf "${site_folder:?}"/{index/*,cache,catalog.json,refresh.json}
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site.yaml
```

A dataset that you have [taken out by hand](nightly-refresh.md#withdraw-a-dataset) stays out.

## If something goes wrong

The command changes nothing before its first checks have passed. Its last lines say why it stopped,
and [Messages and codes](messages.md#the-installation-stops) says what to do about it.

If the site says that it searched with your original words, a model didn't answer. This shows why:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs service/conversation-api --tail=50
```

## Remove the site

This deletes everything for good, also the passwords and the catalog. [Set the
names](#set-the-names) of the site that you want to remove.

### See that the names are right

```sh
kubectl get namespace --selector "depositarai-folder=$(cat "$site_folder/mark")"
```

**Go on only if** it shows the namespace that you have set. Otherwise the folder belongs to
another site.

### Delete everything

If another disk is mounted at the folder `models`, unmount it first, or you lose the models on it.

```sh
systemctl --user stop 'depositarai-k3s-*'
rm -f ~/.config/systemd/user/{,timers.target.wants/}depositarai-k3s-*
systemctl --user daemon-reload
kubectl delete namespace "$SITE_NAMESPACE"
kubectl delete persistentvolume --ignore-not-found \
  "$SITE_NAMESPACE"-{models,catalog,cache,dictionary,index,sessions,quota}
sudo rm -r "$site_folder"
rm -f ~/model-key.txt
```

To remove Kubernetes too, run `k3s-uninstall.sh`.
