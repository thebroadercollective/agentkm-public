"""THE tension plane's certificate — EMPTY at landing, so every machine dismissal REFUSES.

Pattern: ``km.claims.adjudication.certified.CERTIFIED_CONFIG_SHA`` (a PINNED constant, never computed
at import — a constant that recomputes itself from the live config can never disagree with it). The
three pins below are written by ONE commit only: the ratified certificate (owner D-IMPL), after the
pre-registered scorecard passes (PLAN rows T2/T3). Until then ``assert_apply_permitted`` raises for
every caller, with the reason named.

Three pins, because the certificate describes three things:

* ``TENSION_CERTIFIED_CONFIG_SHA`` — what the MACHINE decides with (``TensionConfig.scoring_sha``);
* ``TENSION_CERTIFIED_ROOT`` — which WEIGHTS it decided with, the engine-reported root READ during the
  certification scoring run (fold F-M3: the certificate records its own root, so moving the shared
  ``[adjudication].certified_root`` for the entity-merge plane cannot silently carry this plane);
* ``TENSION_CERTIFIED_PRODUCER_SHA`` — which contradiction ENGINE minted the population it was read on
  (``config.producer_sha``). R-109-32: the Wave 9 re-ingest changes the engine, so this pin is what
  forces stage 2 on the Wave 9 store before any apply there.

Scope (owner decision D3, PLAN §3): ``TENSION_CERTIFIED_CELLS`` lists the ``(ttype, script)`` cells the
certificate covers; a tension outside them is never machine-dismissed. Empty at landing.

A NAMED rehearsal on a throwaway clone may write under ``rehearsal=True`` (``assert_apply_permitted``):
refused when the database is ``km`` — the E-final store takes no machine dismissal in Wave 8 (R-109-32).
"""

from __future__ import annotations

TENSION_CERTIFIED_CONFIG_SHA: str | None = None
TENSION_CERTIFIED_ROOT: str | None = None
TENSION_CERTIFIED_PRODUCER_SHA: str | None = None
TENSION_CERTIFIED_CELLS: frozenset[tuple[str, str]] = frozenset()
CERTIFICATION_RECORD = ""

#: The one database name a rehearsal may never write to.
PRODUCTION_DB = "km"


class NotCertified(RuntimeError):
    """A machine dismissal was attempted without a matching certificate."""


def assert_apply_permitted(
    *,
    config_sha: str,
    live_root: str,
    producer_sha: str,
    database: str,
    rehearsal: bool = False,
) -> str:
    """Return the record marker (``"certified"`` / ``"rehearsal-uncertified"``) or raise.

    ``rehearsal`` lifts the certificate check ONLY on a database that is not ``km``; the rows it
    writes carry ``certified: false`` so nothing can ever read them as the certified plane's.
    """
    if rehearsal:
        assert_rehearsal_database(database, what="apply")
        return "rehearsal-uncertified"
    problems = []
    if TENSION_CERTIFIED_CONFIG_SHA is None:
        problems.append("no certificate exists (TENSION_CERTIFIED_CONFIG_SHA is unset)")
    else:
        if config_sha != TENSION_CERTIFIED_CONFIG_SHA:
            problems.append(
                f"configuration differs: live {config_sha} != certified {TENSION_CERTIFIED_CONFIG_SHA}"
            )
        if live_root != TENSION_CERTIFIED_ROOT:
            problems.append(f"serve differs: live root {live_root!r} != {TENSION_CERTIFIED_ROOT!r}")
        if producer_sha != TENSION_CERTIFIED_PRODUCER_SHA:
            problems.append(
                "the contradiction engine changed since certification (producer_sha "
                f"{producer_sha} != {TENSION_CERTIFIED_PRODUCER_SHA}) — a change-triggered "
                "re-certification is owed (R-109-32 stage 2)"
            )
    if problems:
        raise NotCertified(
            "machine tension dismissal REFUSED — only a certified machine plane acts on a tension (CLAUDE.md INV.03),"
            " and this one (OI-380) is not certified:\n  "
            + "\n  ".join(problems)
            + (f"\n  certificate: {CERTIFICATION_RECORD}" if CERTIFICATION_RECORD else "")
        )
    return "certified"


def assert_rehearsal_database(database: str, *, what: str) -> None:
    """Refuse a REHEARSAL-only act (``apply --rehearsal``, ``score --allow-uncertified-endpoint``) on
    ``km`` (r2 MAJOR-1: the lifted door is fenced to throwaway databases, like the rehearsal apply)."""
    if database == PRODUCTION_DB:
        raise NotCertified(
            f"refusing a REHEARSAL-only {what} on `km`: rehearsals (and any lifted serve door) run on a "
            "throwaway clone only, and the E-final store takes no machine dismissal in Wave 8 (owner "
            "ruling R-109-32)."
        )


def record_serve_root(rec: dict) -> str:
    """The engine root a decision record was SCORED under (its stamp), ``""`` when unstamped."""
    roots = rec.get("serve_roots") or {}
    return str(roots.get(rec.get("endpoint") or "", "")) if isinstance(roots, dict) else ""


def cell_in_scope(ttype: str, script: str) -> bool:
    return (ttype, script) in TENSION_CERTIFIED_CELLS
