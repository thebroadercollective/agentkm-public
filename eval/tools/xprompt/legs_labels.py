"""XPROMPT — THE LABELLED LEG S DOCUMENT OF THE S3 DOOR (TASKPLAN-XB2 3.9 CN-13 (d); card 18 O1 LEG S HALF; PREREG
r3 R7 (i); D-STATUS G-3). XB2-D owns it.

``labels_s`` writes what ``verdict s3 --labels-s`` reads: per language A_delta / B_delta (the kit's paired difference
X - T of Reading A, union view, and of Reading B's U share) and A_floor / B_floor (the 95 % paired interval of rep 0 -
rep 1 on the UNPLANTED pair, the rules' bootstrap), on [P] whole: T = rep 0, X = rep 1 (``synth.split_reps``).

  LABELS    the cache's own verdicts by the kit's keys (the r2 round's reads; nothing is relabelled), served through the
            namespace door (``legs_bounds.namespace_door``).
  KB2       ``kb2_level`` set (controller D-1448: KB2 targets L2): ``synth.kb2_predictions`` on the X half (seed
            ``known_bads.KB2.seed``). Each re-pointed fact is DIFFERENT in Reading A (every pair it is in) and U in
            Reading B (rubric-xc2-b-support-v1, "U different"), by construction, a tier-1 match included (its key
            fact's pair goes to the overlay and the fact to Reading B).
  KB1       ``kb1_level`` set (D-1448: KB1 at 1.00 is L1's door line): ``synth.kb1_predictions`` on the X half (seed
            ``known_bads.KB1.seed``; P4's lowercase rule): the dropped facts leave their key facts to the cache.
  FILLS     a pair the cache does not decide stays UNDECIDED and is counted, as legs_bounds counts it, on the
            PLANTED X side only: the figures are computed under both fills (WORST = A DIFFERENT / B U, BEST = A SAME /
            B S) and the one written as ``A_delta`` / ``B_delta`` is the fill AGAINST the line's pinned word (a
            known-bad: the BEST fill, the least harm X can show), the other printed beside it. The UNPLANTED sides
            (T, and X for the known-good line and the floor) must be fully decided: an undecided label there refuses
            (REVIEW-S3DOOR m2: T sits in both A_delta and the floor, so no one fill is against every line).
  SCORER    production's READING A / READING B rule as the kit scores it: ``xc2.score.score_view`` on
            ``xc2.tiers.tier_states`` (imported, never copied); the paired A difference by modeleval's
            ``paired_bootstrap_delta`` with the passage as the cluster (``xc2.score.compare``'s call), B by
            ``xc2.score._boot_ratio_diff``; the rules' bootstrap n and seed (``margins.boot_seed``).

NOT A READING: the door's material (card 18 O1). Text-free output: counts, rates, intervals. No model, no DB.
"""

from __future__ import annotations

import importlib
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from xprompt import legs_bounds as LB
from xprompt import margins as MG

SCHEMA = "xp-labels-s/1"
VIEW = "union"  # Reading A's view of the door (card 18 O1: "Reading A (union)")
WORST = {"A": "DIFFERENT", "B": "U"}
BEST = {"A": "SAME", "B": "S"}
#: the reroute a tier-1 match to a re-pointed fact takes (not in xc2.tiers.REROUTE_TO_B: no Reading B label added)
KB2_REROUTE = "kb2_repointed"


class _Filled(Mapping[str, Mapping[str, Any]]):
    """A label mapping for ``score_view``: the overlay, else the served label, else the FILL (counted undecided).

    ``[key]`` always answers (the kit indexes only labels it requires). ``get(key)`` answers as the kit's plain dict
    of served labels does: the overlay or the served row, else the fill ONLY for a key in ``need`` (the facts that
    carry a Reading B label, ``tiers.needs_b``), else ``default`` — so a tier-1 fact the kit holds no label for stays
    None, exactly as in ``xc2.score``. Always TRUTHY (REVIEW-S3DOOR M1: ``score._a_outcome`` reads ``b_labels or {}``;
    a sized Mapping of length 0 would drop the supported-qualifier rule's Reading B)."""

    def __init__(
        self,
        reading: str,
        served: Mapping[tuple[str, str], Mapping[str, Any]],
        overlay: Mapping[str, Mapping[str, Any]],
        alias: Mapping[str, str],
        fill: str,
        need: frozenset[str] | set[str] = frozenset(),
    ) -> None:
        self.reading, self.served, self.overlay, self.alias, self.fill = (
            reading,
            served,
            overlay,
            alias,
            fill,
        )
        self.need = need
        self.undecided: set[str] = set()

    def _known(self, key: str) -> Mapping[str, Any] | None:
        if key in self.overlay:
            return self.overlay[key]
        return self.served.get((self.reading, self.alias.get(key, key)))

    def __getitem__(self, key: str) -> Mapping[str, Any]:
        row = self._known(key)
        if row is not None:
            return row
        self.undecided.add(key)
        return {"final": self.fill}

    def get(self, key: str, default: Any = None) -> Any:
        row = self._known(key)
        if row is not None:
            return row
        return self[key] if key in self.need else default

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and self._known(key) is not None

    def __bool__(self) -> bool:
        return True

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


