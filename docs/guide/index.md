# depositar AI handbook

depositar AI finds public datasets for you. You write what data you need in your own
words, in Chinese or English. It lists the datasets that fit, sums up what they contain,
and links to the page of each one. The datasets come from
[depositar](https://data.depositar.io), a public catalog of research data.

![The page after a search for historical maps and old photos of Tainan, with a summary, filters and the first dataset](images/results.png)

The search page is in Chinese here. **English** at the top changes its language.

**There is no public search page yet.** The site still runs as a private test. You can
[open it on your own machine](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#look-at-it-in-five-minutes)
in five minutes, with a few invented datasets.

## How you search

1. Write a topic, such as "Find samples of urban tree inventories."
2. Look at the datasets that it lists. Write "CSV only" or "Change the year to 2024" to
   narrow the search.
3. Open a dataset. Its page on depositar has the files and says how you may use them.

[Search datasets](using-search.md) explains the rest.

## What it can and can't do

- **It searches mainly descriptions, not the files themselves.** It knows the title, the
  text, the publisher and the file formats of each dataset. For some datasets it also knows
  the column names of a CSV file or a part of a PDF, and then it names the file. Ask what is
  in a dataset on the page, and it quotes these texts.
- **It doesn't calculate.** To compare numbers or to look up a row, open the file yourself.
- **You can't come back to a search later.** After 30 minutes, or when you load the page
  again, you start over. So save the links that you need.

## Find the right page

| You want to | Page |
| --- | --- |
| Find data, narrow a search, and read the results | [Search datasets](using-search.md) |
| Run a site of your own | [Install the site](operations/install.md) |
| Look after a site that runs | [Look after the site](operations.md) |
| Understand the parts of the system, and why it is built like this | [Architecture](architecture.md) |
| Find your way through the code, if you know FastAPI | [Reading the code](reading-the-code.md) |
| Change the code or this handbook | [Development](development.md) |

depositar AI is an independent project, and depositar doesn't run or endorse it. The code
is [on GitHub](https://github.com/ThreeMonth03/depositarAI). There you can also
[ask a question or report a bug](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml).
It has [no licence yet](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#licence),
so you can read the code, but you may not reuse it.
