"""OI-502 / PREREG-oi341x (DRAFT) — the SEEDED draw of the cross-language strata (PK PLAN rev 3 rows 1-2).

Session 111, lane PK. Builds on the OI-341 draw primitives in ``oi341_subject_draw.py`` (imported,
never re-spelled: ``draw_pair``, ``refusal_for``, ``seed_record``, the READ ONLY fetchers) and leaves
the OI-341 DEFAULT run untouched (its ``PAIR_TARGETS`` table and golden key list are unchanged).

What it draws (PK PLAN rev 3 row 2; the numbers are :data:`BASE_TARGETS`):

* en-zh 30 zh seeds, of which UP TO :data:`FAMILY_SIDE_QUOTA` ``en-zh`` = 10 come from the zh members
  of the en/zh parallel families (5 families x family cap 2 today; fewer if the family side runs
  short — reported as ``family_side_quota.en-zh.drawn_from_family_side``, 10 on the executed draw);
* zh-zh = the SAME 30 seeds (``--paired-with zh-zh=en-zh``), en-es 16 es seeds, es-es = the SAME 16;
* zh-en 30 en seeds, es-en 20 en seeds, en-de 20 de seeds (the UNTREATED CONTROL R-110-17 spends —
  RD D6: read as the control BEFORE any German keyword leg ships);
* the FAMILY MIRROR (``--family-mirror 14``): en seeds from the en members of the en/zh and en/es
  families, pair ``en-en``, stratum ``family_mirror`` (the echo-balancing side, PK row 4).

Rules, each enforced in code:

* The REQUIRED pair set is DERIVED (:func:`required_pairs`) from the retrieval first-class set — the
  future key ``[retrieval.redesign] keyword_languages`` (R-110-4; renamed under the km.toml-only
  subtree by session-111 step 0; built by lane r2 later). Until the key exists the pinned list
  :data:`PINNED_KEYWORD_LANGUAGES` = {en, ru, zh, es} is read; once it exists, a value that differs
  REFUSES (a changed key is a new instrument). Adding ``fa`` is NOT config-only: the gold loader's
  ``pair`` Literal, ``oi341_subject_draw.DRAWABLE_PAIRS`` and this module must widen in code.
* FAMILIES are keyed by ACQUISITION identity (session-110 trap 7; PK p04 rev 2): the manifest
  ``pair_id``; else the ``pair_id`` of any member whose NORMALISED ``acquisition_url`` equals this
  one's; else the normalised URL. A family's source and scan twin are ONE family (they share the
  acquisition URL); SCAN TWINS (manifest ``scan_of`` set) are never drawn as seeds (they stay in the
  pool — the twin-asymmetry reading needs them). FAMILY CAP 2 seeds per family per stratum.
* DEPLOY MARKERS are excluded by doc_id (:data:`DEPLOY_MARKER_DOC_ID_PREFIXES`, the three markers
  CURRENT-STATE names; instance-minted, so a reset makes the rule vacuous, never wrong).
* Only the PROMOTED manifest is read (``[intake].manifest_path``): the S110 top-up is staged, NOT
  promoted (OI-504) — it is not drawn from.
* Paired seeds are ONE need unit: the draw mints ``need_id`` per seed; both questions of a paired
  seed carry it, and the pool/labelling/fold grade the unit ONCE (``oi341_gold_fold.expand_need_groups``).
* The PILOT (30 queries) is a PREFIX of each stratum (review n3): :data:`PILOT_SEEDS`.

Refusals are data (the OI-341 rule). Text-bearing outputs (seeds, the need-lane shards) go to
``--local-dir`` (a gitignored ``local-only/``); the committed ``--out-dir`` carries only counts,
ids and sha256s.

Usage (READ ONLY on ``km``)::

    PYTHONPATH=$PWD/src python eval/tools/oi341x_draw.py --dsn "$KM_LIVE_DSN" --seed 111 \\
        --out-dir eval/reports/session-111/lanes/pk/draw \\
        --local-dir eval/reports/session-111/lanes/pk/draw/local-only

Exit codes: 0 ok · 2 assertion/refusal (marker chunk drawn, required pair not covered, key mismatch)
· 3 DB/manifest unavailable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341_subject_draw as base  # noqa: E402

#: R-110-4's first-class RETRIEVAL set, pinned until ``[retrieval.redesign] keyword_languages``
#: exists (then that key is the source and a mismatch refuses).
PINNED_KEYWORD_LANGUAGES = ("en", "ru", "zh", "es")
KEYWORD_LANGUAGES_KEY = "retrieval.redesign.keyword_languages"
#: Non-first-class CONTROL languages (en->C only). de = the untreated control (R-110-17, RD D6).
CONTROL_LANGUAGES = ("de",)
PIVOT = "en"
#: Pairs the OI-341 pack already carries (re-pooled with the new strata under ONE source set —
#: PK row 1 (A)); this draw does not re-draw them.
CARRIED_PAIRS = ("en-en", "en-ru", "ru-en", "ru-ru")

#: The BASE strata drawn here and their seed counts (PK PLAN rev 3 row 2; section 1 table).
BASE_TARGETS = {"en-zh": 30, "zh-en": 30, "en-es": 16, "es-en": 20, "en-de": 20}
#: Paired strata: the second question on the SAME seed (review: never a second draw).
DEFAULT_PAIRED = {"zh-zh": "en-zh", "es-es": "en-es"}
#: Seeds a base stratum takes from the <side-language> members of the en/<side> families first.
FAMILY_SIDE_QUOTA = {"en-zh": ("zh", 10)}
DEFAULT_FAMILY_MIRROR = 14
FAMILY_CAP = 2
#: The three deploy markers CURRENT-STATE says to exclude from every census (doc_id prefixes).
DEPLOY_MARKER_DOC_ID_PREFIXES = ("cba4d01c", "91b5d329", "bbd01650")
#: The draw's seed languages: first-class retrieval set + controls.
SEED_LANGUAGES = tuple(dict.fromkeys((*PINNED_KEYWORD_LANGUAGES, *CONTROL_LANGUAGES)))
#: The 30-query pilot = the first N seeds of each BASE stratum (paired strata add their twin):
#: en-zh 6 (+ zh-zh 6) + en-es 4 (+ es-es 4) + zh-en 4 + es-en 3 + en-de 3 = 30 queries.
PILOT_SEEDS = {"en-zh": 6, "en-es": 4, "zh-en": 4, "es-en": 3, "en-de": 3}
DEFAULT_QID_START = 1001
TRUST_LABEL = "Fable-silver (machine, real-corpus) — PREREG-oi341x DRAFT subjects (OI-502)"

#: Session 113 lane L-PKD — the EN/RU OUT-OF-SAMPLE stratum (PREREG-oi341x Rev 1 §C; OI-511's en/ru cell). EN seeds
#: carry en-en + the paired ru-en question, RU seeds ru-ru + the paired en-ru question (one need unit per seed; a twin
#: shares the seed's document language). Targets are PREFIX-STABLE seed counts per side; the round takes the first K
#: surviving units per side in draw order (K by the dry price, §C).
ENRU_TARGETS = {"en-en": 8, "ru-ru": 8}
ENRU_PAIRED = {"ru-en": "en-en", "en-ru": "ru-ru"}
ENRU_QID_START = 2001
ENRU_NEED_START = 2001
ENRU_SEED = 113


class DrawRefusal(RuntimeError):
    """An input the oi341x draw refuses (key mismatch, uncovered required pair)."""


# ---------------------------------------------------------------------------------------------
# the required pair set (R-110-4)
# ---------------------------------------------------------------------------------------------


def keyword_languages(toml: dict[str, Any]) -> tuple[tuple[str, ...], str]:
    """``(languages, source)``: the pinned list, or the key once it exists (equal, else REFUSE)."""
    redesign = (toml.get("retrieval") or {}).get("redesign") or {}
    if "keyword_languages" not in redesign:
        return PINNED_KEYWORD_LANGUAGES, f"pinned (the key {KEYWORD_LANGUAGES_KEY} does not exist)"
    value = redesign["keyword_languages"]
    if not isinstance(value, list) or sorted(value) != sorted(PINNED_KEYWORD_LANGUAGES):
        raise DrawRefusal(
            f"{KEYWORD_LANGUAGES_KEY} = {value!r} differs from the PREREG-oi341x pinned list "
            f"{list(PINNED_KEYWORD_LANGUAGES)} — a changed first-class set is a NEW instrument "
            "(re-pre-register, widen the loader Literal and the draw's pair tables in code)"
        )
    return tuple(value), f"km.toml {KEYWORD_LANGUAGES_KEY} (equal to the pinned list)"


def required_pairs(toml: dict[str, Any]) -> tuple[str, ...]:
    """en->L, L->en, L->L for every first-class L != en, then en->C for every control C."""
    langs, _ = keyword_languages(toml)
    out: list[str] = [f"{PIVOT}-{PIVOT}"]
    for lang in langs:
        if lang == PIVOT:
            continue
        out += [f"{PIVOT}-{lang}", f"{lang}-{PIVOT}", f"{lang}-{lang}"]
    out += [f"{PIVOT}-{c}" for c in CONTROL_LANGUAGES]
    missing = [p for p in out if p not in base.DRAWABLE_PAIRS]
    if missing:
        raise DrawRefusal(f"required pairs the gold loader cannot carry: {missing}")
    return tuple(out)


def assert_coverage(toml: dict[str, Any], paired: dict[str, str]) -> None:
    """Every required pair is carried (OI-341) or drawn here (a base or a paired stratum)."""
    covered = set(CARRIED_PAIRS) | set(BASE_TARGETS) | set(paired)
    uncovered = [p for p in required_pairs(toml) if p not in covered]
    if uncovered:
        raise DrawRefusal(f"required pairs no stratum draws: {uncovered}")


# ---------------------------------------------------------------------------------------------
# families by ACQUISITION identity (ported from PK probe p04 rev 2 — the rule, not the code path)
# ---------------------------------------------------------------------------------------------

URL_LANG = (
    (re.compile(r"developer\.mozilla\.org/[A-Za-z-]+/docs/"), "developer.mozilla.org/docs/"),
    (re.compile(r"install\.[a-z-]+\.txt$"), "install.txt"),
    (re.compile(r"index\.[a-z-]+\.html$"), "index.html"),
    (re.compile(r"docs\.python\.org/[a-z-]+/3/"), "docs.python.org/3/"),
    (re.compile(r"/translations/zh_CN"), ""),
    (re.compile(r"/handbook/zh/"), "/handbook/"),
    (re.compile(r"//cn\."), "//"),
    (re.compile(r"/zh-cn/"), "/"),
)


def norm_url(url: str) -> str:
    """The acquisition URL with its LANGUAGE segment removed (p04 rev 2)."""
    out = "//" + url.split("://", 1)[-1]
    for pat, rep in URL_LANG:
        out = pat.sub(rep, out)
    return out.lstrip("/")


def family_keys(entries: list[dict[str, Any]]) -> dict[str, str]:
    """sha256 -> family key: ``pair_id`` | a paired member's ``pair_id`` by normalised URL |
    the normalised URL. An entry with neither a ``pair_id`` nor an ``acquisition_url`` has NO
    family (absent from the map)."""
    candidates: dict[str, set[str]] = defaultdict(set)
    for e in entries:
        if e.get("pair_id") and e.get("acquisition_url"):
            candidates[norm_url(e["acquisition_url"])].add(e["pair_id"])
    # Fable r1 NIT 6: a normalised URL shared by TWO different pair_ids is ambiguous — an
    # unpaired member there keeps the URL as its own key (joins neither), never last-writer-wins.
    # Probed on the promoted manifest: no such URL today (REPORT fold map).
    by_norm = {n: next(iter(ids)) for n, ids in candidates.items() if len(ids) == 1}
    out: dict[str, str] = {}
    for e in entries:
        url = e.get("acquisition_url")
        if e.get("pair_id"):
            out[e["sha256"]] = e["pair_id"]
        elif url:
            n = norm_url(url)
            out[e["sha256"]] = by_norm.get(n, n)
    return out


def is_scan_twin(entry: dict[str, Any] | None) -> bool:
    return bool(entry and entry.get("scan_of"))


def family_languages(docs: list[dict[str, Any]], family_of: dict[str, str]) -> dict[str, set[str]]:
    """family -> the DETECTED languages of its active/degraded documents."""
    out: dict[str, set[str]] = defaultdict(set)
    for d in docs:
        fam = family_of.get(str(d["sha256"]))
        if fam is not None and d.get("language"):
            out[fam].add(str(d["language"]))
    return dict(out)


# ---------------------------------------------------------------------------------------------
# the draw (pure — the DB reads are its only input)
# ---------------------------------------------------------------------------------------------


def eligible_seed_docs(
    docs: list[dict[str, Any]], manifest: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Drop deploy markers (by doc_id) and scan twins (never seeds); count both."""
    counts = {"deploy_marker": 0, "scan_twin": 0}
    kept: list[dict[str, Any]] = []
    for d in docs:
        if str(d["doc_id"])[:8] in DEPLOY_MARKER_DOC_ID_PREFIXES:
            counts["deploy_marker"] += 1
            continue
        if is_scan_twin(manifest.get(str(d["sha256"]))):
            counts["scan_twin"] += 1
            continue
        kept.append(d)
    return kept, counts