def harness(
    rows: Sequence[Mapping[str, Any]],
) -> dict[tuple[int, str], dict[str, list[dict[str, Any]]]]:
    """``xc2.tiers.load_harness`` on rows in memory (no text is written outside local-only): {(rep, view): {pid:
    claims}}, the pass-1 view = the union's claims sighted in pass 1; a row with a plane error refuses."""
    from xc2 import tiers as T

    out: dict[tuple[int, str], dict[str, list[dict[str, Any]]]] = {}
    for n, r in enumerate(rows, 1):
        if r.get("error"):
            raise MG.Refused(
                f"predictions row {n} carries a plane error (a void run is never read)"
            )
        rep, pid = int(r["rep"]), str(r["pid"])
        claims = [dict(c) for c in r.get("claims") or []]
        for view in T.VIEWS:
            got = out.setdefault((rep, view), {})
            if pid in got:
                raise MG.Refused(f"predictions: passage row {n} appears twice in rep {rep}")
            got[pid] = [c for c in claims if view == "union" or 1 in (c.get("passes") or [])]
    return out


def kb2_overlay(
    unplanted: Sequence[Mapping[str, Any]],
    planted: Sequence[Mapping[str, Any]],
    items: Sequence[Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], int]:
    """(A overlay: every pair key a re-pointed fact is in -> DIFFERENT; B overlay: the re-pointed fact's key -> U;
    the re-pointed fact count). Rows align one to one (``synth.kb2_predictions`` copies)."""
    from xc2 import tiers as T

    n_keys = {it.id: len(it.claims) for it in items}
    a_over: dict[str, dict[str, Any]] = {}
    b_over: dict[str, dict[str, Any]] = {}
    n = 0
    for ru, rp in zip(unplanted, planted, strict=True):
        pid = str(rp["pid"])
        if str(ru["pid"]) != pid or int(ru["rep"]) != int(rp["rep"]):
            raise MG.Refused("KB2 overlay: the planted rows do not align with the unplanted ones")
        for _cu, cp in zip(ru.get("claims") or [], rp.get("claims") or [], strict=True):
            if not cp.get("synth_repointed"):
                continue
            n += 1
            fk = T.fact_key(pid, cp)
            b_over[fk] = {"final": "U", "synth": "KB2 re-pointed"}
            for gi in range(n_keys.get(pid, 0)):
                a_over[T.pair_key(pid, gi, fk)] = {"final": "DIFFERENT", "synth": "KB2 re-pointed"}
    return a_over, b_over, n


def route_repointed(view_rows: Sequence[dict[str, Any]]) -> int:
    """KB2 BY CONSTRUCTION reaches a tier-1 match too: a key fact whose tier-1 partner is a re-pointed fact takes the
    reroute ``KB2_REROUTE`` when it has none (REVIEW-S3DOOR m1: an existing reroute is kept; either way the pair goes
    to Reading A's overlay, DIFFERENT), and the fact leaves the tier-1 class so that it carries a Reading B label
    (its overlay: U). Returns the tier-1 matches routed."""
    from xc2 import tiers as T

    n = 0
    for r in view_rows:
        for k in r["keys"]:
            if k["cls"] == T.A_CORRECT_T1 and r["pred"][k["pi"]].get("synth_repointed"):
                if k.get("reroute") is None:
                    k["reroute"] = KB2_REROUTE
                r["facts"][k["pi"]]["cls"] = T.B_UNALIGNED_KEY
                n += 1
    return n


