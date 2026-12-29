import type { datasets as chinese } from "../locale-zh-tw/datasets";

export const datasets: typeof chinese = {
  csvExcerpt: "CSV field preview",
  fileExcerpt: "File excerpt",
  sourceField: {
    title: "Source: Title",
    description: "Source: Description",
    publisher: "Source: Publisher",
    period: "Source: Period",
    place: "Source: Place",
    format: "Source: Format",
    filename: "Source: File name",
    column: "Source: Column names",
    excerpt: "Source: File excerpt",
  },
  columnPosition: (name, position) => `${name} (Column ${String(position)})`,
  csvColumns: (n) => `${String(n)} ${n === 1 ? "column" : "columns"}`,
  namesShown: (n, partial) =>
    `${partial ? "Only " : ""}${String(n)} ${n === 1 ? "name" : "names"} shown`,
  showColumns: (shown, total) =>
    total === undefined
      ? `Show ${String(shown)} column ${shown === 1 ? "name" : "names"}`
      : shown === total
        ? `Show all columns (${String(total)})`
        : `Show ${String(shown)} of ${String(total)} columns`,
  readCsv: "How to read this file",
  csvSeparators: { ",": "comma", ";": "semicolon", "\t": "tab" },
  csvSettings: ({ separator, line, heading, position, big5, tentative }) => {
    const settings = [
      big5 && "Big5 encoding",
      separator && `a ${separator} as separator`,
    ].filter(Boolean);
    const maybe = tentative ? "probably " : "";
    const use = settings.length
      ? `${tentative ? "Try to import" : "Import"} it with ` +
        `${settings.join(" and ")}. `
      : "";
    return (
      `The column names are ${maybe}on line ${String(line)} of the file. ` +
      (position
        ? `“${heading}” is ${maybe}column ${String(position)}. `
        : `One of them is “${heading}”. `) +
      `${use}Codes that start with zero should be imported as text.` +
      (tentative ? "" : " The code below reads the file as data.csv.")
    );
  },
  csvRows: (count) =>
    `First ${count} rows, with the expected number of columns:`,
  csvHeadingCheck: "The column name differs from the card (card, file):",
  csvReadError:
    "The file can’t be read this way. Check that it is the file from the catalog.",
  csvWidthError:
    "The file has another number of columns than the catalog says.",
  csvShortError: "The file has fewer than two rows of data.",
  copyCode: (language) => `Copy ${language}`,
  codeCopied: "Copied",
  copyCodeByHand: "Copying failed. Select the code and copy it yourself.",
  csvExcerptLabel: "CSV field preview",
  matchingColumn: "Matching column: ",
  matchingColumns: (names) =>
    `Matching ${names.length === 1 ? "column" : "columns"}: ${names.join(", ")}`,
  fittingFile: "Matching file: ",
  fittingColumns: (names) =>
    `, ${names.length === 1 ? "column" : "columns"}: ${names.join(", ")}`,
  columnNames: "Column names: ",
  noLicence: "No licence listed",
  publisherPage: "Publisher’s page",
  publisherPageOf: (name) => `Publisher’s page: ${name}`,
  ownLicence: (text) => `Licence: ${text}`,
  fileCount: (count) =>
    `${String(count)}\u00a0${count === 1 ? "file" : "files"}`,
  resultFiles: "Files",
  datasetInfo: "Dataset information",
  comparison: {
    add: "Add to comparison",
    remove: "Remove from comparison",
    count: (count) => `${String(count)} of 3 selected`,
    more: "Add one more to compare",
    full: "You can compare up to 3",
    view: (count) => `Compare these ${String(count)}`,
    title: "Compare datasets",
    back: "Back to results",
    unknown: "Unknown",
    different: (fields) => `Different: ${fields}. `,
    incomplete: (fields) => `Missing information: ${fields}.`,
    allSame: "All displayed values match.",
    period: "Period",
    sharedPeriod: "Shared period",
    commonDays: { label: "Days in common", none: "No day in common" },
    commonMonths: { label: "Months in common", none: "No month in common" },
    commonYears: { label: "Years in common", none: "No year in common" },
    missingPeriod: (names) => `No confirmed period for ${names}`,
    rowMeaning: "What one row means",
    invalidDate: "Update date couldn’t be read",
    noCsv: "No CSV listed",
    shared: "Column names shared with other datasets",
    noShared: "No shared column names in the preview",
    repeated:
      "Some columns have the same name, or names that differ only in capital letters.",
    version: "Version",
    identifier: "Dataset ID",
    save: "Download comparison (.txt)",
    notes: "My notes",
    saved: "Time of this download",
    noPreview: "No column preview",
    updated: "Updated in the catalog",
    scroll: "Scroll sideways to see all three datasets.",
  },
  unlinkedFiles: "Files without a link",
  unnamedFile: "Unnamed file",
  descriptionCheck: "Description check",
  descriptionCheckOf: (title) =>
    `Description check: ${title} (opens in a new tab)`,
  fileVersion: (date) => `File version ${date}`,
  checkedDetail: "Shows what we read in the file",
  cardDetails: "Details",
  labelled: (label, text) => `${label}: ${text}`,
  withNote: (text, note) => `${text} (${note})`,
  yearsInNames: "Years in file names",
  namesMention: (years) => `File names mention ${years}`,
  inferredLanguage: (label) => `${label} (inferred)`,
  duplicates: (count) =>
    `${String(count)} duplicate ${count === 1 ? "dataset" : "datasets"}`,
  openFileSource: "View source file",
  viewDataset: "View dataset",
  untitledDataset: "Untitled dataset",
  timeRelation: {
    covers: "covers your period",
    inside: "within your period",
    partial: "partial overlap",
  },
  formatReason: {
    archive: (format, declared) => `${format} · the catalog says ${declared}`,
    conflict: (format, declared) =>
      `The catalog says ${declared}, the link suggests ${format}`,
    read: (format) => `Read as ${format}`,
  },
  areaMore: (first, total) =>
    `${first.join(", ")} and ${String(total - first.length)}\u00a0more`,
  mappedArea: "Mapped area",
  showCoverage: "Show on a map",
  countiesTouched: "Counties touched",
  coverageUnavailable: "The map couldn’t load.",
  placeRelation: {
    town: "overlaps your area",
    nearby: "near your area",
    county_only: "county only",
    outside: "outside your area",
  },
  areaSource: {
    files: "from coordinates in the files",
    text: "from the title, the description or the tags",
  },
  fromTitle: "from the title",
  inferredSuffix: (names) =>
    names.length
      ? ` (includes inferred: ${names.join(", ")})`
      : " (includes inferred)",
  processStep: "How it was made",
  summarySources: {
    remarks: "From dataset notes: ",
    resource_description: "From the resource description: ",
    archived_extract: "From file contents: ",
  },
  namesOfFiles: "Files: ",
  fromFile: (name) => `About ${name}: `,
};
