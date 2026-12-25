import type { ReactNode } from "react";

import { Limit, Table, Value } from "../page-parts";
import { siteHref } from "../site-chrome";
import { english as ofAgents } from "./agents";
import { english as browser } from "./browser";
import { consent as consents } from "./consent";
import type { Facts, Service } from "./facts";
import { atEntry, counted, ifShared, onlyForAgents, providers } from "./facts";
import type { Texts } from "./outline";
import type { Work } from "./parts";
import {
  DeletionOnRequest,
  Details,
  List,
  Mail,
  monitoringPeriods,
  NoSharing,
  OutsideInShort,
  Period,
  SentOutside,
  SharedDays,
} from "./parts";

const logFileLink = (text: string) => <a href="#source-logs">{text}</a>;

const operator = ({ name, email }: { name: string; email: string }) => ({
  id: "essentials",
  heading: "Who runs this site",
  content: (
    <p data-promise="operator">
      This site is run by {name}. If you have a question about your data or your
      privacy, write to <Mail address={email} />.
    </p>
  ),
});

const records = (facts: Facts) => ({
  id: "records",
  heading: "Search records",
  content: (
    <>
      {account(facts.keepsAddresses)}
      {maskedInShort(facts.keepsOriginals)}
      <p>
        While a search is active, the server also holds the original words of
        your question. They expire after <Limit name="searchMinutes" />.
      </p>
      {ofAgents.answers(facts)}
      <p data-promise="distress-left-out">
        When the site recognizes that you write about hurting yourself, it keeps
        no search record of that message. It can miss this. If it can’t tell, it
        still keeps a record, but without the words of your message.
      </p>
    </>
  ),
});

function account(keepsAddresses: Facts["keepsAddresses"]) {
  const recorded =
    "We record your questions, the filters that you change, what happened to the AI summary, the datasets that you open and your feedback, in order to improve the search.";
  if (keepsAddresses === false)
    return (
      <p data-promise="records-without-account">
        {recorded} These records contain no account and no IP address.
      </p>
    );
  return (
    <p data-promise="records-can-lead-to-address">
      {recorded}
      {keepsAddresses && (
        <>
          {" "}
          These records contain no account, but the connection logs can lead
          from them to an IP address. See{" "}
          <a href="#connection">IP address and cookies</a>.
        </>
      )}
    </p>
  );
}

function maskedInShort(keepsOriginals: Facts["keepsOriginals"]) {
  if (keepsOriginals === false)
    return (
      <p data-promise="masked-before-saving">
        Before we save them, we mask email addresses, phone numbers and Taiwan
        national ID numbers in their usual forms. Nothing else is masked, so
        please don’t enter names or street addresses.
      </p>
    );
  return (
    <p data-promise="originals-kept">
      {keepsOriginals &&
        "We also keep the original words of your questions, without masking anything. "}
      Please don’t enter names, addresses, phone numbers or other personal data.
    </p>
  );
}

const deletion = (facts: Facts) => ({
  id: "deletion",
  heading: "How long we keep them",
  content: (
    <>
      <p data-promise="deleted-when-over">
        {keptFor(facts)} Only the people who maintain the site and its servers
        can read them.
        {facts.days !== null && (
          <>
            {" "}
            The services that write the records also keep a copy in their log
            files, which have no fixed age limit. See{" "}
            {logFileLink("Log files of the services")}.
          </>
        )}
      </p>
      <DeletionOnRequest
        facts={facts}
        reason="Because the records contain no account and no IP address, we usually can’t confirm which of them are yours. For this reason, we don’t normally delete single records. "
        request={(address) => (
          <>
            If your question contains something that identifies you, you can
            write to {address} and ask us to delete it. Please give the words of
            the question and the approximate time. We will tell you within 30
            days whether we delete it.
          </>
        )}
      />
      {facts.features.sharing && (
        <p data-promise="shared-record-can-go">
          If you agree to “Help improve search”, we also save the original words
          of that search
          {facts.sharing && (
            <>
              , for up to <SharedDays days={facts.sharing.days} />
            </>
          )}
          . You can ask us to delete this record.
        </p>
      )}
    </>
  ),
});

