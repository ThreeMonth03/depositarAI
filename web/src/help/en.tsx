import { inUnit } from "../duration";
import { Limit, SearchDuration, Table, Value } from "../page-parts";
import { linkToSearch } from "../search/question-link";
import type { HelpFacts } from "./facts";
import { address, choiceTexts, wholeUnits } from "./facts";

export const labels = { find: "Find data", catalog: "Full catalog" };

// Only a browser knows the address that the link needs.
export const usage = (example?: string, literal?: boolean) => ({
  id: "usage",
  heading: "Find data",
  content: (
    <>
      {literal ? (
        <p>Type a topic{example ? ", for example:" : "."}</p>
      ) : (
        <p>
          Type what you are looking for. The topic, the period, the place and
          the file format can all go into one sentence
          {example ? ", for example:" : "."}
        </p>
      )}
      {example && (
        <p className="page-example">
          <strong>{example}</strong>
          <a href={linkToSearch(example)} target="_blank" rel="noopener">
            Use this example
          </a>
        </p>
      )}
      {literal ? (
        <p>
          Above the results, you can choose a period or draw an area on the map.
          A new search clears them. This site doesn’t translate your words and
          doesn’t answer questions.
        </p>
      ) : (
        <p>
          The site recognizes the conditions in your sentence. It also
          translates the topic, so an English question finds datasets that are
          described in Chinese. When you see the results, you can add a
          condition, such as “Only show 2022”, or use the filter bar above them.
          To change the topic, select “New search”.
        </p>
      )}
      <p>
        Select the title of a dataset to open its source page. If it has files,
        you can download them there.
      </p>
    </>
  ),
});

export const conditions = (usesTaiwan: boolean, clock?: string) => ({
  id: "conditions",
  heading: "Write conditions",
  content: (
    <>
      <Table
        head={["Condition", "Examples"]}
        rows={[
          ["Period", "2010 to 2015, since 2020, last year"],
          ...(usesTaiwan
            ? [["Place", "Yilan County, near Hualien, northern Taiwan"]]
            : []),
          ["Format", "CSV only, CSV or JSON, no PDF"],
          ...choiceTexts.en.examples,
        ]}
      />
      <p>
        The period is the time that the data describes, not the day when it was
        uploaded. “Last year” is counted from{" "}
        {clock ? <Value name="clock">{clock}</Value> : "today"}. Convert a lunar
        date to the Gregorian calendar first.
      </p>
      {usesTaiwan && (
        <p>
          If you name a county or city, its datasets come first, but others stay
          in the list. To see only local data, write “only Yilan County”. “Near”
          works with the counties and cities of Taiwan. For a district or
          township, write its full Chinese name, as in “near{" "}
          <span lang="zh-Hant">淡水區</span>”. You can also use some English
          spellings, such as “near Tamsui District” or “near Danshui”. For a
          place outside Taiwan, the site looks for its name in the descriptions.
        </p>
      )}
      <p>
        “For commercial use” finds datasets with an open licence. Many datasets
        name no licence, and a single file can have terms of its own. Read them
        on the source page before you use the data.
      </p>
      <p>
        In the filter bar, you can also filter by {choiceTexts.en.names}, or
        draw an area on the map. If the catalog has no data for a filter, its
        button is missing. The site can’t leave out a place, and it can’t
        measure a distance from one
        {usesTaiwan && ", as in “within 5 km of Hualien”"}.
      </p>
    </>
  ),
});

export const noResults = (site: string, literal?: boolean) => ({
  id: "no-results",
  heading: "If nothing fits",
  content: (
    <>
      <p>
        Use fewer conditions, or a broader word. If “chlorophyll a” finds
        nothing, try “water quality”.
      </p>
      <p>
        A dataset marked “Unconfirmed: time” may still be what you need. Its
        publisher gave no dates, or none that are exact enough to decide. Open
        the source page to check. Other conditions can have the same mark.
      </p>
      <p data-promise="searches-only-this-catalog">
        The site searches only the public datasets on {site}. It reads their
        titles and descriptions, and the column names or the beginning of some
        files.
        {!literal &&
          " So you can ask “Where is there data on water temperature?”, but not “How warm was the water yesterday?”"}
      </p>
    </>
  ),
});

