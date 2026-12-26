type Text = { text: string; agent?: string };
type Alternate = Text & { isDraft: boolean };

/** A new submission replaces the previous question. Only the newest
 * unsent text can survive it, even when the visitor has switched boxes.
 */
export function questionTexts(
  box: Text,
  alternate: Alternate | null,
  sent: Text,
  submitting = false,
) {
  const typed = box.text && box.text.trim() !== sent.text ? box : undefined;
  const draft = typed ?? (alternate?.isDraft ? alternate : undefined);
  if (submitting) return { box: draft, alternate: null };
  if (!draft) return { box: sent, alternate: null };
  return {
    box: draft,
    alternate: { text: sent.text, agent: sent.agent, isDraft: false },
  };
}