function keptFor({ days, operator: contact }: Facts) {
  if (days)
    return (
      <>
        We keep the records for <Period of="questions" days={days.questions} />,
        and then they are deleted automatically.
      </>
    );
  if (days === null)
    return (
      <>
        The records stay only with the service that wrote them.{" "}
        {logFileLink("Log files of the services")} has the rules for them.
      </>
    );
  return (
    <>
      {unknownPeriod(contact)} The records are deleted automatically when their
      time is over.
    </>
  );
}

const unknown = (what: string, contact: Facts["operator"]) => (
  <Value name="unknown">
    We can’t show {what} at the moment. Please reload the page later
    {contact && ", or write to us"}.
  </Value>
);

const unknownPeriod = (contact: Facts["operator"]) =>
  unknown("this period", contact);

const unknownService = ({ operator: contact }: Pick<Facts, "operator">) =>
  unknown("whether questions are sent to an outside AI service", contact);

const connection = (facts: Facts) => ({
  id: "connection",
  heading: "IP address and cookies",
  content: (
    <>
      {addressUse(facts)}
      <p data-promise="cookies-only-for-access">
        Cookies are used only to keep out automated programs and count
        questions. They last for <Limit name="passHours" /> at most.
      </p>
    </>
  ),
});

function addressUse({ keepsAddresses, days }: Facts) {
  if (keepsAddresses === false)
    return (
      <p data-promise="address-not-kept">
        The site uses your IP address for a short time, to keep out automated
        programs, count questions and prevent abuse. The connection logs don’t
        contain the address, only a code that is calculated from it.
      </p>
    );
  return (
    <p data-promise="address-kept">
      The site uses your IP address to keep out automated programs, count
      questions and prevent abuse.
      {keepsAddresses && (
        <>
          {" "}
          The connection logs also keep the address, the version of your browser
          and the ID of the request
          {days && (
            <>
              {" "}
              for <Period of="access" days={days.access} />
            </>
          )}
          .{" "}
          {days === null && (
            <>{logFileLink("Log files of the services")} says for how long. </>
          )}
          The search records have the same ID, so during this time a search can
          be traced back to an IP address.
        </>
      )}
    </p>
  );
}

const processing = (facts: Facts) => ({
  id: "processing",
  heading: "Where the data is processed",
  content:
    facts.services === null ? (
      <p data-promise="no-outside-service">
        {ofAgents.allHere(facts)}
        The site has no advertising and uses no third-party analytics service.
      </p>
    ) : (
      <>
        {!facts.modelsKnown && (
          <p data-promise="outside-service-unknown">
            {unknownService(facts)} Until then, please don’t enter personal
            data.
          </p>
        )}
        {facts.services && outsideInShort(facts.services, facts)}
        <p data-promise="no-advertising">
          The site has no advertising and uses no third-party analytics service.
        </p>
      </>
    ),
});

const titleOf = (services: Facts["services"]) =>
  ofAgents.outside(services).replace("o", "O");

const named = (services: Service[]) => providers(services).join(" and ");

const outsideInShort = (services: Service[], facts: Facts) => (
  <>
    <OutsideInShort {...facts} services={services} words={outside} />
    <p data-promise="outside-service-rules">
      The question isn’t masked first, so please don’t enter personal data.{" "}
      {rulesOf(services)} See <a href="#ai-services">{titleOf(services)}</a>.
    </p>
  </>
);

