import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";

const HOURS_1980 =
  "https://www.1980.org.tw/service_item_show.php?service_item_id=1";

export function helpText(messages: Messages): string {
  return [
    messages.distressMessage,
    ...messages.helpLines.map(({ number, label }) => `${number} ${label}`),
    messages.helpElsewhere,
  ].join("\n");
}

/** The phone numbers under the reply to a person in distress. */
export function HelpLines() {
  const messages = useMessages();
  return (
    <>
      <ul className="help-lines">
        {messages.helpLines.map(({ number, label, hours }) => (
          <li key={number}>
            <a href={`tel:${number}`}>{number}</a>
            <span>
              {label}
              {hours && (
                <>
                  {" "}
                  <a
                    href={HOURS_1980}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {hours}
                  </a>
                </>
              )}
            </span>
          </li>
        ))}
      </ul>
      <p className="message-text">{messages.helpElsewhere}</p>
    </>
  );
}
