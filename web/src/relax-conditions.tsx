import type { ReactNode } from "react";

import type { ConditionGroup } from "./api/turn";
import { countyNames, licenceText } from "./card-facts";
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
    ...(countyNames(example.coverage_counties ?? undefined) ?? []),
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
  count?: number;
  example?: PublicFilterExample | null;
};

function RemovalChoice({
  choice,
  topic,
  empty,
  disabled,
  onEdit,
}: {
  choice: Choice;
  topic: string | null;
  empty: boolean;
  disabled?: boolean;
  onEdit?: SubmitEdit;
}) {
  const m = useMessages();
  const { id, label, group, count, example } = choice;
  const countedLabel = empty ? m.matchingWithout : m.withoutFilter;
  return (
    <div className="removal-choice">
      <button
        className="condition-action"
        type="button"
        disabled={disabled}
        onClick={() => {
          void onEdit?.({ op: "remove", id }, (messages) =>
            messages.removeCondition(label()),
          );
        }}
      >
        {count && topic
          ? countedLabel(label(), count, topic)
          : group === "time"
            ? m.anyYear
            : m.removeRelaxedCondition(label())}
      </button>
      {example && <RemovalExample {...{ example, group }} label={label()} />}
    </div>
  );
}

function Rephrase({
  onRelax,
  disabled,
  showHint,
  editOmissions,
  children,
}: {
  onRelax?: (edited?: string) => void;
  disabled?: boolean;
  showHint: boolean;
  editOmissions?: string[];
  children: ReactNode;
}) {
  const m = useMessages();
  if (!onRelax) return null;
  return (
    <div className="relax-conditions" role="group" aria-label={m.editQuery}>
      {showHint && <p>{m.rephraseHint}</p>}
      {editOmissions?.length && (
        <p>{m.linkOmissions(editOmissions.join(m.listSeparator))}</p>
      )}
      {children}
      <button
        className="condition-action"
        type="button"
        disabled={disabled}
        onClick={() => {
          onRelax();
        }}
      >
        {m.editQuery}
      </button>
    </div>
  );
}

function RemoveQuotes({
  question,
  disabled,
  onRelax,
}: {
  question?: string;
  disabled?: boolean;
  onRelax?: (edited?: string) => void;
}) {
  const m = useMessages();
  if (!question || !onRelax) return null;
  return (
    <button
      className="condition-action"
      type="button"
      disabled={disabled}
      onClick={() => {
        onRelax(question);
      }}
    >
      {m.removeQuotes}
    </button>
  );
}

export function RelaxConditions({
  choices,
  topicOnlyOffer,
  sections,
  topic,
  disabled,
  onEdit,
  onRelax,
  editOmissions,
  unquotedQuestion,
}: {
  choices: Choice[];
  topicOnlyOffer?: PublicFilterSuggestion;
  sections: Pick<ResultSections, "primary" | "moreCount" | "uncertainEmpty">;
  topic: string | null;
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onRelax?: (edited?: string) => void;
  editOmissions?: string[];
  unquotedQuestion?: string;
}) {
  const m = useMessages();
  // A folded list still has cards. Its offers count only the gain.
  const empty = sections.primary.length === 0 && sections.moreCount === 0;
  const showHint = !empty || sections.uncertainEmpty;
  const topicOnly = topic && topicOnlyOffer && onEdit;
  const unquote = (
    <RemoveQuotes question={unquotedQuestion} {...{ disabled, onRelax }} />
  );
  if (!choices.length && !topicOnly)
    return (
      <Rephrase {...{ onRelax, disabled, showHint, editOmissions }}>
        {unquote}
      </Rephrase>
    );
  return (
    <div className="relax-conditions" role="group" aria-label={m.relaxFilters}>
      {showHint && <p>{m.relaxHint}</p>}
      {topicOnly && (
        <div className="removal-choice">
          <button
            className="condition-action"
            type="button"
            disabled={disabled}
            onClick={() => {
              void onEdit({ op: "topic_only" }, (messages) =>
                messages.topicOnly(topic),
              );
            }}
          >
            {m.topicOnly(topic)} · {m.matchingDatasets(topicOnlyOffer.count)}
          </button>
          {topicOnlyOffer.example && (
            <RemovalExample example={topicOnlyOffer.example} />
          )}
        </div>
      )}
      {choices.map((choice) => (
        <RemovalChoice
          key={choice.id}
          {...{ choice, topic, empty, disabled, onEdit }}
        />
      ))}
      {unquote}
    </div>
  );
}