def _interleave(seeds: list[dict[str, Any]], seed: int, stratum: str) -> list[dict[str, Any]]:
    """A seeded order over a stratum's seeds, so its PILOT prefix mixes both sub-draws."""
    ordered = sorted(seeds, key=lambda s: (str(s["sha256"]), str(s["chunk_id"])))
    base._rng(seed, stratum, "order").shuffle(ordered)
    return ordered


def draw_strata(
    docs: list[dict[str, Any]],
    chunks_by_doc: dict[str, list[dict[str, Any]]],
    manifest: dict[str, dict[str, Any]],
    *,
    seed: int,
    targets: dict[str, int] | None = None,
    family_mirror: int = DEFAULT_FAMILY_MIRROR,
    doc_cap: int = base.DEFAULT_DOC_CAP,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """``({stratum: seeds}, per-stratum stats)`` for the BASE strata and the family mirror."""
    targets = targets if targets is not None else dict(BASE_TARGETS)
    family_of = family_keys(list(manifest.values()))
    fam_langs = family_languages(docs, family_of)
    seed_docs, excluded = eligible_seed_docs(docs, manifest)
    out: dict[str, list[dict[str, Any]]] = {}
    stats: dict[str, Any] = {"excluded_documents": excluded}
    common = {
        "seed": seed,
        "doc_cap": doc_cap,
        "languages": SEED_LANGUAGES,
        "family_of": family_of,
        "family_cap": FAMILY_CAP,
    }
    for stratum, want in targets.items():
        refusals: Counter[str] = Counter()
        drawn: list[dict[str, Any]] = []
        quota = FAMILY_SIDE_QUOTA.get(stratum)
        if quota is not None:
            side, n_side = quota
            side_fams = {f for f, ls in fam_langs.items() if {PIVOT, side} <= ls}
            in_side = [d for d in seed_docs if family_of.get(str(d["sha256"])) in side_fams]
            rest = [d for d in seed_docs if family_of.get(str(d["sha256"])) not in side_fams]
            part_a, ref_a = base.draw_pair(
                stratum, in_side, chunks_by_doc, manifest, want=min(n_side, want),
                rng_tag=f"{stratum}|family", **common,
            )  # fmt: skip
            part_b, ref_b = base.draw_pair(
                stratum, rest, chunks_by_doc, manifest, want=want - len(part_a),
                rng_tag=f"{stratum}|nonfamily", **common,
            )  # fmt: skip
            drawn = _interleave(part_a + part_b, seed, stratum)
            refusals.update(ref_a)
            refusals.update(ref_b)
            stats.setdefault("family_side_quota", {})[stratum] = {
                "side_language": side,
                "families": sorted(side_fams),
                "wanted": n_side,
                "drawn_from_family_side": len(part_a),
            }
        else:
            drawn, ref = base.draw_pair(
                stratum, seed_docs, chunks_by_doc, manifest, want=want, **common
            )
            refusals.update(ref)
        for s in drawn:
            s["stratum"] = stratum
        out[stratum] = drawn
        stats[stratum] = {"target": want, "refusals": dict(sorted(refusals.items()))}
    if family_mirror:
        mirror_fams = {f for f, ls in fam_langs.items() if PIVOT in ls and ({"zh", "es"} & ls)}
        en_members = [
            d
            for d in seed_docs
            if family_of.get(str(d["sha256"])) in mirror_fams and d.get("language") == PIVOT
        ]
        drawn, ref = base.draw_pair(
            "en-en", en_members, chunks_by_doc, manifest, want=family_mirror,
            rng_tag="family_mirror", **common,
        )  # fmt: skip
        for s in drawn:
            s["stratum"] = "family_mirror"
        out["family_mirror"] = drawn
        stats["family_mirror"] = {
            "target": family_mirror,
            "families": sorted(mirror_fams),
            "en_member_documents": len(en_members),
            "refusals": dict(sorted(ref.items())),
        }
    return out, stats


#: The question languages written for one need unit, by its BASE stratum.
def question_languages(stratum: str, paired: dict[str, str]) -> list[str]:
    pair = "en-en" if stratum == "family_mirror" else stratum
    langs = [base.PAIR_QUERY_LANGUAGE[pair]]
    for twin, of in paired.items():
        if of == stratum:
            langs.append(base.PAIR_QUERY_LANGUAGE[twin])
    return langs


def mint(
    strata: dict[str, list[dict[str, Any]]],
    *,
    paired: dict[str, str],
    qid_start: int = DEFAULT_QID_START,
    need_start: int = 1,
    order: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[str]], list[dict[str, Any]]]:
    """``(query records, need units {need_id: [qid...]}, need-unit records)``.

    One NEED unit per drawn seed; one QUERY record per (unit, question language). qids are
    minted in a fixed order: strata in :data:`BASE_TARGETS` order then the family mirror, seeds in
    their drawn order, the base pair before its paired twin.
    """
    queries: list[dict[str, Any]] = []
    units: dict[str, list[str]] = {}
    unit_records: list[dict[str, Any]] = []
    order = order if order is not None else [*BASE_TARGETS, "family_mirror"]
    n_need = (
        need_start - 1
    )  # need_start (session 113): a new round never re-uses the pilot's need-0001..
    for stratum in order:
        for position, s in enumerate(strata.get(stratum, [])):
            n_need += 1
            need_id = f"need-{n_need:04d}"
            pairs = ["en-en" if stratum == "family_mirror" else stratum]
            pairs += [twin for twin, of in paired.items() if of == stratum]
            qids: list[str] = []
            for pair in pairs:
                qid = f"ret-{qid_start + len(queries):04d}"
                rec = {
                    **s,
                    "qid": qid,
                    "need_id": need_id,
                    "pair": pair,
                    "query_language": base.PAIR_QUERY_LANGUAGE[pair],
                    "stratum": stratum,
                    "stratum_position": position,
                }
                queries.append(rec)
                qids.append(qid)
            units[need_id] = qids
            unit_records.append(
                {
                    "need_id": need_id,
                    "stratum": stratum,
                    "stratum_position": position,
                    "qids": qids,
                    "question_languages": [base.PAIR_QUERY_LANGUAGE[p] for p in pairs],
                    "doc": s["doc"],
                    "sha256": s["sha256"],
                    "seed_chunk_id": s["chunk_id"],
                    "doc_language": s["doc_language"],
                    "family": s.get("family"),
                    "text": s.get("text"),
                }
            )
    return queries, units, unit_records


