/** Write a name into a Chinese sentence. Only a Latin one has spaces beside it. */
export const withName = (sentence: string) =>
  sentence.replace(/(?<=\p{Script=Han}) (?=\p{Script=Han})/gu, "");