const forQuestions = {
  gets: "the original words of your question, the subject and the filters of your search",
  sent: "The original words of your question; the subject, filters and listed titles of your current search, and the subjects of the searches before it; public information about the datasets found, including parts of their files",
};
const outside = {
  search: "The search runs on servers that we manage. ",
  searchAndSummary:
    "The search and the AI summary run on servers that we manage. ",
  inShort: (provider: string, { use, gets }: Work) =>
    `The site also uses the AI service of ${provider} to ${use}. This service gets ${gets}, and public information about datasets.`,
  agents: ofAgents.service,
  works: {
    answer: {
      ...forQuestions,
      use: "understand your question and to write the AI summary",
      purpose: "Understanding your question and writing the AI summary",
    },
    question: {
      ...forQuestions,
      use: "understand your question",
      purpose: "Understanding your question",
    },
    summary: {
      use: "write the AI summary",
      gets: "the original words of your question, or the subject and filters of your search",
      purpose: "Writing the AI summary",
      sent: "The original words of your question, or the subject and filters of your search so far; public information about the datasets found, including parts of their files",
    },
    scope: {
      use: "check whether your question is about data",
      gets: "the original words of your question, the subject of your search",
      purpose: "Checking whether your question is about data",
      sent: "The original words of your question; the subject of your search so far; public information about datasets",
    },
  },
};

const rulesOf = (services: Service[]) =>
  `The rules of ${named(services)} decide how this content is used there and how long it is kept.`;

function sharing(facts: Facts) {
  const consent = consents.en(facts.operator?.name);
  return {
    id: "test-records",
    heading: "Share a record of a search",
    content: (
      <>
        <NoSharing reason={facts.sharing?.unavailable} />
        <p>
          The results alone often don’t show which step went wrong. If you like,
          you can share everything that happened in one search and help us
          improve the site. Your results are the same whether you share or not.
        </p>
        <p>{consent.purpose}</p>
        <p>{consent.contents}</p>
        <p data-promise="ordinary-record-anyway">
          Whether you opt in or not, the site keeps its ordinary{" "}
          <a href="#records">records of searches</a>.
        </p>
        {facts.services && (
          <p data-promise="sent-outside-anyway">
            In both cases, your questions{" "}
            {onlyForAgents(facts.services) ? "can be" : "are"} sent to{" "}
            <a href="#ai-services">{ofAgents.outside(facts.services)}</a>. If a
            record is withdrawn or deleted here, that deletes nothing there.
          </p>
        )}
        <h3>How to share</h3>
        <p>
          If you see “Help improve search” at the top of the search page, open
          it before you start a search, read the notice and decide whether to
          opt in. Your choice applies only to the next search.
        </p>
        {facts.features.public_entry && (
          <p data-promise="one-shared-search">
            Visitors on the same network, such as a school or a company, can
            share one search every <Limit name="sharingHours" /> between them.
            The limit is counted with a code for the network, apart from the
            records.
          </p>
        )}
        <h3>How long we keep the record</h3>
        <p data-promise="shared-record-deleted-when-over">
          {facts.sharing ? (
            <>
              We keep the record for up to{" "}
              <SharedDays days={facts.sharing.days} /> from the moment when its
              first part is saved, and then it is deleted automatically.
            </>
          ) : (
            "The retention period and the contact address can’t be shown at the moment. Please reload the page later."
          )}
        </p>
        <h3>Withdraw and delete</h3>
        <p data-promise="delete-while-active">
          While the search is active, open “Sharing is on” at the top of the
          page and select “Stop sharing and delete this record”. The site stops
          recording and deletes what it has saved. The page then says whether
          the record is deleted.
        </p>
        {facts.operator ? (
          <p data-promise="delete-by-mail">
            If the search has expired or is no longer on the page, email the
            record ID to <Mail address={facts.operator.email} />, and we will
            delete the record. The ID is shown in the same place, so please note
            it down after your first question.
          </p>
        ) : (
          <p data-promise="delete-without-address">
            If the search has expired or is no longer on the page, give the
            record ID to whoever runs this site and ask them to delete the
            record. The ID is shown in the same place, so please note it down
            after your first question.
          </p>
        )}
        <h3>What the record includes</h3>
        <List items={consent.included} />
        <h3>Not added separately to the record</h3>
        <List items={consent.leftOut} />
        <h3>Where the record is stored</h3>
        <p>
          The records are in a private folder on the server, apart from all
          others. By default, it holds up to <Limit name="sharedRecords" />{" "}
          searches. While the recording service is running, it regularly deletes
          the records that have expired.
        </p>
      </>
    ),
  };
}