def pilot_units(unit_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The PILOT = the first :data:`PILOT_SEEDS` units of each base stratum (a prefix)."""
    return [
        u
        for u in unit_records
        if u["stratum"] in PILOT_SEEDS and u["stratum_position"] < PILOT_SEEDS[u["stratum"]]
    ]


def need_shard_rows(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The D-NEED lane's input rows (corpus text — local-only)."""
    return [
        {
            "need_id": u["need_id"],
            "doc": u["doc"],
            "seed_chunk_id": u["seed_chunk_id"],
            "text": u["text"],
        }
        for u in units
    ]


# ---------------------------------------------------------------------------------------------
# the BROAD stratum's substrate (RD REDESIGN-PLAN E.6; authored AFTER the Wave 9 re-ingest)
# ---------------------------------------------------------------------------------------------

#: E.6: an entity hub = a NON-hub entity with live claims in 5-30 documents (df by the C.3 count).
BROAD_ENTITY_DOCS = (5, 30)
BROAD_MIN_EVIDENCE_DOCS = 5


def fetch_entity_hubs(engine, lo: int = BROAD_ENTITY_DOCS[0], hi: int = BROAD_ENTITY_DOCS[1]):
    """Entities whose LIVE claims (``superseded_by IS NULL``) span ``lo..hi`` documents.

    Index-backed (``claims_entity_idx``, EXPLAIN in the lane's probes), READ ONLY, bounded by
    LIMIT, ids and counts only — no name, no text.
    """
    return base._read(
        engine,
        "SELECT entity_id::text AS entity_id, count(DISTINCT doc_id) AS n_docs FROM km.claims"
        " WHERE superseded_by IS NULL AND entity_id IS NOT NULL GROUP BY entity_id"
        " HAVING count(DISTINCT doc_id) BETWEEN :lo AND :hi ORDER BY entity_id LIMIT 20000",
        {"lo": lo, "hi": hi},
    )


def broad_substrate(
    hubs: list[dict[str, Any]],
    fam_langs: dict[str, set[str]],
    *,
    seed: int,
    n_entity: int,
) -> dict[str, Any]:
    """The seeded broad-stratum SUBSTRATE (never the questions): substrate (1) entity hubs and
    (2) parallel families with >= 2 active languages. Substrate (3) — dense neighbourhoods of a
    seed passage across >= 5 documents, the NON-graph source that keeps the stratum from being
    authored only through the KG (RD E.6 circularity) — needs the post-W9 store's embeddings and
    is taken then, by the same rule. Entity ids are instance-minted: this is a DRY RUN artefact
    on today's store; the stratum is authored after the W9 re-ingest (SESSION-PLAN L-R4)."""
    ordered = sorted(hubs, key=lambda h: str(h["entity_id"]))
    base._rng(seed, "broad", "entities").shuffle(ordered)
    families = sorted(f for f, ls in fam_langs.items() if len(ls) >= 2)
    return {
        "rule": (
            "E.6: >= 5 (target 5-15) evidence documents per item; substrate (1) entity hubs = "
            f"entities with live claims in {BROAD_ENTITY_DOCS[0]}-{BROAD_ENTITY_DOCS[1]} documents; "
            "(2) parallel families with >= 2 active languages; (3) dense neighbourhoods (post-W9)"
        ),
        "entity_hub_supply": len(hubs),
        "entity_hub_supply_by_n_docs": dict(
            sorted(Counter(int(h["n_docs"]) for h in hubs).items())
        ),
        "entity_hubs_drawn": [
            {"entity_id": h["entity_id"], "n_docs": int(h["n_docs"])} for h in ordered[:n_entity]
        ],
        "families_multi_language": families,
        "dense_neighbourhoods": "deferred to the post-W9 store (needs its embeddings)",
    }


# ---------------------------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------------------------


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    path.write_text(data, encoding="utf-8")
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def parse_paired(values: list[str] | None) -> dict[str, str]:
    if not values:
        return dict(DEFAULT_PAIRED)
    out: dict[str, str] = {}
    for v in values:
        twin, sep, of = v.partition("=")
        if not sep or of not in BASE_TARGETS or twin not in base.DRAWABLE_PAIRS:
            raise ValueError(f"--paired-with expects <pair>=<base stratum>, got {v!r}")
        if base.PAIR_DOC_LANGUAGE[twin] != base.PAIR_DOC_LANGUAGE[of]:
            raise ValueError(f"--paired-with {v}: a twin must share the seed's document language")
        out[twin] = of
    return out


def exclusion_shas(
    manifest: dict[str, dict[str, Any]],
    *,
    seed_files: list[Path],
    gold_packs: list[Path],
    pool_files: list[Path],
) -> tuple[dict[str, set[str]], dict[str, Any]]:
    """The out-of-sample exclusion sets by document sha256 (PREREG-oi341x Rev 1 §C):
    X1/X2 = seed files (``sha256`` per row), X3 = documents carrying a gold judgment (``judgments[].doc`` -> the
    manifest ``path`` -> sha256), X4 = documents with a candidate in a labelling pool (``candidates[].sha256``).

    Per FILE, keys that name no document of the promoted manifest are COUNTED (``unmatched_by_file``): an older draw
    can name documents a later store no longer holds, and excluding a document that cannot be drawn is vacuous, not
    wrong. A file NONE of whose keys match RAISES ``DrawRefusal`` (an exclusion written against another substrate
    would exclude nothing — the load_exclude_keys discipline)."""
    by_path = {str(e.get("path")): sha for sha, e in manifest.items() if e.get("path")}
    sets: dict[str, set[str]] = {"seeds": set(), "gold_docs": set(), "pool_docs": set()}
    unmatched: dict[str, int] = {}

    def _take(kind: str, f: Path, keys: list[str | None]) -> None:
        hit = [k for k in keys if k is not None and k in manifest]
        unmatched[str(f)] = len(keys) - len(hit)
        if not hit:  # an EMPTY exclusion file excludes nothing either (branch review r1 NIT 9)
            raise DrawRefusal(
                f"{f}: none of its {len(keys)} exclusion keys names a manifest document"
            )
        sets[kind].update(hit)

    for f in seed_files:
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").split("\n") if x.strip()]
        _take("seeds", f, [str(r["sha256"]) for r in rows])
    for f in gold_packs:
        keys: list[str | None] = []
        for line in f.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                keys += [
                    by_path.get(str(j.get("doc"))) for j in json.loads(line).get("judgments", [])
                ]
        _take("gold_docs", f, keys)
    for f in pool_files:
        keys = []
        for line in f.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                keys += [
                    str(c["sha256"])
                    for c in json.loads(line).get("candidates", [])
                    if c.get("sha256")
                ]
        _take("pool_docs", f, keys)
    counts: dict[str, Any] = {k: len(v) for k, v in sets.items()}
    counts["union"] = len(set().union(*sets.values()))
    counts["unmatched_keys_by_file"] = unmatched
    return sets, counts


def enru_main(args: argparse.Namespace) -> int:
    """The --enru-oos draw (READ ONLY on the DSN; seeds + need shard local-only; ids / counts / shas committed)."""
    manifest = base.load_manifest(args.manifest)
    try:
        sets, excl_counts = exclusion_shas(
            manifest,
            seed_files=list(args.exclude_docs or []),
            gold_packs=list(args.exclude_gold_docs or []),
            pool_files=list(args.exclude_pool_docs or []),
        )
    except DrawRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    excluded = set().union(*sets.values())
    engine = base._engine(args.dsn)
    fingerprint = base.substrate_fingerprint(engine)
    docs = base.fetch_documents(engine)
    kept = [d for d in docs if str(d["sha256"]) not in excluded]
    chunks = base.fetch_seed_chunks(engine, [str(d["doc_id"]) for d in kept], visual=False)
    strata, stats = draw_strata(
        kept, chunks, manifest, seed=args.seed, targets=dict(ENRU_TARGETS), family_mirror=0
    )
    drawn_ids = [s["chunk_id"] for ss in strata.values() for s in ss]
    if base.assert_no_markers(engine, drawn_ids):
        print("ASSERTION FAILED: graphic_dropped row(s) drawn", file=sys.stderr)
        return 2
    leaked = sorted({s["sha256"] for ss in strata.values() for s in ss} & excluded)
    if leaked:
        print(f"ASSERTION FAILED: {len(leaked)} excluded document(s) drawn", file=sys.stderr)
        return 2
    queries, units, unit_records = mint(
        strata, paired=dict(ENRU_PAIRED), qid_start=args.qid_start, need_start=args.need_start,
        order=list(ENRU_TARGETS),
    )  # fmt: skip
    local, out = args.local_dir, args.out_dir
    shas = {
        "subject-seeds.jsonl": _write_jsonl(local / "subject-seeds.jsonl", queries),
        "need-units.jsonl": _write_jsonl(local / "need-units.jsonl", unit_records),
        "need-shard.jsonl": _write_jsonl(local / "need-shard.jsonl", need_shard_rows(unit_records)),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "need-groups.json").write_text(
        json.dumps(units, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    keys = (
        "qid",
        "need_id",
        "pair",
        "query_language",
        "stratum",
        "stratum_position",
        "sha256",
        "chunk_id",
        "doc_language",
        "source_type",
    )
    (out / "query-index.jsonl").write_text(
        "".join(json.dumps({k: q.get(k) for k in keys}, sort_keys=True) + "\n" for q in queries),
        encoding="utf-8",
    )
    per_stratum = {
        st: {
            **stats.get(st, {}),
            "drawn": len(ss),
            "documents_drawn": len({s["sha256"] for s in ss}),
        }
        for st, ss in strata.items()
    }
    payload = {
        "tool": "eval/tools/oi341x_draw.py --enru-oos",
        "prereg": "eval/packs/retrieval-silver/PREREG-oi341x.md Rev 1 §C",
        "trust_label": TRUST_LABEL,
        "generated_utc": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "targets": ENRU_TARGETS,
        "paired": ENRU_PAIRED,
        "doc_cap": base.DEFAULT_DOC_CAP,
        "family_cap": FAMILY_CAP,
        "corpus_manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "exclusion_inputs": {
            "seeds": [str(p) for p in args.exclude_docs or []],
            "gold_docs": [str(p) for p in args.exclude_gold_docs or []],
            "pool_docs": [str(p) for p in args.exclude_pool_docs or []],
        },
        "exclusion_counts": excl_counts,
        "documents_after_exclusion": len(kept),
        "excluded_documents": stats["excluded_documents"],
        "strata": per_stratum,
        "queries": len(queries),
        "need_units": len(unit_records),
        "queries_by_pair": {
            p: sum(1 for q in queries if q["pair"] == p) for p in (*ENRU_TARGETS, *ENRU_PAIRED)
        },
        "qid_start": args.qid_start,
        "need_start": args.need_start,
        "local_only_sha256": shas,
        "substrate_fingerprint": fingerprint,
    }
    (out / "draw-manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                k: payload[k]
                for k in (
                    "exclusion_counts",
                    "documents_after_exclusion",
                    "queries",
                    "need_units",
                    "queries_by_pair",
                )
            }
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915 - one linear sequence
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--seed", type=int, default=None, help="default 111; 113 with --enru-oos")
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--out-dir", type=Path, required=True, help="committed: counts/ids/shas")
    ap.add_argument("--local-dir", type=Path, required=True, help="local-only: corpus text")
    ap.add_argument("--family-mirror", type=int, default=DEFAULT_FAMILY_MIRROR)
    ap.add_argument("--paired-with", action="append", metavar="PAIR=BASE")
    ap.add_argument("--qid-start", type=int, default=None)
    ap.add_argument(
        "--broad-substrate",
        type=int,
        default=0,
        metavar="N",
        help="also write broad-substrate.json (N entity hubs; ids only) — a DRY RUN before W9",
    )
    ap.add_argument(
        "--enru-oos", action="store_true", help="the EN/RU out-of-sample stratum (PREREG Rev 1 §C)"
    )
    ap.add_argument("--exclude-docs", type=Path, nargs="*", help="--enru-oos: seed JSONLs (X1, X2)")
    ap.add_argument("--exclude-gold-docs", type=Path, nargs="*", help="--enru-oos: gold packs (X3)")
    ap.add_argument(
        "--exclude-pool-docs", type=Path, nargs="*", help="--enru-oos: labelling pools (X4)"
    )
    ap.add_argument("--need-start", type=int, default=None)
    args = ap.parse_args(argv)
    if args.enru_oos:
        if "local-only" not in args.local_dir.parts:
            ap.error("--local-dir must be a local-only/ directory (corpus text never committed)")
        if not args.dsn:
            print("no DSN (pass --dsn)", file=sys.stderr)
            return 3
        # an EXPLICIT --seed / --qid-start is honoured, never silently rewritten (branch review r1 NIT 9); an id start
        # inside the pilot's range would collide with the pilot's ids and REFUSES
        args.seed = ENRU_SEED if args.seed is None else args.seed
        args.qid_start = ENRU_QID_START if args.qid_start is None else args.qid_start
        args.need_start = ENRU_NEED_START if args.need_start is None else args.need_start
        if args.qid_start < ENRU_QID_START or args.need_start < ENRU_NEED_START:
            ap.error(
                f"--enru-oos ids start at ret-{ENRU_QID_START} / need-{ENRU_NEED_START} or above"
            )
        return enru_main(args)
    args.seed = 111 if args.seed is None else args.seed
    args.qid_start = DEFAULT_QID_START if args.qid_start is None else args.qid_start
    try:
        paired = parse_paired(args.paired_with)
    except ValueError as exc:
        ap.error(str(exc))
    if "local-only" not in args.local_dir.parts:
        ap.error("--local-dir must be a local-only/ directory (corpus text never committed)")
    from km.common.config import load_config

    toml = load_config().toml
    try:
        kw_langs, kw_source = keyword_languages(toml)
        assert_coverage(toml, paired)
    except DrawRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    if not args.dsn:
        print("no DSN (pass --dsn)", file=sys.stderr)
        return 3
    try:
        manifest = base.load_manifest(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"manifest unavailable: {exc}", file=sys.stderr)
        return 3
    engine = base._engine(args.dsn)
    fingerprint = base.substrate_fingerprint(engine)
    docs = base.fetch_documents(engine)
    doc_ids = [str(d["doc_id"]) for d in docs]
    chunks = base.fetch_seed_chunks(engine, doc_ids, visual=False)
    strata, stats = draw_strata(
        docs, chunks, manifest, seed=args.seed, family_mirror=args.family_mirror
    )
    drawn_ids = [s["chunk_id"] for ss in strata.values() for s in ss]
    markers = base.assert_no_markers(engine, drawn_ids)
    if markers:
        print(f"ASSERTION FAILED: {markers} graphic_dropped row(s) drawn", file=sys.stderr)
        return 2
    queries, units, unit_records = mint(strata, paired=paired, qid_start=args.qid_start)
    pilot = pilot_units(unit_records)

    local = args.local_dir
    shas = {
        "subject-seeds.jsonl": _write_jsonl(local / "subject-seeds.jsonl", queries),
        "need-units.jsonl": _write_jsonl(local / "need-units.jsonl", unit_records),
        "need-shard-pilot.jsonl": _write_jsonl(
            local / "need-shard-pilot.jsonl", need_shard_rows(pilot)
        ),
        "need-shard-full.jsonl": _write_jsonl(
            local / "need-shard-full.jsonl", need_shard_rows(unit_records)
        ),
    }
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "pilot-qids.json").write_text(
        json.dumps([q for u in pilot for q in u["qids"]], indent=1) + "\n", encoding="utf-8"
    )
    (out / "pilot-need-ids.json").write_text(
        json.dumps([u["need_id"] for u in pilot], indent=1) + "\n", encoding="utf-8"
    )
    (out / "need-groups.json").write_text(
        json.dumps(units, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out / "query-index.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    k: q.get(k)
                    for k in (
                        "qid",
                        "need_id",
                        "pair",
                        "query_language",
                        "stratum",
                        "stratum_position",
                        "doc",
                        "sha256",
                        "chunk_id",
                        "doc_language",
                        "family",
                        "source_type",
                    )
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
            for q in queries
        ),
        encoding="utf-8",
    )
    per_stratum = {}
    for stratum, seeds in strata.items():
        per_stratum[stratum] = {
            **stats.get(stratum, {}),
            "drawn": len(seeds),
            # the EFFECTIVE n (PK r2 N2): questions from one document share its difficulty
            "documents_drawn": len({s["sha256"] for s in seeds}),
            "families_drawn": len({s.get("family") for s in seeds if s.get("family")}),
            "pilot_prefix": PILOT_SEEDS.get(stratum, 0),
        }
    manifest_payload = {
        "tool": "eval/tools/oi341x_draw.py",
        "prereg": "eval/packs/retrieval-silver/PREREG-oi341x.md (DRAFT — not pinned)",
        "trust_label": TRUST_LABEL,
        "generated_utc": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "doc_cap": base.DEFAULT_DOC_CAP,
        "family_cap": FAMILY_CAP,
        "corpus_manifest": str(args.manifest),
        "corpus_manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
        "keyword_languages": list(kw_langs),
        "keyword_languages_source": kw_source,
        "control_languages": list(CONTROL_LANGUAGES),
        "required_pairs": list(required_pairs(toml)),
        "carried_pairs": list(CARRIED_PAIRS),
        "paired": paired,
        "seed_languages": list(SEED_LANGUAGES),
        "family_key_rule": (
            "pair_id | a paired member's pair_id by normalised acquisition_url | the normalised "
            "acquisition_url (PK p04 rev 2); scan twins (manifest scan_of) never seeds"
        ),
        "excluded_documents": stats["excluded_documents"],
        "family_side_quota": stats.get("family_side_quota", {}),
        "strata": per_stratum,
        "queries": len(queries),
        "need_units": len(unit_records),
        "pilot": {
            "need_units": len(pilot),
            "queries": sum(len(u["qids"]) for u in pilot),
            "qids": [q for u in pilot for q in u["qids"]],
        },
        "qid_start": args.qid_start,
        "local_only_sha256": shas,
        "substrate_fingerprint": fingerprint,
    }
    if args.broad_substrate:
        broad = broad_substrate(
            fetch_entity_hubs(engine),
            family_languages(docs, family_keys(list(manifest.values()))),
            seed=args.seed,
            n_entity=args.broad_substrate,
        )
        (out / "broad-substrate.json").write_text(
            json.dumps(broad, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        manifest_payload["broad_substrate"] = {
            "file": "broad-substrate.json",
            "entity_hub_supply": broad["entity_hub_supply"],
            "entity_hubs_drawn": len(broad["entity_hubs_drawn"]),
            "families_multi_language": len(broad["families_multi_language"]),
        }
    (out / "draw-manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for stratum, row in per_stratum.items():
        print(
            f"{stratum}: drawn {row['drawn']}/{row.get('target')} from {row['documents_drawn']} "
            f"documents, refusals {row.get('refusals')}"
        )
    print(
        f"{len(queries)} queries / {len(unit_records)} need units; pilot "
        f"{manifest_payload['pilot']['queries']} queries -> {out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
