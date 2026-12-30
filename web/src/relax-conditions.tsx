import type { ReactNode } from "react";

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
  count?: number;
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
        {count ? counted(label(), count) : m.removeRelaxedCondition(label())}
      </SearchButton>
      {example && <RemovalExample {...{ example, group }} label={label()} />}
    </div>
  );
}

function Rephrase({
  onRelax,
  editLocked,
  editOmissions,
  children,
}: {
  onRelax?: (edited?: string) => void;
  editLocked?: boolean;
  editOmissions?: string[];
  children: ReactNode;
}) {
  const m = useMessages();
  if (!onRelax) return null;
  return (
    <div className="relax-conditions" role="group" aria-label={m.editQuery}>
      {editOmissions?.length && (
        <p>{m.linkOmissions(editOmissions.join(m.listSeparator))}</p>
      )}
      {children}
      <SearchButton
        className="pill"
        disabled={editLocked}
        onClick={() => {
          onRelax();
        }}
      >
        {m.editQuery}
      </SearchButton>
    </div>
  );
}

function RemoveQuotes({
  question,
  editLocked,
  onRelax,
}: {
  question?: string;
  editLocked?: boolean;
  onRelax?: (edited?: string) => void;
}) {
  const m = useMessages();
  if (!question || !onRelax) return null;
  return (
    <SearchButton
      className="pill"
      disabled={editLocked}
      onClick={() => {
        onRelax(question);
      }}
    >
      {m.removeQuotes}
    </SearchButton>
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
  editLocked,
  editOmissions,
  unquotedQuestion,
}: {
  choices: Choice[];
  topicOnlyOffer?: PublicFilterSuggestion;
  sections: Pick<ResultSections, "primary" | "nothingClose" | "uncertainEmpty">;
  topic: string | null;
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onRelax?: (edited?: string) => void;
  editLocked?: boolean;
  editOmissions?: string[];
  unquotedQuestion?: string;
}) {
  const m = useMessages();
  // A folded list still has cards. Its offers count only the gain.
  const empty = !sections.primary.length && !sections.nothingClose;
  const showHint = !empty || sections.uncertainEmpty;
  const topicOnly = topic && topicOnlyOffer && onEdit;
  const unquote = (
    <RemoveQuotes question={unquotedQuestion} {...{ editLocked, onRelax }} />
  );
  if (!choices.length && !topicOnly)
    return (
      <Rephrase {...{ onRelax, editLocked, editOmissions }}>{unquote}</Rephrase>
    );
  return (
    <div className="relax-conditions" role="group" aria-label={m.relaxFilters}>
      {showHint && <p>{m.relaxHint}</p>}
      {topicOnly && (
        <div className="removal-choice">
          <SearchButton
            className="pill"
            disabled={disabled}
            onClick={() => {
              void onEdit({ op: "topic_only" }, (messages) =>
                messages.topicOnly(topic),
              );
            }}
          >
            {m.topicOnlyCount(topic, topicOnlyOffer.count)}
          </SearchButton>
          {topicOnlyOffer.example && (
            <RemovalExample example={topicOnlyOffer.example} />
          )}
        </div>
      )}
      {choices.map((choice) => (
        <RemovalChoice
          key={choice.id}
          {...{ choice, empty, disabled, onEdit }}
        />
      ))}
      {unquote}
    </div>
  );
}