const allData = (facts: Facts) => ({
  id: "all-data",
  heading: "All data at a glance",
  content: (
    <>
      <p>
        This table lists all data that the site processes. The fields and the
        way we handle them follow below the table.{" "}
        {facts.days === undefined && unknownPeriod(facts.operator)}
      </p>
      <Table
        head={["Data", "Kept for", "Who can see it"]}
        rows={dataRows(facts)}
      />
      <p data-promise="deleted-early">
        {facts.days === null
          ? "The search records and connection logs stay only with the service that wrote them."
          : `If storage runs low, older search records${facts.accessKept ? ", connection logs" : ""} and statistics are deleted earlier. A second copy of the search records${facts.accessKept ? " and connection logs" : ""} stays with the service that wrote it.`}{" "}
        {logFileLink("Log files of the services")} has the rules for{" "}
        {facts.days === null ? "them" : "this copy"}.
      </p>
    </>
  ),
});

function dataRows(facts: Facts): ReactNode[][] {
  const kept = monitoringPeriods(
    facts,
    <>see {logFileLink("Log files of the services")}</>,
    "can’t be shown at the moment",
  );
  const maintainers = "Maintainers and designated incident responders";
  const watchers = "Maintainers with access to the monitoring";
  return [
    [
      <a href="#search-events">Searches, clicks and feedback</a>,
      kept("questions"),
      "People who maintain the site and its servers",
    ],
    [
      <a href="#sessions">The active search</a>,
      <Limit name="searchMinutes" />,
      "You, and maintainers with access to the storage of the server",
    ],
    ...(facts.services === null ? [] : [sentRow(facts)]),
    [
      <a href="#search-links">Links to a search</a>,
      "Not kept on the site",
      "Whoever has the link",
    ],
    ...ifShared(facts, [
      <a href="#test-records">Shared records of a search</a>,
      facts.sharing ? (
        <SharedDays days={facts.sharing.days} />
      ) : (
        "can’t be shown at the moment"
      ),
      "Maintainers with permission",
    ]),
    ...(facts.features.public_entry ? [] : [browser.row]),
    ...atEntry(facts, [
      <a href="#cookies">Human check and cookies</a>,
      <>
        <Limit name="passHours" /> at most
      </>,
      "You, and maintainers who manage the server",
    ]),
    ...atEntry(facts, [
      <a href="#quotas">Number of questions</a>,
      "Until the counting period ends",
      "Maintainers with access to the counters",
    ]),
    [<a href="#access-logs">Connection logs</a>, kept("access"), maintainers],
    ...atEntry(facts, [
      <a href="#abuse-audit">Abuse and temporary blocks</a>,
      <>
        Counters <Limit name="abuseCountMinutes" /> at most, logs{" "}
        {kept("access")}
      </>,
      maintainers,
    ]),
    ...counted<ReactNode[]>(
      facts,
      [
        <a href="#metrics">Usage and performance statistics</a>,
        kept("metrics"),
        watchers,
      ],
      [
        <a href="#country-counts">Country or region counts</a>,
        facts.countsCountries === undefined
          ? "if the site counts them, can’t be shown at the moment"
          : kept("metrics"),
        watchers,
      ],
    ),
  ];
}

function sentRow({ services, modelsKnown }: Facts): ReactNode[] {
  const hidden = "if any is sent, can’t be shown at the moment";
  const rest = modelsKnown ? "" : "; others can’t be shown at the moment";
  return [
    <a href="#ai-services">Content sent to {ofAgents.outside(services)}</a>,
    services ? `Decided by ${named(services)}${rest}` : hidden,
    services ? `${named(services)}${rest}` : hidden,
  ];
}

