"""OI-720 — the ONE definition of which documents a store-wide census counts.

R-135-4 left the rejected documents' rows in the store on purpose ('rejected' is terminal,
OI-707), and every store-wide reader went on counting them: an operator reading ``km status`` /
``km health`` saw a failure picture (quarantined regions, dropped graphics, degradation events)
of documents that are no longer in the corpus.

THE CONTRACT (shared by the ``km health`` readers and the ``km status`` readers — lane HEALTH and
lane STATUS, session 136; written in ``eval/reports/session-136/lanes/health/REPORT.txt``
§CONTRACT):

* A census counts a document's rows only while the document is LIVE:
  ``status NOT IN ('rejected', 'superseded')`` (:func:`live_doc_predicate`). In-flight documents
  (``intake`` / ``processing``) and ``quarantined`` ones STAY counted — they are, or will be, in
  the corpus, and a drain's failure picture must not vanish while it is being made.
* What a census excluded is never silently dropped: the line names it with
  :func:`excluded_clause` and the payload carries it under :data:`EXCLUDED_KEY` (a dict of the
  same field names, counted on the excluded documents only), beside
  ``{SCOPE_KEY: SCOPE_LIVE}``. An absent or zero excluded count renders nothing.
* Rows with NO document (a degradation event whose subject is not a document) are not touched.
"""

from __future__ import annotations

__all__ = [
    "EXCLUDED_DOC_STATUSES",
    "EXCLUDED_KEY",
    "SCOPE_KEY",
    "SCOPE_LIVE",
    "excluded_clause",
    "excluded_doc_predicate",
    "live_doc_predicate",
]

#: Statuses whose documents are no longer in the corpus. Order is the rendering order.
EXCLUDED_DOC_STATUSES: tuple[str, ...] = ("rejected", "superseded")

#: The payload key every OI-720 census writes: ``{SCOPE_KEY: SCOPE_LIVE}``.
SCOPE_KEY = "census_scope"
SCOPE_LIVE = "live_documents"

#: The payload key carrying the same field names counted on the EXCLUDED documents only.
EXCLUDED_KEY = "on_excluded_docs"

_IN_LIST = "(" + ", ".join(f"'{s}'" for s in EXCLUDED_DOC_STATUSES) + ")"


def _col(alias: str) -> str:
    if alias and not alias.isidentifier():
        raise ValueError(f"alias {alias!r} is not a bare SQL identifier")
    return f"{alias}.status" if alias else "status"


def live_doc_predicate(alias: str = "") -> str:
    """SQL boolean over ``km.documents`` (optionally aliased): the document is LIVE.

    A literal fragment (no bind parameters) so it composes into any ``text()`` statement."""
    return f"{_col(alias)} NOT IN {_IN_LIST}"


def excluded_doc_predicate(alias: str = "") -> str:
    """SQL boolean over ``km.documents``: the document is EXCLUDED from a census."""
    return f"{_col(alias)} IN {_IN_LIST}"


def excluded_clause(n: int, noun: str) -> str:
    """The rendered note for what a census left out. ``""`` when nothing was excluded."""
    n = int(n or 0)
    if n <= 0:
        return ""
    return f" [+{n:,} {noun} on rejected/superseded documents, excluded — OI-720]"
