import type { ConditionGroup } from "./api/turn";
import { countyNames, licenceText } from "./card-facts";
import type { ConditionChip, SubmitEdit } from "./condition-editor";
import { catalogField } from "./condition-editor";
import type { FilterExample } from "./generated/public-types";
import { useMessages } from "./locale";
import { DatasetLink } from "./result-cards";
import { coverageLabel, valueLabel } from "./result-conditions";

function RemovalExample({
  example,
  group,
  label,
}: {
  example: FilterExample;
  group: ConditionGroup;
  label: string;
}) {
  const m = useMessages();
  const field = catalogField(group);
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
      {m.removalExample(label)}
      <DatasetLink card={example} /> ({facts.join(m.listSeparator)})
    </p>
  );
}

export function RelaxConditions({
  choices,
  showHint,
  topic,
  disabled,
  onEdit,
  onRelax,
}: {
  choices: (Pick<ConditionChip, "label" | "group"> & {
    id: string;
    count?: number;
    example?: FilterExample | null;
  })[];
  showHint: boolean;
  topic: string | null;
  disabled?: boolean;
  onEdit?: SubmitEdit;
  onRelax?: () => void;
}) {
  const m = useMessages();
  if (!choices.length && !onRelax) return null;
  const [name, hint] = choices.length
    ? [m.relaxFilters, m.relaxHint]
    : [m.editQuery, m.rephraseHint];
  return (
    <div className="relax-conditions" role="group" aria-label={name}>
      {showHint && <p>{hint}</p>}
      {choices.map(({ id, label, group, count, example }) => (
        <div key={id} className="removal-choice">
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
              ? m.withoutFilter(label(), count, topic)
              : group === "time"
                ? m.anyYear
                : m.removeRelaxedCondition(label())}
          </button>
          {example && (
            <RemovalExample {...{ example, group }} label={label()} />
          )}
        </div>
      ))}
      {!choices.length && onRelax && (
        <button
          className="condition-action"
          type="button"
          disabled={disabled}
          onClick={onRelax}
        >
          {m.editQuery}
        </button>
      )}
    </div>
  );
}