const searchEvents = ({ keepsOriginals, days }: Facts) => ({
  id: "search-events",
  heading: "Searches, clicks and feedback",
  content: (
    <>
      <p>
        The site adds a record each time you ask a question, change a filter,
        open a result or give feedback. It also records each request for a
        pending AI summary, even if you stop sharing your search.
      </p>
      {masked(keepsOriginals)}
      <Details label="What is recorded, and where">
        <Table
          head={["When", "What is recorded"]}
          rows={[
            [
              "You ask a question or change a filter",
              "The time; whether you typed or changed a filter; the masked question and the filters that were applied; whether the question was in scope, and whether you chose to search anyway; how the site handled it, and why; the datasets that were listed, their order and the number of relevant results; the time for each step and for all of them; how often the site asked each model, how long it waited and why it asked again for a search plan; the outcome, its reason and the HTTP status code; the IDs of the request, the search and the turn",
            ],
            [
              "The page requests a pending AI summary",
              <span data-promise="summary-record">
                The request, search and turn IDs link the summary to your search.
                The site records the outcome and counts, by reason, how many
                sentences it kept, replaced with dataset facts or dropped.
              </span>,
            ],
            [
              "You open a result or give feedback",
              "The time; whether you opened a result, rated the answer as helpful or not, or marked a result as irrelevant; the IDs of the request, the search and the turn; the dataset and its rank; your earlier choice, if you changed your feedback",
            ],
          ]}
        />
        <p>
          A record is written to the {logFileLink("log files of the services")}
          {days !== null &&
            " first, and then kept in Loki, a private log system"}
          {days && (
            <>
              , for <Period of="questions" days={days.questions} exact />
            </>
          )}
          . Records that could not be written are only counted.
        </p>
      </Details>
    </>
  ),
});

function masked(keepsOriginals: Facts["keepsOriginals"]) {
  const formats =
    "Text in a question or filter that looks like an email address, a phone number or a Taiwan national ID number is masked first";
  if (keepsOriginals === false)
    return (
      <p data-promise="only-masked-kept">
        {formats}, and only the masked version is kept. Other text isn’t masked
        and may still identify you. “Key points” says which questions are not
        kept.
      </p>
    );
  return (
    <p data-promise="masked-and-original-kept">
      {formats}
      {keepsOriginals &&
        ", but the site also keeps the original words of the question"}
      . The records may still identify you. “Key points” says which questions
      are not kept.
    </p>
  );
}

const activeSearch = ({ features }: Facts) => ({
  id: "sessions",
  heading: "The active search",
  content: (
    <>
      <p>
        The server holds your current filters, the results, its latest reply and
        the original words of your latest search, so that you can go on asking
        and get your results back after a lost connection. If you ask about one
        dataset, it may hold that question too.
      </p>
      <p>
        So that you can return to earlier results, it also holds the topics,
        filters and translations of your last searches, at most five. “New
        search” clears them
        {features.sharing && ", and so does deleting a shared record"}.
      </p>
      <p data-promise="search-expires">
        It holds them for <Limit name="searchMinutes" /> from your first
        question. A finished reply is held for up to{" "}
        <Limit name="replyMinutes" />, and never longer than the search.
      </p>
      <Details label="How the server stores it">
        <p>
          The server also holds the IDs of the search
          {features.sharing && ", and whether you agreed to share a record"}.
          All of this is in a private Redis database, and only your own browser
          can use your search.
        </p>
        <p>
          Redis has a second copy in a file on disk. When it works normally, it
          rewrites this file every hour and leaves out what has expired.
        </p>
      </Details>
    </>
  ),
});

