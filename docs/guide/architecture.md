# How it works

This page follows one question from the search box to the results. It also says where the
question goes, where the data comes from, and which parts a site has.

<a id="what-happens-when-someone-searches"></a>
<a id="the-turn"></a>

## From a question to a list

Suppose that somebody writes:

> Find river water quality in Taipei City for 2024, CSV only

1. **The site checks that this is a search for data.** Two models read the sentence. The answer
   model can overrule an uncertain refusal, but the plan must then confirm the search. If the
   plan fails, the refusal stands, unless the answer model had seen a question about data. Then the
   page asks to try again. The planner can also refuse a search on its own.
   A smaller site leaves the first check to one model.
2. **It takes the sentence apart.** A program finds the parts that can be a filter: years, places,
   formats, and names of publishers in the catalog. Here these are "2024", "Taipei City" and "CSV".
   A large language model, the answer model, then says what each part is for, and what the topic is.
   Here, the year and the format are required, and data from Taipei should come first. For a first
   question, a site can let [a small
   model](operations/models.md#let-a-small-model-read-the-questions) do this step, as ours does.
3. **It translates the topic.** Many datasets are described only in Chinese or only in
   English. So the site looks for "river water quality" and also for its Chinese name.
4. **It searches in two ways.** One search looks for the same words. The other compares the
   meaning, so it also finds a dataset about "monitoring of streams". Both leave out datasets
   that clearly don't fit the filters, for example one that ended in 2019. The two lists become
   one, and a dataset that is near the top of both comes first.
5. **It puts the best ones in a better order.** Another model, the reranker, compares the search
   words or their translation with each of up to 40 datasets. This is more exact than the search
   before, but too slow for the whole catalog. On the CPU it reads up to 20. A site can also
   leave this step out. Then it has no summary either, because only datasets that fit well get into
   one.
6. **It shows the list,** which has up to ten datasets, and up to twenty after **Show more
   results** or if you choose a place under **Place**. Those that clearly fit come first, and the
   weaker ones are behind a button. If a dataset doesn't say which years it covers, it stays in the
   list, with a note that nobody can tell whether it fits.

A follow-up such as "change the year to 2022" goes the same way, but changes only one filter.

You can also ask for a number, for example "How many datasets have a CSV file?" The
program counts in the whole catalog and gives two numbers, one for datasets that match and one for
those where it can't tell. For air quality, the title and description together must contain both
words, or either field must contain the Chinese translation, 「空氣品質」. Put “air quality” in
quotation marks to require the words together in one field. The answer names the words it used.
In a new search you can also ask which publisher has the most datasets, or which years they cover.

After a search, "How many of these have a CSV file?" adds CSV to the topic and filters for the
count. The answer gives the number and lists the datasets. If the site can't list them, your
present list stays. If it can't apply a condition, it says so.

There are two exceptions:

- **Many people ask at once.** The site answers one question at a time, unless its operator
  allows more, and three more can wait. If the line is full or you wait 30 seconds, the subject
  model checks your first question alone. If the question is fine, you get a plain search by words
  and meaning, without filters or a summary. A count question gets a list here, too. Otherwise you
  see the usual explanation or help. For a follow-up, the page keeps your results and filters, and
  tries again up to three times. A site without a separate subject model says that it is busy, for
  a first question too.
- **Somebody writes about hurting themselves.** Then the site doesn't search. It shows a fixed
  text with telephone numbers for help, which no model has written.

## How the summary is made

The page shows the list first and usually asks for the summary automatically. The operator
can make it wait until you press **Generate AI summary**. If the site is busy, you may have
to ask again.

The answer model gets up to five datasets that fit well, at most two from the same publisher. It
chooses up to three of them and describes each in a few words. The program adds the title, the
years and the formats from the catalog, so these always agree with the list. It also checks the
description. It drops it for links or contact details and may cut it short at an unsupported
number, format or name.

On depositar, if only your question names Chiayi, the site drops an explanation that puts the
data there. It checks Taiwanese place names and keeps the title, years and formats. A town
or the county shown on the card can support a county name.

But the program can't check whether the description is right. So each sentence has a number that
leads to its dataset. Look there before you rely on it.

If you ask what is inside a dataset, the model writes nothing at all. The program looks for
passages that may fit, the model only says which of them do, and the page shows these word for
word.

## Where your question goes

**It goes to the models that the operator of the site has chosen.** On our own site, all of them run
on its own machine, and no other company gets a question. The example settings for a new site name
[a service on the internet](operations/models.md#use-a-service-on-the-internet)
instead. This service then gets the full text of each question, before anything is masked, and the
site's page **Data and privacy** names it. No other company counts the visitors.

The page in your browser talks only to the website server. It can't reach the search or the
models, because the network of a site lets each part talk only to the parts that it needs. Before
the first search, your browser solves a short puzzle. This keeps out programs that would search
thousands of times.

[What happens to your question](using-search.md#what-happens-to-your-question) says what the
site keeps, for how long, and who can read it.

## Where the data comes from

The site doesn't search depositar itself, but a copy of its descriptions. It makes a new copy
once a day, so you find a new dataset on the next day. A dataset that was deleted or made
private usually disappears sooner, because the site asks for that every hour.

A search never opens the files. For some datasets, we have read the names of the columns in a
CSV file or the beginning of a PDF file beforehand, and the search uses these words too.

The new copy is made next to the old one. Only when it is complete and checked do the searches
move over, so nobody notices the change. If many datasets are suddenly missing, the site keeps
the old copy until its operator has checked the reason.

## The parts of a site

![A question goes from the browser through the entry and the website server to the search API, which uses the models and the search index. The nightly refresh fills the index from depositar.](images/how-it-works.svg)

| Part | What it does |
| --- | --- |
| Entry | Checks that the browser has solved the puzzle, and limits the questions of each visitor and network |
| Website server | Keeps your search until it expires and gives the page only what is public |
| Search API | Does the steps above |
| Models | Up to six, each in a program of its own |
| Search index | OpenSearch, an open-source search engine. It finds descriptions by their words and meaning. |
| Nightly refresh | Makes the new copy of the catalog |

All of this runs in k3s, a small version of Kubernetes, on one machine. Only the models can also run
elsewhere: the settings can name a service on the internet, which then gets each question. A Helm
chart, a package for Kubernetes, installs it. [Is it for you?](is-it-for-you.md#what-it-needs) says
how big the machine is.

## The models

Our own site uses these. The operator of another site can choose others:

| Task | Model | Made by | Licence |
| --- | --- | --- | --- |
| Is this a search for data? | Ministral 3 8B, which we trained further for this question | Mistral AI | [Apache 2.0](https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b) |
| Question model: say what each part of a first question is for | Nemotron 3.5 Bolt E4B, which we trained further for this step | NVIDIA | [OpenMDW 1.1 and Apache 2.0](https://huggingface.co/threemonth03/depositarai-question-reader-nemotron-3.5-bolt-e4b) |
| Answer model: give a second opinion, read follow-ups, translate, summarize | gpt-oss-20b | OpenAI | [Apache 2.0](https://huggingface.co/openai/gpt-oss-20b/blob/main/LICENSE) |
| Compare the meaning | EmbeddingGemma 2, 270M | Google | [Apache 2.0](https://huggingface.co/google/embeddinggemma-2) |
| Reranker | Llama Nemotron Rerank 1B v2 | NVIDIA | [OpenMDW 1.1](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/blob/828765652b05bd439c9789d2a6d093db1caa1443/LICENSE) and the [Llama terms](https://huggingface.co/nvidia/llama-nemotron-rerank-1b-v2/blob/828765652b05bd439c9789d2a6d093db1caa1443/README.md#licenseterms-of-use). Built with Llama. |

We don't use models that were made by Chinese developers or built on their weights. The models
aren't part of the repository. [Get the model files](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md)
says where each one comes from, and [What the licences
ask](operations/models.md#what-the-licences-ask) what a site must show.

## Why it is built this way

This section is for developers.

- **All models can run on the site's own machine,** so that no question has to go to somebody
  else. That is why our site has graphics cards.
- **A model can't invent a filter,** because a program finds the years, places and formats in the
  sentence. The model only decides what each of them is for. It can still misread the sentence,
  so the page always shows which filters it used.
- **A server stands between the page and the search API**, because the API needs a key, and
  anybody could read a key in the page. The server also remembers the search, so that a page
  can't send filters that nobody chose.
- **There is no database.** The catalog is in the search index, and active ordinary
  searches are in Redis, a small store for such things. There are no accounts yet that would
  need more.
- **The servers use Django and not FastAPI**, because accounts may come later, and Django has
  them built in. Pydantic describes the messages between the two servers, so each format is
  written down only once.
- **The page uses a few fixed addresses (REST) and not GraphQL.** There is only one page that
  asks, and a search is expensive. With fixed addresses, the entry can count each search.

## Read on

- [Follow the same question through the code](reading-the-code.md)
- [Every field of a request and a reply](reference/api.md)
- [Which part has which password, and which parts can talk to each other](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#passwords-and-network-rules)
- [Look after a site](operations.md)
