"""M12 KIT L3-H, THE HEADROOM REASON (B3; PREREG-xc2-r4 R7 (i) (a); CARD-XPROMPT 7.1 L3-H; CONTRACT-S3A section 5).

Card 7.1 L3-H, verbatim: "When L3 does not hold in en or ru and the upper end of T_nn's own 95 % document interval is
under 0.10 there, the word stays NO GAIN and its reason is NO HEADROOM: today's prompt lists under a tenth non-names in
that language on this model. The relay says exactly that, never that xp1's naming failed, and carries FH, LH and the
type agreement as figures." (T_nn's interval: the same resampler read against a zero row a document. No change to
decide_m12, which already returns NO GAIN; the reason is the S3 report's. L3 stays absolute at 0.10: no bar moves.
The word NO HEADROOM is read on the full draw alone; the canary only triggers the question of 4.2 row 30.)

HOW (no figure of its own beyond the interval the pinned scorer does not print):
  rows      per language, per document [T1 entries not a name, T1 entries], the verdict map, unsure and UNRESOLVED
            out: m12.score's own L3a rows, rebuilt with the pinned ``m12.final_label`` and checked to sum to
            m12.json's T_nn k and n (else refused: the rows would not be the scorer's).
  interval  the pinned ``xc2.score._boot_ratio_diff(rows, zero, 0, 1, seed=the rules' bootstrap seed)``, ``zero`` = a
            row of zero non-names a document (the document's own entry count as its denominator, so the zero side's
            ratio is defined wherever T_nn's is; any positive denominator gives the same interval).
  reason    NO HEADROOM in a language of ``languages.cells`` (en, ru) when decide_m12's L3 there is not "gain" and the
            interval's upper end is under the rules' L3 min_difference (0.10); only when M12's word is NO GAIN (the
            word the text says "stays"); the word itself is never changed (decide_m12 is not touched).
  printed   T_nn's upper end per language always (report-only, whatever the word; A-20).
  full draw state.json's n must be fixed and equal m12.json's n (the canary is never read here; EVAL.10).
Writes local-only/score/headroom.json (counts, rates, words). Counts and words only on stdout.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G
from m12kit import state as ST

SCHEMA = "xp-m12kit-headroom/1"
FILE = "headroom.json"
REASON = "NO HEADROOM"

Rows = dict[str, list[float]]


def t_nn_rows(
    rules: Mapping[str, Any],
    units: Mapping[str, Sequence[Mapping[str, Any]]],
    t1: Mapping[str, Mapping[str, Any]],
    labels: Mapping[str, Any],
) -> dict[str, Rows]:
    """lang -> document -> [T1 entries not a name, T1 entries] under the verdict map (m12.score's L3a rows)."""
    from xprompt import m12

    lab: dict[tuple[str, str], dict[str, Any]] = {}
    for row in labels.get("units") or []:
        lab[(str(row["chunk_id"]), str(row["surface"]))] = m12.final_label(
            rules, row.get("reads") or []
        )
    out: dict[str, Rows] = {}
    for lang in sorted(units):
        rows: Rows = {}
        for u in units[lang]:
            cid, doc = str(u["chunk_id"]), str(u["doc_id"])
            rows.setdefault(doc, [0.0, 0.0])
            t_ents = t1.get(cid, {})
            for s in u["surfaces"]:
                if (cid, s) not in lab:
                    raise K.Refused(
                        f"headroom: a surface of a drawn unit ({lang}) carries no label"
                    )
                fl = lab[(cid, s)]
                if fl["final"] in (m12.UNSURE, m12.UNRESOLVED) or s not in t_ents:
                    continue
                rows[doc][0] += fl["final"] != m12.NAME
                rows[doc][1] += 1
        out[lang] = rows
    return out


def zero_rows(rows: Mapping[str, Sequence[float]]) -> Rows:
    """A row of zero non-names a document (its own entry count as the denominator)."""
    return {d: [0.0, float(r[1])] for d, r in rows.items()}


def interval(rules: Mapping[str, Any], rows: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    """T_nn's own 95 % document interval: the pinned resampler against the zero row (the rules' bootstrap seed)."""
    from xc2 import score as S
    from xprompt import margins as MG

    return S._boot_ratio_diff(rows, zero_rows(rows), 0, 1, seed=MG.boot_seed(rules))


def read(
    rules: Mapping[str, Any], m12doc: Mapping[str, Any], rows: Mapping[str, Rows]
) -> dict[str, Any]:
    """headroom.json's body from m12.json and the T_nn rows (refuses rows that do not sum to m12.json's T_nn)."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    bar = MG.number(rules, "rules", "L3", "min_difference")
    cells = MG.languages(rules, "cells")
    dm = V.decide_m12(rules, m12doc)
    bl = m12doc.get("by_language") or {}
    per: dict[str, Any] = {}
    for lang in [*cells, *MG.languages(rules, "printed")]:
        if lang not in bl:
            continue
        b = bl[lang]
        r = rows.get(lang) or {}
        tn = b.get("T_nn") or {}
        k, n = sum(x[0] for x in r.values()), sum(x[1] for x in r.values())
        if (k, n) != (float(tn.get("k") or 0), float(tn.get("n") or 0)):
            raise K.Refused(
                f"headroom: the T_nn rows of {lang} ({int(k)}/{int(n)}) are not m12.json's T_nn "
                f"({tn.get('k')}/{tn.get('n')}): not the scorer's rows"
            )
        iv = interval(rules, r)
        p = (dm.get("per_language") or {}).get(lang) or {}
        l3 = p.get("L3")
        hi = iv.get("hi")
        nh = (
            lang in cells
            and dm.get("word") == "NO GAIN"
            and l3 is not None
            and l3 != "gain"
            and hi is not None
            and float(hi) < bar
        )
        per[lang] = {
            "T_nn": tn,
            "T_nn_interval": iv,
            "T_nn_upper": hi,
            "L3": l3 if l3 is not None else p.get("state"),
            "no_headroom": nh,
            "FH": b.get("FH"),
            "LH": b.get("LH"),
            "type_agreement": b.get("type_agreement"),
        }
    langs = [lang for lang in cells if (per.get(lang) or {}).get("no_headroom")]
    return {
        "schema": SCHEMA,
        "bar": bar,
        "m12_word": dm.get("word"),
        "reason": REASON if langs else None,
        "no_headroom_languages": langs,
        "by_language": per,
        "note": "the reason is the S3 report's; the word is decide_m12's, unchanged (card 7.1 L3-H)",
    }


def _r(rate: Mapping[str, Any] | None) -> str:
    if not rate:
        return "-"
    return f"{int(rate.get('k') or 0)}/{int(rate.get('n') or 0)} ({rate.get('rate')})"


def lines(doc: Mapping[str, Any]) -> list[str]:
    """The headroom lines of the S3 report (counts, rates, words) and, per language with the reason, its relay."""
    out = [
        f"M12KIT HEADROOM: reason {doc['reason'] or 'none'} (M12 {doc['m12_word']}; bar {doc['bar']}; full draw)"
    ]
    for lang, p in doc["by_language"].items():
        iv = p["T_nn_interval"]
        out.append(
            f"M12KIT HEADROOM {lang}: T_nn {_r(p['T_nn'])} 95 % document interval {iv.get('lo')} .. {iv.get('hi')} "
            f"(documents {iv.get('n_passages')}); T_nn's upper end {p['T_nn_upper']} (report-only); L3 {p['L3']}; "
            f"reason {REASON if p['no_headroom'] else 'none'}"
        )
    for lang in doc["no_headroom_languages"]:
        p = doc["by_language"][lang]
        out.append(
            f"M12KIT HEADROOM RELAY {lang}: the word stays NO GAIN, its reason NO HEADROOM: today's prompt lists "
            f"under a tenth non-names in {lang} on this model (T_nn's upper end {p['T_nn_interval'].get('hi')} under "
            f"{doc['bar']}); FH {_r(p['FH'])}, LH {_r(p['LH'])}, type agreement {_r(p['type_agreement'])}"
        )
    return out


def run(run_root: Path) -> tuple[dict[str, Any], list[str]]:
    """After ``score``: headroom.json from score/m12.json, the label file and the full draw at the fixed n."""
    from xprompt import m12
    from xprompt import margins as MG

    run_root = Path(run_root)
    st = ST.load(run_root)
    if st.get("n") is None:
        raise K.Refused("headroom: n is not fixed: NO HEADROOM is read on the full draw alone")
    sd = Path(run_root) / "local-only" / "score"
    mp = sd / "m12.json"
    if not mp.is_file():
        raise K.Refused("headroom: score/m12.json is absent (score first)")
    m12doc = K.read_json(mp)
    if {str(k): int(v) for k, v in (m12doc.get("n") or {}).items()} != st["n"]:
        raise K.Refused(
            "headroom: m12.json is not the full draw at the fixed n (the canary is never read here)"
        )
    labels = K.read_json(Path(run_root) / "local-only" / "labels" / "labels.json")
    if K.sha_file(Path(run_root) / "local-only" / "labels" / "labels.json") != m12doc.get(
        "labels_sha256"
    ):
        raise K.Refused("headroom: labels.json is not the label file m12.json scored")
    mat = G.material(run_root)
    rules = MG.load_rules(K.RULES)
    draw = K.read_json(mat.draw)
    t1 = m12.side_entities(mat.t1, "T1")
    units = m12.pooled_units(m12.prefix(draw, st["n"]), t1, m12.side_entities(mat.x, "X"))
    doc = read(rules, m12doc, t_nn_rows(rules, units, t1, labels))
    doc |= {
        "m12_sha256": K.sha_file(mp),
        "n": st["n"],
        "rules_sha256": MG.rules_sha256(K.RULES),
        "of_record": bool(m12doc.get("of_record")),
        "stamp": m12doc.get("stamp"),
    }
    K.write_json(sd / FILE, doc)
    return doc, lines(doc)
