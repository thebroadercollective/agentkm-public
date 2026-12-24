"""Cited pictures: the picture a CITED source points at, for the answer screen (owner R-147-23 option (B); D-1748,
D-1834; lane s147-inlinepics).

The owner's question (R-147-21): "If that picture description chunk is retrieved and makes the cut, does the
synthesized answer include the image? That is definitely how it should work." His ruling (R-147-23): a cited
picture appears inline in the answer, under the sentence that cites it, as well as in the sources panel.

Two kinds of cited chunk point at a picture:

* a ``visual`` chunk — its ``chunks.image_path`` names its own figure crop (``km.ingest.figures.figure_rel_path``);
* a picture DESCRIPTION — a ``text`` chunk holding the ``figure`` stage's transcription fence of a figure
  (review L-1 of lane s147-small: it carries no ``image_path``). Its figure is found from the document's own
  ``meta``, never by a new scanner: the chunk overlaps exactly one ``meta.figure_text_spans`` body (the overlap test
  of the DB twin ``km.ingest.quarantine._FIGURE_SPAN_EXISTS``), and that body's figure is the ``meta.figures`` entry
  whose ``[[FIGURE …]]`` token ends last at or before the body starts — ``km.ingest.figure_stage.FIGURE_BLOCK_RE``
  writes the token line, one blank line and the fence opener immediately before every body, and ``normalize`` keeps
  a body in ``figure_text_spans`` only when its figure is kept in ``meta.figures``. Fail-closed: no picture when the
  chunk overlaps no body or several, when no token precedes the body, when another body lies between the token and
  this body, when the gap is shorter than the token's own fence opener (the fence may be WIDER than three
  backticks: ``figure_stage._fence``), or when the gap is long enough to hold another figure's token (review L-1:
  the body's own entry missing from ``meta.figures`` with a refused figure's token before it would otherwise name
  the refused figure's crop; :data:`MAX_TOKEN_TO_BODY`).

Either way the figure's path goes through :func:`km.api.page_images.figure_crop_filename` (the writer's exact form
for THIS document's sha) and :func:`km.api.page_images.resolve_page_image` (strict grammar, containment on the
resolved path, a regular file) under the request's own pages root — the corpus ``[paths].derived`` tree or the
caller's personal store tree — and the URL takes the request's own prefix (``/derived/pages`` or the always-personal
``km.pus.scope.PAGE_IMAGE_PREFIX``, CONTRACTS 3.1 / 3.3). So no new path rule exists here, and a personal picture is
only ever named to its owner: the lookup runs on the request engine (the caller's own store under scope ``mine``,
row-level security plus the store's own tree) exactly as the passage view does.

INV.01: a picture is emitted only for a citation the answer text MARKS (:func:`km.retrieval.post_checks.cited_ids`)
and carries that citation's ``cite_id`` and ``chunk_id``; a delivered-but-uncited source and a knowledge-page
citation get none. The ``label`` is the figure's OWN caption when ``normalize`` linked one
(``meta.figures[].human_caption``, a canonical span; OI-254, dark behind ``[ingest].figure_caption_link``), never the
model's description or transcription; otherwise ``None`` (the screen then says only where the picture is from).

Nothing here is persisted: the pictures are derived when an answer is served (the ``final`` frames and
:func:`km.api.trace_access.answer_block`), so ``km.answers.citations`` keeps its shape and an older answer gets its
pictures too. A failed lookup never fails the answer: it is logged and the list is empty.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from km.api.page_images import crop_page, figure_crop_filename, resolve_page_image
from km.common.logsafe import exc_trace
from km.common.spanmap import canon_paths, read_canon_file
from km.ingest.fences import FIGURE_TEXT_INFO
from km.pus import scope as pus_scope

log = logging.getLogger(__name__)

__all__ = [
    "FIGURE_FACT_COLUMNS",
    "MAX_TOKEN_TO_BODY",
    "MIN_TOKEN_TO_BODY",
    "PICTURES_KEY",
    "FINAL_FRAME_PICTURES_TIMEOUT_S",
    "ImageScope",
    "answer_pictures",
    "chunk_picture",
    "figure_path_for_span",
    "image_scope",
    "image_url",
    "request_image_scope",
    "row_picture",
    "served_pictures",
]

#: The additive key of an answer payload (the ``final`` frames, the trace / conversation ``answer`` block).
PICTURES_KEY = "pictures"
#: The shortest text between a figure token's end and its fence body: one blank line ("\n\n"), a fence opener of at
#: least three backticks, the ``figure-text`` info string and the opener's newline (``figure_stage.FIGURE_BLOCK_RE``).
MIN_TOKEN_TO_BODY = len("\n\n```" + FIGURE_TEXT_INFO + "\n")
#: The fewest characters ANOTHER figure's token adds between a token and a body: the line break before it (a token
#: is a whole line) and the shortest token ``figure_stage.FIGURE_BLOCK_RE`` accepts, a one-character path.
OTHER_TOKEN_MIN = len("\n[[FIGURE x]]")
#: The longest gap between a figure token's end and its fence body (review L-1). The writer puts nothing there but
#: one blank line and the fence opener, and the opener is wider than three backticks only by the extra backticks
#: ``figure_stage._fence`` adds for a body holding a backtick run; a gap of :data:`OTHER_TOKEN_MIN` more than the
#: minimum could hold another figure's token line, so it is refused. Fences of up to 3 + 12 = 15 backticks map; a
#: wider one is no picture (never a wrong one). The corpus census of review L-1 found every gap at the minimum.
MAX_TOKEN_TO_BODY = MIN_TOKEN_TO_BODY + OTHER_TOKEN_MIN - 1
#: A caption label longer than this is cut (with an ellipsis): it is alt text, not a passage.
LABEL_MAX_CHARS = 300
#: The longest a ``final`` frame waits for its picture lookup (review L-4 (d)): past it the frame goes out with no
#: pictures, logged, and the stored answer's re-render (GET /traces, GET /conversations) still derives them. The
#: lookup is one indexed read of the cited chunks plus a few file stats: 61-67 ms measured for 12 cited chunks of the
#: largest-meta production document (review L-4), so this is ~75 times that, and small beside the seconds an answer
#: takes to compose. The same figure is the read's own statement timeout, so a lookup that times out also ends.
FINAL_FRAME_PICTURES_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class ImageScope:
    """Where the current request's page images live and the URL prefix that serves them."""

    derived_dir: Path
    pages_root: Path
    prefix: str


