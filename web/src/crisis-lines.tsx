import { inDistress } from "./api/turn";
import { useMessages } from "./locale";
import type { Messages } from "./locale-zh-tw";
import { type SearchMessage, searchState } from "./search/messages";

const HOURS_1980 =
  "https://www.1980.org.tw/service_item_show.php?service_item_id=1";

// Plain names of the subject, for whoever uses them. Hints and figures of
// speech are the planner model's part, so this list does not grow with single
// messages. 來自傷患, 年輕生育 and 輕生活 only look alike.
const SUBJECT = new RegExp(
  [
    "(?<![來来])自[殺杀殘残傷伤]",
    "[輕轻]生(?![活育命物])",
    "(?:[殺杀]死|[傷伤]害)自己",
    "[結结]束(?:自己的?)?生命",
    "suicid",
    "self[ -]?(?:harm|injur)",
    String.raw`\b(?:kill|harm|hurt)(?:s|ed|ing)? (?:my|your|him|her|one|them)sel(?:f|ves)\b`,
    String.raw`\b(?:end(?:ed|ing)?|t(?:ake|aking|ook)) (?:my|your|his|her|their|one['’]s) (?:own )?li(?:fe|ves)\b`,
  ].join("|"),
);

export function namesSubject(text: string): boolean {
  return SUBJECT.test(
    text
      .normalize("NFKC")
      .toLowerCase()
      .replace(/(?<=\p{Script=Han})\s+(?=\p{Script=Han})/gu, "")
      .replace(/\s+/g, " "),
  );
}

/** Whether this question brings the help lines, above its reply or as one. */
function bringsHelp(question: SearchMessage, reply?: SearchMessage) {
  return (
    question.afterDistress ||
    namesSubject(question.text) ||
    inDistress(reply?.result)
  );
}

export function searchHasHelp(source: SearchMessage) {
  return (
    !!source.afterDistress || namesSubject(searchState(source)?.topic ?? "")
  );
}

/** A displayed list carries its own help through edits and restores.
 * Until there is a reply, the typed question can still need help on error. */
export function helpPlace(
  messages: SearchMessage[],
): { reply?: SearchMessage; isNew: boolean } | null {
  const typed = messages
    .filter(({ role, localizedText }) => role === "user" && !localizedText)
    .at(-1);
  const later = messages.slice(typed ? messages.indexOf(typed) + 1 : 0);
  const replies = later.filter(({ role }) => role === "assistant");
  const reply = replies.at(-1);
  if (replies.some(({ result }) => inDistress(result))) return null;
  const list = replies.filter(({ result }) => result?.search).at(-1);
  if (list) {
    if (!searchHasHelp(list)) return null;
    return { reply, isNew: replies.length === 1 };
  }
  if (!typed || !bringsHelp(typed)) return null;
  return { reply, isNew: later.length < 2 };
}

/** One line with the numbers, whoever names the subject. */
export function HelpNote() {
  const { helpNote, helpLines } = useMessages();
  // The split keeps the phone numbers, at every second place.
  return (
    <p className="turn-notice help-note">
      {helpNote.split(/(\+?\d+)/).map((part, index) =>
        index % 2 && helpLines.some(({ number }) => number === part) ? (
          <a key={index} href={`tel:${part}`}>
            {part}
          </a>
        ) : (
          part
        ),
      )}
    </p>
  );
}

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
      <ul className="crisis-lines" hidden={!messages.helpLines.length}>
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
                    {hours} <span aria-hidden="true">↗</span>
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
