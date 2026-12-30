import type { ConditionGroup } from "./api/turn";
import { cardArea, licenceText } from "./card-facts";
import type { ConditionChip, SubmitEdit } from "./condition-editor";
import { catalogField } from "./condition-editor";
import type {
  PublicFilterExample,
  PublicFilterSuggestion,
} from "./generated/public-types";
import { useMessages } from "./locale";
import { DatasetLink } from "./result-cards";
import { coverageLabel, valueLabel } from "./result-conditions";
import type { ResultSections } from "./search/result-sections";
import { SearchButton } from "./search-button";

function RemovalExample({
  example,
  group,
  label,
}: {
  example: PublicFilterExample;
  group?: ConditionGroup;
  label?: string;
}) {
  const m = useMessages();
  const field = group && catalogField(group);
  const values = example.values?.map((value) =>
    field ? valueLabel(field, value) : value,
  );
  const facts = [
    ...example.resource_formats,
    coverageLabel(example.temporal_coverage),
    group === "licence_include" && example.licence
      ? licenceText(example.licence, m)
      : undefined,
    cardArea({ coverage_counties: example.coverage_counties ?? undefined }, m)
      ?.full,
    ...(values ?? []),
  ].filter(Boolean);
  return (
    <p className="removal-example">
      {label ? m.removalExample(label) : m.topicOnlyExample}
      <DatasetLink card={example} />
      {facts.length > 0 && ` (${facts.join(m.listSeparator)})`}
    </p>
  );
}

type Choice = Pick<ConditionChip, "label" | "group"> & {
  id: string;
  count: number;
  example?: PublicFilterExample | null;
};

function RemovalChoice({
  choice,
  empty,
  disabled,
  onEdit,
}: {
  choice: Choice;
  empty: boolean;
  disabled?: boolean;
  onEdit?: SubmitEdit;
}) {
  const m = useMessages();
  const { id, label, group, count, example } = choice;
  const counted = empty ? m.matchingWithout : m.withoutFilter;
  return (
    <div className="removal-choice">
      <SearchButton
        className="pill"
        disabled={disabled}
        onClick={() => {
          void onEdit?.({ op: "remove", id }, (messages) =>
            messages.removeCondition(label()),
          );
        }}
      >
        {counted(label(), count)}
      </SearchButton>
      {example && <RemovalExample {...{ example, group }} label={label()} />}
    </div>
  );
}

function TopicOnly({
  topic,
  offer: { count, example },
  disabled,
  onEdit,
}: {
  topic: string;
  offer: PublicFilterSuggestion;
  disabled?: boolean;
  onEdit?: SubmitEdit;
}) {
  const m = useMessages();
  return (
    <div className="removal-choice">
      <SearchButton
        className="pill"
        disabled={disabled}
        onClick={() => {
          void onEdit?.({ op: "topic_only" }, (messages) =>
            messages.topicOnly(topic),
          );
        }}
      >
        {m.topicOnlyCount(topic, count)}
      </SearchButton>
      {example && <RemovalExample example={example} />}
    </div>
  );
}

/** Put a question into the search box, for the visitor to send. */
export type Reword = (question: string, isUnquoted: boolean) => void;

function RewordButton({
  question,
  isUnquoted = false,
  disabled,
  onReword,
}: {
  question?: string;
  isUnquoted?: boolean;
  disabled?: boolean;
  onReword?: Reword;
}) {
  const m = useMessages();
  if (!question) return null;
  return (
    <SearchButton
      className="pill"
      disabled={disabled}
      onClick={() => {
        onReword?.(question, isUnquoted);
      }}
    >
      {isUnquoted ? m.removeQuotes : m.editQuery}
    </SearchButton>
  );
}

/** The ways on where no search with fewer filters finds more. */
function OtherWords({
  unquoted,
  edited,
  omissions,
  ...button
}: {
  unquoted?: string;
  edited?: string;
  omissions?: string[];
  disabled?: boolean;
  onReword?: Reword;
}) {
  const m = useMessages();
  if (!unquoted && !edited) return null;
  return (
    <div className="relax-conditions" role="group" aria-label={m.editQuery}>
      {omissions?.length ? (
        <p>{m.linkOmissions(omissions.join(m.listSeparator))}</p>
      ) : null}
      <RewordButton question={unquoted} isUnquoted {...button} />
      <RewordButton question={edited} {...button} />
    </div>
  );
}

type Sections = Pick<
  ResultSections,
  "primary" | "nothingClose" | "uncertainEmpty"
>;

/** A folded list still has cards. Its offers count only the gain. */
const isEmpty = ({ primary, nothingClose }: Sections) =>
  !primary.length && !nothingClose;

/** The text of an empty list leads to the offers by itself. */
const needsHint = (sections: Sections) =>
  !isEmpty(sections) || sections.uncertainEmpty;

/** Other searches that find more. The filters themselves stand above. */
export function RelaxConditions({
  choices,
  topicOnlyOffer,
  sections,
  topic,
  disabled,
  onEdit,
  onReword,
  editLocked,
  editQuestion,
  editOmissions,
  unquotedQuestion,
}: {
  choices: Choice[];
  topicOnlyOffer?: PublicFilterSuggestion;
  sections: Sections;
  topic: string | null;
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onReword?: Reword;
  editLocked?: boolean;
  editQuestion?: string;
  editOmissions?: string[];
  unquotedQuestion?: string;
}) {
  const m = useMessages();
  const empty = isEmpty(sections);
  const topicOnly = topic && topicOnlyOffer && (
    <TopicOnly offer={topicOnlyOffer} {...{ topic, disabled, onEdit }} />
  );
  if (!choices.length && !topicOnly)
    return (
      <OtherWords
        unquoted={unquotedQuestion}
        edited={empty ? editQuestion : undefined}
        omissions={editOmissions}
        disabled={editLocked}
        onReword={onReword}
      />
    );
  return (
    <div className="relax-conditions" role="group" aria-label={m.relaxFilters}>
      {needsHint(sections) && <p>{m.relaxHint}</p>}
      {topicOnly}
      {choices.map((choice) => (
        <RemovalChoice
          key={choice.id}
          {...{ choice, empty, disabled, onEdit }}
        />
      ))}
      <RewordButton
        question={unquotedQuestion}
        isUnquoted
        disabled={editLocked}
        onReword={onReword}
      />
    </div>
  );
}
