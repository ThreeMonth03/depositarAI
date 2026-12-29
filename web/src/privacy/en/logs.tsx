import { Limit } from "../../page-parts";
import type { Facts } from "../facts";
import { Period } from "../parts";

export const accessLogs = ({
  keepsAddresses,
  accessKept,
  days,
  features,
}: Facts) => ({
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
      <h3>What is recorded, and what is kept</h3>
      <p>
        Each entry has a request ID, an HTTP status code and the processing
        time. Depending on the service, there is also the type of event and the
        part of the site, or the HTTP method.
        {features.public_entry && (
          <>
            {" "}
            Some entries have a network code, a sample count, a mark for blocked
            requests, or the ID that the request had in another service. The
            network code is calculated as for the number of questions, but with
            a key that changes every <Limit name="sourceKeyHours" />.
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
    </>
  ),
});

export const abuse = {
  id: "abuse-audit",
  heading: "Abuse and temporary blocks",
  content: (
    <>
      <p>
        To prevent abuse, the site counts unusual requests for a short time.
        After several failed checks, questions beyond your own limit or unsafe
        requests, it can block you for <Limit name="abuseBlockMinutes" />. If
        the same question is sent many times, the site only makes a note of it,
        and nobody is blocked.
      </p>
      <h3>How traffic is recognized, counted and recorded</h3>
      <p>
        The entrance of the site uses your full IP address in memory to limit
        connections and the speed of requests. A block applies to the IP address
        together with a hash of your check ID or pass cookie, so it doesn’t
        affect others on the same network. To find repeated questions, the site
        brings each question into one standard form and turns it into a
        short-lived code with a key.
      </p>
      <p data-promise="blocks-only-in-memory">
        Counters and blocks are held only in memory. The counters for abuse last
        for <Limit name="abuseCountMinutes" /> at most, and those for the
        samples for <Limit name="abuseSampleMinutes" />.
      </p>
      <p>
        A block or a repeated question is logged with the rule, the request ID,
        a short-lived code that is calculated with a key from the full IP
        address, and the length of the block. Of the requests that were too
        fast, beyond a limit or blocked, only a sample is logged. These entries
        are kept as long as the connection logs.
      </p>
    </>
  ),
};

export const logFiles = ({ days, accessKept }: Facts) => ({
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

export const metrics = ({ days, features }: Facts) => ({
  id: "metrics",
  heading: "Usage and performance statistics",
  content: (
    <>
      <p data-promise="metrics-without-persons">
        The site counts questions, processing times, clicks and feedback, so
        that we know how well it works. The statistics contain no questions, IP
        addresses or visitor codes.
      </p>
      <h3>What is counted, and for how long it is kept</h3>
      <p>
        There are also counts of outcomes,{" "}
        {features.literal_search
          ? ""
          : "refusals, requests for clarification, later questions, "}
        filters by place and records that could not be written, and the share of
        searches with no results or only weak ones
        {features.ai_summary && ", of AI summaries by outcome"}
        {!features.literal_search &&
          ", and of second requests to the language model by reason"}
        .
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
    </>
  ),
});
