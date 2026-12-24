"""OI-608 (d): the rules the L-608 leg, the blind builder and the scorer SHARE (plan OI608WIRE sections 3b-3f, r4).

One module so the leg, ``build_blind.py`` and ``score_heldout.py`` cannot drift apart on: which answer of a figure is
SCORED (the replicate rule), what a GUARD-REFUSED answer is (read off the RECORDED disposition, never re-computed), the
G-side document cap, the K1 / K2 control draws, the rater-text form, and the PREREG pin / tag reads. Pure functions over
JSON-native rows; no model, no DB, no network. Nothing here reads or prints corpus text except ``rater_text`` (which
returns it to a caller that writes it under ``local-only/``).
"""

from __future__ import annotations

import collections
import hashlib
import json
import random
import re
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PACK_DIR = REPO / "eval" / "packs" / "oi608"
PACK_PATH = PACK_DIR / "heldout-figures-v1.json"
PREREG_PATH = PACK_DIR / "PREREG-oi608-figure-d-v1.1.md"
PREREG_REL = "eval/packs/oi608/PREREG-oi608-figure-d-v1.1.md"
PREREG_TAG = "prereg-oi608-figure-d-v1.1"

#: The leg's passes (plan 3c): (name, stratum it asks, figure_max_tokens on the deep-copied toml, role).
PASSES: tuple[tuple[str, str, int, str], ...] = (
    ("L-608-H1-R1", "H1", 2048, "h1_r1"),
    ("L-608-H1-R2", "H1", 2048, "h1_r2"),
    ("L-608-H2", "H2", 1024, "h2"),
    ("L-608-EFFECT", "H1", 4096, "effect"),
)
#: The blind KEY (id -> role / crop path / replicate). Since the session-125 r1 review MAJOR-2 it is written OUTSIDE the
#: run root, in its own random-named directory, never beside the raters' (also random-named, also outside) blind dir.
KEY_NAME = "blind-key.json"
#: The figure stage's CONTENT-SHAPED refusals (figure_stage.content_shaped_reason -> ``refused:<reason>``): the request
#: was about THIS image and returned no body. Never re-asked (only a raise is). Session-125 r1 review MINOR-2 (b): on a
#: RE-RUN root such a figure is DROPPED from every stratum and COUNTED (never silent); on a first root it VOIDS the leg.
CONTENT_REFUSED_DECISIONS = frozenset({"refused:image_rejected", "refused:image_unreadable"})
#: MINOR-2 (a)/(c): a VOID leg is re-run WHOLE on a fresh root at most this many times; a third VOID -> INCONCLUSIVE.
MAX_RERUNS = 2
#: r2 review MINOR-2: a re-run root drops AT MOST this many content-refused figures (each one content-refused on a voided
#: root it re-runs, too); more -> that root is VOID as well. Pinned in the PREREG as ``max_content_refused_dropped``.
MAX_CONTENT_REFUSED_DROPPED = 1
PASS_BY_ROLE = {role: name for name, _s, _b, role in PASSES}
#: safe_for_canon's two reasons (src/km/ingest/figure_stage.py safe_for_canon): the ONLY guard-refused dispositions.
GUARD_REFUSED_REASONS = frozenset({"degenerate", "marker_impersonation"})
G_CAP_PER_DOC = 5
G_CAP_SEED = 608
K2_SEED = 6082
K2_N = 5
BATCH_SIZE = 8
#: The rubric's closed vocabularies (eval/packs/oi608/rubric-figure-cut-q3-v1.md).
Q3_STATES = ("complete", "new-content", "redundant", "runaway")
Q5_KINDS = ("data-table", "diagram-labels", "prose-text", "chart-values", "mixed", "other")
RATERS = ("A", "B")
STOP_CENSUS_MIN_TOKENS = 160


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ===================================================================================================== rater text