export const contents = {
  id: "contents",
  heading: "Ask what is in a dataset",
  content: (
    <>
      <p>
        When you see the results, you can ask what a dataset contains, for
        example “Does number 2 record water temperature, and how was it
        measured?” The site answers with quotes from the files and links to each
        file.
      </p>
      <p data-promise="files-read-in-part">
        It has read only the beginning of some PDF files and the column names of
        some CSV files. If it finds no answer, the file may still have one, so
        open the file to be sure.
      </p>
    </>
  ),
};

export const summary = {
  id: "summary",
  heading: "How far to trust the AI summary",
  content: (
    <>
      <p data-promise="summary-can-be-wrong">
        The AI summary can be incomplete or wrong. Before you cite a dataset,
        rely on its source page.
      </p>
      <p>
        An AI model writes the summary from the titles, descriptions, tags and
        file names in the catalog. For some files it also gets the column names
        or a short passage, but never the whole file. The number after each
        sentence leads to the dataset below, so that you can check it.
      </p>
      <p>
        Some sites write the summary only when you ask for it. If you want one,
        select “Generate AI summary” above the results.
      </p>
    </>
  ),
};

export const results = (literal?: boolean) => ({
  id: "results",
  heading: "Download and share",
  content: (
    <>
      <p>
        Select “Download results list” to save it as CSV or JSON. It includes
        the collapsed results. “Cite” beside a dataset saves a file for programs
        that manage references, such as Zotero.
      </p>
      {literal ? (
        <p>
          “Copy link” shares the words that you searched for, without your
          filters.
        </p>
      ) : (
        <p>
          “Copy link” shares your first question. “Copy current search” turns
          your topic and filters into a new question. Check it before copying.
          The page names any filters it leaves out. Whoever opens the link can
          edit the question before sending it. Their results may differ.
        </p>
      )}
    </>
  ),
});

export const searchLimits = (allowance: HelpFacts["allowance"]) => ({
  id: "limits",
  heading: "Limits",
  content: (
    <>
      <p>
        <SearchDuration /> It can have up to <Limit name="searchQuestions" />{" "}
        questions, and each changed filter counts as one. After a reload, you
        can run an earlier search again, which also counts as a question.
        Download the list if you want to keep it.
      </p>
      {allowance && (
        <p>
          <Value name="allowance">
            Each visitor can ask up to {allowance.turns} questions every{" "}
            {period(allowance.seconds)}
          </Value>
          . Changed filters and “Load more results” count as well.
        </p>
      )}
    </>
  ),
});

/** "every hour" for one hour, and "every 2 hours" for two. */
function period(seconds: number) {
  const { amount, unit } = wholeUnits(seconds);
  return amount === 1 ? unit : inUnit("en", amount, unit);
}

export const catalog = (site: string) => ({
  id: "catalog",
  heading: "Full catalog",
  content: (
    <>
      <p>
        The full catalog describes every public dataset on {site}. Use it for
        statistics, or to compare many datasets at once. It is updated every
        day, and you download it as one compressed file.
      </p>
      <p>
        Give the three links below to an AI tool such as Claude Code or Codex,
        and ask your question, for example “Which organizations publish the most
        water quality data?” If you know SQL, you can also query the file
        yourself.
      </p>
      <ul>
        <li>
          <a href={address.catalog}>Download the catalog (SQLite)</a>
        </li>
        <li>
          <a href={address.program} download>
            Download the search program (Python)
          </a>
        </li>
        <li>
          <a href={address.skill} target="_blank" rel="noopener">
            Instructions for AI tools
          </a>
        </li>
      </ul>
      <p>
        To share the catalog, use its{" "}
        <a href={address.page} target="_blank" rel="noopener">
          download page
        </a>
        .
      </p>
      <h3>What is in the catalog</h3>
      <p>
        For each dataset, the catalog has the title, the description, the
        publisher and the list of files. It also has the column names of some
        CSV files and the beginning of some PDF files. The data files themselves
        are not included.
      </p>
      <h3>Names and corrections</h3>
      <p data-promise="catalog-without-contacts">
        We have removed contact persons, email addresses and the phone numbers
        that we recognized. Names in descriptions and documents stay, because
        authors are part of the data.
      </p>
      <p>
        To correct or remove something, contact the publisher of the dataset.
        When it has changed on {site}, the next update changes the catalog as
        well.
      </p>
    </>
  ),
});