def _score(
    items: Sequence[Any],
    rows: Sequence[Mapping[str, Any]],
    served: Mapping[tuple[str, str], Mapping[str, Any]],
    a_over: Mapping[str, Mapping[str, Any]],
    b_over: Mapping[str, Mapping[str, Any]],
    fill: Mapping[str, str],
) -> tuple[dict[str, Any], dict[str, int], int]:
    """(score_view's per-unit detail of rep X's union view, undecided counts, tier-1 matches on a re-pointed fact)."""
    from xc2 import score as S
    from xc2 import tiers as T

    states = T.tier_states(items, harness(rows))
    reps = sorted({rep for rep, _v in states})
    if len(reps) != 1:
        raise MG.Refused(f"one rep a side: the rows hold reps {reps}")
    view_rows = states[(reps[0], VIEW)]
    t1_on_repointed = route_repointed(view_rows)
    need = {f["key"] for r in view_rows for f in r["facts"] if T.needs_b(r, f)}
    fa = _Filled("A", served, a_over, {}, fill["A"])
    fb = _Filled("B", served, b_over, {}, fill["B"], need)
    _fig, detail, _conf = S.score_view(items, view_rows, fa, fb)
    return detail, {"A": len(fa.undecided), "B": len(fb.undecided)}, t1_on_repointed


def _a_units(detail: Mapping[str, Any], lang_of: Mapping[str, str], lang: str) -> dict[str, float]:
    return {
        k: 1.0 if v == "CORRECT" else 0.0
        for k, v in detail["A"].items()
        if lang_of.get(k.split("|")[0]) == lang
    }


def _b_units(
    detail: Mapping[str, Any], lang_of: Mapping[str, str], lang: str
) -> dict[str, list[float]]:
    return {p: [float(x) for x in v] for p, v in detail["B"].items() if lang_of.get(p) == lang}


def _paired_a(x: Mapping[str, float], t: Mapping[str, float], n: int, seed: int) -> dict[str, Any]:
    """xc2.score.compare's READING A paired difference x - t (modeleval's paired bootstrap, passage clusters)."""
    from xc2 import score as S

    if str(S.REPO / "modeleval") not in sys.path:
        sys.path.insert(0, str(S.REPO / "modeleval"))
    bs = importlib.import_module("kmeval.stats.bootstrap")
    if not x or not t:
        return {"delta": None, "lo": None, "hi": None, "n": 0}
    d = bs.paired_bootstrap_delta(x, t, n=n, seed=seed, clusters={k: k.split("|")[0] for k in t})
    return {"delta": round(d.delta, 4), "lo": round(d.lo, 4), "hi": round(d.hi, 4), "n": d.n}


