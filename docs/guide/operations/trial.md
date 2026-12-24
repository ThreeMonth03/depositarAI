# Try the site on one machine

One command puts the whole site on one Linux machine and lets it search the CKAN site of
your choice. Only programs on that machine can open it. Use it to see whether the search
fits your data. It isn't made for visitors: see
[what is missing for a public site](#what-is-missing-for-a-public-site).

**The graphics card decides.** You need one NVIDIA card with 24 GB of memory at the very
least, and better 32 GB. The files of the three models that run on it need 20,470 MiB. On the
four cards of our own site, the models needed up to 27,524 MiB together. See what you have:

```sh
nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv
```

**What nobody has tried yet.** We tested every step with stand-ins for the cluster and the
downloads. On a real machine, none of this has been tried:

- whether the three models fit on one card together, and which card is enough
- whether the memory and the processor cores in the table below are enough
- whether all parts start with these settings and answer a search
- how long the downloads and the build take on such a machine

**One file is missing.** We haven't published the model yet that decides what a question is
about. Until then, the command stops before it changes anything, and says so.

If you try it, please tell us how it went in
[#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

## What you need

| What | How much |
| --- | --- |
| Graphics card | NVIDIA, 24 GB at least. Several cards count together. |
| Processor | x86-64 with 4 cores. The site reserves 3. |
| Memory | 16 GiB at least, because the site reserves 14. We guess that 32 are better. |
| Disk | 30 GB for the folder of the trial, and about 40 GB more for the images in `/var/lib/rancher`. The second number is a guess. |
| Download | 22 GB of models and 12 GB of images |
| Machine | Linux that no other Kubernetes uses, and `sudo` for the preparation |

## Prepare the machine

1. Install the [driver of your card](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/)
   and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
   The toolkit needs no configuration. k3s finds it when it starts.
2. Turn off the parts of k3s that a trial doesn't need. Two of them would answer other
   machines. Write this into `/etc/rancher/k3s/config.yaml`:

   ```yaml
   disable: [traefik, servicelb, local-storage, metrics-server]
   ```

3. Install [k3s](https://docs.k3s.io/quick-start) in the version `v1.36.7+k3s1`. Its
   installer takes the version from the variable `INSTALL_K3S_VERSION`. k3s itself listens on
   the ports 6443 and 10250 on all addresses, so block them for other machines in the
   firewall.
4. Give your own account access to the cluster:

   ```sh
   mkdir -p ~/.kube
   sudo install -m 0600 -o "$(id -u)" -g "$(id -g)" /etc/rancher/k3s/k3s.yaml ~/.kube/trial.yaml
   export KUBECONFIG=~/.kube/trial.yaml
   ```

5. Install git, curl, openssl and `htpasswd`, which is in the package `apache2-utils` or
   `httpd-tools`. Then get the code and the programs that it needs:

   ```sh
   git clone https://github.com/ThreeMonth03/depositarAI.git
   cd depositarAI
   bash scripts/operations/k3s-release-tools.sh "$HOME/trial-tools"
   export PATH="$HOME/trial-tools/tools/bin:$PATH"
   ```

6. Write the [site file](another-ckan-site.md) `site.json` for your CKAN site. **Start with a
   small part of it**, for example `"filter": "organization:parks"`. The search engine needs
   vectors of all texts, and the machine computes only about 1,700 of them in an hour.

In a new shell, set `KUBECONFIG` and `PATH` again.

## Start

```sh
python3 scripts/depositarai.py trial start --site site.json --folder "$HOME/trial"
```

The folder must be on a disk of this machine, and it must be new. Don't copy or move it later,
because the cluster reads its files from this place. This happens:

1. The command looks at the card, the cluster, the disk and your site file. If something is in
   the way, it names everything at once and changes nothing.
2. It downloads the metadata of your site. Then it says how many vectors it will compute and
   how long that took on our machine, and asks whether to go on. `--yes` answers for you.
3. It downloads the models and compares each file with its checksum.
4. It makes new passwords, keys and certificates for this trial. They stay in the folder,
   which only you can open, and in the cluster. No password has a value that others know.
5. It builds the search index. This is the long part.
6. It starts the site, waits for every part, and does a first search.

If it stops, read the last lines, and start the same command again. It keeps what is finished.
You can also stop it with Ctrl+C. During the build of the index, the machine then goes on for
up to ten hours.

At the end it prints a command. Keep it running, and open `http://127.0.0.1:18083` in a browser
on the machine:

```sh
kubectl --namespace depositarai-shadow port-forward --address=127.0.0.1 \
  deployment/web-nginx 18083:8080
```

If the machine has no screen, take the port to your own computer. Set `trial_machine` to the
SSH name of the machine, and open the same address on your computer:

```sh
ssh -N -L 127.0.0.1:18083:127.0.0.1:18083 "$trial_machine"
```

## If it goes wrong

| What you see | What to do |
| --- | --- |
| A list that begins with `Nothing was changed` | Each line says what is missing and where it comes from. |
| `Not ready:` with names, after two hours | `kubectl --namespace depositarai-shadow describe pods` shows why a part doesn't start, and `kubectl --namespace depositarai-shadow logs deployment/answer-model` what a model says. |
| `another operation (install/upgrade/rollback) is in progress` | Helm was cut off. Remove the trial and start again. The models stay. |
| The same error again and again | Remove the trial and start again. If that doesn't help, write to [#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239). |

## Get newer data or a newer version

A trial stays with its commit and its data. Remove it, update the checkout if you like, and
start again. The index is built from the beginning, but the models stay.

## Remove

```sh
python3 scripts/depositarai.py trial remove --folder "$HOME/trial"
```

This deletes the site, its index and its passwords. It never touches a site that this folder
didn't make. The models stay in the folder for the next trial. To delete them too, add `--data`.
Then remove k3s with `sudo /usr/local/bin/k3s-uninstall.sh`.

If k3s is gone already, or if you have installed it again since, the command can't remove the
trial any more. Delete the folder yourself. Some folders in it are read-only, so the first line
is needed:

```sh
chmod -R u+w "$HOME/trial"
rm -r "$HOME/trial"
```

## What is missing for a public site

Don't pass the port on to other people. A trial has none of these:

- quotas and the protection against bots, so one program could keep the card busy
- HTTPS for visitors
- the nightly refresh, and the check for datasets that are no longer public. A dataset that its
  owner deletes stays in the search.
- the summaries of CSV and PDF files, which nobody can make for another site yet
- alarms, and the rules for deleting the data of visitors
- cards of its own for each model, so that several people can search at the same time
- certificates that somebody renews. Those of a trial end after a year.

[Install the site](install.md) has the steps for a site with all this.
