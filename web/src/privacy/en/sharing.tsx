import { Limit } from "../../page-parts";
import { english as ofAgents } from "../agents";
import { consent as consents } from "../consent";
import { type Facts, sentOnlySometimes } from "../facts";
import { List, Mail, NoSharing, SharedDays } from "../parts";

export function sharing(facts: Facts) {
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
            {sentOnlySometimes(facts.services) ? "can be" : "are"} sent to{" "}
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
          the record is deleted. This doesn’t delete the ordinary records of
          your search.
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
