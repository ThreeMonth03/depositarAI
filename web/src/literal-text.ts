/** Compare words as the catalog does, across case, width and 台/臺. */
export function literalText(text: string) {
  return text.normalize("NFKC").toLowerCase().replaceAll("臺", "台");
}