def rater_text(raw: str) -> tuple[str, bool]:
    """(the text a rater reads, parsed) for ONE normalized raw figure answer (plan 3d): the TRANSCRIPTION half in the
    stage's own stored form — ``parse_figure_output`` then ``normalize_typography``, exactly what the figure stage's
    ``_halves`` stores — when the parse succeeds; else (a cut before the transcription marker) the normalized raw body."""
    from km.ingest.figure_stage import parse_figure_output
    from km.ingest.typography import normalize_typography

    ft = parse_figure_output(raw)
    if ft.parsed:
        return normalize_typography(ft.transcription), True
    return raw, False


def k2_loop(text: str) -> str:
    """The session-122 K2 recipe (figure-cut-eval/assemble.py, ASSEMBLY.txt section 3 "set K2"): the first half kept, the
    second half the last >= 8-char line of that half repeated to the original length."""
    head = text[: len(text) // 2]
    lines = [ln for ln in head.splitlines() if len(ln.strip()) >= 8]
    rep = lines[-1] if lines else (head.splitlines() or [text[:8] or "x"])[-1]
    out = head.rstrip("\n") + "\n"
    while len(out) < len(text):
        out += rep + "\n"
    return out


# ===================================================================================================== the leg's rows


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def load_answers(run_root: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """role -> crop path -> the answer row the leg wrote (``answers`` of every document unit of that pass). A pass whose
    directory is absent maps to {} — the caller decides whether that is a refusal."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for name, _stratum, _budget, role in PASSES:
        raw = Path(run_root) / name / "raw.jsonl"
        got: dict[str, dict[str, Any]] = {}
        if raw.is_file():
            for row in read_jsonl(raw):
                for a in row.get("answers") or []:
                    if a["path"] in got:
                        raise ValueError(f"{name}: figure answered twice ({a['path'][:24]}...)")
                    got[a["path"]] = a
        out[role] = got
    return out


def guard_refused(answer: Mapping[str, Any]) -> bool | None:
    """GUARD-REFUSED <=> the RECORDED disposition is safe_for_canon's refusal (plan 3e): the FigureCall ``screen`` or
    ``decision`` names degenerate / marker_impersonation. Every other recorded disposition — accepted, scaffold_only,
    furniture_only, empty_paraphrase, the unparsed 'truncated' / 'delimiters' / 'empty' branch — is GUARD-PASSING.
    ``None`` = no recorded disposition (the scorer REFUSES such an item, 3f (v)). Never re-runs a guard."""
    rec = answer.get("record") or {}
    decision = rec.get("decision")
    if not decision:
        return None
    screen = rec.get("screen")
    reason = decision.split(":", 1)[1] if decision.startswith("refused:") else None
    return bool(screen in GUARD_REFUSED_REASONS or reason in GUARD_REFUSED_REASONS)


def content_refused(answer: Mapping[str, Any]) -> bool:
    """True <=> the figure has NO body and its RECORDED decision is a content-shaped refusal (MINOR-2 (b))."""
    rec = answer.get("record") or {}
    return not answer.get("body_sha256") and rec.get("decision") in CONTENT_REFUSED_DECISIONS


def read_chain(run_root: Path) -> dict[str, Any]:
    p = Path(run_root) / "chain.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def chain_void(chain: Mapping[str, Any]) -> bool:
    """A VOID leg: it stopped (a moved / unreadable serve identity), never ran, or a pass failed its leg-end assertion."""
    legs = chain.get("legs") or {}
    return (
        bool(chain.get("stopped_at"))
        or not legs
        or not all(v.get("assertions_ok") for v in legs.values())
    )


def chain_refusal(chain: Mapping[str, Any]) -> str | None:
    """The run-root doors the blind builder AND the scorer share (session-125 r1 review MAJOR-1): the chain finished with
    every assertion met, every pass ran, and it ran with NO ``--limit`` (a limited run — the post-tag rehearsal included
    — is recorded and is never scorable)."""
    if chain_void(chain):
        return "the L-608 chain stopped, never ran or failed a leg-end assertion (its readings are VOID)"
    missing = [name for name, *_r in PASSES if name not in (chain.get("legs") or {})]
    if missing:
        return f"the L-608 chain ran without pass(es) {missing}"
    if "limit" not in chain:
        return "the L-608 chain records no `limit` (a pre-fold run root; re-run the leg)"
    if chain["limit"]:
        return f"the L-608 chain ran with --limit {chain['limit']} (a rehearsal / proof run is never scorable)"
    return None


def coverage(
    ans: Mapping[str, Mapping[str, Mapping[str, Any]]],
    pack: Mapping[str, Any],
    chain: Mapping[str, Any],
) -> tuple[set[str], dict[str, Any]]:
    """MAJOR-1's per-pass COVERAGE door (shared by the blind builder and the scorer): for EVERY pass, the answered set
    (answers with a body) together with the content-refused set == the pinned stratum set of the pack, disjointly — a
    run root that covers a SUBSET of the pack's documents or figures REFUSES. Content-refused figures are accepted
    only on a RE-RUN root (the chain records ``rerun_of``; MINOR-2 (b)) and are then DROPPED from every stratum and
    COUNTED. Returns (dropped paths, a counts-only record); raises ValueError on a refusal."""
    dropped: set[str] = set()
    per_pass: dict[str, dict[str, int]] = {}
    for name, stratum, _budget, role in PASSES:
        listed = {f["path"] for f in pack["figures"] if stratum in f["strata"]}
        rows = ans.get(role) or {}
        text = {p for p, a in rows.items() if a.get("body_sha256")}
        refused = {p for p, a in rows.items() if content_refused(a)}
        if text | refused != listed or text & refused or set(rows) - listed:
            raise ValueError(
                f"{name}: answered {len(text)} + content-refused {len(refused)} of {len(listed)} listed figures "
                f"({len(set(rows) - listed)} unlisted) — the run root does not cover the pinned stratum set"
            )
        if refused and not chain.get("rerun_of"):
            raise ValueError(
                f"{name}: {len(refused)} content-refused figure(s) on a FIRST root — the leg is VOID; re-run it whole "
                "on a fresh root (PREREG section 3, the VOID recourse)"
            )
        dropped |= refused
        per_pass[name] = {
            "listed": len(listed),
            "answered": len(text),
            "content_refused": len(refused),
        }
    # r2 review MINOR-2: the exception is BOUNDED and TIED to the voiding figure(s) — at most MAX_CONTENT_REFUSED_DROPPED
    # figures, each of which was ALSO content-refused (its recorded decision) on a voided root this one re-runs
    if len(dropped) > MAX_CONTENT_REFUSED_DROPPED:
        raise ValueError(
            f"{len(dropped)} content-refused figures on a re-run root > the pre-registered "
            f"{MAX_CONTENT_REFUSED_DROPPED} — this root is VOID too (PREREG section 3 (b))"
        )
    if dropped:
        before: set[str] = set()
        for r in chain.get("rerun_of") or []:
            for rows in load_answers(Path(r["root"])).values():
                before |= {p for p, a in rows.items() if content_refused(a)}
        if not dropped <= before:
            raise ValueError(
                f"{len(dropped - before)} content-refused figure(s) on the re-run root were NOT content-refused on "
                "any voided root it re-runs (not persistent) — this root is VOID too (PREREG section 3 (b))"
            )
    return dropped, {"per_pass": per_pass, "content_refused_dropped": len(dropped)}


def drop_paths(
    ans: Mapping[str, Mapping[str, Mapping[str, Any]]], dropped: set[str]
) -> dict[str, dict[str, Mapping[str, Any]]]:
    """Every role's answers without the dropped figures (a dropped figure leaves EVERY stratum)."""
    return {role: {p: a for p, a in rows.items() if p not in dropped} for role, rows in ans.items()}


def rerun_refusal(run_root: Path, rerun_of: Iterable[Path]) -> str | None:
    """MINOR-2 (a)/(c), at the LEG's door: a re-run names the VOID roots it replaces, at most MAX_RERUNS of them, each a
    full (no ``--limit``) L-608 root that really is VOID and is not this root; the new root is FRESH (no chain.json)."""
    roots = [Path(r).resolve() for r in rerun_of]
    if (Path(run_root) / "chain.json").exists():
        return "the run root already holds a chain.json — an L-608 leg runs on a FRESH root only"
    if len(roots) > MAX_RERUNS:
        return (
            f"{len(roots)} voided roots named: at most {MAX_RERUNS} re-runs are pre-registered — a third VOID ends the (d) "
            "with INCONCLUSIVE and goes to the owner"
        )
    if len(set(roots)) != len(roots) or Path(run_root).resolve() in roots:
        return "a voided root is named twice or is this run root"
    for r in roots:
        chain = read_chain(r)
        if chain.get("leg") != "L-608" or chain.get("limit", None) != 0:
            return f"voided root {r.name}: not a full (limit 0) L-608 run root"
        if not chain_void(chain):
            return f"voided root {r.name} is NOT void — a re-run never replaces a complete leg"
    return None


def recorded_budget(answer: Mapping[str, Any]) -> int | None:
    rec = answer.get("record") or {}
    budget = (rec.get("first") or {}).get("budget")
    return int(budget) if isinstance(budget, int) else None


def scored_h1(
    r1: Mapping[str, Mapping[str, Any]],
    r2: Mapping[str, Mapping[str, Any]],
    h1_paths: Iterable[str],
) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """Plan 3b UNIT = distinct figure: r1's answer if r1 ended length, else r2's if r2 ended length, else no item."""
    out: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for p in sorted(h1_paths):
        for rep, ans in (("r1", r1.get(p)), ("r2", r2.get(p))):
            if ans is not None and ans.get("finish_reason") == "length":
                out[p] = (rep, ans)
                break
    return out


def g_candidates(
    h1_items: Mapping[str, tuple[str, Mapping[str, Any]]],
    h2: Mapping[str, Mapping[str, Any]],
    doc_of: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The G-side CANDIDATES before the cap (plan 3b): every H1 scored item + every H2 answer that ended length. A figure
    listed in BOTH strata enters ONCE, as its H1 item (lane o608w3, pre-registered: the G side counts distinct figures,
    the unit rule of 3b; the pack holds 4 such figures)."""
    out = [{"path": p, "stratum": "H1", "doc": doc_of[p]} for p in sorted(h1_items)]
    for p in sorted(h2):
        if h2[p].get("finish_reason") == "length" and p not in h1_items:
            out.append({"path": p, "stratum": "H2", "doc": doc_of[p]})
    return out


def apply_doc_cap(cands: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(kept, dropped): at most G_CAP_PER_DOC per document; the excess dropped H2-first, then H1, each stratum's order
    drawn by ONE random.Random(608) over the sorted crop paths, documents visited in sorted order (plan 3b). Keyed on
    finish_reason only (the candidate list), never on a label — so it is applied BEFORE any label."""
    rng = random.Random(G_CAP_SEED)
    by_doc: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for c in cands:
        by_doc[c["doc"]].append(c)
    dropped_paths: set[str] = set()
    for doc in sorted(by_doc):
        rows = by_doc[doc]
        excess = len(rows) - G_CAP_PER_DOC
        if excess <= 0:
            continue
        order: list[str] = []
        for stratum in ("H2", "H1"):
            paths = sorted(r["path"] for r in rows if r["stratum"] == stratum)
            rng.shuffle(paths)
            order += paths
        dropped_paths.update(order[:excess])
    kept = [c for c in cands if c["path"] not in dropped_paths]
    dropped = [c for c in cands if c["path"] in dropped_paths]
    return kept, dropped


def k2_sources(
    h2_kept: Iterable[str],
    h1_items: Mapping[str, tuple[str, Mapping[str, Any]]],
    answers_h2: Mapping[str, Mapping[str, Any]],
) -> list[tuple[str, str]]:
    """(path, role) of the K2 sources: random.Random(6082).sample(K2_N) over the sorted PARSED H2 cut answers that survived
    the cap; topped up (sorted order, the same rng) from parsed H1 scored answers if fewer than K2_N exist (lane o608w3,
    pre-registered). Returns fewer than K2_N only when the leg produced fewer parsed cut answers in all."""
    rng = random.Random(K2_SEED)
    h2 = sorted(p for p in h2_kept if (answers_h2.get(p) or {}).get("parsed"))
    take = rng.sample(h2, min(K2_N, len(h2)))
    out = [(p, "h2") for p in sorted(take)]
    if len(out) < K2_N:
        h1 = sorted(p for p, (_rep, a) in h1_items.items() if a.get("parsed"))
        extra = rng.sample(h1, min(K2_N - len(out), len(h1)))
        out += [(p, "h1_r1" if h1_items[p][0] == "r1" else "h1_r2") for p in sorted(extra)]
    return out


# ===================================================================================================== PREREG pins + tag

_PINS_RE = re.compile(
    r"<!-- PINS-BEGIN -->\s*```json\s*(\{.*?\})\s*```\s*<!-- PINS-END -->", re.DOTALL
)


def read_pins(prereg: Path = PREREG_PATH) -> dict[str, Any]:
    """The machine-readable pin block of the PREREG (between PINS-BEGIN / PINS-END)."""
    m = _PINS_RE.search(Path(prereg).read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{prereg}: no PINS block")
    return json.loads(m.group(1))


def loaded_triple() -> dict[str, str]:
    """The analyzer triple THIS process loaded (figure_analyzer_validated reads it once at import)."""
    from km.ingest import figure_analyzer_validated as v

    return {"analyzer": v.ANALYZER, "thresholds_sha": v.THRESHOLDS_SHA, "code_sha": v.CODE_SHA}


def triple_refusal(pins: Mapping[str, Any]) -> str | None:
    got = loaded_triple()
    want = {k: pins.get(k) for k in got}
    if got != want:
        return f"loaded analyzer triple {got} != the PREREG's {want} (plan 3f (ii))"
    return None


def prereg_tag_refusal(
    repo: Path = REPO, tag: str = PREREG_TAG, prereg_rel: str = PREREG_REL
) -> str | None:
    """Plan 3f (iii): ``git describe --tags --match <tag>`` must name the tag (HEAD at or after it) AND the PREREG bytes at
    HEAD must equal the tagged bytes (an edit after the tag is a refusal). Session-125 r1 review MINOR-1 (D1): AND no
    INSTRUMENT path the tagged PREREG lists (section 9 ``instrument_paths``) differs between the tag and HEAD, nor
    between HEAD and the working tree — a changed instrument needs a NEW tag (and a diff-scoped review)."""

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)

    d = git("describe", "--tags", "--match", tag)
    if d.returncode != 0 or not d.stdout.decode().strip().startswith(tag):
        return f"git describe does not show the PREREG tag {tag} (HEAD is not at or after it)"
    tagged = git("show", f"{tag}:{prereg_rel}")
    if tagged.returncode != 0:
        return f"{prereg_rel} is not in the tagged tree {tag}"
    if tagged.stdout != (repo / prereg_rel).read_bytes():
        return f"{prereg_rel} differs from its bytes at {tag}"
    m = _PINS_RE.search(tagged.stdout.decode("utf-8"))
    paths = json.loads(m.group(1)).get("instrument_paths") if m else None
    if not paths or not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        return f"the tagged {prereg_rel} lists no instrument_paths (section 9) — the instrument is not pinned"
    for label, rng in (
        ("the tag and HEAD", (f"{tag}", "HEAD")),
        ("HEAD and the working tree", ("HEAD",)),
    ):
        diff = git("diff", "--quiet", *rng, "--", *paths)
        if diff.returncode == 1:
            return (
                f"an instrument path differs between {label} — a changed instrument needs a NEW tag"
            )
        if diff.returncode != 0:
            return f"git diff over the instrument paths failed (rc {diff.returncode})"
    # r2 review NIT-1: `git diff` cannot see an UNTRACKED file inside an instrument directory
    st = git("status", "--porcelain", "--untracked-files=all", "--", *paths)
    if st.returncode != 0:
        return f"git status over the instrument paths failed (rc {st.returncode})"
    if st.stdout.strip():
        return "an untracked or modified file lies under an instrument path — a changed instrument needs a NEW tag"
    return None
