"""OI-686 K5 — the GOVERNING T1 extraction write inside ``km-eval --write-gates`` (lane s143-k5write, D-579).

The contract of record is lane T's K1-K5 (eval/reports/session-109/lanes/t/PLAN.txt row T.1 (f)); K1-K4 were built as
the REPORT-ONLY dry writer ``eval/tools/t1_w1_writer.py`` (with its re-scorer ``eval/tools/t1_w1_rescore.py``). K5 is
"tiers 1-2 inside the existing live --write-gates loop". This module is that loop's half: it holds the r3 instrument's
doors and its scorer, and MINTS the evidence stamp. ``km.evalx.runner.run`` calls :func:`check_instrument` before any
model call and :func:`score_reading` on the live extraction predictions; ``km.evalx.report.write_strata_gates`` calls
:func:`governing_rows`, which re-runs every door, re-scores the persisted predictions itself (review MINOR-1) and builds
the rows itself.

FAIL CLOSED. A live extraction ``--write-gates`` run writes ONLY the rows this module mints: f1 rows scored by the
signed r3 instrument (owner R-142-143; policy G at module-pin-r3, PREREG-w1-matcher-r3 at m-prereg-w1-matcher-r3, the
owner pin eval/packs/fact-match/pin-g-r3.json of R-136-48), the bar = the pin's ``bars_f1_lower`` (never km.toml's
``extraction_f1_min``).

POOLED PER LANGUAGE (owner R-143-74, amending R-142-143's 21-cell form; lane s143-trustrule). The verdict is ONE
pooled reading per language in :data:`POOLED_LANGUAGES` (en, ru): the scorer's own ``_lang/<l>`` tally (matched /
predicted / gold summed over every passage of the language, f1 from the sums — the figure the owner was shown,
eval/reports/session-143/lanes/s143-draincards/probes/oi686_c4_posture.py), written as one f1 row onto EVERY
claim-eligible cell of that language (14 rows), so ``km.claims.strata.stratum_failing`` reads it per cell unchanged.
zh has a pinned bar and writes NO row (R-143-74: its pooled row does not repeat; zh is trusted by ruling, R-143-77 /
R-143-80); a language trusted by ruling can never be pooled (refused). Each row's evidence states the pooling. No
pinned file changes: PREREG r3 section 9 puts this writer out of its scope and no pin hashes this module. The exact scorer's
``GateResult``\\ s never become rows on that path and never carry the key; rows already in ``km.strata_gates`` are never
touched or relabelled by anything here (they stay "suspect — under OI-487").

THE DOORS (:func:`check_instrument`; any one differing REFUSES with :class:`T1GoverningRefused`):
  P1 the pin record's bytes = :data:`PIN_SHA256` (a constant — the CLI takes no pin path);
  P2 the pin's kind / policy id / ruling of record (the dry writer's hardening (d)) / PREREG r3 path + tag (hardening
     (a)) / the bar derivation of record and its bars (hardening (b) + (c));
  P3 the PREREG bytes in the checkout = the bytes AT the tag = the pin's ``prereg_sha256``;
  P4 module-pin-r3.json: the pin names :data:`MODULE_PIN_PATH`; its checkout bytes = the pin's sha256 = its bytes AT
     the tag; and EVERY file it names hashes, at the running checkout, to its pinned sha256;
  P5 every other ``{path, sha256}`` the pin record names (bands as read, ceiling, the read, its review, the r3 bars file)
     hashes to its recorded sha256 at the checkout;
  P6 the RUNNING policy G (``km.claims.fact_match.load_policies``) has the pinned sha and bands state, and no pinned band
     (an embedder-free scorer cannot read one), and the running lexicon is the pinned qualifiers.toml;
  G1 (at scoring) the gold suite's content hash is the one r3 registered (:data:`GOLD_CONTENT_HASH`, the frozen copy
     eval/gold/frozen/extraction-9720f025 — PREREG-w1-matcher-r3-REVNOTE-20261117).

THE SCORER (:func:`score_cells`) is the dry re-scorer's tally, transcribed (src never imports eval/tools): per passage
``km.claims.fact_match.align`` under the shipped policy G, NO embedder; sides built as the FM-G pack builds them
(entity / attribute / value_raw / quote, the quote located in the passage text); f1_lower = MATCH only (UNDECIDED
counts as unmatched). Pinned equal to ``t1_w1_rescore.score_rep`` and the dry writer's rows by
tests/unit/evalx/test_t1_governing.py (parity on the committed FM-G predictions). The predictions are persisted beside
the report in the FM-G shape and scored FROM those bytes, so ``t1_w1_rescore`` re-scores the written rows from the file.

Zero model calls; no database (the write itself is ``km.evalx.report``'s, through ``km.claims.spot_check``).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from km.claims import fact_match as fm
from km.claims.strata import CLAIM_ELIGIBLE_SOURCE_TYPES, trusted_by_ruling
from km.claims.strata_trust import Trust
from km.common.config import REPO_ROOT
from km.common.degradations.labels import T1_SUSPECT_EVIDENCE_KEY
from km.common.jsonl import jsonl_lines

__all__ = [
    "EVIDENCE_KEY",
    "GOLD_CONTENT_HASH",
    "MODULE_PIN_PATH",
    "PIN_PATH",
    "PIN_SHA256",
    "POOLED_LANGUAGES",
    "POOLING_ID",
    "POOLING_RULING",
    "SCORER_ID",
    "Instrument",
    "T1GoverningReading",
    "T1GoverningRefused",
    "check_gold",
    "check_instrument",
    "governing_rows",
    "persist_predictions",
    "predictions_lines",
    "score_cells",
    "score_reading",
]

#: K1 — the key, imported (never restated). Its PRESENCE on an extraction T1 row is what clears "suspect".
EVIDENCE_KEY = T1_SUSPECT_EVIDENCE_KEY
#: The owner G pin of record (R-136-48) and its bytes. A CONSTANT: a governing run never chooses its own pin.
PIN_PATH = "eval/packs/fact-match/pin-g-r3.json"
PIN_SHA256 = "5114935a5711990f69025d86743e3fdfd7be3110302eea54b937d7d0e6c8a04c"
PIN_KIND = "fm-g-owner-pin-v1"
#: Hardening (a): the ONE pre-registration a governing stamp may cite.
PREREG_R3_PATH = "eval/packs/fact-match/PREREG-w1-matcher-r3.txt"
PREREG_R3_TAG = "m-prereg-w1-matcher-r3"
#: PREREG r3 §1 / §0 G3: the instrument = the four files this pin names; anchored at the r3 tag too.
MODULE_PIN_PATH = "eval/packs/fact-match/module-pin-r3.json"
#: Hardening (b)/(c): the B5 bar derivation of record (R-109-30 midpoints of the known-worse arms).
B5_DERIVATION_PATH = "eval/reports/session-136/lanes/tbpin/run/b5-bars.json"
B5_DERIVATION_SHA256 = "c86fcd9ebc7739b60a753d1714593e509a26f193a662a21afed227a34c01b196"
#: G1: the gold r3 registered (§2), read from its frozen copy since the 2026-11-17 revision note.
GOLD_CONTENT_HASH = "9720f0256bc4e9cc61ac029a2fe0bb3725f5afa2b70f7f015f41799de2be75f7"
#: The frozen copy the minter re-scores against (and its corpus, passed explicitly as draw_g does).
GOLD_ROOT = "eval/gold/frozen/extraction-9720f025"
GOLD_CORPUS_ROOT = "eval/corpus"
#: The scorer identity — the SAME id as the dry re-scorer (t1_w1_rescore.SCORER_ID), pinned equal by test: this is that
#: instrument, transcribed into src.
SCORER_ID = "w1-policy-G-tiers12-v1"
#: R-143-74 ("B: one row per language"): the languages whose governing verdict is ONE POOLED row. A CONSTANT citing
#: the ruling, so zh is absent BY RULE, never by accident of a missing bar (the pin still carries zh's bar, unread).
POOLED_LANGUAGES: tuple[str, ...] = ("en", "ru")
POOLING_RULING = "R-143-74"
#: The pooling's identity on a row's evidence (``evidence.pooling.id``): what ``km strata show`` marks a row by.
POOLING_ID = "per-language-pooled-v1"
_LEXICON_REL = "src/km/claims/data/fact_match/qualifiers.toml"
_PIN_FIELDS = (
    "pin",
    "ruling",
    "prereg_path",
    "prereg_tag",
    "prereg_sha256",
    "policy_id",
    "policy_sha",
    "bands_pinned",
    "bars_f1_lower",
    "module_pin",
    "bars_derivation",
    "ruling_source",
    "ruling_text_key",
)
#: P5: the pin record's other file pointers — (name, the object holding them, its path key, its sha256 key); each must
#: hold at the checkout. ``None`` = the pin record's top level.
_PIN_FILE_POINTERS = (
    ("bars_r3", None, "bars_r3_path", "bars_r3_sha256"),
    ("bands_as_read", "bands_as_read", "path", "sha256"),
    ("ceiling", "ceiling", "path", "sha256"),
    ("read.report", "read", "report_path", "report_sha256"),
    ("read.results", "read", "results_path", "results_sha256"),
    ("read_review", "read_review", "path", "sha256"),
)
_RULING_RE = re.compile(r"R-(\d+[a-z]?)-\d+")

TagReader = Callable[[Path, str, str], bytes]


class T1GoverningRefused(RuntimeError):
    """A governing T1 extraction write (OI-686 K5) cannot proceed: a pin differs, the gold is not the registered
    suite, or a row would be written without the r3 instrument. Raised before any row is written."""


@dataclass(frozen=True)
class Instrument:
    """The r3 instrument as the doors found it at the running checkout."""

    pin_sha256: str
    prereg_sha256: str
    prereg_tag: str
    policy_sha: str
    bands_pinned: bool
    lexicon_sha: str
    module_pin_sha256: str
    module_files: tuple[tuple[str, str], ...]
    bars: tuple[tuple[str, float], ...]
    ruling: str

    def fingerprint(self) -> dict[str, str]:
        return {
            "pin_sha256": self.pin_sha256,
            "prereg_sha256": self.prereg_sha256,
            "policy_sha": self.policy_sha,
            "lexicon_sha": self.lexicon_sha,
            "module_pin_sha256": self.module_pin_sha256,
        }


class T1GoverningReading(BaseModel):
    """The r3 reading of ONE live extraction suite run — the numbers only. It carries NO stamp: the evidence is minted
    by :func:`governing_rows` at write time, after the doors re-run."""

    scorer: str
    gold_content_hash: str
    instrument: dict[str, str]
    #: the persisted predictions file (``<out>/<run_id>.t1-predictions.jsonl``); "" until :func:`persist_predictions`
    predictions_file: str
    predictions_sha256: str
    #: cell key "source_type/language" (and the dry re-scorer's "_lang/<l>" / "_suite" rollups) -> its tally
    cells: dict[str, dict[str, Any]]
    #: the scored bytes, in memory only (never serialised into the report JSON)
    predictions_bytes: bytes = Field(default=b"", exclude=True, repr=False)


# ------------------------------------------------------------------------------------------------ the doors


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _read(root: Path, rel: str, what: str) -> bytes:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        raise T1GoverningRefused(f"{what} path {rel!r} leaves the repository")
    f = root / rel
    if not f.is_file():
        raise T1GoverningRefused(f"{what} {rel} does not exist at the running checkout")
    return f.read_bytes()


def _git_show(root: Path, tag: str, rel: str) -> bytes:
    r = subprocess.run(
        ["git", "-C", str(root), "show", f"refs/tags/{tag}:{rel}"],
        capture_output=True,
        check=False,
    )
    if r.returncode != 0:
        raise T1GoverningRefused(f"tag {tag!r} does not carry {rel} (git show rc {r.returncode})")
    return r.stdout


def _pointer(d: Mapping[str, Any], what: str) -> tuple[str, str]:
    if (
        not isinstance(d, Mapping)
        or not isinstance(d.get("path"), str)
        or not isinstance(d.get("sha256"), str)
    ):
        raise T1GoverningRefused(f"pin {what} must be {{path, sha256}}")
    return str(d["path"]), str(d["sha256"])


def _check_ruling(pin: Mapping[str, Any], root: Path) -> None:
    ruling = pin["ruling"]
    m = _RULING_RE.fullmatch(ruling) if isinstance(ruling, str) else None
    if m is None:
        raise T1GoverningRefused(
            f"pin ruling {ruling!r} is not exactly a ruling id R-<session>-<n>"
        )
    want_src = f"eval/reports/session-{m.group(1)}/owner-rulings.txt"
    if pin["ruling_source"] != want_src:
        raise T1GoverningRefused(
            f"pin ruling_source {pin['ruling_source']!r} is not ruling {ruling}'s rulings file {want_src}"
        )
    key = str(pin["ruling_text_key"])
    if not (key == ruling or key.startswith(ruling + " ") or key.startswith(ruling + "(")):
        raise T1GoverningRefused(f"pin ruling_text_key does not start with the ruling id {ruling}")
    text = _read(root, want_src, "rulings file").decode("utf-8")
    cut = len(ruling)
    if not any(
        line.startswith(key) and line[cut : cut + 1] in ("", " ", "(") for line in text.splitlines()
    ):
        raise T1GoverningRefused(
            f"ruling {ruling}: {want_src} carries no line starting with the pin's ruling_text_key"
        )


def _check_bars(pin: Mapping[str, Any], root: Path) -> dict[str, float]:
    path, sha = _pointer(pin["bars_derivation"], "bars_derivation")
    if path != B5_DERIVATION_PATH or sha != B5_DERIVATION_SHA256:
        raise T1GoverningRefused(
            f"bars_derivation {path} at {sha[:16]} is not the B5 derivation of record "
            f"({B5_DERIVATION_PATH} at {B5_DERIVATION_SHA256[:16]})"
        )
    raw = _read(root, B5_DERIVATION_PATH, "bars_derivation")
    if _sha(raw) != B5_DERIVATION_SHA256:
        raise T1GoverningRefused(
            f"bars_derivation {B5_DERIVATION_PATH} sha256 {_sha(raw)[:16]} != {B5_DERIVATION_SHA256[:16]}"
        )
    deriv = json.loads(raw.decode("utf-8"))
    if deriv.get("pin_ruling") != pin["ruling"]:
        raise T1GoverningRefused(
            f"bars_derivation pin_ruling {deriv.get('pin_ruling')!r} != the pin's ruling {pin['ruling']!r}"
        )
    mids = deriv.get("midpoint")
    if not isinstance(mids, dict) or not mids:
        raise T1GoverningRefused("bars_derivation carries no per-language midpoint")
    bars = pin["bars_f1_lower"]
    if not isinstance(bars, dict) or set(bars) != set(mids):
        raise T1GoverningRefused(
            f"pin bars cover {sorted(bars) if isinstance(bars, dict) else bars!r}; every gold language "
            f"{sorted(mids)} needs a bar and no other language may carry one"
        )
    out: dict[str, float] = {}
    for lang in sorted(mids):
        b, mid = bars[lang], mids[lang]
        for name, v in (("bar", b), ("midpoint", mid)):
            if (
                isinstance(v, bool)
                or not isinstance(v, int | float)
                or not math.isfinite(v)
                or not 0 < v < 1
            ):
                raise T1GoverningRefused(f"{name} for {lang!r} is not a number in (0, 1): {v!r}")
        if float(b) < float(mid):
            raise T1GoverningRefused(
                f"pin bar for {lang!r} {b} is below that language's known-worse midpoint {mid}"
            )
        out[lang] = float(b)
    return out


def check_instrument(*, root: Path = REPO_ROOT, tag_reader: TagReader = _git_show) -> Instrument:
    """Run every door (P1-P6 of the module docstring) at ``root``; return the instrument or REFUSE."""
    root = Path(root)
    raw_pin = _read(root, PIN_PATH, "owner pin record")
    if _sha(raw_pin) != PIN_SHA256:
        raise T1GoverningRefused(
            f"owner pin {PIN_PATH} sha256 {_sha(raw_pin)[:16]} != the pinned {PIN_SHA256[:16]}"
        )
    try:
        pin = json.loads(raw_pin.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise T1GoverningRefused(f"owner pin {PIN_PATH} is not JSON: {e}") from e
    missing = [k for k in _PIN_FIELDS if k not in pin]
    if missing:
        raise T1GoverningRefused(f"owner pin {PIN_PATH} lacks {missing}")
    if pin["pin"] != PIN_KIND:
        raise T1GoverningRefused(f"pin kind {pin['pin']!r} != {PIN_KIND!r}")
    if pin["policy_id"] != "G":
        raise T1GoverningRefused(f"pin names policy {pin['policy_id']!r}; the T1 instrument is G")
    _check_ruling(pin, root)
    bars = _check_bars(pin, root)
    # P3 — the PREREG, three ways
    if pin["prereg_path"] != PREREG_R3_PATH or pin["prereg_tag"] != PREREG_R3_TAG:
        raise T1GoverningRefused(
            f"pin names PREREG {pin['prereg_path']!r} at {pin['prereg_tag']!r}; the stamp cites only r3 "
            f"({PREREG_R3_PATH} at {PREREG_R3_TAG})"
        )
    prereg_here = _sha(_read(root, PREREG_R3_PATH, "PREREG"))
    prereg_tag = _sha(tag_reader(root, PREREG_R3_TAG, PREREG_R3_PATH))
    if prereg_here != prereg_tag:
        raise T1GoverningRefused(
            f"PREREG bytes in the checkout ({prereg_here[:16]}) differ from the tag's ({prereg_tag[:16]})"
        )
    if pin["prereg_sha256"] != prereg_here:
        raise T1GoverningRefused(
            f"pin prereg_sha256 {str(pin['prereg_sha256'])[:16]} != the PREREG bytes {prereg_here[:16]}"
        )
    # P4 — the module pin and every file it names
    mp_path, mp_sha = _pointer(pin["module_pin"], "module_pin")
    if mp_path != MODULE_PIN_PATH:
        raise T1GoverningRefused(f"pin module_pin {mp_path!r} is not {MODULE_PIN_PATH}")
    raw_mp = _read(root, MODULE_PIN_PATH, "module pin")
    if _sha(raw_mp) != mp_sha:
        raise T1GoverningRefused(
            f"module pin {MODULE_PIN_PATH} sha256 {_sha(raw_mp)[:16]} != the pin record's {mp_sha[:16]}"
        )
    if _sha(tag_reader(root, PREREG_R3_TAG, MODULE_PIN_PATH)) != mp_sha:
        raise T1GoverningRefused(
            f"module pin {MODULE_PIN_PATH} differs from its bytes at {PREREG_R3_TAG}"
        )
    files = json.loads(raw_mp.decode("utf-8")).get("files")
    if not isinstance(files, dict) or not files:
        raise T1GoverningRefused(f"module pin {MODULE_PIN_PATH} has no 'files' table")
    for rel, want in sorted(files.items()):
        got = _sha(_read(root, str(rel), "pinned module"))
        if got != want:
            raise T1GoverningRefused(
                f"pinned module {rel} sha256 {got[:16]} != module-pin-r3's {str(want)[:16]}"
            )
    # P5 — every other file the pin record points at
    for what, holder, pkey, skey in _PIN_FILE_POINTERS:
        d = pin if holder is None else pin.get(holder)
        rel = d.get(pkey) if isinstance(d, Mapping) else None
        want = d.get(skey) if isinstance(d, Mapping) else None
        if not isinstance(rel, str) or not isinstance(want, str):
            raise T1GoverningRefused(f"pin {what} must carry a path and a sha256")
        got = _sha(_read(root, rel, f"pin {what}"))
        if got != want:
            raise T1GoverningRefused(f"pin {what} {rel} sha256 {got[:16]} != recorded {want[:16]}")
    # P6 — the RUNNING instrument
    pol = fm.load_policies()["G"]
    if (
        pin["policy_sha"] != pol.sha256
        or files.get("src/km/claims/data/fact_match/policy.toml") != pol.sha256
    ):
        raise T1GoverningRefused(
            f"running policy G sha {pol.sha256[:16]} != the pin's {str(pin['policy_sha'])[:16]}"
        )
    running_bands = pol.attribute_band.pinned and pol.entity_band.pinned
    if not isinstance(pin["bands_pinned"], bool) or pin["bands_pinned"] is not running_bands:
        raise T1GoverningRefused(
            f"pin bands_pinned {pin['bands_pinned']!r} != running policy G bands state {running_bands}"
        )
    if pol.attribute_band.pinned or pol.entity_band.pinned:
        raise T1GoverningRefused(
            "running policy G has a pinned band: its cosines need the text embedder, which this scorer never calls"
        )
    lex = fm.load_lexicon()
    if files.get(_LEXICON_REL) != lex.sha256:
        raise T1GoverningRefused(
            f"running lexicon sha {lex.sha256[:16]} != the pinned qualifiers.toml"
        )
    return Instrument(
        pin_sha256=PIN_SHA256,
        prereg_sha256=prereg_here,
        prereg_tag=PREREG_R3_TAG,
        policy_sha=pol.sha256,
        bands_pinned=running_bands,
        lexicon_sha=lex.sha256,
        module_pin_sha256=mp_sha,
        module_files=tuple(sorted((str(k), str(v)) for k, v in files.items())),
        bars=tuple(sorted(bars.items())),
        ruling=str(pin["ruling"]),
    )


def check_gold(content_hash: str) -> None:
    """G1: the governing rows are read on the gold r3 registered, never on another suite."""
    if content_hash != GOLD_CONTENT_HASH:
        raise T1GoverningRefused(
            f"gold content_hash {content_hash[:16]} != the r3 gold {GOLD_CONTENT_HASH[:16]} "
            "(run with --gold eval/gold/frozen/extraction-9720f025)"
        )


# ------------------------------------------------------------------------------------------------ the scorer


def _side(d: Mapping[str, Any]) -> fm.Side:
    """The FM-G side construction (fact_match_c0.scoring.side over draw_g._gold_row / _pred_row)."""
    return fm.Side(
        d.get("entity_surface") or "",
        d.get("attribute_surface") or "",
        d.get("value_raw") or "",
        quote=d.get("quote") or None,
    )


def _prf(m: int, npred: int, ngold: int) -> float:
    if npred == 0 and ngold == 0:
        return 1.0
    p = m / npred if npred else 0.0
    r = m / ngold if ngold else 0.0
    return round(2 * p * r / (p + r), 4) if p + r else 0.0


def _finish(t: Mapping[str, Counter]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k in sorted(t):
        c = t[k]
        lo, up = c["lower"], c["upper"]
        out[k] = {
            "gold": c["gold"],
            "pred": c["pred"],
            "lower": lo,
            "upper": up,
            "mod_diag": c["mod_diag"],
            "decided_by": {d[4:]: n for d, n in sorted(c.items()) if d.startswith("dec_")},
            "f1_lower": _prf(lo, c["pred"], c["gold"]),
            "f1_upper_REPORT_ONLY": _prf(up, c["pred"], c["gold"]),
            "undecided_share_of_aligned": round((up - lo) / up, 4) if up else None,
            "modality_accuracy_on_match": round(c["mod_diag"] / lo, 4) if lo else None,
        }
    return out


def _gold_dict(c: Any) -> dict[str, Any]:
    return {
        "entity_surface": c.entity_surface,
        "attribute_surface": c.attribute_surface,
        "value_raw": c.value_raw,
        "modality": c.modality,
        "quote": c.span.quote,
    }


def score_cells(
    items: Sequence[Any], preds: Mapping[str, Sequence[Mapping[str, Any]]]
) -> dict[str, dict[str, Any]]:
    """One rep's claim dicts (passage id -> claims) against the gold items, under the shipped policy G with no
    embedder; per cell / ``_lang/<l>`` / ``_suite``. Every gold passage is scored (no prediction = 0 preds)."""
    pol = fm.load_policies()["G"]
    if pol.attribute_band.pinned or pol.entity_band.pinned:
        raise T1GoverningRefused(
            "policy G has a pinned band; the embedder-free scorer cannot read it"
        )
    known = {it.id for it in items}
    unknown = sorted(set(preds) - known)
    if unknown:
        raise T1GoverningRefused(
            f"predictions name {len(unknown)} unknown passage id(s), e.g. {unknown[0]!r}"
        )
    t: dict[str, Counter] = defaultdict(Counter)
    for it in items:
        g = [_gold_dict(c) for c in it.claims]
        p = [dict(x) for x in preds.get(it.id, [])]
        res = fm.align(
            [_side(x) for x in g], [_side(x) for x in p], policy=pol, text=it.text, embedder=None
        )
        mod = sum(
            1
            for gi, pi, v in res.pairs
            if v.verdict == "MATCH" and g[gi].get("modality") == p[pi].get("modality")
        )
        dec = Counter(v.decided_by for _g, _p, v in res.pairs)
        for k in (f"{it.source_type}/{it.language}", f"_lang/{it.language}", "_suite"):
            t[k]["lower"] += res.bounds.match_lower
            t[k]["upper"] += res.bounds.match_upper
            t[k]["gold"] += res.bounds.n_gold
            t[k]["pred"] += res.bounds.n_pred
            t[k]["mod_diag"] += mod
            for d, n in dec.items():
                t[k][f"dec_{d}"] += n
    return _finish(t)


def _claim_dict(c: Any) -> dict[str, Any]:
    return {
        "entity_surface": c.entity_surface,
        "attribute_surface": c.attribute_surface,
        "value_raw": c.value_raw,
        "value_type": c.value_type,
        "modality": c.modality,
        "quote": c.span.quote,
        "char_start": c.span.char_start,
        "char_end": c.span.char_end,
    }


def predictions_lines(items: Sequence[Any], preds: Mapping[str, Any]) -> bytes:
    """The persisted predictions, FM-G shape (one sorted-key JSON line per passage, rep 0) — the bytes
    ``t1_w1_rescore --predictions`` reads. ``preds``: passage id -> ExtractionPrediction (anything with ``claims``).
    ASCII-escaped on purpose: the dry re-scorer splits on ``str.splitlines`` (this module reads with
    ``km.common.jsonl``, OI-740), which also breaks at U+2028 / U+0085 / U+001C.., so a raw separator would split a record."""
    lines = []
    for it in sorted(items, key=lambda x: x.id):
        pred = preds.get(it.id)
        claims = [_claim_dict(c) for c in (pred.claims if pred is not None else [])]
        lines.append(
            json.dumps(
                {"arm": "live", "claims": claims, "pid": it.id, "rep": 0},
                sort_keys=True,
                ensure_ascii=True,
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _score_bytes(items: Sequence[Any], predictions_bytes: bytes) -> dict[str, dict[str, Any]]:
    preds: dict[str, list[dict[str, Any]]] = {}
    for ln in jsonl_lines(predictions_bytes.decode("utf-8")):
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
            pid, rep, claims = str(r["pid"]), int(r["rep"]), list(r.get("claims") or [])
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise T1GoverningRefused(f"predictions: a line is not an FM-G record ({e!r})") from e
        if rep != 0 or pid in preds:
            raise T1GoverningRefused(f"predictions: passage {pid} repeated or not rep 0")
        preds[pid] = claims
    return score_cells(items, preds)


def score_reading(
    instrument: Instrument,
    gold_content_hash: str,
    items: Sequence[Any],
    predictions_bytes: bytes,
) -> T1GoverningReading:
    """Score the PERSISTED predictions bytes (never the in-memory objects) on the r3 gold."""
    check_gold(gold_content_hash)
    return T1GoverningReading(
        scorer=SCORER_ID,
        gold_content_hash=gold_content_hash,
        instrument=instrument.fingerprint(),
        predictions_file="",
        predictions_sha256=_sha(predictions_bytes),
        cells=_score_bytes(items, predictions_bytes),
        predictions_bytes=predictions_bytes,
    )


def persist_predictions(reading: T1GoverningReading, out_dir: Path, run_id: str) -> Path:
    """Write the scored bytes beside the report (never overwriting), read them back, record the path."""
    if (
        not reading.predictions_bytes
        or _sha(reading.predictions_bytes) != reading.predictions_sha256
    ):
        raise T1GoverningRefused(
            "the reading carries no scored predictions bytes matching its sha256"
        )
    out = Path(out_dir) / f"{run_id}.t1-predictions.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with out.open("xb") as fh:
            fh.write(reading.predictions_bytes)
    except FileExistsError as e:
        raise T1GoverningRefused(f"{out} exists (never overwritten)") from e
    if _sha(out.read_bytes()) != reading.predictions_sha256:
        raise T1GoverningRefused(f"{out}: the persisted bytes differ from the scored bytes")
    reading.predictions_file = str(out)
    return out


# ------------------------------------------------------------------------------------------------ the stamp


def _rescored_cells(predictions_bytes: bytes) -> dict[str, dict[str, Any]]:
    """The minter's own re-score: the persisted bytes against the frozen r3 gold, through :func:`score_reading`'s
    parse and :func:`score_cells` (the gold's content hash re-checked on load)."""
    from km.evalx.goldset import load_suite

    gold = load_suite(REPO_ROOT / GOLD_ROOT, "extraction", corpus_root=REPO_ROOT / GOLD_CORPUS_ROOT)
    check_gold(gold.manifest.content_hash)
    return _score_bytes(gold.items, predictions_bytes)


def governing_rows(
    reading: T1GoverningReading,
    *,
    root: Path = REPO_ROOT,
    tag_reader: TagReader = _git_show,
    report_only: bool = False,
) -> list[dict[str, Any]]:
    """The ONLY minter of the evidence stamp. Re-runs every door, refuses a reading from any other scorer, gold or
    instrument, one whose predictions are not persisted (or not carried in memory: a reloaded report never mints), and
    one whose cells differ from its own re-score of the persisted bytes on the r3 gold; then builds, for each
    language of :data:`POOLED_LANGUAGES`, one f1 row per claim-eligible cell carrying that language's POOLED reading
    (R-143-74): threshold = the pin's bar, trust T1, evidence K2 + the pooling.

    The pooling doors (each REFUSES): a pooled language without a pinned bar; a pooled language that is trusted by
    owner ruling (its figures are report-only — no machine row, ``km.claims.spot_check.upsert_gate_row``); a
    language whose scored cells are not EXACTLY the claim-eligible source types (the pooled verdict would then speak
    for a type it did not read, or leave one out); a ``_lang/<l>`` tally that is not the sum of that language's
    cells.

    ``report_only=True`` is the DISPLAY of the reading (``km-eval``'s summary line), never a write: it lifts only the
    ruling door, so a language trusted by owner ruling still has its figure REPORTED (R-143-76 / R-147-198: "its
    figures are reported and change nothing"); the rows it returns must never reach a writer (the write path,
    ``km.evalx.report``, calls this without it and refuses)."""
    inst = check_instrument(root=root, tag_reader=tag_reader)
    if reading.scorer != SCORER_ID:
        raise T1GoverningRefused(
            f"reading scorer {reading.scorer!r} is not the r3 instrument {SCORER_ID!r}: the exact scorer never stamps"
        )
    check_gold(reading.gold_content_hash)
    pf = Path(reading.predictions_file) if reading.predictions_file else None
    if pf is None or not pf.is_file() or _sha(pf.read_bytes()) != reading.predictions_sha256:
        raise T1GoverningRefused(
            f"the scored predictions are not persisted at {reading.predictions_file!r} with sha256 "
            f"{reading.predictions_sha256[:16]}: a governing row is written only beside its predictions"
        )
    if reading.instrument != inst.fingerprint():
        raise T1GoverningRefused(
            "the instrument moved between scoring and writing (pin / PREREG / policy / lexicon / module pin)"
        )
    file_bytes = pf.read_bytes()
    if reading.predictions_bytes != file_bytes:
        # Review MINOR-1 (Opus, K5): a reading reloaded from its report JSON (predictions_bytes excluded) never mints.
        raise T1GoverningRefused(
            "the reading does not carry the scored predictions bytes in memory (a reloaded report never mints): "
            "governing rows are written only by the run that scored them"
        )
    if _rescored_cells(file_bytes) != reading.cells:
        # Review MINOR-1: the cells are RE-DERIVED from the persisted bytes on the r3 gold; any edit refuses.
        raise T1GoverningRefused(
            "the reading's cells differ from a re-score of its persisted predictions on the r3 gold"
        )
    ev = {
        EVIDENCE_KEY: inst.prereg_sha256,
        "matcher_policy_sha": inst.policy_sha,
        "matcher_lexicon_sha": inst.lexicon_sha,
        "matcher_embedder_root": None,
        "predictions_sha": reading.predictions_sha256,
        "matcher_tag": inst.prereg_tag,
        "matcher_scorer": SCORER_ID,
        "matcher_pin_ruling": inst.ruling,
        "matcher_module_pin_sha": inst.module_pin_sha256,
        "matcher_pin_sha": inst.pin_sha256,
        "gold_content_hash": reading.gold_content_hash,
    }
    bars = dict(inst.bars)
    kinds = sorted(CLAIM_ELIGIBLE_SOURCE_TYPES)
    ruled = frozenset() if report_only else trusted_by_ruling()
    rows: list[dict[str, Any]] = []
    for lang in POOLED_LANGUAGES:
        pooled = _pooled_reading(reading.cells, lang, kinds, bars, ruled)
        thr = bars[lang]
        measured = float(pooled["f1_lower"])
        for st in kinds:
            rows.append(
                {
                    "source_type": st,
                    "language": lang,
                    "stage": "extraction",
                    "metric": "f1",
                    "measured": measured,
                    "threshold": thr,
                    "passing": measured >= thr,
                    "trust": Trust.T1.value,
                    "evidence": {
                        **ev,
                        # the pooled denominator (km strata show's `n` column reads `n`)
                        "n": int(pooled["gold"]),
                        "pooling": {
                            "id": POOLING_ID,
                            "ruling": POOLING_RULING,
                            "scope": "language",
                            "language": lang,
                            "cells": [f"{k}/{lang}" for k in kinds],
                            "gold": int(pooled["gold"]),
                            "pred": int(pooled["pred"]),
                            "match_lower": int(pooled["lower"]),
                            # REPORT-ONLY: this cell's own reading, which does not decide the row
                            "cell_f1_lower_report_only": float(
                                reading.cells[f"{st}/{lang}"]["f1_lower"]
                            ),
                            "cell_gold_report_only": int(reading.cells[f"{st}/{lang}"]["gold"]),
                        },
                    },
                }
            )
    return rows


def _pooled_reading(
    cells: Mapping[str, Mapping[str, Any]],
    lang: str,
    kinds: Sequence[str],
    bars: Mapping[str, float],
    ruled: frozenset[str],
) -> Mapping[str, Any]:
    """The pooled ``_lang/<lang>`` tally, after the four pooling doors of :func:`governing_rows`."""
    if lang not in bars:
        raise T1GoverningRefused(
            f"pooled language {lang!r} has no pinned bar ({POOLING_RULING}: one pooled row per language against "
            "the pin's own bar)"
        )
    if lang in ruled:
        raise T1GoverningRefused(
            f"pooled language {lang!r} is trusted by owner ruling ([strata].trusted_by_ruling): its figures are "
            "report-only and no governing T1 row may be written for it"
        )
    scored = sorted(
        k.split("/", 1)[0] for k in cells if not k.startswith("_") and k.split("/", 1)[1] == lang
    )
    if scored != list(kinds):
        raise T1GoverningRefused(
            f"the gold cells of {lang!r} are {scored}, not exactly the claim-eligible source types {list(kinds)}: "
            f"a pooled verdict ({POOLING_RULING}) is read over every claim-eligible type of the language and no other"
        )
    pooled = cells.get(f"_lang/{lang}")
    if pooled is None:
        raise T1GoverningRefused(f"the reading carries no pooled tally _lang/{lang}")
    sums = {
        x: sum(int(cells[f"{st}/{lang}"][x]) for st in kinds) for x in ("lower", "pred", "gold")
    }
    if any(int(pooled[x]) != sums[x] for x in sums) or float(pooled["f1_lower"]) != _prf(
        sums["lower"], sums["pred"], sums["gold"]
    ):
        raise T1GoverningRefused(
            f"the pooled tally _lang/{lang} is not the sum of that language's {len(kinds)} cells: the pooling "
            "of record is matched / predicted / gold summed over the language's passages"
        )
    return pooled
