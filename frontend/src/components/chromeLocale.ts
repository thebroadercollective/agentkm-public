// The chrome's date/number locale (session 141b lane L-UI, Farsi DESIGN §2.10 item 8). The chrome stays
// English (F-O7), so its dates and numbers are formatted in `en`, never in the browser's locale (a fa browser
// would otherwise show Persian digits and a Jalali-looking chrome next to English labels). Content text and
// content digits are never rewritten.
export const CHROME_LOCALE = "en";

/** "Nov 7, 2026, 12:00 PM" for an ISO timestamp; null when absent or unparsable. */
export function formatChromeDateTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString(CHROME_LOCALE, { dateStyle: "medium", timeStyle: "short" });
}