const services = ({ services: known, ...facts }: Facts) => ({
  id: "ai-services",
  heading: titleOf(known),
  content: known ? (
    <>
      {!facts.modelsKnown && (
        <p data-promise="outside-service-unknown">{unknownService(facts)}</p>
      )}
      <p data-promise="what-goes-outside">
        When you ask a question or change a filter, the server sends the content
        in this table as needed. This also applies to questions that leave no
        search record.
      </p>
      <SentOutside
        head={["Purpose", "Who runs the service", "What is sent"]}
        services={known}
        words={outside}
      />
      <p data-promise="outside-without-address">
        Your IP address, your cookies and the version of your browser are not
        sent. The question isn’t masked first, so any email address or phone
        number in it {onlyForAgents(known) ? "can be" : "is"} sent too.
      </p>
      <p data-promise="rules-of-the-service">
        {rulesOf(known)} If a record of this site is deleted, that deletes
        nothing there.
      </p>
    </>
  ) : (
    <p data-promise="outside-service-unknown">{unknownService(facts)}</p>
  ),
});

const searchLinks = {
  id: "search-links",
  heading: "Links to a search",
  content: (
    <>
      <p>
        When you select “Copy link”, your browser puts the original words of
        your first question into the link, but no later questions, filters or
        results. Whoever has the link can read the question, and so may the
        service that you send it with.
      </p>
      <p data-promise="link-leaves-no-record">
        The question stands behind the “#” in the address. Browsers don’t send
        this part to the site, so neither making nor opening a link leaves a
        record here. There is a record, as of any other search, once somebody
        sends the question. After the link is opened, the question disappears
        from the address bar, but it may stay in the history of the browser.
      </p>
    </>
  ),
};

const cookies = {
  id: "cookies",
  heading: "Human check and cookies",
  content: (
    <>
      <p>
        The site checks that its visitors are not automated programs. Cookies
        remember the result and recognize the same visitor. Your browser stores:
      </p>
      <Table
        head={["Data", "What it is for", "Kept for"]}
        rows={[
          [
            "Check ID cookie",
            "The check itself",
            <Limit name="checkMinutes" />,
          ],
          [
            "Pass cookie",
            "Shows that you have passed. It holds details of the check and a code that is calculated from your IP address.",
            <Limit name="passHours" />,
          ],
          [
            "Referrer cookie",
            "Restores, after the check, which page led you here",
            <>
              <Limit name="referrerMinutes" /> at most
            </>,
          ],
          [
            "Visitor cookie",
            "Counts your questions. It holds a visitor code, a quota group and an expiry time, all encrypted.",
            <>
              <Limit name="passHours" /> at most
            </>,
          ],
          [
            "Language",
            "Shows the site in the language that you chose",
            "Until you clear it",
          ],
          [
            "The key to your current search and when it ends, dismissed notices, and the time of the last check and automatic reload",
            "So that you can go on after a reload, a notice doesn’t come back and the page doesn’t leave again and again",
            "Until you close the tab",
          ],
          [
            "Questions from before the check, and text that you haven’t sent",
            "Restored after the check, in the original words",
            "Until you return to the search page or close the tab",
          ],
          [
            "Resend marker",
            "Makes sure that a question is sent again only once. It holds an ID and a time.",
            <>
              Valid for <Limit name="resendMinutes" />. Removed when it is used,
              or when the next one is made.
            </>,
          ],
        ]}
      />
      <p>
        A question that you had already sent is sent again after the check. If
        more than <Limit name="resendMinutes" /> have passed, or it can’t be
        sent, it goes back into the search box and you decide.
      </p>
      <p data-promise="check-only-in-memory">
        During the check, the server holds the details of the check, your IP
        address, the version of your browser and the page that led you here. It
        holds them in memory for <Limit name="checkMinutes" />, which start
        again when you pass. They are never written to disk. They are deleted a
        few minutes after they expire, and all of them when the service of the
        check restarts.
      </p>
    </>
  ),
};

