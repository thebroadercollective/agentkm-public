// PUS-P5-X3 and the status lines of the My documents screen (session 142 lane E-UI). Interface text stays English
// (PUS-P5-X5); document content keeps its own direction.
export const STRINGS = {
  /** R-141b-3's stated limit (DESIGN, "Superuser and shell access reads everything. The UI help says so"). */
  privacyLimit:
    "Only you can see what is in your store: other users never see it, and administrators see only numbers " +
    "(how many documents, how much space, how many failed). One limit: anyone with shell or database access to " +
    "the AgentKM server itself can read everything stored on it, your documents included.",
  privacyHeading: "Who can see your documents",
  /** R-141b-9: searchable now, deep later. */
  retrievalSetLine:
    "Your documents become searchable as soon as they are processed. Deeper features (claims, entity pages, " +
    "tensions) arrive when the ingestion set is next served.",
  indexesPending:
    "Your store's search indexes are being set up. Asking it may find nothing until they are ready.",
  /** R-141b-20: figures later, scans wait. */
  figuresLine:
    "Figures are described later: a document marked “figures pending” is searchable now from its text. A scanned " +
    "document with no text waits for OCR.",
  notEnabled: "Your personal store is not enabled. Ask an administrator to enable it.",
  resyncLine:
    "Re-sync: pick the same folder again. New files and changed files are uploaded; a file that is gone from the " +
    "folder is never deleted here.",
} as const;

export type StringKey = keyof typeof STRINGS;

/** The delete line (DESIGN 6.4): N is the backup's own retention, read from the API, never a literal here. */
export function retentionLine(days: number): string | null {
  if (!(days > 0)) return null;
  return `Removed from AgentKM now. Backup copies expire after ${days} day${days === 1 ? "" : "s"}.`;
}
