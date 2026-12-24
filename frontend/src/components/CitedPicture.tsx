// A cited picture shown inline in the answer, under the sentence that cites it (lane s147-inlinepics; owner R-147-23
// option (B): "a cited picture appears not only in the sources panel but also inline in the answer"). The server
// names the picture (src/km/api/cited_pictures.py: a cited visual chunk's own figure crop, or a cited picture
// DESCRIPTION resolved to its figure's crop); this component only shows it:
//  * small (a size cap), lazily loaded, click to enlarge (a dialog with the picture at full width and links to open
//    the picture, and the full page when the server named its render);
//  * the alt text is the figure's own caption label when the document links one, else a plain statement of where the
//    picture is from (document and page) — never a description this client or a model made up;
//  * every URL passes `personalSafeImageUrl` (CONTRACTS C-C 3.1: in scope `mine` only the always-personal image
//    route, since an image element sends no scope header); a picture that fails to load is not shown at all.
import { useState } from "react";
import { createPortal } from "react-dom";

import { personalSafeImageUrl } from "../api/scope";
import type { AnswerPicture } from "../api/types";
import styles from "./CitedPicture.module.css";
import { DocName } from "./DocName";
import { useScope } from "./scope/ScopeContext";
import { Icon, Modal } from "./ui";

export interface CitedPictureProps {
  picture: AnswerPicture;
  /** The cited source's document title (the alt text and caption when the figure has no label of its own). */
  sourceTitle: string | null;
  /** R-147-197: that document's stored title; the caption then shows it with the file name beside it. */
  displayTitle?: string | null;
  /** "Hide citations" is on (OI-786): the picture stays (it is answer content) and its number badge is not shown,
   * as the marks it repeats are hidden (controller decision D-1856, review L-5). */
  hideNumber?: boolean;
}

/** The alt text: the figure's own label, else where it is from. Never invented content. */
export function pictureAlt(picture: AnswerPicture, sourceTitle: string | null): string {
  if (picture.label) return picture.label;
  const from = sourceTitle ? `Picture from ${sourceTitle}` : "Cited picture";
  return Number.isInteger(picture.page) ? `${from}, page ${picture.page}` : from;
}

export function CitedPicture({
  picture,
  sourceTitle,
  displayTitle = null,
  hideNumber = false,
}: CitedPictureProps) {
  const { scope } = useScope();
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const url = personalSafeImageUrl(picture.url, scope);
  const pageUrl = personalSafeImageUrl(picture.page_url, scope);
  if (!url || failed) return null;
  const alt = pictureAlt(picture, sourceTitle);
  const n = picture.cite_id;
  return (
    <span className={styles.figure} role="group" aria-label={`Picture cited as source ${n}`}>
      <button
        type="button"
        className={styles.thumbButton}
        onClick={() => setOpen(true)}
        aria-label={`Enlarge picture cited as source ${n}: ${alt}`}
        data-cited-picture={n}
      >
        <img
          className={styles.thumb}
          src={url}
          alt={alt}
          loading="lazy"
          decoding="async"
          onError={() => setFailed(true)}
        />
      </button>
      <span className={styles.caption}>
        {!hideNumber && (
          <span className={styles.num} aria-hidden="true" data-picture-number={n}>
            {n}
          </span>
        )}
        <span dir="auto">
          {picture.label ?? (
            <DocName name={sourceTitle ?? "Cited picture"} title={displayTitle} inline />
          )}
        </span>
        {Number.isInteger(picture.page) ? <span> · p. {picture.page}</span> : null}
      </span>
      {open &&
        // Portalled to <body>: this element sits inside the answer's paragraph, and a dialog there would be invalid
        // markup and sit under the docked composer.
        createPortal(
          <Modal open onClose={() => setOpen(false)} size="lg" title={`[${n}] ${alt}`}>
            <figure className={styles.full}>
              <img className={styles.fullImage} src={url} alt={alt} />
              <figcaption className={styles.links}>
                <a href={url} target="_blank" rel="noreferrer">
                  Open picture
                  <Icon name="external" size={14} />
                </a>
                {pageUrl && (
                  <a href={pageUrl} target="_blank" rel="noreferrer">
                    Open full page
                    <Icon name="external" size={14} />
                  </a>
                )}
              </figcaption>
            </figure>
          </Modal>,
          document.body,
        )}
    </span>
  );
}