def image_scope(toml: Mapping[str, Any], derived: str | Path) -> ImageScope:
    """The current request's image scope: the caller's own store tree and the always-personal route under scope
    ``mine``; the corpus ``[paths].derived`` tree and ``/derived/pages`` otherwise (CONTRACTS 3.1 / 3.3)."""
    store_id = pus_scope.current_store_id()
    if store_id is not None:
        d = pus_scope.store_tree(dict(toml), store_id) / "derived"
        return ImageScope(d, d / "pages", pus_scope.PAGE_IMAGE_PREFIX)
    d = Path(derived)
    return ImageScope(d, d / "pages", "/derived/pages")


def request_image_scope(cfg: Any = None) -> ImageScope:
    """:func:`image_scope` for the current request. ``cfg`` is the configuration the route already read (review
    L-4 (b): read once per request, never once per answer); absent, it is read through ``km.api.app.load_config`` at
    call time (the route modules' seam, so a test's monkeypatch of it applies)."""
    if cfg is None:
        # Lazy: km.api.app imports the routers that import this module.
        from km.api import app as app_module

        cfg = app_module.load_config()
    return image_scope(cfg.toml, cfg.paths["derived"])


def image_url(scope: ImageScope, sha256: str, name: str) -> str:
    """The URL the request's own image route serves ``name`` of document ``sha256`` under."""
    return f"{scope.prefix}/{sha256}/{name}"