// The link carries the language of the moment.
const quotas = () => ({
  id: "quotas",
  heading: "Number of questions",
  content: (
    <>
      <p>
        So that everybody can use the site, it counts the questions and the new
        searches of each visitor, each network and the whole site. Each count
        has a fixed period and expires with it.{" "}
        <a href={siteHref("/help#limits")}>Help</a> says how many questions you
        can ask.
      </p>
      <Details label="How the counting works">
        <p data-promise="counters-without-address">
          The visitor cookie tells the site that you are the same visitor. The
          counters use only a visitor code, a network code and the period, but
          no IP address. The network code is calculated with a key from the
          first part of the address: the first 24 bits for IPv4, and the first
          48 bits for IPv6.
        </p>
        <p>
          The counters are in a Redis database that only the entrance of the
          site uses. Its file on disk is rewritten about once an hour, without
          the expired counters.
        </p>
      </Details>
    </>
  ),
});

const accessLogs = ({ keepsAddresses, accessKept, days, features }: Facts) => ({
  id: "access-logs",
  heading: "Connection logs",
  content: (
    <>
      <p>
        The services of the site log the result of each connection and how long
        it took, so that we can maintain them and look into problems.
      </p>
      {keepsAddresses === false ? (
        <p data-promise="logs-without-address">
          The logs contain no IP address, browser version, full address of a
          page, question or cookie.
        </p>
      ) : (
        <p data-promise="logs-without-questions">
          {keepsAddresses &&
            "The logs contain the IP address, the browser version and the ID of the request, which also stands in the search records. "}
          The logs contain no full address of a page, question or cookie.
        </p>
      )}
      <Details label="What is recorded, and what is kept">
        <p>
          Each entry has a request ID, an HTTP status code and the processing
          time. Depending on the service, there is also the type of event and
          the part of the site, or the HTTP method.
          {features.public_entry && (
            <>
              {" "}
              Some entries have a network code, a sample count, a mark for
              blocked requests, or the ID that the request had in another
              service. The network code is calculated as for the number of
              questions, but with a key that changes every{" "}
              <Limit name="sourceKeyHours" />.
            </>
          )}
        </p>
        {accessKept && (
          <p>
            Loki keeps only the entries about too many requests, used-up limits,
            failed checks, errors of other services and abuse
            {keepsAddresses && ", and those with an IP address"}
            {days && (
              <>
                , for <Period of="access" days={days.access} exact />
              </>
            )}
            .
          </p>
        )}
      </Details>
    </>
  ),
});

const abuse = ({ days }: Facts) => ({
  id: "abuse-audit",
  heading: "Abuse and temporary blocks",
  content: (
    <>
      <p>
        To prevent abuse, the site counts unusual requests for a short time.
        After several failed checks, questions beyond your own limit or unsafe
        requests, it can block you for <Limit name="abuseBlockMinutes" />.
        {days !== null &&
          " If the same question is sent many times, the maintainers get a notice, but nobody is blocked."}
      </p>
      <Details label="How traffic is recognized, counted and recorded">
        <p>
          The entrance of the site uses your full IP address in memory to limit
          connections and the speed of requests. A block applies to the IP
          address together with a hash of your check ID or pass cookie, so it
          doesn’t affect others on the same network. To find repeated questions,
          the site brings each question into one standard form and turns it into
          a short-lived code with a key.
        </p>
        <p data-promise="blocks-only-in-memory">
          Counters and blocks are held only in memory. The counters for abuse
          last for <Limit name="abuseCountMinutes" /> at most, and those for the
          samples for <Limit name="abuseSampleMinutes" />.
        </p>
        <p>
          A block or a repeated question is logged with the rule, the request
          ID, a short-lived code that is calculated with a key from the full IP
          address, and the length of the block. Of the requests that were too
          fast, beyond a limit or blocked, only a sample is logged. These
          entries are kept as long as the connection logs.
        </p>
      </Details>
    </>
  ),
});

