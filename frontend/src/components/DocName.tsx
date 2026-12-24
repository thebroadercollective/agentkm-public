// How a screen names a document (owner R-147-197): its stored title when the server sends one, with the file name
// still visible: under it (a list row), or beside it in parentheses (`inline`, inside a sentence). Without a title
// the output is the file name alone, exactly as before titles were shown.
//
// Each of the two names is its own bidi isolate with its own direction, so a Persian, Arabic or Hebrew title and a Latin
// file name never reorder each other. A long title is cut by CSS; the whole text is in the tooltip (and in the DOM).
// Plain text only: both names are React text nodes, never markdown or HTML.
import styles from "./DocName.module.css";

export interface DocNameProps {
  /** Today's name: the file name. */
  name: string;
  /** The stored title, when the server sent one. */
  title?: string | null;
  inline?: boolean;
}

export function DocName({ name, title, inline = false }: DocNameProps) {
  if (!title) return <>{name}</>;
  return (
    <span className={inline ? styles.inline : styles.block}>
      <bdi dir="auto" className={styles.title} title={title}>
        {title}
      </bdi>
      {inline && " ("}
      <bdi dir="auto" className={styles.file} title={name}>
        {name}
      </bdi>
      {inline && ")"}
    </span>
  );
}

/** The same name as one string (a dialog's sentence, an accessible name): each part in Unicode isolates (FSI..PDI). */
export function docNameText(name: string, title?: string | null): string {
  return title ? `⁨${title}⁩ (⁨${name}⁩)` : name;
}

export interface LabelledDocument {
  doc_id: string;
  /** documents.title, an older title (normally null). */
  title: string | null;
  filename: string | null;
  display_title?: string;
}

/** The name the document list gives a document: documents.title, else its file name, else its id. Beside a shown title
 * it is the file name whenever there is one: an older title never takes its place. */
export function docFileLabel(d: LabelledDocument): string {
  if (d.display_title && d.filename) return d.filename;
  return d.title || d.filename || d.doc_id;
}
