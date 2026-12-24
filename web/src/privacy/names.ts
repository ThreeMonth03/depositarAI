const endsInChinese = /\p{Script=Han}$/u;
const startsInChinese = /^\p{Script=Han}/u;

/**
 * Write names into a Chinese sentence that has a space on each side of them.
 * A Chinese name loses these two spaces. The name itself never changes.
 */
export const withNames = (words: TemplateStringsArray, ...names: string[]) =>
  words.reduce((sentence, next, index) => {
    const name = names[index - 1];
    const before = startsInChinese.test(name)
      ? sentence.replace(/(?<=\p{Script=Han}) $/u, "")
      : sentence;
    const after = endsInChinese.test(name)
      ? next.replace(/^ (?=\p{Script=Han})/u, "")
      : next;
    return before + name + after;
  });
