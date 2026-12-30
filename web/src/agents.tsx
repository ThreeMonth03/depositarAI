import type { Access, TurnResult } from "./api/endpoints";
import { useLocale, useMessages } from "./locale";
import { OutsideLink } from "./new-tab";
import { SearchButton } from "./search-button";

type Answer = NonNullable<TurnResult["answer"]>;

export function useAgentTitle() {
  const locale = useLocale();
  return (title: Answer["title"]) => (locale === "en" ? title.en : title.zh);
}

/** Let the visitor ask an agent. A second click goes back to the search. */
export function AgentChoice({
  agents,
  chosen,
  disabled,
  onChoose,
}: {
  agents: NonNullable<Access["agents"]>;
  chosen?: string;
  disabled: boolean;
  onChoose: (name?: string) => void;
}) {
  const m = useMessages();
  const titleOf = useAgentTitle();
  return (
    <div className="examples agent-choice" role="group" aria-label={m.askAgent}>
      <span aria-hidden="true">{m.askAgent}</span>
      {agents.map(({ name, title }) => (
        <SearchButton
          key={name}
          className="pill"
          aria-pressed={name === chosen}
          disabled={disabled}
          onClick={() => {
            onChoose(name === chosen ? undefined : name);
          }}
        >
          {name === chosen && <span aria-hidden="true">✓ </span>}
          {titleOf(title)}
        </SearchButton>
      ))}
    </div>
  );
}

/** Say which agent answered, and show what its tools found. */
export function AgentResults({ answer }: { answer: Answer }) {
  const m = useMessages();
  const titleOf = useAgentTitle();
  return (
    <div className="resource-contexts">
      {answer.displays.map((display, index) => (
        <div className="resource-context" key={index}>
          <ToolResult display={display} />
        </div>
      ))}
      <p className="turn-notice">{m.answeredBy(titleOf(answer.title))}</p>
    </div>
  );
}

// The result is a stranger's: it is shown as text, never as HTML.
function ToolResult({ display }: { display: Answer["displays"][number] }) {
  if (display.kind === "text") return <p>{display.text}</p>;
  if (display.kind === "list")
    return (
      <ul>
        {display.items.map(({ text, note, url }, index) => (
          <li key={index}>
            {url ? (
              <OutsideLink className="text-action" href={url}>
                {text}
              </OutsideLink>
            ) : (
              text
            )}
            {note && <p>{note}</p>}
          </li>
        ))}
      </ul>
    );
  return (
    <table className="tool-table">
      <thead>
        <tr>
          {display.columns.map((column, index) => (
            <th scope="col" key={index}>
              {column}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {display.rows.map((row, index) => (
          <tr key={index}>
            {row.map((cell, position) => (
              <td key={position}>{cell}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
