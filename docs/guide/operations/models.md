# Choose the models

This page is for operators. A search uses up to six models, and under `models` in the settings of
the site, you say where each of them runs. This is what you can use today:

| Model | What it does | What you can use |
|---|---|---|
| Answer model | Reads each question, translates it, and writes the AI summary | [Two cards in this machine](#use-two-cards-in-one-machine), [a service on the internet](#use-a-service-on-the-internet), or [an Ollama you already run](#use-a-model-on-your-own-ollama) |
| Question model, only if you set one | Plans the search for a first question instead of the answer model | A small one of ours, [on your own card](#let-a-small-model-read-the-questions), or another one on your own machines |
| Summary model, only if you set one | Writes the AI summary instead of the answer model | [A larger one of a service](#take-another-model-for-the-summary), for example |
| Subject check | Says whether a message asks for data | Ours, [on your own card](#use-our-model-for-the-subject-check), [the answer model](#let-the-answer-model-do-the-subject-check), or another model of the same two kinds |
| Reranker | Sorts the results again, and chooses the datasets for the summary | Ours, [on your own card](#use-your-own-card-for-the-reranker), [on the CPU](#the-reranker-on-the-cpu), or [none](#do-without-the-reranker) |
| Embedding | Finds texts with the same meaning | Ours, on the CPU. `install` downloads it. You can also [choose r07](#choose-r07-for-the-embedding). |

The chart starts our own models by default. `install` downloads their files, except those of the
[reranker](#use-your-own-card-for-the-reranker).

If you use our reranker, its licence asks you to [show three words](#what-the-licences-ask).

## Search without a language model

If you have neither a graphics card nor a model service, your site can still search. Replace the
whole `models` section of `site.yaml` with this:

```yaml
models: {answer: null}
```

The site then searches for what a visitor types, by the words and by their meaning. The visitor
chooses a year, a format and other conditions above the results. A new search clears them.

A site like this doesn't have:

- translation of the topic, or conditions that a visitor writes into the sentence
- answers about datasets or about the site itself, and the AI summary
- agents, but your own [search steps](../reading-the-code.md#add-a-step-of-your-own) can stay
- searches that visitors share with you to improve the site
- the check for messages of people who want to hurt themselves. They get a search like any other.

The log of searches doesn't have the words, because no model checks which messages must not be kept.
It has the filters only in the lines of a change above the results, with `input_kind` as
`condition_edit`.

## Use two cards in one machine

Start with [Install the site](install.md). At **Write the settings**, follow steps 1 and 2 there.
Then follow [steps 1 to 3 for the reranker](#use-your-own-card-for-the-reranker) here. They show
that a Pod sees both cards, and they get the reranker's files. After you replace a card, check the
numbers with `nvidia-smi -L` again. Keep both cards free for the site.

**We haven't tried this on two cards.** So the 14 GB that the answer model needs on a single card
are an estimate. The reranker needs 2.7 GB on the other one. If a file or a card is missing,
`install` says so before the long steps. It doesn't check whether something else uses a card.

Replace the whole part `models` in `site.yaml`. Here the answer model uses card 0 and the reranker
card 1:

```yaml
models:
  answer: {device: "0"}
  scope: {use: answer}
  reranker: {device: "1"}
```

Then add these two lines at the end of the part `requests`, below its other six:

```yaml
  answer-model: {cpu: 500m, memory: 4Gi}
  reranker: {cpu: 500m, memory: 4Gi}
```

Leave out the key and go straight to [Install](install.md#install). The default `api: ollama`
selects `gpt-oss:20b` by digest. The same model checks the message, plans the search and writes
the summary. No question goes to a model service outside the site.

1. Leave 74 GB free in the site folder after getting the reranker. `install` prints the SHA-256
   of the answer manifest and checks each file as it downloads about 14 GB into `models/api`.
   If it stops, run the same command again. It checks and reuses complete files.
2. The chart starts Ollama in `answer-model` with the site's pinned GPU image. The Pod reads
   the files at `/models` and listens on port 11434. Only the search API can reach
   the service from another Pod. There is no port on the machine, and
   the Pod has no route to download models.
3. After the release, `install` asks one question through the search API Pod. Look for
   `"status": "ready"`, `"processor": "GPU"` and `"num_ctx": 16384`. The check verifies
   the digest, a JSON reply and that the whole model fits on the GPU. If it fails, the release
   is already there. Check the cards and try `install` again.
4. [Test the models](#test-the-models) and try a search with a summary. Use `nvidia-smi`
   to check which card each process uses.

### Memory for this example

These are the requests and limits in the chart for the private site. The card figures are
estimates of use in GB, with no memory reservation or limit on either card.

| Pod | System RAM requested (MiB) | Limit (MiB) | Card memory |
|---|---:|---:|---|
| answer-model | 4,096 | 16,384 | Card 0, about 14 GB, estimated |
| reranker | 4,096 | 20,480 | Card 1, 2.7 GB measured |
| filtered-embedding | 1,024 | 8,192 | CPU |
| opensearch-search | 3,072 | 8,192 | — |
| conversation-api | 1,024 | 2,048 | — |
| session-redis | 64 | 192 | — |
| web | 256 | 512 | — |
| web-nginx | 64 | 64 | — |
| **Running site** | **13,696** | **56,064** | **Two cards** |
| resource-extractor, only when reading files | 512 | 2,048 | — |
| Each extra search API during refresh or an update | 1,024 | 2,048 | — |

With one extra API and the reader, the requests reach 15,232 MiB, so the machine [needs more than 16
GB](install.md#what-you-need). That much is enough only without cards, where the running Pods request
5,504 MiB. A limit is the most that a Pod may take. Without the example requests, Kubernetes reserves
7 cores and all 56,064 MiB. `install --check` shows the requests for your settings.

## Use a service on the internet

With this in the values, a service answers instead of your own answer model:

```yaml
models:
  answer:
    api: openai
    address: https://models.example/v1
    model: the-name-at-the-service
    effort: low
    keySecret: model-key
    provider: Example Models Ltd.
  scope: {use: answer}        # The service checks the subject too.
  reranker: {enabled: false}  # No graphics card, and no AI summary.
```

Without the last two lines, the site also starts our subject model and the reranker, which need
[cards of your own](#use-your-own-card-for-the-reranker).

The service then receives:

- the full text of each message, before anything is masked, even if the search then refuses it. The
  program first makes the spaces and some characters uniform.
- the subject and filters of the search, and of the earlier ones in the same conversation
- an earlier question of the visitor, if the site then asked which dataset was meant
- the date where the visitor is, for a question about a dataset
- public information about datasets: titles, descriptions, lists of files, and passages from files

If the service only does the subject check (`models.scope`, with the same settings), it receives the
message, the subject of the search, and the IDs of datasets that stand in the message. With [agents
of your own](your-own-agents.md), the service of the answer model also receives the message before,
the date, the time and the time zone of the visitor, and what the tools of the agents return.

Visitors have to know that before they ask, so the page **Data and privacy** then names the service
and says what it receives.

<a id="before-a-service-gets-the-questions"></a>If you change to a service, from your own model or
from no model at all, searches that are open at that moment go on. With the next question in such a
search, the service also receives its subjects and filters from before the change. The visitor wrote
them when **Data and privacy** didn't name this service yet. To prevent this, [close the
site](../operations.md#close-the-site-for-a-day) 40 minutes before the change. Each search then has
at most 32 minutes left, because nobody can keep it for longer while the site is closed.

1. Put the key into a file with one line, and the file into a Secret. If you follow [Install the
   site](install.md#store-the-key), you have done this already:

    ```sh
    kubectl -n "$SITE_NAMESPACE" create secret generic model-key \
      --from-file=key="$HOME/model-key.txt"
    ```

2. Give the settings to the site. If `install` made it, write them into its settings file and [start
   `install` again](update-the-site.md#change-a-setting). Otherwise see
   [Change a setting](release.md#change-a-setting).
3. [Test the models](#test-the-models).

Before it changes the site, `install` asks each service samples of what a search asks. The answer
model gets six: a search, a follow-up, the purpose of a message, a translation, a quote and the
choice of a file. If it also writes the summary, that is the seventh. A question model gets the
first one instead. The model for the subject check gets two of its own, and a separate model for the
summary gets one. If the service refuses a sample, `install` stops and says which. A search has
other forms too, and a service can still refuse one of those.

`install` doesn't try the tools of [your own agents](your-own-agents.md). All tools of one agent
stand in one form. Azure takes at most 100 fields in a form, so give these tools fewer than 80
together. A tool with a list may be nested too deeply for Azure. We haven't tried that.

| Setting | Meaning |
|---|---|
| `api` | `openai` for a service that speaks the format of OpenAI's `/chat/completions`. `ollama`, the default, is for the model that this project chose. The search checks its digest, and the address has no `/v1`. |
| `address` | The address of the service without `/chat/completions`, which the search adds. [The table below](#what-we-know-about-each-service) has examples. The key goes along as a bearer token. A query, such as `?api-version=1`, isn't possible. The address needs `https://`, unless it is a private IPv4 address or a service in the cluster. Over `http://`, the key and the questions can be read on the way. |
| `model` | The name of the model there. For Azure, this is the name of your deployment. The model must be able to reply in a JSON schema. |
| `effort` | How long the model may think: `low`, `medium`, or empty if it doesn't know this setting |
| `temperature` | Leave it empty for the temperature 0, with which the same question mostly gets the same answer. Write `none` if the service refuses that. The model then uses its own temperature. An older version doesn't know this setting, so take it out before you go back to one. |
| `keySecret` | The Secret with the entry `key`. Leave it empty if the service needs none. |
| `provider` | Who runs the service, as the page **Data and privacy** shows it to visitors. The chart refuses `openai` without it. For a service on your own machines, write `own`. |

The network rules let the search reach a private IPv4 address only at its port. For a service in the
cluster, they open its whole namespace, so give the models a namespace of their own. For a name on
the internet, they open its port to all public addresses, because Kubernetes can't allow a host by
its name. The embedding always stays in the site.

### What we know about each service

Not every service takes the same request. So the form of a reply leaves out what one of these
services refuses or ignores. It says which fields a reply has. How long a text or a list may be
only stands in the descriptions of the fields, where the model can read it. The search checks these
limits itself. In a summary, a translation or a step of an agent, only the part that breaks a limit
is left out, shortened or corrected. No other reply that breaks one is used.

We read these pages on 29 and 30 December 2026. **Nobody has run a whole search with a paid service
yet.** Only Google and Groq have got the requests of whole searches from us: the purpose of the
question, its plan, the translation and the summary. No service has got a request of an agent. In
our tests, a small program plays the service. It refuses what the documentation of Anthropic and
Azure says, and what Groq refused when we tried it, but it doesn't know every rule of a service. The
addresses are those of the documentation. If the last column says "Nothing", we haven't tried the
address either.

| Service | `address` | What its documentation says | What we have tried |
|---|---|---|---|
| [OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs) | `https://api.openai.com/v1` | It takes a strict form like ours. A model that thinks first can refuse the temperature 0. | Nothing |
| [Azure OpenAI](https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/structured-outputs) | `https://NAME.openai.azure.com/openai/v1` | It takes no limits for texts, numbers and lists in a form, so we send none. A form can have 100 fields and five levels. A model that thinks first can [refuse the temperature 0](https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/reasoning). | Nothing |
| [Anthropic](https://platform.claude.com/docs/en/api/openai-sdk) | `https://api.anthropic.com/v1` | It takes a form only with `strict: true`, as we send it. From Claude 4.7 on, a model refuses a temperature below 1, so write `temperature: none`. It ignores `effort`. From Claude 5 on, it normally thinks first, but the reply doesn't show that. A form can have [no ranges and almost no limits for lists](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules), so we send none. | Nothing |
| [Google](https://aistudio.google.com/docs/openai) | `https://generativelanguage.googleapis.com/v1beta/openai` | It takes `effort`. It [ignores some limits](https://aistudio.google.com/docs/structured-output) in a form, so we send none. | 30 invented questions with `gemini-3.5-flash-lite` and a free account. 5 of 97 calls failed because the service was busy (HTTP 503). |
| [Groq](https://console.groq.com/docs/structured-outputs) | `https://api.groq.com/openai/v1` | `gpt-oss` takes a strict form like ours, the temperature 0 and `effort: low`. | 30 invented questions with `openai/gpt-oss-120b` and a free account. It first refused 12 of them, because a form had an object without fields. We leave such an object out now, and then no call failed. |
| [Mistral](https://docs.mistral.ai/capabilities/completion/) | `https://api.mistral.ai/openai/v1` | It gives this address for the OpenAI format, as a public preview. A model that thinks can [put its thoughts into the reply](https://docs.mistral.ai/inference/conversations/reasoning) in a way that the search can't read. | Nothing |
| [OpenRouter](https://openrouter.ai/docs/guides/features/structured-outputs) | `https://openrouter.ai/api/v1` | It passes the request on, so the rules of the service behind it count too. | Nothing |
| [LiteLLM](https://docs.litellm.ai/docs/completion/drop_params) | [In the cluster](#several-services-behind-one-address), for example `http://litellm.models.svc:4000/v1` | It passes the request on, too. | Nothing |
| [Ollama](https://docs.ollama.com/api/openai-compatibility) | [On your own machine](#use-a-model-on-your-own-ollama), for example `http://ollama.models.svc:11434/v1` | It takes our form and the temperature 0. | A subject check |

### How good the models of two services were

On 30 and 31 December 2026, we asked the search of depositar the same 30 invented questions with
three models. Those of Google and Groq ran with free accounts. Two AI judges, who didn't know which
model wrote a reply, then compared the replies:

| | `gpt-oss:20b` on our own machine | `gemini-3.5-flash-lite` at Google | `openai/gpt-oss-120b` at Groq |
|---|---|---|---|
| Question understood | 28 of 30 | 28 of 30 | 29 of 30 |
| Reply among the best | 15 of 30 | 18 of 30 | 16 of 30 |
| Sentences of the summaries that say more than the record | 7 of 30 | 0 of 24 | 3 of 22 |
| Results after, median | 8.9 s | 10.0 s | 9.3 s |

The first two rows count where both judges agree. An AI agent counted the sentences afterwards, and it
knew the models. Most of these sentences put a word of the question on a dataset that doesn't
have it.

This was one run, except that we asked Groq 12 questions again after the repair. A difference of two or
three can be chance. The search behind the models is the same. For 18 of the 27 questions with
results, all three models led to the same first dataset. So the test shows that both services can do
the work, and not which model is the best for your catalog.
[All numbers](https://github.com/ThreeMonth03/depositarAI/issues/1552) are on GitHub.

### What a service may do with the questions

Read the terms of your service before you open the site. They can be different for a free account.
This is what we read on 30 December 2026:

- **Google** uses the questions and replies of a free account [to improve its
  products](https://aistudio.google.com/docs/terms), and people may read them. It asks you not to
  send personal data. For a paid account, it doesn't use them for this, and keeps them only for a
  limited time, mainly to find misuse. In the European Economic Area, Switzerland and the United
  Kingdom, the rules for paid accounts also apply to free ones.
- **Groq** may [not train models with them](https://console.groq.com/docs/legal/services-agreement)
  unless you allow it. Normally it [doesn't keep them](https://console.groq.com/docs/your-data). To
  examine faults or misuse, it may keep them for up to 30 days. Its setting **Zero Data Retention**
  prevents that. These pages name no difference for a free account.

A visitor can write personal data into a question. So don't use a free account of Google for a site
that is open to others.

### Models that think first

Some models think before they answer, also about a short question. You pay for these tokens too.
A reply can have 4,096 tokens together with the thinking. If a model needs more, its reply is cut
off. The search can use this only if the whole plan is already there. Otherwise it asks for the plan
once more, if there is time. After that, visitors get the same as [without an answer
model](#a-graphics-card-fails-or-is-replaced). A translation or a summary is left out.

## Replace the key of a model service

Write the new key into `~/model-key.txt`, as in [Write the settings](install.md#write-the-settings).
These commands replace the Secret `model-key`. If your `keySecret` has another name, use that one:

```sh
kubectl -n "$SITE_NAMESPACE" create secret generic model-key \
  --from-file=key="$HOME/model-key.txt" --dry-run=client -o yaml |
  kubectl -n "$SITE_NAMESPACE" replace -f - &&
  python3 scripts/depositarai.py install ~/my-site/site.yaml
```

`install` first tests the service with the new key, also if the service is in the cluster.
If it refuses the key, the message names the setting, such as `models.answer.keySecret`, and the
search API goes on with its copy of the old key. Correct the Secret that this setting names then.
Otherwise only the search API restarts.

Then revoke the old key at the service, because the site keeps copies of earlier keys in Secrets of
its namespace. If somebody else may have the old key, revoke it before you begin.

## Use our model for the subject check

We trained [a small model][scope-model] for this check, and our own site uses it. One setting starts
it on your card: `scope: {device: "0"}`. It needs one card from NVIDIA with 5.8 GB of free memory.
On a GTX 1080 Ti, half of the checks took less than 0.22 seconds.

| What it did | 317 messages | 708 harder messages |
|---|---|---|
| Asks for data, but was refused | 0 of 168 | 17 of 530 |
| About something else, but passed | 3 of 72 | 10 of 138 |
| Unsafe, but passed | 2 of 77 | 3 of 40 |

No person checked the labels of the harder messages, and we have no record of who labelled the
others. The training had only two kinds of unsafe messages: requests for private data, and tricks to
get a secret. So this is no general safety filter. [Its page][scope-model] says what else it gets
wrong.

**We haven't tried these steps on a machine that was set up with `install`,** because our own site
hands out its cards in another way.

1. Prepare the card with [steps 1 and 2 for the reranker](#use-your-own-card-for-the-reranker).
   For a first `install`, leave 66 GB free in the folder of the site.
2. Change the settings of your site. This is the whole part `models` with a service for the
   questions, and one new line at the end of the part `requests`:

    ```yaml
    models:
      answer:
        api: openai
        address: https://models.example/v1
        model: name-of-the-model
        keySecret: model-key
        provider: Example Ltd.
      scope: {device: "0"}
      reranker: {enabled: false}

    requests:
      scope-model: {cpu: 500m, memory: 4Gi}
      # The other lines stay as they are.
    ```

3. [Start `install` again](install.md#start-the-installation). It downloads 5.2 GB into
   `models/api`, and checks the SHA-256 of the file. After the release, it asks the model one
   question. **It worked if** you see `"status": "ready"` and `"processor": "GPU"`.

If the answer model runs on your own cards too, `install` gets both. To go back, write
`scope: {use: answer}` again.

[scope-model]: https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b

## Let the answer model do the subject check

A model of its own checks whether a message asks for data. Without a card for it, the answer model
can do this alone:

```yaml
models:
  scope: {use: answer}
```

The answer model judges every message anyway, so this costs no extra call. A refused message can
still be searched with one click, except for one about private persons, harm or secrets. If the
answer model gives no usable reply, nothing is searched, and the page asks the visitor to try again.
Nobody has measured how well this works without a model of its own. [The test of the
models](#test-the-models) gives a first impression.

## Let a small model read the questions

Before each search, a model finds the topic of the question, and says what each year, place and
format in it is for. Usually the answer model does this. We trained a small model for only this
step, so that the results come sooner:

| In one test of our own | Answer model, `gpt-oss:20b` | Small model |
|---|---|---|
| Right plans for 204 messages | 142 | 143 |
| Half of the plans took less than | 3.1 seconds | 0.57 seconds |

The plans are about as good. But the two models fail on different messages, so some searches will
give other results than before.

**The small model reads only first questions,** also the one after **New search**. A follow-up such
as "only CSV" still goes to the answer model, which reads these better. On January 2, 2027, each
model planned the same 140 messages of 45 conversations, and two AI judges read the replies that
differed. For 83 later messages, one judge found 18 good replies with the small model and 32 with
the answer model, and the other judge 21 and 31. For 25 first ones, both found 22 and 19. This was
one test with AI judges, but [an earlier
one](https://github.com/ThreeMonth03/depositarAI-research/blob/main/reports/question-reader.md#decision)
had the same weak point.

**Don't use it**

- **to keep questions from a service.** The answer model still gets each question in full, because
  it also judges, translates and answers.
- **without a graphics card.** We haven't tried it on the CPU.
- **on a card that is nearly full.** The small model needs 4.1 GB of free memory.
- **with another [`country`](another-ckan-site.md) than Taiwan.** The request then has other
  examples, and we haven't tested the model with them.

**It can share the card of the reranker, but check the memory first.** The reranker needs 2.7 GB
beside it, and no check before the release says whether both fit. If they don't, a part of the small
model runs on the CPU, or the reranker can't start. Our site has both on one card, and they used at
most 6.5 GiB of it on January 2, 2027.

**We haven't tried these steps on a machine that was set up with `install`,** because our own site
hands out its cards in another way.

1. Prepare the card with [steps 1 and 2 for the reranker](#use-your-own-card-for-the-reranker), and
   look at its free memory with `nvidia-smi`. For a first `install`, leave 7 GB more free in the
   folder of the site than without this model. That is 67 GB if a service does the rest, and 86 GB
   with all our models. If you use `make release`, [get the file of the
   model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#question-model),
   too.
2. Add one line to the part `models` of `site.yaml` and one to `requests`. Every other model that
   uses a card also needs its `device` there, because Kubernetes doesn't count cards that you name:

    ```yaml
    models:
      question: {api: ollama, device: "1"}
      # The other lines stay as they are.

    requests:
      question-model: {cpu: 500m, memory: 4Gi}
      # The other lines stay as they are.
    ```

    Without the second line, Kubernetes keeps 16 GB of the machine's memory free for this model.

3. [Start `install` again](install.md#start-the-installation). With `--check`, it names the models
   that share a card. Without it, it downloads 6.2 GB into `models/api`, checks the SHA-256 of the
   file, and keeps the catalog. After the release, it asks the model one question. **It worked if**
   you see `"status": "ready"` and `"processor": "GPU"`. With `CPU+GPU`, the memory isn't enough.
   The site already uses the small model then, so go back as shown below.
4. [Test the models](#test-the-models).

**If the small model is slow, away or writes nonsense,** the answer model doesn't step in. A first
question usually gets a [plain search](../architecture.md#from-a-question-to-a-list). If the subject
check had refused it, nothing is searched, and the page may ask to try again. Follow-ups work as
always, because they don't need the small model.

**To go back,** delete both lines, and start `install` again. With `make release`, set
`models.question` to `null` instead, because the site [keeps its
settings](release.md#change-a-setting). The catalog stays as it is, and so does the file of the
model. An older version refuses both lines. With `make release`, the one under `requests` stays, so
[go back by hand](release-by-hand.md#go-back-by-hand) to such a version.

**On an Ollama that you already run,** [add our
model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#question-model)
there, and give its `address` without `/v1` instead of `device`. You don't need the line under
`requests`. `install` then asks the model for one plan before it changes the site.

**Another model** can do this step too, if it runs on your own machines and speaks the format of
OpenAI. It takes the settings [from above](#use-a-service-on-the-internet), but `provider` must be
`own`, because the page **Data and privacy** doesn't name this model:

```yaml
models:
  question:
    api: openai
    address: http://small-model.models.svc/v1
    model: the-name-there
    provider: own
```

## Take another model for the summary

The answer model also writes the AI summary. With `models.summary`, a service of its own writes it,
for example a larger model:

```yaml
models:
  summary:
    api: openai
    address: https://models.example/v1
    model: the-name-of-a-larger-model
    keySecret: summary-model-key
    provider: Example Models Ltd.
```

It takes the settings of the table above. Its key needs a [Secret](install.md#write-the-settings) of
its own, here with the name `summary-model-key`. The chart starts no model for it, so it always
needs `api: openai` and an address, also for [a model on your own
Ollama](#use-a-model-on-your-own-ollama).
The service receives the full text of the question, or the subject of the search with a place that
the visitor named. It also receives public information about up to five datasets, including passages
from their files. If it isn't your own service, the page **Data and privacy** names it and says what
it gets.

If your site runs an older version, bring it to this one first, and add `summary` in a second
release. A page that is still open from the older version doesn't know this entry, and can say that
no question goes to an outside service.

## Choose r07 for the embedding

[r07](https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2)
is the embedding after our own training. **We don't use it ourselves:** in our whole search, it was
slightly worse, perhaps by chance. Alone, it found datasets better in our test, but not with
questions in English. So [compare both
models](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#compare-two-embedding-models)
with questions about your own datasets first.

It runs on the CPU like the other one, and one setting chooses it:

```yaml
identity: {embeddingManifest: 4069ae9b7c907a15b61f04f33491804583c546d81fd829720114b02ae2a2ad20}
```

`install` doesn't download this file, and a site that already runs must make its index anew. [Use
r07 instead](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#use-r07-instead)
has the steps.

## Models at the same address

Requests to models at the same host and port wait in one line. Otherwise they would wait inside the
server, where the search can't give each visitor a fair turn. `aiConcurrency.answer_slots` says how
many of them run at once, one by default. If the server can work on two, set `answer_slots` and
`answer_ollama_parallel` to 2. Use the same host name in each entry, because the search can't know
that two names lead to the same server.

## Use a model on your own Ollama

If you already run [Ollama](https://docs.ollama.com/) on your own network, give its address here.
For a new server, [use the chart's Ollama](#use-two-cards-in-one-machine).

```yaml
models:
  answer:
    api: openai
    address: http://ollama.models.svc:11434/v1
    model: gpt-oss:20b
    effort: low
    provider: own
  scope: {use: answer}
```

The address is that of a service in the cluster, as here, or the private IPv4 address of a machine.
`gpt-oss:20b` is the answer model of our own site. It needs [a large card or
two](#choose-the-card-or-the-cpu). We have tried the `/v1` of Ollama only with a subject check, so
[test the models](#test-the-models).

- `own` is a promise to your visitors: this service runs on your own machines and passes no question
  on. The chart accepts it only with one of these two kinds of address.
- Set `OLLAMA_CONTEXT_LENGTH` to 16,384 in that Ollama. Its default can be 4,096 tokens, which is
  enough only for a subject check.
- Ollama asks nobody for a key, so there is no `keySecret`. Let only the search API reach it.

`models.reranker.address` is for our own reranker image on another machine, for example
`http://reranker.models.svc:8001`. With an address, the search uses the
time limits of a card, even if the other machine uses its CPU.

## Use your own card for the reranker

With the reranker, your site shows an AI summary. A service or your own Ollama still answers the
questions. The reranker needs one card from NVIDIA with 2.7 GB of free memory. We haven't tried
these steps on a machine that was set up with `install`, because our own site hands out its cards in
another way. So we name no versions for Ubuntu, and the check in step 2 shows whether yours work.

1. Install the driver with [NVIDIA's
   guide](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/). Take a version that
   still supports your card. Then do the part **Installation** in the guide for the
   [container toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
   You don't need its part **Configuration**, because k3s finds the toolkit itself. **Go on only
   if** the first command shows `CUDA Version: 12.6` or higher, for the reranker, and the second one
   lists your cards. The number after `GPU` is the `device` in step 4:

    ```sh
    nvidia-smi
    nvidia-smi -L
    ```

    The image of the reranker contains CUDA 12.6, and we run it on the GTX 1080 Ti. A card so new that
    it needs a later CUDA doesn't work with it.

    For a language model on a card of the GTX 10 series or older, [Ollama needs driver 570 or
    newer](https://docs.ollama.com/gpu).

2. Restart k3s, because it looks for this toolkit [only when it
   starts](https://docs.k3s.io/advanced). Then let a small Pod list the cards. It gets them in the
   same way as our models. **Go on only if** you see the cards of step 1 again:

    ```sh
    sudo systemctl restart k3s
    image=$(sed -n 's/^ *image: //p' ~/depositarAI/deploy/k3s/gpu/device-plugin.yaml)
    kubectl run card-check --rm -i --restart=Never --image="$image" \
      --env=NVIDIA_VISIBLE_DEVICES=all --env=NVIDIA_DRIVER_CAPABILITIES=compute,utility \
      --overrides='{"spec": {"runtimeClassName": "nvidia"}}' --command -- nvidia-smi -L
    ```

3. Download the files of the reranker into the folder `models/reranker` in the folder of your site,
   for example `/srv/depositarai/models/reranker`. You can do this before the first `install` too.
   The command is under **Reranker** in the file
   [`deploy/models/README.md`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#reranker)
   of your checkout.

4. Change the settings of your site. This is the whole part `models` with a service for the
   questions:

    ```yaml
    models:
      answer:
        api: openai
        address: https://models.example/v1
        model: name-of-the-model
        keySecret: model-key
        provider: Example Ltd.
      scope: {use: answer}
      reranker: {enabled: true, device: "0"}
    ```

    Then add this line at the end of the part `requests`. Without it, Kubernetes keeps 20 GB of
    memory free for the reranker, which never starts on a smaller machine:

    ```yaml
      reranker: {cpu: 500m, memory: 4Gi}
    ```

5. [Start `install` again](install.md#start-the-installation), and search for a
   dataset that you know. **It worked if** an AI summary stands above the results. If there is none,
   look whether the Pod `reranker` runs, and at its log:

    ```sh
    kubectl -n "$SITE_NAMESPACE" get pods
    kubectl -n "$SITE_NAMESPACE" logs deployment/reranker --tail=50
    ```

[The test of the models](#test-the-models) leaves out the reranker. Don't apply the files in
`deploy/k3s/gpu/` to the cluster. They are for our own site with its four cards, and they forbid
cards that you name yourself.

## Test the models

This command sends eight invented questions through the whole search, beside an empty catalog. Run
it before you open the site, and after each change of a model:

```sh
kubectl -n "$SITE_NAMESPACE" exec service/conversation-api -- \
  python -m depositarai.operations.shared.check_models
```

For each question you see whether the reply was right, the time, the calls and the tokens. At the end
stands `Good enough to open the site` or `Not good enough to open the site`. One wrong reply of eight
is allowed. The line before it, `Subject check`, says how many messages this check refused or let
through by mistake.

The nightly refresh starts a second search API with another name, such as
`conversation-api-0123456789abcdef`. If the first one is gone, `kubectl -n "$SITE_NAMESPACE" get
deployments` shows the name for its logs. In the test, `service/conversation-api` stays right.

The test finds a model that can't do the work. It doesn't measure how good the results are, and it
leaves out the reranker. With a limited account, `--question 1` asks only one question, with 4 or 5
calls, and `--pause 60` waits a minute between two questions.

## How much quota a search needs

| Model | Calls for each search |
|---|---|
| Answer model | 4. One more if the search quotes files, or two if it also translates the question for them. One more if the site asks [for a second plan](../reference/questions.md#without-a-usable-answer) |
| Subject check | 1, or 2 before it refuses a question. None with `use: answer`. |
| Question model, if you set one | For a first question 1, or 2 with a second plan. The answer model then needs one less, and none for a second plan. For a follow-up none. |
| Model for the summary, if you set one | 1. The answer model then needs one less. |

A free account often allows about a hundred calls a day and a few thousand tokens a minute, for
example at [Groq](https://console.groq.com/docs/rate-limits). If one service does all of it, a search
takes 4 or 5 calls, so that is enough for this test, but only for about 20 searches a day. A public
site needs a paid account, with a limit for the cost that you set at the service. The
[quotas of the public entry](../reference/limits.md#quotas) keep single visitors from using it up.

In [the test with 30 questions](#how-good-the-models-of-two-services-were), all calls for one question
together took this many tokens:

| Model | Median | Largest |
|---|---|---|
| `gpt-oss:20b` on our own machine | 4,115 | 6,195 |
| `gemini-3.5-flash-lite` at Google, for the 25 questions without a failed call | 3,604 | 5,293 |
| `openai/gpt-oss-120b` at Groq | 4,375 | 6,726 |

More than 90 percent of them are for what the search sends, because the replies are short. The
summaries got no passages from files in this test, so a search with passages takes more. Another
question can take more, too.

The first `install` needs 6 calls for the answer model, or 7 if it also writes the summary. So does
each change of its settings or its key. With a question model, one of them goes to it instead. Some
services count the 4,096 tokens that a reply may have in advance, so each of these calls can take up
to 6,000 tokens of a limit per minute. If the service then says to wait for up to a minute,
`install` does so, once for each question.

A search doesn't repeat a call that failed. If the service says how long to wait, no search calls it
before that, or for one hour at most.

## Choose the card or the CPU

`device` says where a model runs that the chart starts itself:

| `device` | Meaning |
|---|---|
| empty | For the embedding, the CPU. For the others, the [GPU plug-in](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#hand-out-the-graphics-cards) chooses two cards for the answer model and one for each of the others. With all our models, that takes four cards, or five with the question model. With fewer, name them. It also needs the `depositarai-nvidia` RuntimeClass and both node labels `depositarai-gpu-handoff` and `depositarai-gpu-product` set to `approved`. |
| `"0"`, `"1,2"`, `GPU-…` | The cards with these numbers or names, as `nvidia-smi -L` lists them. Several models can share one. |
| `"2,3"` for the reranker | [One copy on each of the two cards](#use-a-second-copy-of-the-reranker). |
| `all` | All cards. For the reranker, this works only on a machine with one card. |
| `cpu` | No card. The reranker is [slow there](#the-reranker-on-the-cpu). For a search, the answer model and the subject check are too slow there, so in this machine they need a card. |

With named cards, Kubernetes doesn't count who uses which. So name them for every model that uses
one, and check yourself that the memory is enough. If Kubernetes hands out the cards and another Pod
has one, the release doesn't start. You learn that only after `install` has made the catalog.

| Model | Memory on a card | On the CPU |
|---|---|---|
| Subject check | 5.8 GB | About 6 GB, a guess. With four cores of a Xeon E5-2620 v4, half of the messages took more than 52 seconds, but a search waits only 30. |
| Answer model | Up to 7.2 GB on each of two cards. On one card about 14 GB, a guess. | 14.7 GB. On four cores of a Core i7-7700K, a search with a summary took over 100 seconds, so it is too slow. |
| Reranker | 2.7 GB, in 16 bits | 5.6 GB, in 32 bits. On the same processor, 20 datasets took 33 seconds. With very long descriptions, the results keep the order of the index. |
| Question model | 4.1 GB | We haven't tried it. |
| Embedding | Its file has 0.3 GB. We haven't tried a card, and don't know whether its vectors are the same there. | The normal place |

What isn't called a guess was measured, on GTX 1080 Ti cards. Together the first three need about
23 GB. We haven't tried them on one card with 24 GB. `limits` changes the most CPU and memory that a
model may use.

## Use a second copy of the reranker

A search sorts up to 40 datasets, in parts of at most 20 in one language. With two cards for the
reranker, a copy on each takes the next part. This example is for a machine with four cards:

```yaml
models:
  answer: {device: "0,1"}
  scope: {use: answer}
  reranker: {device: "2,3"}
```

Name both cards by number, or both by UUID. The second copy needs 2.7 GB on its card. It also
reserves as much memory of the machine as the first one: 4,096 MiB with the
[requests of the example](#memory-for-this-example), and 20,480 MiB without them.

- **Speed:** on our site, 40 datasets took 2.5 seconds instead of 4.7. These are the medians of 100
  searches on two GTX 1080 Ti cards, on January 2, 2027. Every search had the same order as with one
  copy. A search with a single part isn't faster.
- **A copy fails:** the other one does its part too. If the time is too short for that, the results
  keep the order of the index, and there is no summary.
- **A copy hangs:** until its Pod is no longer ready, the same happens to each search that gives it
  a part, as with a single copy.

A site with a single card runs one copy, because a second one there would only take its turns with
the first.

## The reranker on the CPU

The reranker works without a card, but slowly. On four cores of a Core i7-7700K, 20 datasets of
about 300 tokens each took 33 seconds. With 512 tokens, the most that it reads of one, the time
wasn't enough.

Follow [steps 3 to 5](#use-your-own-card-for-the-reranker) with `device: cpu` in step 4, and leave
out the line for `requests`. The chart then reserves 6 GiB of memory, because the model needs 5.6 GB
on the CPU.

The reranker uses one thread for each core of the processor, but not more than
`limits.reranker.cpu` rounded up. A second thread on the same core made it slower. It reads one
passage at a time, up to 20 datasets or 20 passages from files. It gets up to 60 seconds for
datasets instead of 8, leaving 5 seconds for the reply. If the rest looks too slow, the search keeps
the index order. For passages from files it gets at most 12 seconds.

By default, one search runs at a time, and others wait at most 30 seconds
before a first question can get a [plain search](../architecture.md#from-a-question-to-a-list).

## Do without the reranker

`models.reranker.enabled: false` turns off the reranker. The chart ignores its `device` and
`address`. The results keep the order of the index, and none is marked as a weak match.
We haven't measured how much worse the results are.

There is also no AI summary, because only datasets that the reranker found relevant get into one.
`models.summary` then has no effect: the installer doesn't test that service, and the site doesn't
get its key.

## Several services behind one address

[LiteLLM](https://docs.litellm.ai/docs/simple_proxy) gives several vendors one address in the format
of OpenAI. You need it only if you want to change between them, or to set a limit for the cost in one
place. Run it only inside the cluster, with the newest version pinned by its digest and without its
admin page. It doesn't start without a key of its own, `LITELLM_MASTER_KEY`. Put the same key into
the Secret that `keySecret` names. The keys of the vendors stay with LiteLLM. As `model`, write the
`model_name` from the settings of LiteLLM, and as `provider` the vendors, not LiteLLM and never
`own`. Set `num_retries: 0`, because each new try uses quota, and `drop_params: true`, because not
every vendor knows `effort`.

## A graphics card fails or is replaced

We haven't tried this with a broken card. `nvidia-smi -L` doesn't list such a card any more, and the
Pods that use it don't get ready. What visitors notice depends on the model:

| Model on this card | What visitors get | Until the new card is there |
|---|---|---|
| Reranker | The results in the order of the index, and no summary. With [a second copy](#use-a-second-copy-of-the-reranker), usually only a longer wait | [Do without it](#do-without-the-reranker) |
| Answer model | A plain search for a first question. If you have a [question model](#let-a-small-model-read-the-questions), this search has its filters, but its topic isn't translated. A follow-up works only if it changes nothing but the filters. With `scope: {use: answer}`, no results at all | [Use a service](#use-a-service-on-the-internet), or [search without a language model](#search-without-a-language-model) |
| Question model | A plain search for a first question. Follow-ups work [as always](#let-a-small-model-read-the-questions). | [Go back to the answer model](#let-a-small-model-read-the-questions) |
| Subject check | No results, only a message that the search doesn't work | [Let the answer model do it](#let-the-answer-model-do-the-subject-check) |

When you change the card:

1. The machine must be off for it. So do what comes [before](visitor-data.md#after-a-time-offline)
   and [after a restart](recovery.md#after-a-restart-of-the-machine).
2. Look at the names and numbers with `nvidia-smi -L`. They can change, also those of the other
   cards. If one in your settings is different now, change its `device`, and [start `install`
   again](install.md#start-the-installation) or [release the setting](release.md#change-a-setting).
3. [Test the models](#test-the-models), and search for a dataset that you know. If the reranker runs
   on this card, the search must have an AI summary again.

## What the licences ask

These are the models that our commands download, and the three that this project trained further:

| Model | Made by | Licence | What you must show |
|---|---|---|---|
| gpt-oss-20b, the answer model | OpenAI | [Apache 2.0](https://huggingface.co/openai/gpt-oss-20b/blob/main/LICENSE) | Nothing |
| Llama Nemotron Rerank 1B v2, the reranker | NVIDIA, from Llama 3.2 by Meta | [OpenMDW 1.1](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/blob/828765652b05bd439c9789d2a6d093db1caa1443/LICENSE) and the [Llama 3.2 Community License](https://www.llama.com/llama3_2/license/) | [Built with Llama](#built-with-llama) |
| EmbeddingGemma 2, 270M, the embedding | Google. The file is from ggml-org. | [Apache 2.0](https://ai.google.dev/gemma/docs/gemma_4_license) | Nothing. Google asks you to keep to its [list of prohibited uses](https://ai.google.dev/gemma/prohibited_use_policy). |
| Gemma 4 26B, for missing entries | Google | [Apache 2.0](https://ai.google.dev/gemma/docs/gemma_4_license) | Nothing |
| [Our subject check](https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b) | depositarAI, from Ministral 3 8B by Mistral AI | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) | Nothing |
| [Our question model](https://huggingface.co/threemonth03/depositarai-question-reader-nemotron-3.5-bolt-e4b) | depositarAI, from [Nemotron 3.5 Bolt E4B](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-BF16) by NVIDIA, which comes from Gemma 4 by Google | [OpenMDW 1.1](https://openmdw.ai/license/1-1/) and [Apache 2.0](https://ai.google.dev/gemma/docs/gemma_4_license) | Nothing |
| [r07](https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2), another embedding | depositarAI, from EmbeddingGemma 2 by Google | [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) | Nothing |

If you give one of these files to somebody else, add the text of its licence and its notices. If you
have changed the file, Apache 2.0 also asks you to say so.

### Built with Llama

NVIDIA made the reranker from Llama 3.2. Every site that uses it has these duties:

- **Show the words "Built with Llama"** on the site, on a page about it, or in its documentation,
  where they are easy to see. For our own site, they stand beside [its
  models](../architecture.md#the-models).
- **Keep to the [Acceptable Use Policy](https://www.llama.com/llama3_2/use-policy)** of Llama 3.2.
- **If you give the files to somebody else,** add the Llama licence and a text file `Notice` with
  this line:

    > Llama 3.2 is licensed under the Llama 3.2 Community License, Copyright © Meta Platforms, Inc.
    > All Rights Reserved.

- **If you train a model with the reranker or with its results,** and others can use that model, its
  name must begin with "Llama".

## If something goes wrong

The log of the search API names the reason once, for example `answer model: the service refused the
key (HTTP 401)`. The test shows it after `Why:`.

| What you see | What to do |
|---|---|
| `refused the key` | [Replace the key](#replace-the-key-of-a-model-service). |
| `refused the model or the form of the request` | Look up the name of the model, and whether it can reply in a JSON schema. A model can also refuse our temperature 0. `install` tries that and tells you. |
| `cut off` | The model thinks too long, or the service allows fewer tokens than the 4,096 that we ask for. Try a lower `effort`, raise that limit, or take another model. |
| `has no quota left` | Raise the limit at the service. Until then, visitors get a plain search. If the model that does the subject check is the one without quota, they get no results, only a message that the search doesn't work at the moment. If it is the model for the summary, they get the results without a summary. |
| `has no such address or model`, `doesn't reply in the OpenAI format` | Compare the address with [the table](#what-we-know-about-each-service), and look up the name of the model. |
| `the model refused to answer` | This can happen with a single question. If the test shows it, take another model. |
| No reason, but `no usable reply` | The model is too slow or broke off its reply. Try a lower `effort`. |
| The chart refuses the values | It names the setting and what it expects. |