def _ints(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _spans(raw: Any) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for sp in raw if isinstance(raw, list) else []:
        if isinstance(sp, list | tuple) and len(sp) >= 2:
            a, b = _ints(sp[0]), _ints(sp[1])
            if a is not None and b is not None and a < b:
                out.append((a, b))
    return out


def figure_path_for_span(
    start: int, end: int, figures: Sequence[Mapping[str, Any]], spans: Sequence[Any]
) -> str | None:
    """The figure path whose ``figure-text`` body the canonical ``[start, end)`` overlaps, or ``None`` (pure; the
    module docstring states the rule and every fail-closed case)."""
    bodies = _spans(list(spans))
    hit = [(a, b) for a, b in bodies if start < b and end > a]
    if len(hit) != 1:
        return None
    a, _b = hit[0]
    tokens = [
        (ce, f["path"])
        for f in figures
        if isinstance(f, Mapping)
        and isinstance(f.get("path"), str)
        and (ce := _ints(f.get("canon_end"))) is not None
        and ce <= a
    ]
    if not tokens:
        return None
    last = max(ce for ce, _ in tokens)
    owners = [p for ce, p in tokens if ce == last]
    if len(owners) != 1:
        return None
    if not MIN_TOKEN_TO_BODY <= a - last <= MAX_TOKEN_TO_BODY:
        return None  # too short for the fence opener, or long enough to hold another figure's token (review L-1)
    if any(last <= a2 < a for a2, _ in bodies):
        return None  # another body lies between the token and this one: not this token's fence
    return owners[0]


def _label(scope: ImageScope, sha256: str, figure: Mapping[str, Any] | None) -> str | None:
    """The figure's own linked caption (``human_caption``, a canonical span), whitespace-collapsed and bounded; None
    when it has none or the canon cannot give it."""
    hc = figure.get("human_caption") if isinstance(figure, Mapping) else None
    if not isinstance(hc, Mapping):
        return None
    s, e = _ints(hc.get("start")), _ints(hc.get("end"))
    if s is None or e is None or not (0 <= s < e):
        return None
    txt_path, _ = canon_paths(scope.derived_dir, sha256)
    if not txt_path.is_file():
        return None
    canon = read_canon_file(txt_path)
    if e > len(canon):
        return None
    label = " ".join(canon[s:e].split())
    if not label:
        return None
    if len(label) > LABEL_MAX_CHARS:
        label = label[: LABEL_MAX_CHARS - 1].rstrip() + "…"
    return label


def chunk_picture(
    scope: ImageScope,
    *,
    kind: str,
    image_path: Any,
    sha256: str,
    span: tuple[int, int],
    figures: Sequence[Mapping[str, Any]],
    spans: Sequence[Any],
) -> dict[str, Any] | None:
    """The picture one chunk points at — ``{"url", "page", "page_url", "label"}`` — or ``None``.

    ``url`` is the figure crop (it must resolve under the request's pages root); ``page_url`` the full-page render of
    the crop's page when one exists (an OCR'd page; review L-3), else ``None``; ``label`` the figure's own caption or
    ``None``. ``span`` is the cited canonical span (the chunk's own, or a claim row's claim span inside it)."""
    if kind == "visual":
        path = image_path if isinstance(image_path, str) else None
    elif kind == "text":
        path = figure_path_for_span(span[0], span[1], figures, spans)
    else:
        path = None
    name = figure_crop_filename(path, sha256) if path is not None else None
    if name is None:
        return None
    page = crop_page(name)
    if (
        page is None
        or resolve_page_image(scope.pages_root, sha256, name.removesuffix(".png")) is None
    ):
        return None
    render = f"{page:04d}.png"
    page_url = (
        image_url(scope, sha256, render)
        if resolve_page_image(scope.pages_root, sha256, render.removesuffix(".png")) is not None
        else None
    )
    figure = next((f for f in figures if isinstance(f, Mapping) and f.get("path") == path), None)
    return {
        "url": image_url(scope, sha256, name),
        "page": page,
        "page_url": page_url,
        "label": _label(scope, sha256, figure),
    }


#: The document's picture facts as two select-list columns over alias ``d`` (``figures``, ``spans``): ``meta.figures``
#: projected to the three keys used — never the model description it also holds — and ``meta.figure_text_spans``.
#: ``jsonb_typeof`` guards both casts (an absent key, a JSON null or a scalar reads as an empty list). Shared by the
#: passage view's read and :data:`_ROWS_SQL`, so the two can never read different facts.
FIGURE_FACT_COLUMNS = (
    "(SELECT COALESCE(jsonb_agg(jsonb_build_object('path', f -> 'path', 'canon_end', f -> 'canon_end',"
    "                                              'human_caption', f -> 'human_caption')), '[]'::jsonb)"
    "   FROM jsonb_array_elements(CASE WHEN jsonb_typeof(d.meta -> 'figures') = 'array'"
    "                                  THEN d.meta -> 'figures' ELSE '[]'::jsonb END) f) AS figures,"
    " CASE WHEN jsonb_typeof(d.meta -> 'figure_text_spans') = 'array'"
    "      THEN d.meta -> 'figure_text_spans' ELSE '[]'::jsonb END AS spans"
)

#: The cited chunks' picture facts in ONE read (index: the chunks pkey; the documents pkey). Review L-4 (a): each
#: DOCUMENT's facts are read once (``f``, one row per document), not once per cited chunk row (the select-list
#: subquery detoasts ``documents.meta``), and only for a document with a cited ``text`` or ``visual`` chunk (a visual
#: chunk reads ``figures`` for its label). Both CTEs are MATERIALIZED so the planner cannot inline ``f`` back into a
#: per-row subquery.
_ROWS_SQL = text(
    "WITH c AS MATERIALIZED ("
    "  SELECT chunk_id, doc_id, kind, image_path, char_start, char_end"
    "    FROM km.chunks WHERE chunk_id = ANY(:ids)"
    "), f AS MATERIALIZED ("
    "  SELECT d.doc_id, " + FIGURE_FACT_COLUMNS + "    FROM km.documents d"
    "   WHERE d.doc_id IN (SELECT doc_id FROM c WHERE kind IN ('text', 'visual'))"
    ")"
    " SELECT c.chunk_id, c.kind, c.image_path, c.char_start, c.char_end, d.sha256,"
    "        COALESCE(f.figures, '[]'::jsonb) AS figures, COALESCE(f.spans, '[]'::jsonb) AS spans"
    "   FROM c JOIN km.documents d USING (doc_id) LEFT JOIN f USING (doc_id)"
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))