def labels_s(
    rules: Mapping[str, Any],
    p_run: Path,
    cache: Path,
    *,
    kb2_level: float | None = None,
    kb2_seed: str = "xb2-kb2-1",
    kb1_level: float | None = None,
    kb1_seed: str = "xb2-kb1-1",
) -> dict[str, Any]:
    """The ``verdict s3 --labels-s`` document on [P] (rep 0 as T, rep 1 as X): no level = the unplanted pair (the
    known-good's Leg S half); ``kb2_level`` = KB2 on the X half (L2's line); ``kb1_level`` = KB1 on the X half (L1's
    line); one known-bad at a time. NOT A READING."""
    from xc2 import score as S
    from xc2 import tiers as T

    from xprompt import synth as SY

    if kb2_level is not None and kb1_level is not None:
        raise MG.Refused("labels_s: one known-bad a document (KB2 or KB1)")
    seed = MG.boot_seed(rules)
    n_boot = int(MG.get(rules, "bootstrap", "n"))
    comp = LB.computed_namespace()
    ns, notes = LB.namespace_door(rules, Path(cache), True, comp)
    _L, M = LB._kit()
    served, records = M.load_cache([Path(cache).resolve()], ns)
    items, man_sha = T.load_items()
    lang_of = {it.id: it.language for it in items}
    rd = SY.load_run(Path(p_run))
    t_rd, x_rd = SY.split_reps(rd)
    worst, best = WORST, BEST
    t_det, t_und, _ = _score(items, t_rd.predictions, served, {}, {}, worst)
    x0_det, x0_und, _ = _score(items, x_rd.predictions, served, {}, {}, worst)
    if any(t_und.values()) or any(x0_und.values()):
        # REVIEW-S3DOOR m2: only the planted X side is filled (against its line's word); an unplanted side the cache
        # does not decide has no fill that is against every line at once (T sits in A_delta and in the floor)
        raise MG.Refused(
            f"labels_s: the unplanted pair holds undecided labels (T {t_und}, X {x0_und}): the door reads none"
        )
    plant: dict[str, Any] | None = None
    a_over: dict[str, dict[str, Any]] = {}
    b_over: dict[str, dict[str, Any]] = {}
    n_rep = 0
    if kb2_level is None and kb1_level is None:
        x_rows = x_rd.predictions
        governing, other = (
            worst,
            best,
        )  # against the known-good's word: the fill that shows the most harm
    else:
        if kb2_level is not None:
            x_p, pl = SY.kb2_predictions(x_rd, float(kb2_level), kb2_seed)
            a_over, b_over, n_rep = kb2_overlay(x_rd.predictions, x_p.predictions, items)
            plant = {
                "kb": "KB2",
                "level": kb2_level,
                "seed": kb2_seed,
                "by_language": pl.by_language,
            }
        else:
            from xprompt import census

            x_p, pl = SY.kb1_predictions(x_rd, float(kb1_level or 0.0), kb1_seed, census.p4lib())
            plant = {
                "kb": "KB1",
                "level": kb1_level,
                "seed": kb1_seed,
                "by_language": pl.by_language,
            }
        x_rows = x_p.predictions
        governing, other = (
            best,
            worst,
        )  # against the known-bad's word: the fill that shows the least harm
    xg_det, xg_und, t1_rep = _score(items, x_rows, served, a_over, b_over, governing)
    xo_det, xo_und, _ = _score(items, x_rows, served, a_over, b_over, other)
    out_lang: dict[str, Any] = {}
    for lang in sorted({lang_of[p] for p in t_det["B"]}):
        ta, x0a = _a_units(t_det, lang_of, lang), _a_units(x0_det, lang_of, lang)
        tb, x0b = _b_units(t_det, lang_of, lang), _b_units(x0_det, lang_of, lang)
        xga, xoa = _a_units(xg_det, lang_of, lang), _a_units(xo_det, lang_of, lang)
        xgb, xob = _b_units(xg_det, lang_of, lang), _b_units(xo_det, lang_of, lang)
        out_lang[lang] = {
            "A_delta": _paired_a(xga, ta, n_boot, seed),
            "A_floor": _paired_a(ta, x0a, n_boot, seed),
            "B_delta": S._boot_ratio_diff(xgb, tb, 1, 0, seed=seed),
            "B_floor": S._boot_ratio_diff(tb, x0b, 1, 0, seed=seed),
            "A_delta_other_fill": _paired_a(xoa, ta, n_boot, seed),
            "B_delta_other_fill": S._boot_ratio_diff(xob, tb, 1, 0, seed=seed),
            "key_facts": len(ta),
            "passages": len(tb),
            # the CORRECT counts behind A (the cross-check against legs_bounds' bound and the kit's score)
            "A_correct": {
                "T": int(sum(ta.values())),
                "X_unplanted": int(sum(x0a.values())),
                "X": int(sum(xga.values())),
            },
        }
    return {
        "schema": SCHEMA,
        "material": "[P]: rep 0 as T, rep 1 as X (synth.split_reps); the cache's own verdicts",
        "view": VIEW,
        "plant": plant,
        "repointed_facts": n_rep,
        "tier1_matches_on_a_repointed_fact": t1_rep,
        "fill_written": "BEST (A SAME, B S)" if governing is best else "WORST (A DIFFERENT, B U)",
        "undecided": {
            "T": t_und,
            "X_unplanted": x0_und,
            "X_written_fill": xg_und,
            "X_other_fill": xo_und,
        },
        "by_language": out_lang,
        "cache": records,
        "dataset_manifest_sha256": man_sha,
        "namespace": ns,
        "notes": notes,
        "of_record": False,
        "stamp": "NOT A READING",
    }


def l_words(rules: Mapping[str, Any], doc: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """L1's and L2's words per language on a labels_s document, by ``verdict.l_reading`` (the S3 rule itself:
    L1 harm when A_delta < -margin, L2 harm when B_delta > margin; margin = max(abs_min, the floor's far end))."""
    from xprompt import verdict as V

    a_min = MG.number(rules, "figures", "S.reading_a_paired", "abs_min")
    b_min = MG.number(rules, "figures", "S.reading_b_paired", "abs_min")
    return {
        lang: {
            "L1": V.l_reading(b.get("A_delta"), b.get("A_floor"), a_min, False)["state"],
            "L2": V.l_reading(b.get("B_delta"), b.get("B_floor"), b_min, True)["state"],
        }
        for lang, b in sorted((doc.get("by_language") or {}).items())
    }


def l1_words(rules: Mapping[str, Any], doc: Mapping[str, Any]) -> dict[str, str]:
    """L1's word per language (``l_words``' L1 column)."""
    return {lang: w["L1"] for lang, w in l_words(rules, doc).items()}


def counts_line(doc: Mapping[str, Any]) -> str:
    c: Counter[str] = Counter()
    for side, d in (doc.get("undecided") or {}).items():
        for reading, n in d.items():
            c[f"{side}:{reading}"] = int(n)
    return " ".join(f"{k}={v}" for k, v in sorted(c.items()))
