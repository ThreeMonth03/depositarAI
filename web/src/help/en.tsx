import { inUnit } from "../duration";
import {
  ExampleLink,
  Limit,
  SearchDuration,
  Table,
  Value,
} from "../page-parts";
import type { HelpFacts } from "./facts";
import { address, choiceTexts, largestUnit } from "./facts";

export const labels = { find: "Find data", catalog: "Download full catalog" };

// Only a browser knows the address that the link needs.
export const usage = ({ example, literal, hasSearch }: HelpFacts) => ({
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
      <ExampleLink question={example} hasSearch={hasSearch} />
      {literal ? (
        <p>
          Above the results, you can choose a period or draw an area on the map.
          A new search clears them. This site doesn’t translate your words and
          doesn’t answer questions.
        </p>
      ) : (
        <p>
          The site recognizes the filters in your sentence. It also translates
          the topic, so an English question finds datasets that are described in
          Chinese. When you see the results, you can add a filter, such as “Only
          show 2022”, or use the filters above them. To change the topic, select
          “New search”.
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
  heading: "Filters in your question",
  content: (
    <>
      <Table
        head={["Filter", "Examples"]}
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
        Above the results, you can also filter by {choiceTexts.en.names}, or
        draw an area on the map. If the map can’t load, enter the coordinates of
        the area instead. The site can’t leave out a place, and it can’t measure
        a distance from a place name
        {usesTaiwan &&
          ", as in “within 5 km of Hualien”. Write the coordinates instead, as in “within 5 km of 25.05, 121.5”"}
        .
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
        Use fewer filters, or a broader word. If “chlorophyll a” finds nothing,
        try “water quality”.
      </p>
      <p>
        Some datasets say “No dates given, so we can’t tell whether it has data
        from 2022.” They may still be what you need, so open the source page to
        check. A dataset can say the same about its place or its format.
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
        measured?” The site shows what the catalog says about it. If the files
        say more, it also quotes them and links to each file.
      </p>
      <p>
        You can also ask about the dataset itself, for example “Who published
        number 2, and when was it updated?” This answer comes from the catalog.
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
        If “Generate AI summary” stands above the results, select it to get the
        summary.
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
        Select “Download and share” to save the list as CSV or JSON, or its
        citations as RIS. The collapsed results are included. “Download
        citation”, under “Details” in a result, saves only that one, as JSON.
        Programs that manage references, such as Zotero, read both. Neither has
        the year of publication, so look it up on the source page.
      </p>
      {literal ? (
        <p>
          “Copy link to this search” in the same menu shares the words that you
          searched for, without your filters.
        </p>
      ) : (
        <p>
          “Copy link to this search” in the same menu turns your topic and
          filters into one question. The page then names the question and any
          filters it leaves out. Whoever opens the link can edit the question
          before sending it. Their results may differ.
        </p>
      )}
    </>
  ),
});

export const page = {
  id: "page",
  heading: "Use this page",
  content: (
    <Table
      head={["What you want", "How"]}
      rows={[
        [
          "Return to an earlier list",
          "Scroll up and select “Earlier results”. “Go back to this search” searches again and counts as one question. It also works after a reload. After “New search”, the earlier lists are gone.",
        ],
        [
          "Share a search",
          "Select “Download and share”, then “Copy link to this search”. The address in your browser doesn’t contain your search.",
        ],
        ["Save the list", "Select “Download and share”, then CSV or JSON."],
        [
          "Print",
          "Use your browser’s print function. Collapsed results aren’t printed, so select “Show more” first.",
        ],
        [
          "Make the text larger",
          "Use your browser’s zoom, for example with Ctrl and +, or ⌘ and + on a Mac.",
        ],
        [
          "Work without a network",
          "The site doesn’t work without a network. Download or print the list first.",
        ],
      ]}
    />
  ),
};

export const terms = (literal?: boolean) => ({
  id: "terms",
  heading: "Cost and licences",
  content: (
    <>
      <p>Searching is free, and you don’t need an account.</p>
      <p>
        {!literal &&
          "“For commercial use” finds datasets with an open licence. "}
        Many datasets name no licence, and a single file can have terms of its
        own. Read them on the source page before you use the data.
      </p>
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
          . Changed filters and “Show more results” count as well.
        </p>
      )}
    </>
  ),
});

/** "every hour" for one hour, and "every 2 hours" for two. */
function period(seconds: number) {
  const { amount, unit } = largestUnit(seconds);
  return amount === 1 ? unit : inUnit("en", amount, unit);
}

export const catalog = (site: string) => ({
  id: "catalog",
  heading: "Download full catalog",
  content: (
    <>
      <p>
        The full catalog describes the datasets of {site} that you can search
        here. Use it for statistics, or to compare many datasets at once. You
        download it as one compressed file. When the catalog changes, the site
        writes a new file, usually at night.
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
          <a href={address.skill}>Instructions for AI tools</a>
        </li>
      </ul>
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