def row_picture(
    scope: ImageScope, row: Mapping[Any, Any], span: tuple[int, int]
) -> dict[str, Any] | None:
    """:func:`chunk_picture` over a row carrying ``kind``, ``image_path``, ``sha256`` and the
    :data:`FIGURE_FACT_COLUMNS`; ``span`` is the cited canonical span. A file-system or decoding failure (an
    unreadable tree, a canon that is not UTF-8) is no picture, logged: the passage view still answers."""
    try:
        return chunk_picture(
            scope,
            kind=str(row["kind"]),
            image_path=row["image_path"],
            sha256=str(row["sha256"]),
            span=span,
            figures=row["figures"] if isinstance(row["figures"], list) else [],
            spans=row["spans"] if isinstance(row["spans"], list) else [],
        )
    except (OSError, ValueError, RuntimeError) as exc:
        # OI-1196 / OI-1218: the trace with every message withheld (an OSError can carry a path, a ValueError a value).
        log.error(
            "cited picture: the picture of one chunk could not be read; none is shown: %s",
            exc_trace(exc),
        )
        return None


def _uuid(v: Any) -> UUID | None:
    if isinstance(v, UUID):
        return v
    if isinstance(v, str):
        try:
            return UUID(v)
        except ValueError:
            return None
    return None


def _cited_refs(
    markdown: str, citations: Iterable[Any]
) -> list[tuple[int, UUID, tuple[int, int] | None]]:
    """``(cite_id, chunk_id, claim span or None)`` for every delivered citation the text marks and that resolves
    through a chunk (a point cite, a chunk cite, a claim row); a page cite has no chunk."""
    # Lazy: keeps this module light for the passage view and the image routes.
    from km.retrieval.post_checks import cited_ids

    marked = cited_ids(markdown)
    out: list[tuple[int, UUID, tuple[int, int] | None]] = []
    for c in citations:
        if not isinstance(c, Mapping):
            continue
        n = _ints(c.get("cite_id"))
        if n is None or n not in marked:
            continue
        kind = c.get("kind")
        span: tuple[int, int] | None = None
        if kind is None:
            chunk = _uuid(c.get("chunk_id"))
        elif kind == "chunk":
            chunk = _uuid(c.get("ref_id"))
        elif kind == "claim_row":
            chunk = _uuid(c.get("ref_id"))
            s, e = _ints(c.get("char_start")), _ints(c.get("char_end"))
            if s is not None and e is not None and s < e:
                span = (s, e)
        else:
            continue
        if chunk is not None:
            out.append((n, chunk, span))
    return out


