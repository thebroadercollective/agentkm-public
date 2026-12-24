// Word counting for the saved-run description (DESIGN §8.2 step 5: at most 100 words, enforced on
// the client and the server). A word is a maximal run of non-whitespace characters.

export const DESCRIPTION_WORD_LIMIT = 100;

export function countWords(text: string): number {
  const m = text.match(/\S+/g);
  return m ? m.length : 0;
}

/**
 * Hard stop: returns `text` unchanged when it holds at most `limit` words, otherwise the text cut
 * right after the `limit`-th word (so typing or pasting past the limit never enters a 101st word).
 */
export function clampWords(text: string, limit = DESCRIPTION_WORD_LIMIT): string {
  const re = /\S+/g;
  let n = 0;
  while (re.exec(text) !== null) {
    n += 1;
    if (n === limit) {
      const rest = text.slice(re.lastIndex);
      return /\S/.test(rest) ? text.slice(0, re.lastIndex) : text;
    }
  }
  return text;
}
