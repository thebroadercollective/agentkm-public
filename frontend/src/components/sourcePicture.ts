// The picture of one cited passage, as the sources rail and the two passage modals show it (lane s147-inlinepics;
// lane s147-small review L-1 .. L-3, owner R-147-23). One reading of GET /chunks/{id}/view, so the three places
// cannot disagree:
//  * `image` — what a VISUAL passage shows instead of its text (`page_image_url`, unchanged), and `imageIsCrop` —
//    whether that image is the figure's own crop or the full page (review L-2: the wording and the alt follow it);
//  * `picture` — the cited picture's crop, for a picture DESCRIPTION too (review L-1: shown under its highlighted
//    text); `description` — the passage is such a description;
//  * `render` — the full-page render, offered as a second link wherever a crop is shown (review L-3);
//  * `alt` — the figure's own caption label when the document links one, else where the picture is from.
// Every URL passes `personalSafeImageUrl` (CONTRACTS C-C 3.1).
import { type RequestScope, personalSafeImageUrl } from "../api/scope";
import type { ChunkView } from "../api/types";

export interface SourcePicture {
  image: string | null;
  imageIsCrop: boolean;
  picture: string | null;
  description: boolean;
  render: string | null;
  alt: string;
}

export function sourcePicture(
  view: ChunkView | null | undefined,
  scope: RequestScope,
): SourcePicture {
  const image = view?.visual ? personalSafeImageUrl(view.page_image_url, scope) : null;
  const imageIsCrop = view?.page_image_kind === "figure";
  const picture = personalSafeImageUrl(view?.picture_url, scope);
  const render = personalSafeImageUrl(view?.page_render_url, scope);
  const description = !!view && !view.visual && picture !== null;
  const where = view
    ? `Picture from ${view.doc_title}${typeof view.page === "number" ? `, page ${view.page}` : ""}`
    : "Cited picture";
  return {
    image,
    imageIsCrop,
    picture,
    description,
    // Only where a crop is shown: the visual passage's crop, or a description's picture.
    render: (image && imageIsCrop) || description ? render : null,
    alt: (typeof view?.picture_label === "string" && view.picture_label) || where,
  };
}