def answer_pictures(
    conn: Any, markdown: Any, citations: Any, scope: ImageScope | None = None, *, cfg: Any = None
) -> list[dict[str, Any]]:
    """The pictures of one served answer, in cite order: ``{"cite_id", "chunk_id", "url", "page", "page_url",
    "label"}`` per CITED citation whose chunk points at a picture that resolves. ``conn`` is the request's own
    connection (the answer's own plane); ``scope`` defaults to :func:`request_image_scope` of ``cfg`` (the route's own
    configuration when it has one). Never raises: a failure is logged and the list is empty."""
    if not isinstance(markdown, str) or not isinstance(citations, list) or not citations:
        return []
    try:
        refs = _cited_refs(markdown, citations)
        if not refs:
            return []
        if scope is None:
            scope = request_image_scope(cfg)
        # A savepoint: a failed read must not abort the caller's transaction (the conversation read commits an
        # audit row after this).
        with conn.begin_nested():
            rows = {
                r["chunk_id"]: r
                for r in conn.execute(
                    _ROWS_SQL, {"ids": sorted({chunk for _, chunk, _ in refs})}
                ).mappings()
            }
        out: list[dict[str, Any]] = []
        for n, chunk, claim_span in sorted(refs, key=lambda r: r[0]):
            row = rows.get(chunk)
            if row is None:
                continue
            pic = row_picture(
                scope, row, claim_span or (int(row["char_start"]), int(row["char_end"]))
            )
            if pic is not None:
                out.append({"cite_id": n, "chunk_id": str(chunk), **pic})
        return out
    except Exception as exc:  # noqa: BLE001 — a picture lookup never fails a composed answer
        log.error(
            "cited picture lookup failed; the answer is served without pictures: %s", exc_trace(exc)
        )
        return []


def served_pictures(
    engine: Any, markdown: Any, citations: Any, *, cfg: Any = None
) -> list[dict[str, Any]]:
    """:func:`answer_pictures` on a fresh connection of ``engine`` (the request engine a ``final`` frame's worker
    holds), waited for at most :data:`FINAL_FRAME_PICTURES_TIMEOUT_S` (review L-4 (d)): the pool checkout and the
    read run on a helper thread bound to the caller's request plane and store (``bind_request_scope``, as the ask
    worker itself is), so a stuck checkout or a slow read costs the frame its pictures (logged), never the answer.
    ``cfg`` is the route's own configuration (no second read of km.toml). Never raises."""
    if not isinstance(markdown, str) or not isinstance(citations, list) or not citations:
        return []
    found: list[list[dict[str, Any]]] = []

    def lookup(_none: None) -> None:
        try:
            with engine.connect() as conn:
                # Its own connection and transaction: the bound also stops the read itself, so a timed-out lookup
                # ends and gives its connection back.
                conn.execute(
                    text(
                        "SET LOCAL statement_timeout = "
                        f"{int(FINAL_FRAME_PICTURES_TIMEOUT_S * 1000)}"
                    )
                )
                found.append(answer_pictures(conn, markdown, citations, cfg=cfg))
        except Exception as exc:  # noqa: BLE001 — a picture lookup never fails a composed answer
            log.error(
                "cited picture lookup failed; the answer is served without pictures: %s",
                exc_trace(exc),
            )

    try:
        helper = threading.Thread(
            target=pus_scope.bind_request_scope(lookup),
            args=(None,),
            name="km-cited-pictures",
            daemon=True,
        )
        helper.start()
        helper.join(FINAL_FRAME_PICTURES_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — a picture lookup never fails a composed answer
        log.error(
            "cited picture lookup failed; the answer is served without pictures: %s", exc_trace(exc)
        )
        return []
    if helper.is_alive():
        log.warning(
            "cited picture lookup timed out after %.1f s; the answer is served without pictures",
            FINAL_FRAME_PICTURES_TIMEOUT_S,
        )
        return []
    return found[0] if found else []
