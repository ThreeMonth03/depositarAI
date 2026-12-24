# Install the site

This page takes you from an empty machine to the first search in your own CKAN catalog. You
need no experience with Kubernetes. Afterwards, only this machine can open the site.

Some things don't work yet, so this site is for trying and not for visitors:

- **No refresh at night.** New datasets of your catalog appear only when you
  [copy the metadata again](#copy-the-metadata-again).
- **No visitors.** [Open the site to visitors](open-to-visitors.md) says what is missing for that.
  For example, visitors have to come through a second machine.
- **No contents of files.** The search knows the titles and descriptions, but not what stands in
  the CSV and PDF files.
- **No AI summary without a graphics card.** The reranker chooses the datasets for it, and needs a
  card from NVIDIA.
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

Your own work takes about an hour. After that, the machine computes the vectors that find
descriptions with the same meaning. In our test with four cores, it computed one in a second. Most
datasets need one to three, so 5,000 datasets take about three hours.

## Prepare the machine

Kubernetes opens the ports 6443 and 10250 (TCP) and 8472 (UDP) of the machine to the network.
Close them in the firewall if other people can reach this machine.

### Install the programs

```sh
sudo apt-get update
sudo apt-get install --yes apache2-utils curl git jq openssl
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
the checksum in this repository. The last three give your account the access to it, and a
folder for all data of the site:

```sh
bash scripts/ci/install/install-tool.sh k3s ~/depositarai-tools/k3s
sudo install ~/depositarai-tools/k3s/k3s /usr/local/bin/
sudo INSTALL_K3S_SKIP_DOWNLOAD=true ~/depositarai-tools/k3s/install-k3s.sh \
  --disable servicelb,local-storage,traefik
mkdir -p ~/.kube
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config
sudo install -d -m 0700 -o "$(id -un)" -g "$(id -gn)" /srv/depositarai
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
write it here.

## Write the settings

One file has all settings of your site:

1. Copy the example, and open the copy in an editor. Each part of it says what it is for.

    ```sh
    cp ~/depositarAI/deploy/k3s/my-site.yaml ~/my-site.yaml
    nano ~/my-site.yaml
    ```

2. Under `site`, write the address and the names of your catalog.
   [Use another CKAN site](another-ckan-site.md) explains the five keys. If your site uses other
   field names than CKAN itself, the page also shows how to name them.
3. Under `models`, write the address, the name of the model and who runs the service. The model
   must be able to reply in a JSON schema. It does all the work of a language model here, and the
   comments in the file say which other entries there are. The page **Data and privacy** of your
   site names the service and says what it gets.
4. Write the key of the service into a file that only you can read:

    ```sh
    (umask 077 && nano ~/model-key.txt)
    ```

    Then store it in Kubernetes, because the settings contain no secrets.

### Store the key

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

The command makes the passwords and certificates, downloads the programs, copies the metadata of
your catalog and computes the vectors. Then it starts the site. If it stops for any reason, start
it again: it goes on where it was.

**It worked if** the last lines are `The site runs` and the command for the next step.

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
   `Which datasets are about street lights?`. Use the subject of a dataset that you know.
3. The first answer can take a minute. You see how the site understood the question, and a list of
   datasets below. Yours should be among the first ten.

If the results don't fit the questions, the models may be too weak.
[Test the models](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#test-the-models)
asks them eight invented questions and explains what the answers mean.

## Change a setting or the version

There is one command for everything. Change `~/my-site.yaml`, and start `install` again. It
changes only what is different and keeps the catalog. The site doesn't answer for a minute.

For a new version of the code, get it first:

```sh
cd ~/depositarAI
git pull --ff-only
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
python3 scripts/depositarai.py install ~/my-site.yaml
```

A change under `site` copies the metadata again. So does a new version that reads the metadata in
another way. The vectors are then computed again, and the site keeps the old catalog until they
are ready.

Start the command at least every ten months, because the certificates inside the site are valid
for one year. It replaces them in the last 60 days.

### Copy the metadata again

Delete the note about the last copy, and start `install`:

```sh
rm "$site_folder/catalog.json"
python3 scripts/depositarai.py install ~/my-site.yaml
```

This computes all vectors again.

## If something goes wrong

The command changes nothing before its first checks have passed. Its last line says why it
stopped.

| Message | What to do |
| --- | --- |
| `values don't meet the specifications of the schema` | The lines after it name the setting that is wrong. |
| `the Secret model-key has no key` | [Store the key](#store-the-key) again, with the name that stands in the settings. |
| `the namespace … has things of others` | This folder didn't make what is in the namespace, so the command doesn't touch it. Use the folder of that site, or another machine. |
| `… must be empty, or made for this namespace and cluster` | The folder has other files, or belongs to another site. Only the folder `models` may be there before. If it is the folder of this site, and only Kubernetes is new, run `printf new > "$site_folder/mark"`. |
| `Another install works in this folder` | The command runs in another shell, or the release of a run that was killed hasn't ended. Wait a few minutes, and start it again. |
| `… is a link` | The command writes only into real folders. Move the files to the place of the link. If your models are on another disk, mount it at the folder `models` instead. Links deeper in `models` stay as they are, but the site can follow them only inside this folder. |
| `the nightly refresh is on` | Write the [folder of the refresh](nightly-refresh.md#turn-it-on-for-the-first-time) into `refresh.root` of your settings. Without it, a release would show your visitors an old catalog. If the release stops afterwards, [How it ended](release.md#how-it-ended) says how to go on. |
| `invalid secret` | Somebody changed this password, or others can read the file. Put the old file back, with the mode 0600. |
| `the cluster must be this one machine` | Start the command on the machine that runs Kubernetes. The site needs a cluster with one machine. |
| `CKAN certificate verification failed` | This machine doesn't trust the certificate of your catalog. |
| `This checkout has local changes` | The site runs only published code. `git status` shows what is different. |
| `The index … is there, but … doesn't have all files about it` | Somebody deleted a part of the folder `build`. [Build the index again](recovery.md#the-index-is-gone-or-damaged). |
| Another message of the release | [Messages and codes](messages.md#a-release-refuses-to-start) explains it. |

If the site says that it searched with your original words, a model didn't answer. This shows why:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs deployment/conversation-api --tail=50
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
kubectl delete namespace "$SITE_NAMESPACE"
kubectl delete persistentvolume --ignore-not-found \
  "$SITE_NAMESPACE"-{models,catalog,dictionary,index,sessions,quota}
sudo rm -r "$site_folder"
rm -f ~/model-key.txt
```

To remove Kubernetes too, run `k3s-uninstall.sh`.
