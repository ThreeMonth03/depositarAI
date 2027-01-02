# Messages and codes

Look here when a command, a log or the website shows a message that you don't understand. Search
this page for a part of the message, because names and numbers in it can differ.

Three other pages explain their own results: [A new version](release.md#how-it-ended) for a release
that has ended, [The nightly refresh](nightly-refresh.md#see-whether-it-worked) for `status` and
`reason`, and [The catalog](../reference/catalog.md#if-the-download-fails) for the `error_code` of
`stage-catalog`.

## A visitor asks about a message

An error, a refusal, a question of the site, and a search of which a part failed show a reference,
such as `(Reference 5f0c9a4be1d2)`. If the page had to fetch the reply again, there is none. The
reference [leads to the log lines](alarms.md#follow-one-request) while they are kept, and so do [the
words and the time](visitor-data.md#find-it) of the question. Most codes in this table are in the
line [`turn`](../reference/logs.md#fields-of-turn).

| The page says | Why | What to look at |
| --- | --- | --- |
| We didn’t search, because this didn’t look like a question about data.<br>這次沒有搜尋，因為這看起來不像在找資料。 | The [subject check](../reference/questions.md#when-a-message-is-refused) saw no question about data. The log has `off_topic` as `reason`, and `out_of_scope` as `scope_outcome`. | It is sometimes wrong. The button below the message searches anyway. After a list, there is no button, so choose **New search** first. |
| We didn’t search, because the site can’t help with this request.<br>這次沒有搜尋，因為網站無法處理這個要求。 | A model found a private person, harm or a secret. The log has `unsafe` as `reason`. If `scope_verdict` isn't `unsafe`, it wasn't the subject check but the answer model or, for a first question, perhaps the [question model](models.md#let-a-small-model-read-the-questions), if you set one. | Other words can help. Five such refusals in three minutes [block the browser](alarms.md#public-entry-abuse-signal) for ten minutes. |
| No datasets found.<br>沒有找到資料集<br>No datasets match these filters.<br>沒有資料集符合這些條件<br>No confirmed matches.<br>沒有確認符合條件的資料集 | Nothing fits the words and the filters, or the descriptions don't say whether it does. | `applied_conditions` has the filters. If one dataset is missing, [ask the site](#a-dataset-doesnt-appear). |
| Only the search for words worked this time<br>這次只能比對你輸入的字詞<br>Only the words you typed were compared.<br>這次只比對了你輸入的詞 | The search by meaning failed, so `warnings` has `vector_recall_unavailable`. | See whether the Pods of the embedding model and the index [are ready](../operations.md#is-the-site-well). If they are, they may only have been busy. If it happens again, read their logs. |
| The order is less precise this time<br>這次的排序較不精確 | The reranker failed or was busy, so `warnings` has a code with `rerank_`. | The same for the Pod of the reranker. During a release, [this is normal](../reference/limits.md#when-two-versions-share-the-reranker). |
| Your words couldn’t be translated this time.<br>這次無法翻譯你的搜尋詞 | The answer model gave no translation in time. | The same for the Pod of the answer model |
| Part of the search didn’t work<br>Part of this search didn’t work<br>這次搜尋有一部分沒有完成<br>We can’t apply this filter right now<br>目前無法套用這項條件 | A filter wasn't applied, or a model didn't answer. | `warnings` says which part it was. If it is empty, there was no plan, as in the next row. |
| we searched for your message as you typed it<br>這次直接以你輸入的文字搜尋 | The site was busy, or there was no usable plan. | `cause` in the line of the API. If it happens often, see [When many people search](../reference/limits.md#when-many-people-search). |
| Search is busy, so this request wasn’t processed.<br>搜尋服務忙碌，這次的要求沒有處理。 | No place became free in time, or the short subject check for a first question got no answer. | The same page |
| We couldn’t complete your search.<br>暫時無法完成搜尋<br>We couldn’t update your search.<br>無法更新這次搜尋 | A part of the search failed, there was no plan for a follow-up or for a message that two models judged differently, or the website can't reach the store of the conversations. | [`stage`](../reference/logs.md#why-a-search-failed) or `cause` in the line of the API. If the website wrote `redis_health`, the Pod `session-redis-0` |
| Too many searches in a short time.<br>短時間內的搜尋太多 | Too many requests at once came from one address, or the browser is blocked for ten minutes. | A block has [`abuse_block_started`](alarms.md#public-entry-abuse-signal) in the log of the entry. |
| You’ve reached the search limit<br>的搜尋次數已用完<br>has reached its shared search limit.<br>The limit for new searches has been reached.<br>新搜尋的次數已達上限 | A quota for searches is used up. It starts again when its own window ends. | [Which one it was](#a-quota-is-used-up) |
| Too many searches are open at the moment.<br>目前開啟的搜尋太多 | The store of the conversations has no room for a new one. | [How long they stay open](../reference/limits.md#open-conversations) |
| Search is unavailable for now.<br>搜尋服務暫時無法使用<br>Search is down for maintenance.<br>搜尋服務維護中 | The entry is closed, or the machine in front shows the maintenance page. | [Which of the two, and why](alarms.md#why-is-the-maintenance-page-on) |
| Browser verification couldn’t finish.<br>無法完成瀏覽器驗證<br>The site is being updated, or it isn’t set up correctly.<br>網站正在更新，或設定有誤<br>The site couldn’t accept this search.<br>網站無法接受這次搜尋 | A part in front of the website refused the request. For the last one, the visitor came by an address that isn't in `entry.origin`, or not through the machine in front. | The code [below](#the-entry-answers-with-an-error) |

After these messages, visitors can go on without you:

| The page says | Why |
| --- | --- |
| What kind of dataset are you looking for?<br>想找哪一類資料集 | The message had no subject, but for example only a year. |
| This site can read only the beginning of some files<br>網站只能讀取部分檔案的開頭 | The question was about rows or a calculation. The visitor opens the file. |
| Your question is too long.<br>你的問題太長<br>Your question has an invisible character<br>你的問題含有看不見的字元<br>We couldn’t read that query.<br>無法讀取這個問題<br>This filter couldn’t be applied.<br>無法套用這項條件<br>The site doesn’t know the time zone of your browser.<br>網站無法辨識瀏覽器的時區 | Something in the message has to change. A question needs at least one word or number. The log has the reason in `turn_refused`. The page doesn't send a question that is too long, so that one isn't in the log. |
| Your earlier searches are still running.<br>先前的搜尋還在進行<br>Automatic retries have ended.<br>自動重試已結束 | The visitor has a search in another tab, or the page has sent this one too often. |
| This search has expired.<br>This search expired, or it changed in another tab.<br>這次搜尋已到期<br>Your previous search expired.<br>先前的搜尋已到期<br>Your earlier search is no longer valid.<br>先前的搜尋已失效<br>Your filters changed or expired.<br>條件已變更或失效<br>This search is no longer kept.<br>這次搜尋已不再保留<br>That button has expired.<br>這個按鈕已失效<br>This search has reached its limit<br>次提問的上限 | A conversation ends after [some time or many questions](../reference/limits.md#fixed-limits), or went on in another tab. After [a step back to an older version](update-the-site.md#go-back-to-the-version-before), some searches can't go on either. |
| The connection dropped<br>連線中斷<br>We don’t know whether your previous question was answered.<br>無法確認網站是否已回覆上一個問題<br>We couldn’t read the reply.<br>無法讀取回覆<br>The site didn’t get your question.<br>網站沒有收到你的問題 | The connection broke on the way, or the website couldn't reach the store of the conversations. If several visitors see this, look at the machine in front and at the Pod `session-redis-0`. |

## A dataset doesn't appear

Somebody asks why their dataset isn't in the results. This command says what happens to that
dataset. It asks the question as the first one of a new conversation, with today's date in the [time
zone of your site](another-ckan-site.md), so write filters from before into it. [Set the names](../operations.md#names-in-the-commands) first, and use
the same settings as for a [withdrawal](withdraw-a-dataset.md):

```sh
as_refresh python3 -I -B scripts/depositarai.py explain-search "$REFRESH_CONFIG" \
  --question - --dataset roadside-trees
```

Then type the question on one line and press Enter, so that it doesn't get into the history of the
shell. `--dataset` takes the name in the address of the dataset, its ID or its exact title.

The first line after your question is the answer. If the dataset fell out of the search, the lines
below it follow each form of the question on its own: the original words, their translation and the
synonyms. They name the words that the search looked for, the ones that the record also has, and the
rank by words and by meaning. The first 20 of each list go into a joined list of up to 40, and the
reranker sorts that one.

| Answer | What to do |
| --- | --- |
| `No search ran` | The answer says why, and the [table above](#a-visitor-asks-about-a-message) explains the refusals. |
| `Missing from catalog` | Check the name. A new dataset comes with [the nightly refresh](nightly-refresh.md). |
| `Ambiguous name` | Several datasets have this title. Use the ID. |
| `Withdrawn` | It is on [the list of withdrawn datasets](withdraw-a-dataset.md). |
| `Excluded by …` | It doesn't meet this filter of the question. If it should, the publisher has to correct the description of the dataset. The next refresh reads it. |
| `No hit by words, and the search by meaning failed` | See whether the Pod of the embedding model is ready, and try again. |
| `No words in common` | The record has none of the words, and the search by meaning didn't find it either. If the question is right, a better title or description helps. |
| `No hit` | The record has some of the words, but it isn't among the first 40 by words or by meaning. A more exact title or description helps. |
| `Below the list cut` | It is among the first 40 of a list, but not among the first 20. Other datasets fit better. |
| `The joined list was full`, `Exact match missed the candidate cut` | It was in a list, but others stood higher when the lists were joined. Nothing is wrong. |
| `Other datasets ranked higher` | It was in the joined list, but not among the first ones after the sorting. Nothing is wrong. |
| `Outside the newest results` | The question asked for the newest datasets, and others are newer. |
| `Beyond the page` | It is further down in the list. `--top-k 20` gives up to twenty, and so does the button **Show more results**, if the page has it. |
| `Shown` | It is on the page. |
| `Unconfirmed` | It is on the page, in the part for datasets whose description doesn't say whether they meet a filter. |
| `Weaker match`, `Folded into another card` | It is on the page, behind the button for weaker matches or on the first card of its copies. |
| `Search unavailable` | A part of the search failed. See whether [all Pods are ready](../operations.md#is-the-site-well). |

`Plain search` or `Reranking failed` before an answer means that a model was missing or busy, so the
order can differ at another time.

The search takes a place in the queue like that of a visitor. If none is free, it says `The site is
busy. Try again later.` [Your models](models.md) get the question. It opens no conversation, keeps
no record and counts against no quota.

## Ask for help

If an installation or release stops, copy only the last line starting with
`depositarAI step=` into the [public form](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml).
It gives the step, outcome, commit, local k3s and Helm versions, and the number
and size of the graphics cards in MiB. A `?` means the value was unavailable.
Keep the other lines private.

## What works now

`python3 scripts/depositarai.py site` says which parts of your site work. `install` ends with the
same lines:

```text
Site: reachable (web and web-nginx ready)
Search: words, meaning
Summary: off (models.reranker.enabled=false)
```

- **Site** says whether the two Pods of the website, `web` and `web-nginx`, are ready. It doesn't
  test the way in for visitors, so also open the address yourself. If the installation stopped,
  this line names the last step.
- **Search** lists the ways of searching that are ready: by words, by meaning, and with the
  reranker, which puts the results in order. If something is missing, the line names the Pod to
  look at. With `Check reranker-2`, the other copy of the reranker does all the work.
  `literal search` means that the site works [without a language
  model](models.md#search-without-a-language-model).
- **Summary** says whether visitors get an AI summary, and which setting decides that. It needs
  [the reranker](models.md#use-your-own-card-for-the-reranker) and the model that writes it.
- **Not ready** comes only if a Pod of the site isn't ready, and names each one. So look at it also
  when the other lines are good: without `quota-redis`, for example, the entry refuses every search.

`Unknown` means that the command can't tell, for example while Pods start or when a model runs
outside the cluster. The command itself asks no model, so [look at the
Pods](../operations.md#is-the-site-well) and try a search.

With `Cannot read the cluster`, k3s doesn't run, or your account may not ask it. `sudo systemctl
status k3s` shows which. If it is off, start it with `sudo systemctl start k3s`, and do [the checks
after a restart](recovery.md#after-a-restart-of-the-machine). If it runs, use the second command of
the message. `No site found` comes from a cluster that answers: check `KUBECONFIG`.

## The installation stops

The last lines of [`install`](install.md) say why it stopped. You can always start it again, because
it goes on where it was. If it stops with the same message, look here:

| Message | What to do |
| --- | --- |
| `Unknown setting`, `invalid setting` | Check the name or value at the place shown. For `refresh`, write `enabled: true` or `enabled: false`. For a blank `models.answer`, write `null` to disable it or remove the line for the default. |
| `site changed` | The message names the changed keys under `site`. Restore them or [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `For a private site, set publicEntry.enabled to false` | The default is `true`. Only if you [open the site to visitors](open-to-visitors.md), turn on the listener instead: `entry.proxy.precheck: true` for a test, or `entry.proxy.enabled: true` to open its port. |
| `public_entry_…` | The message names the setting of `entryPolicy` and says what it should be. A visitor may not have more searches than the network, and a network not more than a quarter of everybody. [Quotas](../reference/limits.md#quotas) has an example. |
| `For entry.proxy.enabled` | Turn on `refresh.enabled` for the nightly update and the hourly check. If you remove withdrawn datasets by hand, write `refresh: {enabled: false, withdrawals: manual}` instead. |
| `For inputs.foundFacts` | AI [looks for missing entries](nightly-refresh.md#let-ai-look-for-missing-entries) after the nightly refresh, and on the card of the answer model. So set `refresh.enabled: true`, and [run the answer model on this machine](models.md#use-two-cards-in-one-machine), or leave `inputs.foundFacts` out. |
| `Check refresh-settings.json` | Somebody deleted this file from the folder of the site. Put it back from a copy. If there is none, [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `site.… (…): expected …`, `site.… is missing: …`, `site (…): unknown key …`, `site.fields (…): unknown field …`, `site.fields.…: leave out numbers` | [Use another CKAN site](another-ckan-site.md) explains the keys. |
| `site is missing` | Write [the part `site`](another-ckan-site.md) into your settings. An older site can go on without it, and then searches depositar. |
| `The reranker's files are missing or damaged in …` | [Download them](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#reranker), and start again. |
| `Delete …, because its size isn't … bytes` | The file belongs to a language model but isn't whole. Delete it, and `install` downloads it again. |
| `Kubernetes has no RuntimeClass …` | For `nvidia`, [install the NVIDIA container toolkit and restart k3s](models.md#use-your-own-card-for-the-reranker). Otherwise, check the name in `placement.gpuRuntimeClass`. |
| `The node has no runtime handler …` | For `nvidia`, [install the NVIDIA container toolkit and restart k3s](models.md#use-your-own-card-for-the-reranker). |
| `Kubernetes must choose … but has …` | [Name the cards yourself](models.md#choose-the-card-or-the-cpu). |
| `models.reranker.device must name one card, or two different cards, both by number or both by UUID` | [Choose one card](models.md#choose-the-card-or-the-cpu), or [two for two copies](models.md#use-a-second-copy-of-the-reranker). |
| `… is empty, and nothing here chooses a card` | [Write the number of the card](models.md#choose-the-card-or-the-cpu) into this setting. Without a card for the subject check, [let the answer model do it](models.md#let-the-answer-model-do-the-subject-check). |
| `nvidia-smi doesn't list the card in …` | Compare the number with `nvidia-smi -L`. If this command shows nothing, repair the driver first. |
| `site.fields.title removed the title of more than half the datasets` | Add the original title as the last path, for example `title: [title_translated.en, title]`. [Check the fields](another-ckan-site.md#the-fields-of-your-site) and start again. |
| `The processor of this machine is …, and the site needs x86_64` | The images run only on x86-64, which is also called amd64. Take [such a machine](install.md#what-you-need). |
| `Your account can't open …` | Your account must own the folder of the site and the folders in it, with the mode 0700. The owner of a folder above it must give your account the right to read and to enter it. |
| `storage.folder must name a folder of this machine`, `write the full path in place of ~` | Write the folder for the data into your settings, for example `/srv/depositarai`. |
| `inputs.… must be cache or empty` | `install` makes only the volume claim `cache` for these files. Write `cache` to turn it on, or leave the setting out. |
| `the Secret … has no …` | [Store the key](install.md#store-the-key) again, with the name that stands in the settings. If the name begins with `catalogtls-`, somebody deleted a Secret of the site that runs. Then remove the programs with `helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"`, and start again. The data stays. With the [nightly refresh](install.md#the-refresh-at-night) on, [make the catalog anew](update-the-site.md#make-the-catalog-anew) instead. |
| `the key in the Secret … isn't one word` | [Replace the key](models.md#replace-the-key-of-a-model-service) with one line of ASCII without spaces. |
| `the test of models.… failed: …` | The message names the role, the cause and what to check. If `the TLS connection` failed, the service needs a certificate from a public authority for the host in `address`. For `has no such model`, check `model`. For `doesn't have our …`, give that Ollama [our file](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#question-model) under this name. A plain 404 can also mean the address is wrong. For `refused the key`, [replace the key](models.md#replace-the-key-of-a-model-service). |
| `the new version runs, but a model failed the check above` | The report above it names the model. `CPU+GPU` there means that its card has too little memory. [Take the question model out again](models.md#let-a-small-model-read-the-questions), or check the cards for another model, and start `install` again. |
| `Check the model test Pod`, `the API check returned no result` | Check whether Kubernetes can create a Pod and network policies, run a command in the Pod and delete both. Check the disk for images. |
| `Can't find the published conversation-api image: …` | The machine couldn't read this image from `ghcr.io`. Repair what the message names, and start again. After `refused the request`, wait some minutes first. |
| `Check the published conversation-api image` | Check that the workflow on main published and signed the image of your checkout. Then start again. |
| `every account of this machine may change …` | Your account runs the files of the agents. Take this right away from the others: `chmod o-w` with the path in the message. |
| `agents check found the mistakes above` | Each line that starts with `wrong:` names one. Correct it in the folder of your agents, and [try the files](your-own-agents.md#try-it) before you start again. |
| `With models.answer: null, no agent can answer` | Do what the message says, or [choose an answer model](models.md). |
| `… can't go to the site with the agents` | The folder of the agents may have only files, and their names only the letters A to Z, digits, `.`, `_` and `-`. Move everything else to another place. |
| `the files of the agents have more than … bytes` | Keep large data in a program of your own, and let the tool [ask it as a service](your-own-agents.md#other-services). |
| `Kubernetes didn't store the …` | The line above it says why. For a Secret there is no such line, because the answer of Kubernetes can contain the passwords. `kubectl auth can-i create secrets --namespace "$SITE_NAMESPACE"` must say `yes`, and `kubectl get --raw /readyz` must say `ok`. Then start again. |
| `the metadata couldn't be copied` | The word after it is a code. [The catalog](../reference/catalog.md#if-the-download-fails) says what to do. |
| `no good Helm revision for the refreshed site` | Helm has no state of this site that worked. [Make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `the release failed` | The lines above it say why. Look for them [in the next table](#a-release-refuses-to-start). Repair the cause, and start `install` again. |
| `Run install without --rotate first` | An installation hasn't finished. Finish it, and then [change the key](../operations.md#change-a-key). |
| `The site needs the public entry for this key`, `The nightly refresh needs the same API key` | This site can't change this key. [The table](../operations.md#change-a-key) says which ones it can. |
| `Choose a key made by install for this site` | The site uses a Secret that `install` didn't make, or the key isn't in the folder `private`. Replace the key where you made it. |
| `helm … failed`, `kubectl … failed` | The line above it says why. For `Cannot start`, check that you can run the program. After `certificate has expired` or `You must be logged in to the server`, [renew the certificates](update-the-site.md#renew-the-certificates). After `connection refused`, start Kubernetes with `sudo systemctl start k3s`. For `Check the Kubernetes certificate`, check the certificate and its issuer. For `timed out waiting` or `context deadline exceeded`, check the Pods. If Helm gives no cause, check the cluster and the settings. |
| `returned non-zero exit status` | A download or another program failed. The lines above it say why. |
| `… isn't on your PATH` | [Set the names](install.md#set-the-names) in this shell. If that doesn't help, [get the tools](install.md#get-the-code-and-the-tools). |
| `No such file or directory` | If the message names a program, such as `htpasswd`, [install the programs](install.md#install-the-programs). If it names the folder of the site, [create it](install.md#install-kubernetes). |
| `Permission denied`, `private_io_…`, `model_source_…`, `model_destination_…`, `Cannot open the site folder …` | Your account must own the folder of the site and everything in it. Nobody else may read it, so folders have the mode 0700, and files 0600. |
| `Need … bytes more for install` | The first start needs 60 GB free on the disk of `storage.folder`, and 74 GB if it [downloads the answer model](models.md#use-two-cards-in-one-machine) too. [Our model for the subject check](models.md#use-our-model-for-the-subject-check) needs 6 GB more, and [the one for the questions](models.md#let-a-small-model-read-the-questions) 7 GB. A site that is already there needs only the room for these models. [Make room](recovery.md#the-data-of-the-site) there, or name a folder on another disk. |
| `No space left on device` | [Make room](recovery.md#full-storage). |
| `start this as yourself, not as root` | Start it without `sudo`, because your account must own the files. |
| `Another install or the nightly refresh works in this folder` | The command runs in another shell, or the release of a run that was killed hasn't ended. Or [the refresh or its hourly check](install.md#the-refresh-at-night) runs. The check needs up to 21 minutes, and the refresh ends by 20:48 UTC [by default](../operations.md#what-runs-when). Wait for it. |
| `find-facts works in this folder` | AI looks for missing entries, until about 23:15 UTC [by default](../operations.md#what-runs-when). Wait for it, or [stop it](nightly-refresh.md#let-ai-look-for-missing-entries). |
| `the namespace … has things of others` | This folder didn't make what is in the namespace, so the command doesn't touch it. Use the folder of that site, or another namespace. |
| `The ConfigMaps eligibility and withdrawals differ` | Compare the two lists in the namespace. Keep all withdrawals in `withdrawals`, then remove `eligibility` and start again. |
| `Restore the ConfigMap … before installing` | Keep the site closed. Put back the last good list of [withdrawals](withdraw-a-dataset.md#put-the-list-back) or the [entry switch](alarms.md#close-or-limit-the-entry) under the same name. Check it with `site` before you open the site. |
| `…: the commands set this. Delete it from your settings.`, `…: expected settings below this line` | Remove the named setting from your file. The second message comes from a line such as `agents:` with nothing below it. For `nameOverride`, the site keeps the label that selects its running Pods. |
| `the site needs a namespace of its own` | [Set the names](install.md#set-the-names) with another namespace than `default`. |
| `… must be empty, or made for this namespace and cluster` | The folder has other files, or belongs to another site. Only the folder `models` may be there before. If it is the folder of this site, and only Kubernetes is new, [say so](#the-folder-of-a-site-on-a-new-kubernetes). |
| `… is a link` | Copy the files to the place of the link. The command doesn't follow it. If your models are on another disk, mount it at the folder `models` instead. Links deeper in `models` stay as they are, but the site can follow them only inside this folder. |
| `the cluster must be this one machine` | Start the command on the machine that runs Kubernetes. The site needs a cluster with one machine. |
| `invalid secret …`, `secret changed during read` | Somebody changed this password, or others can read the file. Put the old file back, with the mode 0600. |
| `product_source_…` | The site runs only published code. `git status` in `~/depositarAI` shows what is different. |
| `The index … is there, but … doesn't have all files about it` | Somebody deleted a part of the folder `build`. [Build the index again](recovery.md#the-index-is-gone-or-damaged). |
| `identity.embeddingManifest must be`, `… doesn't have the model that identity.embeddingManifest names` | Without this setting, the site uses our choice, and `install` downloads it. If a file in the folder is missing or damaged, delete the folder, and `install` downloads the model again. For the other model, [put its file into the folder first](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#use-r07-instead). |
| `The catalog needs a newer version of the program` | A newer version has built the catalog that the site uses now. [Restore the previous catalog](recovery.md#restore-the-previous-catalog) with that version first, or stay with it. |
| `catalog_embedding_mismatch` | If the message names two models, look at `identity.embeddingManifest`, and correct it if it is wrong. If another version of the program has built the index, [go back](../operations.md#go-back) to that version. Only if this doesn't help, [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `catalog_…` | The index or the model for the vectors didn't answer as it should. Wait until `kubectl --namespace "$SITE_NAMESPACE" get pods` shows all Pods as ready, and start again. If it stops again, [build the index again](recovery.md#the-index-is-gone-or-damaged). |
| `index_tls_…`, `local_tls_…`, `tls_certificate_invalid` | A certificate couldn't be read or made. [Install the programs](install.md#install-the-programs), because `openssl` may be missing. If it is there, the machine was too slow, so start again. If that doesn't help, a file is damaged. Put the folders `index`, `site` and `hop` in `private` back from your backup. Only if the refresh has never worked here can you delete them instead, and the command makes them again. |
| `… and … don't belong together` | One of the two files is damaged, or belongs to another certificate. Put both back from the same backup. If you have none, delete the first one, and start again: the command makes both new. |
| `the certificate of the index has ended` | The nightly refresh has already worked here, so the command can't start the index anew by itself. [Replace the certificate](certificates.md#replace-an-ended-certificate-of-the-index), and start again. |
| `the machine isn't prepared for the nightly refresh` | Type the last two commands of [Install Kubernetes](install.md#install-kubernetes), and start again. |
| `another site here has the nightly refresh` | Only one site of a machine can have it. For the others, write `refresh: {enabled: false}`. If the other site is gone, turn its timers off with `for name in refresh visibility find-facts; do systemctl --user disable --now "depositarai-k3s-$name.timer"; done`, and start again. An older site has no timer `find-facts`, so an error about it doesn't matter. |
| `invalid public metadata cache marker` | Check `address`, `filter`, `types` and `fields` under `site`. If they changed, [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `the timers of the refresh don't start` | Check the timers. The site may already run the new version. Read the lines above, repair the cause and start `install` again. Until the hourly check runs, [take datasets out yourself](withdraw-a-dataset.md). |
| `the timer stays off until you give the result of a passed comparison …` | The new version computes the vectors with another program than the one that made your index. A refresh would mix both, so it stays off. [Make the catalog anew](update-the-site.md#make-the-catalog-anew) when nobody needs the search for some hours. |
| `k3s_refresh_journal_missing`, `k3s_refresh_journal_mismatch` | [Put the newest copy of `refresh.json` back](recovery.md#the-record-is-lost-or-old). Check the slot and the Service. A new cluster needs a [new folder](recovery.md#rebuild-from-empty-storage). |
| Any other message | We didn't expect it. [Tell us](https://github.com/ThreeMonth03/depositarAI/issues) what the last lines say. |

The test of a model can also fail because of its reply:

- **It was cut off:** the model thinks too long, or the service allows fewer tokens than the 4,096
  that we ask for. Set a lower `effort`, raise that limit, or take another model.
- **The reply is incomplete:** it is far too long, or the service stopped the model. Take another
  one.
- **Without a temperature, it answered:** the model refuses our temperature 0. Write the line of the
  message into your settings. If the message names another fault instead, look that up too.
- **It isn't in the OpenAI format:** something else answers at this address. Compare it with [the
  table of the services](models.md#what-we-know-about-each-service).
- **It doesn't follow the JSON schema:** the service answers, but fields are missing or wrong. This
  model can't do the work. Take one that supports strict JSON schemas.
- **It gives no usable search:** the form is right, but the model didn't understand the question.
  [Try another model](models.md#test-the-models).

### The folder of a site on a new Kubernetes

The folder remembers its cluster. After you have installed Kubernetes again, the folder and the new
cluster don't know each other. If the folder has a `refresh.json`, [rebuild the site in an empty
folder](recovery.md#rebuild-from-empty-storage). Otherwise, first see what the namespace has:

```sh
kubectl --namespace "$SITE_NAMESPACE" get all,configmaps,secrets,persistentvolumeclaims
```

**Go on only if** it shows nothing except the ConfigMap `kube-root-ca.crt` and the Secrets with the
keys of your models. Otherwise somebody else uses this namespace, and you need another one. The
next command lets the folder take the namespace without this check:

```sh
printf new > "${REFRESH_ROOT:?}/mark"
```

## A release refuses to start

After `make release`, first look up the line that begins with `Result:` in [How it
ended](release.md#how-it-ended). This table explains the error above it.

| The output names | What it means | What to do |
| --- | --- | --- |
| `has not published …`, `didn't sign …` | `main` hasn't built all images of this commit, or not yet. | If the commit is new, start again in an hour. Otherwise, [take the newest version](update-the-site.md#get-a-new-version), or a commit whose run of `Container image security` on GitHub is green. |
| `Can't find the published images` with another reason | The machine couldn't read the images from `ghcr.io`, or couldn't check who signed them. | Repair what the message names, and try again. After `refused the request`, wait some minutes first. |
| `This checkout has local changes`, `Check out a commit of origin/main first` | The site runs only the published code of `main`. | `git status` shows what is different. |
| `The site folder is locked` | Another program works on the site, for example the hourly check, which can take 21 minutes. | Try again when it has ended. To shut visitors out now, [show the maintenance page](open-to-visitors.md#shut-visitors-out-at-once). |
| `site changed` | The running catalog used other values for the keys named in the message. | Restore those values or [make the catalog anew](update-the-site.md#make-the-catalog-anew). |
| `Check the index dictionary` | The files with the lists of words aren't those of this version. | [Copy them](release.md#the-index-dictionary). |
| `inputs.entryMode` | The ConfigMap with the switch of the entry is missing, can't be changed, or has a word in it that the entry doesn't know. | Compare its name. Its key `open` must say `normal` or `tightened`. |
| `Image filesystem usage` | The disk with the images is too full. With 12 GB more, it must still be below 80%. | [Make room](recovery.md#the-disk-with-the-images). |
| `Cannot measure image filesystem` | Your account may not enter the folder with the images, or there is no such folder. | [Let your account pass](recovery.md#the-disk-with-the-images), or correct `K3S_IMAGE_STORE`. |
| `timed out waiting`, `context deadline exceeded`, `not ready. status: Failed` | Helm ran out of time, or a program keeps crashing. A Pod may still be starting. | `kubectl --namespace "$SITE_NAMESPACE" get pods` shows which one. If it is `Pending`, the machine has too little CPU or memory for `requests` in your settings. Otherwise, look at its log. |
| `This host has a refresh timer`, `Pass the refresh root` | If the nightly refresh runs on this machine, the release must know its folder. | Give the [refresh root](release.md#the-steps) to the release. Without a refresh, use [the script](release.md#without-a-refresh). |
| `Helm can't read the installed values` | Helm couldn't read the release. | Check the cluster and your access to the namespace. |
| `Helm rejected the settings` | Helm couldn't render the combined settings and gave no recognised cause. | Check the YAML syntax, the release options and the chart version. Run `install --check` on your file to check it separately. |
| `Helm doesn't know an option of this version. Get Helm with bash scripts/operations/k3s-release-tools.sh TOOLS_DIR.` | This isn't [the Helm of this version](../operations.md#the-version-of-helm), or one of your own options is wrong. | Run the command with the folder of your tools, for example `~/depositarai-tools`. [Set the names](../operations.md#names-in-the-commands) again, and repeat what you did. |
| The timer, the service or the lock of the refresh | The refresh is on or still runs. Or the hourly check for withdrawn datasets has the lock: it starts at five past and can take 21 minutes. Or [AI looks for missing entries](nightly-refresh.md#let-ai-look-for-missing-entries). | Turn the timer off, wait until both have ended, and start again. If the message names `depositarai-k3s-find-facts.service`, type its command instead. The answers stay, and the next night goes on. |
| `Cannot lock the site folder through SITE_FOLDER_LOCK_FD` | Another program works in this folder, and `install` needs it for itself. | When no other `install` and no refresh works, start `install` again. |
| `incumbent Helm status` | The last release didn't finish and the command can't continue it. | Check Helm's history. [Go back by hand](release-by-hand.md#go-back-by-hand) to the last good release before retrying. |
| `refresh release history`, `Helm names no running commit`, `missing incumbent refresh revision` | The refresh needs the release that owns the current catalog. | Check the release name and namespace. Compare Helm's history with `refresh.json` before retrying. |
| `incumbent chart required for slot-sync`, `slot-sync incumbent chart and values`, `slot-sync render diff` | The command can't reproduce the running release with just the catalog changed. | Use the chart of the running commit and its installed values. Check the changes before you retry. |
| `release_slot_sync=failed`, `slot-sync resume target`, `slot-sync incumbent revision`, `slot-sync Helm read-back` | Helm's recorded change of catalog differs from the one the release expected. | Keep the refresh off. Compare the last two Helm revisions and the API Service with `refresh.json`. For `release_slot_sync=failed`, leave Helm alone and see [How it ended](release.md#how-it-ended). |
| `incumbent Service selector`, `slot-sync Service selector`, `planned Service selector`, `planned Helm slot`, `Service slot`, `Service selector for a later copy requires a slot`, `refresh journal active slot`, `cutover.refreshSlot and refresh.slot disagree` | The API Service, the chart or the refresh record names a different catalog. | Check [what is running](recovery.md#see-what-is-running). If a switch is pending, [finish it](recovery.md#finish-an-interrupted-refresh) first. |
| `Service identity or selector`, `missing Service read-back`, `missing routed API Service`, `routed Deployment selector`, `routed Deployment identity or settings` | The release couldn't confirm which search API the Service reaches. | Check the Service and the labels of the API Pods. Wait for any other change to finish. |
| `missing mounted input identity`, `the Secret … has no …` | A file that a Pod needs couldn't be identified or read. | Check the named Secret or ConfigMap, its keys and your access to it. |
| `Helm preview manifest`, `planned API image`, `target Helm images`, `target Helm revision`, `target Helm status` | Helm's preview or the result of the upgrade differs from the plan. | Compare the chart, values and images with the requested release. Check the last revision with `helm history`. |
| `release_rollback=refused`, `release_rollback=failed`, `rollback Helm history`, `rollback Helm revision`, `rollback Helm status`, `rollback Deployment identity`, `rollback read-back`, `Helm rollback read-back`, `Helm rollback`, `Deployment … annotations restore`, `Deployment … annotations rollout`, `Deployment annotations read-back`, `routed API template restore`, `routed API rollout or read-back`, `routed API rollback read-back`, `rollback version check failed` | The command couldn't restore or verify the old release. | Keep the maintenance page on. Compare the running Pods with the last good Helm revision. See [How it ended](release.md#how-it-ended). |
| `routed version baseline unavailable`, `routed_version_baseline=unavailable` | The release couldn't read the old API version. It can't verify a rollback against it. | Check the API key and whether the Service answers at `/v1/version` before you retry. |
| `routed API revision`, `routed API manifest`, `routed version mismatch` | The release couldn't confirm the expected commit, catalog or API format. | Compare the API image and catalog with `refresh.json` and the release you asked for. |
| `routed endpoint budget`, `routed version budget`, `routed version transport`, `routed HTTP …`, `routed version JSON`, `routed version response read`, `routed version response size` | The Service didn't give a usable version reply in time. | Check that just one ready API Pod answers. Look at its log and check the API key if access was refused. |
| `release run deadline before …`, `release time budget` | Too little time remained for the next step or a safe return. | Check the slow step and the Pod events. Read [How it ended](release.md#how-it-ended) before retrying. |
| `invalid release read-back`, `k3s_tls_mounts_missing`, `k3s_tls_release_input_invalid`, `k3s_tls_yaml_unavailable` | The command couldn't read the release data or check the certificates. | Check the rendered chart, your access to Kubernetes and the Secrets it names. Use the tools of this checkout. |
| `scheduler capacity` | The machine couldn't fit the planned Pods. | Read `reasons` above the error. Check the requests and free resources before trying again. |
| `release checkout revision`, `k3s_schema_version`, `Helm transaction option is managed by the release command` | The checkout or Helm options don't match the release command. | Start from a clean checkout of the requested commit. Leave Helm's wait, history and rollback options to the command. |
| `identity.embeddingManifest must be`, `catalog_embedding_mismatch` | The setting names an unknown model, or another one than the model of the index. The second code also comes if another version of the program has built the index. | Correct the setting, or [go back](release.md#go-back) to that version. If you want the other model, see [how a site changes](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#use-r07-instead). |
| `The catalog needs a newer version of the program` | A newer version has built the catalog that the site uses now, and this one can't search it. | [Restore the previous catalog](recovery.md#restore-the-previous-catalog) with the newer version first, or stay with it. |
| `active catalog manifest changed` | The catalog manifest doesn't match the release. | Check the catalog folder and restore the matching files from your backup. |
| `incumbent refresh binding revision`, `refresh binding revision`, `Helm upgraded but refresh binding update failed` | The release and the refresh record may name different commits. | Keep the timer off. Check the running revision and `refresh.json`. If the record is intact, repeat the same release to finish writing it. |
| `refresh Python`, `invalid refresh unit path`, `invalid refresh working directory`, `invalid systemd user unit directory`, `refresh unit template`, `template placeholders`, `is not installed` | The refresh service or its files don't fit this installation. | Check the Python executable, the paths in the user units and the templates in `deploy/systemd`. Use the account that runs the refresh. |
| `timer state`, `read-back mismatch`, `FragmentPath mismatch`, `DropInPaths must be empty`, `ExecStart mismatch`, `WorkingDirectory mismatch`, `TimeoutStartUSec mismatch`, `TimersCalendar mismatch`, `NextElapseUSecRealtime`, `systemctl … failed`, `busctl … failed`, `systemd-analyze … failed` | systemd couldn't confirm the refresh service or its schedule. | Check the user manager, the unit files and any overrides with `systemctl --user cat`. Check the next start before turning the timer on. |
| `kube-dns has no IPv4 address` | The entry needs an IPv4 address for cluster DNS. | Check the address of the `kube-dns` Service in `kube-system`. |
| `release_helm=failed`, `helm … failed`, `kubectl … failed` | Helm or Kubernetes couldn't finish the named command. | Read the lines above. Check cluster access and Pod events. For an upgrade, read [How it ended](release.md#how-it-ended). |
| `storage.bundle` | The catalog path would leave the catalog folder. | Use a relative path inside that folder without `..`. |
| `nameOverride must keep the name on the running Pods` | The new name would change the identity of the running site. | Keep the installed name. Check the values of the running release before you retry. |
| `k3s_release_refresh_slot_mismatch` | The record of the refresh doesn't fit the site that runs. A refresh was cut off, or the record is missing or older than the last switch between two [catalogs](nightly-refresh.md). | If [`site`](../operations.md) says that a slot is pending, [finish the refresh](recovery.md#finish-an-interrupted-refresh). Otherwise, [put the newest record back](recovery.md#the-record-is-lost-or-old). |
| `"capacity_preflight": "refused"` | The machine has no room for an old and a new Pod side by side. | Read `reasons`. With `cpu` or `memory`, compare `required_cpu_m` and `required_memory_mi` with what is free. With `pending_pods`, find out why a Pod of the site doesn't start. With `gpu_surge` or `gpu_capacity`, another Pod uses the GPU. |
| `k3s_certificate_preflight_blocked` | A certificate ends within 14 days, or can't be read. | [Renew it](certificates.md#renew-a-certificate). The output names the Secret, the file and the date. |
| `another API key in inputs.queryCredentials` | The website would get another key than the search API, and every search would fail. While the nightly refresh is on, a release can't change this key. | Name a Secret with the same `api_key` as before. |
| `Unknown setting` | The settings of the site have a name that this version doesn't know. | For a new version, [remove the name](release-by-hand.md#remove-a-value-that-the-chart-no-longer-has). On the way back, remove nothing, because the settings are right and only the chart is too old. [Go back by hand](release-by-hand.md#go-back-by-hand). |
| `is retired. Please delete it.` | The named setting has no effect. | [Remove the retired setting](release.md#retired-settings) from your file. |
| `set operator.name and operator.email` | Visitors must see who runs the site and where they can write to. | [Set both](release.md#once-say-who-runs-the-site). |
| `set logCleanupConfirmed=true` | The privacy page promises that the machine deletes its old logs every day. The chart can't see whether it does, so you confirm it. | [See that the timer works](visitor-data.md#see-that-it-is-deleted), and [set the value](release.md#once-confirm-that-old-logs-are-deleted). |
| `k3s_settings_failed`, and the name of a setting | This setting of the entry is missing or has the wrong form. The output says what it must look like. | Correct it in your settings file. [Let a few visitors in](open-to-visitors.md#let-a-few-visitors-in) has an example. This prints a fingerprint in the right form: `openssl x509 -in client.crt -outform DER \| sha256sum`. |
| `k3s_settings_failed (values)` | Another value of the entry can't be read. The output doesn't repeat it, because it could be private. | Compare your settings with the [list of all settings](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md). |
| `Only install changes site.name` | The nightly refresh keeps the name in settings of its own, and only `install` writes both. [Start `install` instead](another-ckan-site.md), or take the change out of your settings. |
| `Only install changes refresh.start` | The time in your settings isn't the one that `install` has set, or 19:30 UTC if it has set none. | [Start `install` instead](nightly-refresh.md#choose-when-it-starts), or take the change out of your settings. |
| A setting whose path isn't absolute | The refresh starts in another folder after each release, so a relative path would lead nowhere. | Write the full path into the settings of the refresh. |
| `the refresh settings file is missing` | The service of the refresh names a settings file that isn't there. | Compare the path in the service with `REFRESH_CONFIG`. On a site from `install`, put the file back from a copy. If the refresh has never worked here, start `install` again instead, because it writes the file. |

`refresh_unit_drift` isn't an error. The last step of the release replaces these files.

## The entry answers with an error

Each part in front of the website can refuse a request itself. Somebody who opens a page sees an
error page. A program gets JSON with `error.code`:

| Status and code | Who answers | What it means, and what to do |
| --- | --- | --- |
| 403 `challenge_required` | Browser check | The browser hasn't passed the check yet. The page does this by itself, but a program can't. |
| 403 `forbidden` | Listener on the host | It doesn't accept the [machine in front of the site](machine-in-front.md). Compare its certificate and its address with `clientFingerprints` and `frontMachineCIDR` in `entry.proxy`. |
| 408 `request_timeout` | Website server | The question arrived too slowly. Send it again. |
| 409 `public_entry_contract_changed` | Website server | The website and the entry are of different versions, which ends with the release, or the website lacks its public address. Compare `entry.origin`, and [release](release.md#the-steps) again. |
| 421 `misdirected_request` | Any | Somebody asked for another host name than the one in `entry.origin`. |
| 429 `rate_limited`, or 429 without a code | Browser check, or the machine in front | Too many requests at once from one address, or a [block of ten minutes](alarms.md#public-entry-abuse-signal). The `Retry-After` header says how long to wait. |
| 404 `not_found` | Any | There is no page at this address. Nothing is broken. |
| 429 `guest_quota_exceeded`, `pool_quota_exceeded`, `global_quota_exceeded` | Quotas | Too many searches within the window of the quota. See [which limit it was](#a-quota-is-used-up). |
| 429 `quota_exceeded` | Quotas | Too many new conversations [within the window of the quota](#a-quota-is-used-up). |
| 429 `session_capacity` | Website server | Too many open conversations to start or extend a search. |
| 500 | Any | Something broke inside this part. The entry usually shows it as 503. Look at the log of the part. |
| 502 `bad_gateway`, 504 `gateway_timeout` | Listener, or the machine in front | The next part doesn't answer, or not in time. If the site works on the host itself, look at the network between the two machines. |
| 503 `service_unavailable`, or the page "We can’t verify your browser at the moment" | Browser check | The next part doesn't answer, or the browser check itself doesn't. See which [Pod isn't ready](../operations.md#is-the-site-well). |
| 503 `public_entry_maintenance` | Browser check, or the machine in front | Somebody [closed the entry](alarms.md#close-or-limit-the-entry) or shows the maintenance page. [Find out why](alarms.md#why-is-the-maintenance-page-on) before you open it. |

To see which part a request reached, [follow it through the logs](alarms.md#follow-one-request). The
codes of the website and of the search are in the [API reference](../reference/api.md#when-it-fails).

### A quota is used up

| Code | Whose searches | Usual limit in one hour | Setting in `entryPolicy` |
| --- | --- | --- | --- |
| `guest_quota_exceeded` | This visitor | 20 | `quota_per_guest` |
| `pool_quota_exceeded` (later `network_quota_exceeded`) | Everybody in the same network, for example a school | 60 | `quota_per_network` |
| `global_quota_exceeded` | All visitors together | 300 | `quota_global` |

Wait as long as the `Retry-After` header says. Each counter resets at the end of its own window.
For example, a visitor's searches can reset every half hour and the network's every hour.

**New conversations have their own limits.** The code is `quota_exceeded` for all three.
Their window is `session_window_seconds`. [Limits and
capacity](../reference/limits.md#limits-that-you-can-change) has all limits, and says how to change
one.

## A line in a log

| Message | Where | What it means, and what to do |
| --- | --- | --- |
| `session_redis_empty_volume` | `session-redis-0` | The volume is empty. This is normal on a new site. On any other, see whether it is the right volume. If it is, the open conversations are lost, and visitors start again. |
| `session_redis_log_missing` | `session-redis-0` | The volume has files, but not the ones that Redis needs, so it doesn't start. See whether it is the right volume. If the files can't be found, give it an empty one. |
| `redis_aof_rewrite_unconfirmed` | `session-redis-0`, `quota-redis-0` | Redis couldn't write its new file, and tries again after a minute. If this goes on for two hours, the Pod isn't ready any more. See whether the [disk is full](recovery.md#the-data-of-the-site). |
| `quota_redis_disk_capacity` | `quota-redis-0` | Its own files are too large or damaged, so Redis doesn't start. More room on the disk doesn't help. [Delete these files](recovery.md#the-data-of-the-site). |
| `Can't handle RDB format version` | Both | An older Redis can't read the files of a newer one. Go back to the newer image. |
| `trace_prune_skipped` | `depositarai-trace-expiry.service` | The folder with the shared searches has something in it that doesn't belong there. [Look at it today](visitor-data.md#let-visitors-share-a-search). |
| `k3s_refresh_blocked` | Nightly refresh | The refresh stopped. Check `stage`, `exception` and any `error_code` against [the steps](nightly-refresh.md). If a switch is pending, [finish it](recovery.md#finish-an-interrupted-refresh) first. |
| `k3s_refresh_verification_failed`, `k3s_refresh_resource_response_invalid`, `k3s_refresh_api_status`, `k3s_refresh_deadline` | Nightly refresh | A check of the site or the new catalog failed. Look at the step, any HTTP status and the API and index logs. Check the Service before you retry. |
| `k3s_refresh_initial_slot_invalid`, `k3s_refresh_previous_manifest_changed` | Nightly refresh or install | The first catalog's slot or the previous catalog's files don't match the record. Check the settings and restore the matching files before another switch. |
| `k3s_refresh_status_write_failed` | Nightly refresh | The status may be old. Check the disk and write access to the folder of the refresh reports. Read the service log for the actual result. |
| `k3s_refresh_idle_api_failed`, `k3s_refresh_reader_failed` | Nightly refresh | The command couldn't change the number of Pods. Check the API Service selector, the API and file reader Deployments and the Pod events. |
| `k3s_refresh_catalog_file_failed`, `older_file_not_deleted` | Nightly refresh | The download may be stale. Check the disk and permissions. If an old file remains, close the download until you have checked it for withdrawn datasets. |
| `k3s_refresh_files_list_damaged`, `k3s_refresh_files_failed` | Nightly refresh | The list of earlier attempts was damaged or the reading stopped. Check `files.json.damaged` if present, the disk and [the file reader](nightly-refresh.md#files-of-new-datasets). |
| `Nothing to do: inputs.foundFacts is empty.` | `depositarai-k3s-find-facts.service` | This is normal if you don't want that [AI looks for missing entries](nightly-refresh.md#let-ai-look-for-missing-entries). |
| `Nothing to do: the site's Ollama needs …` | `depositarai-k3s-find-facts.service` | This model isn't there, or it is another version. [Get the model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#model-for-missing-entries). If the line names `gpt-oss:20b`, your visitors have no answer model either, so look at the Pod `answer-model` first. |
| `Nothing to do: no answer model runs on a card of this machine.` | `depositarai-k3s-find-facts.service` | A service or a processor answers your visitors, or `models.answer` is `null`. The program can't work on this site, so [turn it off](nightly-refresh.md#let-ai-look-for-missing-entries). |
| `… Check the site and its model.` | `depositarai-k3s-find-facts.service` | The line begins with the error that stopped the program. With `Ollama can't load …`, look for room in the log of the Pod `answer-model`. With `private_io_directory_unsafe`, [the folder for the answers](nightly-refresh.md#let-ai-look-for-missing-entries) belongs to another account. Otherwise see whether the Pods `answer-model` and `conversation-api` are ready. The next night tries again. |
| `… The next search loads the answer model.` | `depositarai-k3s-find-facts.service` | The program has ended, but the answer model isn't back on the cards. The line begins with the reason. The next search loads the model, and takes longer. If the reason is that Ollama needs `gpt-oss:20b`, the model itself is missing or another version: [get it](models.md). You can search yourself to see that this works. If you only get [plain results](alarms.md#many-searches-show-only-plain-results), look at the Pod `answer-model`. |
| `Another run of find-facts has the cards. …` | `depositarai-k3s-find-facts.service` | Somebody has started `find-facts` by hand, and the service has left the cards alone. Only the service loads the answer model at its end. So after that run, start the same command with `--restore`. |
| `Refresh busy. Try again later.` | `depositarai-k3s-find-facts.service`, or a report on the catalog | The refresh, the hourly check or a release has the lock, or AI already looks for missing entries. Start a report again when the other one has ended. The service goes on in the next night, so you don't have to start it. |
| `A file is missing. Check the path of refresh-settings.json …` | `depositarai-k3s-find-facts.service` | If the settings and the catalog are there, the folder `cache/found-facts` is missing. [Make it](nightly-refresh.md#let-ai-look-for-missing-entries). |
| `The catalog needs a newer version of the program` | `conversation-api` | This Pod runs an older version than the one that built the catalog, so it doesn't become ready. If it can't even read the catalog, the line names what is wrong instead, for example `catalog corpus record is invalid`. [Restore the previous catalog](recovery.md#restore-the-previous-catalog) with the newer version, or stay with it. |
| `refresh_index_mismatch` | Nightly refresh | The active index doesn't match the catalog. Check both, and [recover the index](recovery.md#the-index-is-gone-or-damaged) if it is damaged. |
| `k3s_visibility_blocked` | `depositarai-k3s-visibility.service`, or the command that takes out a dataset | The dataset can still be found. `cause` says what stopped the program, and [this table](withdraw-a-dataset.md#if-it-cant-be-taken-out) says what to do. |
| `withdrawal_dataset_ambiguous` | The command that takes out a dataset | Several datasets have this name, so [use the ID](withdraw-a-dataset.md#if-it-cant-be-taken-out). |
| `withdrawal_already_manual` | The command that takes out a dataset | An earlier command has put the dataset on the list. [Ask the site](#a-dataset-doesnt-appear) for it, to see that visitors don't find it any more. |
| `datasets_left` | `depositarai-k3s-visibility.service`, or the command `withdrawals … check` | There wasn't enough time to ask the source about all datasets. The next check continues. During a repair, run the command again. |
| `slot_pending` | The same | The last refresh was cut off. [Finish it](recovery.md#finish-an-interrupted-refresh). |
| `--allow-client-cidr: expected …` | Command `render-front-machine` | A line in `front_machine_client_cidrs_file` isn't an IPv4 network with its first address. Correct it, for example to `192.0.2.0/24`. [Two lines](open-to-visitors.md#let-everybody-in) let everybody in. |
| `product_operation_recovery_required` | Command `stage-catalog` | An earlier `stage-catalog` was cut off. Keep its folder as it is, and run `stage-catalog` again with a new `--state-root`. |
| `site_notice_k3s_target_invalid` | Command `notice` | The site runs with another ConfigMap than `inputs.notice` names, or with none. [Release](release.md#the-steps) again. |

## A check from outside

Each of the [four checks](alarms.md#checks-from-outside) prints one line. `code` is the result, and `delivery`
says whether the report reached Healthchecks:

| Value | What it means, and what to do |
| --- | --- |
| `code`: `health_failed`, `homepage_failed`, `asset_failed`, or a name that starts with `refresh_` or `disk_` | See [the alarm](alarms.md#checks-from-outside). |
| `code`: `StalledError` | The check took longer than a minute. Look for a slow name lookup, network or website. |
| `code`: `IncompleteRead` | A page was cut off, or has more than 4 MiB. |
| `code`: `KeyError` or `AttributeError` | In the settings file, `HEARTBEAT_SITE` is missing or doesn't start with `https://`. |
| `code`: another name of an error | The machine in front couldn't read the website. Look at the name lookup, the certificate, `HEARTBEAT_CA` and the network. |
| `delivery`: `rejected` | Healthchecks doesn't know this Ping URL, or got too many reports. |
| `delivery`: `FileNotFoundError`, `PermissionError` or `ValueError` | The file with the Ping URL is missing, others can read it, or it has something else in it. |
| `delivery`: another name of an error | The machine couldn't reach Healthchecks. Look at its network. |

If a check goes down and up every few minutes, its timer also runs on another machine with the same
home folder. Let it [run on one only](open-to-visitors.md#set-up-the-checks-from-outside).