const logFiles = ({ days, accessKept }: Facts) => ({
  id: "source-logs",
  heading: "Log files of the services",
  content: (
    <>
      <p data-promise="log-files-by-size">
        Search records and connection logs{" "}
        {days === null ? "stay only" : accessKept ? "also stay" : "stay"} with
        the service that wrote them. Each container keeps up to{" "}
        <Limit name="logFiles" /> files of <Limit name="logFileMebibytes" />,
        and starts a new one when a file is full.
      </p>
      <p data-promise="last-log-file">
        Once a day, older files are deleted if nothing was written to them for{" "}
        <Limit name="logFileHours" />. A file that is still in use has no fixed
        age limit. When a container stops, its last file stays until the
        container is replaced or removed. If the public entrance runs on a
        separate machine, that machine has log files of its own, which are also
        replaced by size.
      </p>
      <p>
        Maintainers and designated incident responders with access to the log
        files of the servers can read them.
      </p>
    </>
  ),
});

const metrics = ({ days, features }: Facts) => ({
  id: "metrics",
  heading: "Usage and performance statistics",
  content: (
    <>
      <p data-promise="metrics-without-persons">
        The site counts questions, processing times, clicks and feedback, so
        that we know how well it works. The statistics contain no questions, IP
        addresses or visitor codes.
      </p>
      <Details label="What is counted, and for how long it is kept">
        <p>
          There are also counts of outcomes, refusals, requests for
          clarification, later questions, filters by place and records that
          could not be written, and the share of searches with no results or
          only weak ones. The site counts summary requests by outcome and
          retries of search plans by reason.
          {features.public_entry &&
            " For human checks, refusals at the entrance, blocks, errors and signs of abuse, there are totals of requests and events."}
        </p>
        <p>
          The statistics are kept in Prometheus, a private monitoring system
          {days && (
            <>
              , for <Period of="metrics" days={days.metrics} exact />
            </>
          )}
          . The dashboard keeps notes about events for up to{" "}
          <Limit name="dashboardNoteDays" /> and the history of alerts for{" "}
          <Limit name="alarmRecordDays" />.
        </p>
      </Details>
    </>
  ),
});

const countries = ({ countsCountries, keepsAddresses }: Facts) => ({
  id: "country-counts",
  heading: "Country or region counts",
  content: (
    <>
      {countsCountries === undefined ? (
        <p data-promise="country-counts-unknown">
          We can’t show at the moment whether the site counts from which
          countries or regions requests come. If it does, an internal service
          looks up the IP address in a database of our own, and the count has
          only the number of requests for each place.
        </p>
      ) : keepsAddresses === false ? (
        <p data-promise="country-totals-only">
          The site counts from which countries or regions requests come. An
          internal service looks up the IP address in a database of our own,
          adds one to the count and then discards the address. Only the number
          of requests for each place is kept.
        </p>
      ) : (
        <p data-promise="country-totals-beside-addresses">
          The site counts from which countries or regions requests come. An
          internal service looks up the IP address in a database of our own. The
          count has only the number of requests for each place, but the address
          itself stays in the <a href="#access-logs">connection logs</a>.
        </p>
      )}
      <Details label="Which requests count">
        <p>
          {keepsAddresses === false
            ? "For requests from private networks, only a fixed mark is sent, and automatic"
            : "Automatic"}{" "}
          health checks aren’t counted. Requests without a known place are
          counted as “private or unknown”. Of the requests that were too fast,
          beyond a limit or blocked, only a sample is counted, so the numbers
          can’t tell how many visitors there were.
        </p>
      </Details>
    </>
  ),
});

export const english: Texts = {
  tabs: {
    essentials: "Key points",
    sharing: "Help improve search",
    allData: "Details",
  },
  operator,
  records,
  deletion,
  connection,
  processing,
  sharing,
  allData,
  searchEvents,
  activeSearch,
  services,
  searchLinks,
  cookies,
  browser: browser.section,
  quotas,
  accessLogs,
  abuse,
  logFiles,
  metrics,
  countries,
};
