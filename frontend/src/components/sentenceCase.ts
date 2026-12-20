/** UX-17 (D-2): page titles in sentence case. Keeps ALL-CAPS words (ICU, OPD), words with digits and MediBytes; only the display changes. */
export function sentenceCase(title: string): string {
  return title.split(" ").map((word, i) => {
    if (i === 0 || word === "MediBytes" || /[A-Z]{2}|\d/.test(word) || !/^[A-Z][a-z]/.test(word)) return word;
    return word[0].toLowerCase() + word.slice(1);
  }).join(" ");
}
