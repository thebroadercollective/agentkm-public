// A NEWER VERSION OF A STORED DOCUMENT as a review item (K3 lane L6, PLAN-W11DEL AL-6.6; DESIGN-W11DEL r1 A46.2; the
// L6 review's m-10, handed to W11-DEL DEL-7): intake files a 'supersession' item whose ref is {new, old} (document
// ids, no claim). On the CORPUS plane accepting it is a DIRECTED REPLACE: the stored version is removed by the removal
// core and the newer one enters processing, so the accept carries the two counts its preview showed, and the batch
// route refuses such an item. A personal store's own version item keeps its path (km.api.review._corpus_version).
import type { RequestScope } from "../api/scope";

export interface VersionRef {
  /** the newer version */
  new: string;
  /** the stored version accepting would replace */
  old: string;
}

/** The {new, old} of a corpus version item, or null for any other item (km.api.review._corpus_version's test). */
export function corpusVersionRef(
  item: { kind: string; ref: unknown },
  scope: RequestScope,
): VersionRef | null {
  if (scope === "mine" || item.kind !== "supersession") return null;
  const ref = (item.ref ?? {}) as Record<string, unknown>;
  if (!ref.new || !ref.old || ref.winner_claim_id) return null;
  return { new: String(ref.new), old: String(ref.old) };
}

/** True for a {new, old} document item in any scope (its summary words). */
export function isDocumentVersionRef(ref: unknown): boolean {
  const r = (ref ?? {}) as Record<string, unknown>;
  return Boolean(r.new && r.old && !r.winner_claim_id);
}

export const VERSION_NO_BATCH_TITLE =
  "a newer version of a stored document is decided one at a time: accepting it removes the stored version";

export const HELD_REJECT_REASON =
  "A held newer version is not rejected: rejecting it would leave it waiting with no item. To keep both versions, " +
  "or to discard the newer one, use Admin → Documents → Waiting versions.";
