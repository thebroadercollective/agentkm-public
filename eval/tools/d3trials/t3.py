"""Trial 3 (plan step F-T3): the merge reject pre-filter, with the veto read from the same call. RECORD ONLY.

Card: docs/plans/session-142/d3/TEST-CARD-T3-merge-reject.md (Rev 2). Question stamp dd8908bbbfee (QUESTIONS-v1.json
``T3``). d3 decides nothing here: the reading records P(same) beside the certified stack's own decisions (INV.03 /
03a), and nothing under src/km/claims/adjudication/ is imported or edited (card section 1, CD-10).

STATE (card section 2). Names only, two lines: ``left record name: {left}`` and ``right record name: {right}``
(:data:`STATE`, byte-equal to d3card.T3_STATE). The VARIANT slice (card section 4, "Variant slice owed") sends the
same two names with left and right swapped. A name that would add a line to the state is refused at load (any
``str.splitlines`` separator, C1 NEL and U+2028 / U+2029 included), so the two lines always parse back.

ROW (d3card's T3 row): ``p`` = P(yes) of the one ``same`` question; ``stack`` = the stack's outcome (``merge`` /
``open`` / ``reject``, and ``abstain`` on the recorded DEV golds); ``certified`` (False for the failed f7 stack's
recorded decisions on cert-1: left out of the t_veto fit); and, on the held-out draw, ``stratum``, ``cell``
(stratum | outcome) and ``cell_N`` (the cell's population in the store): the design weights of card section 4.

TWO DEV MODES. The card's DEV split is the three owner golds d3 was ALREADY scored on in session 141 (963 pairs:
adj-dev 216, cert-1 448, cert-2 299), RECORDED answers, no new call (card section 3). Those answers came from an
older engine build than today's pin, and their serve was never recorded. So:
  * :func:`recorded_dev_record` turns the session-141 recorded files into a DEV record the shared fit reads. Its
    identity is :data:`RECORDED_IDENTITY` (a label that can never equal a read serve), its record carries
    ``dev_source: recorded`` and the sha256 of both input files, and the fit made on it carries the same flag. A
    held-out leg read under such a fit is CROSS-SERVE: the driver and the scorer accept it ONLY for this trial
    (``TrialSpec.recorded_dev``), ONLY when the pack carries no DEV item, and the leg and the score say so. This is
    the card as written.
  * a pack with a DEV split of its own (the 963 owner-gold pairs re-sent on today's serve, the T1 / T2 pattern) is
    read by the shared driver like any other trial, identity-bound. That is a card revision, not the card as
    written; which mode the PREREG freezes is the controller's call (REPORT.txt).

THE HELD-OUT PACK. :func:`build_heldout_pack` builds OI193-FROZEN-GOLD-T3-v1 from the OI-193 frozen gold's files
(the draw and top-up lanes' local-only items and keys, the consolidated final labels) and the committed draw and
top-up manifests (the cell populations). It reads labels, and it is run BEFORE the PREREG tag (controller decision
D-489 D2, the controller's reading of EVAL.14): it is a deterministic join of sha-pinned files that scores nothing,
and its manifest adds no label-derived count beyond the committed session-136 pack-manifest; the tagged PREREG then
names its manifest sha256. Its outputs: the items under ``<out>/local-only/`` and a counts-only manifest. Pairs whose
key d3 has already seen (the session-141 resolution items) are dropped and counted — that drop (``pair_key in seen``)
is what keeps every DEV pair out of the held-out split; canaries, reserve rows and labels other than SAME / DIFFERENT
never enter. With ``dev_items_path`` the called DEV split (card Rev 3 R3-2) is added beside it.

THE TAG GUARD (GOLD-SPECS.md section 5: "The harness refuses a d3 call on an OI-193 pair key outside trial 3's
PREREG-tagged run"). :func:`check_prereg_tag`: the held-out leg of T3 needs a git tag whose tree holds the PREREG
file, and that file must name this pack's manifest sha256 and the frozen fit's sha256. ``cli.py run`` refuses a T3
held-out leg without it (exit 4, no call).

NOT BUILT HERE (owed, named in the PREREG draft): the homonym stratum's full-payload second call (report line H2)
and the fa stratum from the FA names pack (report-only). Neither enters the verdict.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from d3trials.contract import Answer, Plane, Question, State
from d3trials.spec import Item, Row, TrialSpec, diagnostics, number
from km.common.jsonl import read_jsonl

PACK_NAME = "OI193-FROZEN-GOLD-T3-v1"
#: the card's state, byte-equal to d3card.T3_STATE (a test pins the equality)
STATE = "left record name: {left}\nright record name: {right}"
_LEFT, _RIGHT = "left record name: ", "right record name: "
CLASSES = {"same": 1, "different": 0}
STACKS = ("merge", "open", "reject", "abstain")
#: the held-out draw strata (eval/tools/resolution_gold_draw.py STRATA); s2_homonym is d3card.T3_HOMONYM
STRATA = (
    "s1_cross_script",
    "s2_homonym",
    "s3_alias_variant",
    "s4_twin_sweep",
    "s5_middle_band",
    "s6_zh",
)
#: the OI-193 stack outcome -> the row's ``stack`` (accept = merged by the campaign; d3card counts ``merge``)
OUTCOME_STACK = {"accept": "merge", "open": "open", "reject": "reject"}
#: the card's DEV sets of the session-141 resolution run (card section 3; probes.py t3 rows_of)
DEV_SETS = ("adj-dev", "adj-c1", "adj-c2")
#: cert-1's recorded decisions are the FAILED f7 stack's (session-141 resolution REPORT.txt:6): out of the t_veto fit
UNCERTIFIED_SETS = ("adj-c1",)
#: the serve of the session-141 recorded answers: never recorded (the pin did not exist yet). A label, so it can
#: never equal a serve read off the engine.
RECORDED_IDENTITY: dict[str, str | None] = {
    "root": None,
    "vllm_version": None,
    "enable_prefix_caching": None,
    "recorded": "session-141 d3 resolution run (eval/reports/session-141/d3/resolution); serve identity not recorded",
}
#: the names the state may carry: str.splitlines separators would add a line to the two-line state
_LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85  ")


def _h16(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def state(item: Item) -> State:
    return STATE.format(left=item["left"], right=item["right"])


def _parse(st: str) -> tuple[str, str]:
    lines = st.split("\n")
    if len(lines) != 2 or not lines[0].startswith(_LEFT) or not lines[1].startswith(_RIGHT):
        raise ValueError("t3: the state is not the card's two name lines")
    return lines[0][len(_LEFT) :], lines[1][len(_RIGHT) :]


def variant(
    st: State, questions: Mapping[str, Question], plane: Plane
) -> tuple[State, Mapping[str, Question]]:
    """The same two names with left and right swapped (card section 4); the question is unchanged."""
    if not isinstance(st, str):
        raise ValueError("t3: the state is text")
    left, right = _parse(st)
    return STATE.format(left=right, right=left), questions


def row(item: Item, answers: Mapping[str, Answer]) -> Row:
    return {
        "id": item["id"],
        "cluster": item["cluster"],
        "lang": item["lang"],
        "cls": item["cls"],
        "gold": item["gold"],
        "p": number(answers["same"].p_yes, "same: no P(yes)"),
        "stack": item["stack"],
        "certified": bool(item["certified"]),
        "stratum": item["stratum"],
        "cell": item["cell"],
        "cell_N": item["cell_N"],
        **diagnostics(answers),
    }


def _name_problem(side: str, v: Any) -> str | None:
    if not isinstance(v, str) or not v.strip():
        return f"{side} name is empty"
    if any(c in _LINE_BREAKS for c in v):
        return f"{side} name carries a line break (the state is two lines)"
    return None


def item_check(item: Item) -> str | None:
    for side in ("left", "right"):
        why = _name_problem(side, item[side])
        if why:
            return why
    if item["cls"] not in CLASSES:
        return f"cls {item['cls']!r} is not one of {sorted(CLASSES)}"
    if item["gold"] != CLASSES[item["cls"]] or isinstance(item["gold"], bool):
        return f"gold {item['gold']!r} does not follow class {item['cls']!r}"
    if item["stack"] not in STACKS:
        return f"stack {item['stack']!r} is not one of {STACKS}"
    if not isinstance(item["certified"], bool):
        return "certified is not a boolean"
    if item["split"] == "heldout":
        # the trial guard draw_cell_and_stack_on_every_row would trip at the reading; refuse at load instead
        if item["stratum"] not in STRATA:
            return f"stratum {item['stratum']!r} is not a draw stratum"
        if item["cell"] != f"{item['stratum']}|{item['stack']}":
            return f"cell {item['cell']!r} is not stratum|stack"
        n = item["cell_N"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            return f"cell_N {n!r} is not a positive population"
    return None


SPEC = TrialSpec(
    trial="T3",
    card="docs/plans/session-142/d3/TEST-CARD-T3-merge-reject.md",
    card_stamp="dd8908bbbfee",
    pack_name=PACK_NAME,
    site="src/km/claims/adjudication/campaign.py",
    splits=("dev", "heldout"),
    langs=(
        "latin-latin",
        "cyrillic-cyrillic",
        "cyrillic-latin",
        "han-han",
        "han-latin",
        "cyrillic-han",
    ),
    item_fields=(
        "cluster",
        "cls",
        "gold",
        "left",
        "right",
        "stack",
        "certified",
        "stratum",
        "cell",
        "cell_N",
    ),
    variant_note="left and right record names swapped",
    state=state,
    variant=variant,
    row=row,
    item_check=item_check,
    recorded_dev=True,
)


# ------------------------------------------------------------------------------------------- the recorded DEV split
def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _pinned(path: Path, sha256: str, what: str) -> Path:
    got = _sha(path)
    if got != sha256:
        raise ValueError(f"t3: {what} {path} has sha256 {got}, not the pinned {sha256}")
    return Path(path)


def dev_digest(rows: Iterable[Row]) -> str:
    """The digest a recorded DEV fit is bound to: sha256 over each row's canonical JSON, one per line, by id."""
    lines = "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for r in sorted(rows, key=lambda r: r["id"])
    )
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def recorded_dev_record(
    items_path: Path, items_sha256: str, raw_path: Path, raw_sha256: str
) -> dict[str, Any]:
    """The DEV record of the card (section 3) from the session-141 resolution run's recorded files: ``items.jsonl``
    (set, key, lang, gold, llm.action) and ``raw/names.jsonl`` (one names-only answer per (set, key) under the yes/no
    question ``yn``, whose wording is this card's). Rows of the DEV sets only, built as the card's probes built them
    (probes.py t3 rows_of). A recorded answer without P(yes) is counted as a request error (the DEV guard then trips:
    nothing is repaired). No call; no text leaves the input files (the record carries ids, labels and numbers)."""
    items = list(read_jsonl(_pinned(items_path, items_sha256, "recorded items")))
    raw = {tuple(r["id"]): r for r in read_jsonl(_pinned(raw_path, raw_sha256, "recorded answers"))}
    rows: list[Row] = []
    errors: Counter[str] = Counter()
    missing = 0
    for it in items:
        if it["set"] not in DEV_SETS:
            continue
        k = (it["set"], it["key"])
        o = raw.get(k)
        if o is None:
            missing += 1
            continue
        probs = ((o.get("answers") or {}).get("yn") or {}).get("probs") or {}
        p = probs.get("yes")
        if p is None or isinstance(p, bool) or not isinstance(p, int | float):
            errors["unscorable"] += 1
            continue
        dg = (o.get("diagnostics") or o.get("diag") or {}).get("yn") or {}
        if it["gold"] not in CLASSES:
            raise ValueError(f"t3: a recorded DEV item has gold {it['gold']!r}")
        rows.append(
            {
                "id": _h16(it["set"] + "|" + it["key"]),
                "cluster": _h16(it["key"]),
                "lang": it["lang"],
                "cls": it["gold"],
                "gold": CLASSES[it["gold"]],
                "p": float(p),
                "stack": (it.get("llm") or {}).get("action"),
                "certified": it["set"] not in UNCERTIFIED_SETS,
                "stratum": None,
                "cell": None,
                "cell_N": None,
                "label_mass": dg.get("label_mass"),
                "argmax_is_label": dg.get("argmax_is_label"),
            }
        )
    if missing:
        errors["no_recorded_answer"] += missing
    rows.sort(key=lambda r: r["id"])
    digest = dev_digest(rows)
    sets = Counter(it["set"] for it in items if it["set"] in DEV_SETS)
    return {
        "trial": SPEC.trial,
        "card": SPEC.card,
        "card_stamp": SPEC.card_stamp,
        "site": SPEC.site,
        "split": "dev",
        "dev_source": "recorded",
        "recorded_inputs": {
            "items_sha256": items_sha256,
            "answers_sha256": raw_sha256,
            "sets": dict(sorted(sets.items())),
        },
        "question_sha256": None,
        "pack": {
            "name": SPEC.pack_name,
            "manifest_sha256": raw_sha256,
            "dev_sha256": digest,
            "split_sha256": digest,
        },
        "calls": {"planned": 0, "requests": {"main": 0, "second": 0, "variant": 0}},
        "rows": rows,
        "context": {
            "identity_start": dict(RECORDED_IDENTITY),
            "identity_end": dict(RECORDED_IDENTITY),
            "request_errors": sum(errors.values()),
            "reader_agreement": None,
            "second_calls": [],
            "variant_calls": [],
        },
        "errors": dict(sorted(errors.items())),
        "latency": "no call: recorded answers of session 141",
        "legs": [],
    }


# -------------------------------------------------------------------------------------------- the held-out pack
def side_name(side: Mapping[str, Any], name_field: str) -> Any:
    """The name one side of a draw row puts in the state. ``canonical_name``: the side's canonical name (the card).
    ``surface``: the name the OI-193 raters saw, derived as eval/tools/resolution_gold_draw.py rater_side derives it
    (the first own alias, else the canonical name): the draw rows carry the entity snapshot, never a surface field."""
    canonical = side.get("canonical_name") or ""
    if name_field == "canonical_name":
        return canonical
    aliases: list[str] = []
    for a in side.get("aliases") or []:
        al = a.get("alias") if isinstance(a, dict) else a
        if al and al not in aliases:
            aliases.append(al)
    return aliases[0] if aliases else canonical


def cell_populations(
    draw_manifest: Mapping[str, Any], topup_manifest: Mapping[str, Any]
) -> dict[str, int]:
    """stratum|stack -> the cell's eligible pairs in the store (GOLD-SPECS.md section 5): the draw's census by outcome
    (draw-manifest ``census.strata.<s>.by_outcome``) and, for the merged cells, the population the top-up recorded
    (top-up manifest ``weights_merged_outcome.<s>.eligible_merged_at_topup_store``)."""
    out: dict[str, int] = {}
    strata = (draw_manifest.get("census") or {}).get("strata") or {}
    merged = topup_manifest.get("weights_merged_outcome") or {}
    for s in STRATA:
        by = (strata.get(s) or {}).get("by_outcome") or {}
        for outcome, stack in OUTCOME_STACK.items():
            n = by.get(outcome)
            if outcome == "accept" and s in merged:
                n = merged[s].get("eligible_merged_at_topup_store")
            if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                out[f"{s}|{stack}"] = n
    return out


def dev_items(items_path: Path, name_field: str) -> list[Item]:
    """The CALLED DEV split (card Rev 3, controller D-489 D1): the same 963 owner-gold pairs of the session-141
    resolution items (sets adj-dev, adj-c1, adj-c2) as pack items, to be SENT on today's serve. Ids are those of
    :func:`recorded_dev_record`, so the recorded answers stay comparable row by row (a report-only comparison)."""
    out: list[Item] = []
    for it in read_jsonl(items_path):
        if it["set"] not in DEV_SETS:
            continue
        if it["gold"] not in CLASSES:
            raise ValueError(f"t3: a DEV item has gold {it['gold']!r}")
        out.append(
            {
                "id": _h16(it["set"] + "|" + it["key"]),
                "split": "dev",
                "lang": it["lang"],
                "cluster": _h16(it["key"]),
                "cls": it["gold"],
                "gold": CLASSES[it["gold"]],
                "left": side_name(it.get("left") or {}, name_field),
                "right": side_name(it.get("right") or {}, name_field),
                "stack": (it.get("llm") or {}).get("action"),
                "certified": it["set"] not in UNCERTIFIED_SETS,
                "stratum": None,
                "cell": None,
                "cell_N": None,
                "draw": it["set"],
            }
        )
    return out


def build_heldout_pack(
    draws: Iterable[tuple[str, Path]],
    labels_path: Path,
    draw_manifest_path: Path,
    topup_manifest_path: Path,
    seen_items_path: Path,
    out_root: Path,
    *,
    name_field: str = "canonical_name",
    reader_agreement: float | None = None,
    reader_agreement_source: str | None = None,
    dev_items_path: Path | None = None,
) -> dict[str, Any]:
    """Write ``<out_root>/local-only/items.jsonl`` and ``<out_root>/manifest.json``; return the manifest.

    ``draws`` = (draw name, lane dir) for the frozen draw and the top-up, each dir holding ``local-only/items.jsonl``
    (pair_key, stratum, reserve, outcome, script_pair, left, right) and ``local-only/key.jsonl`` (rid, pair_key,
    canary). ``labels_path`` = the consolidated ``final-labels.jsonl`` (rid, final). ``seen_items_path`` = the
    session-141 resolution items (only their ``key`` is read: pairs d3 has seen are dropped). ``name_field`` = the
    side field the state carries (the card: the canonical name). Counts only go to the manifest; it records every
    input's sha256 and every drop by reason."""
    if name_field not in ("canonical_name", "surface"):
        raise ValueError("t3: name_field is canonical_name or surface")
    if reader_agreement is not None and not reader_agreement_source:
        raise ValueError("t3: a reader agreement needs its source named")
    inputs: dict[str, str] = {}

    def pin(name: str, p: Path) -> Path:
        inputs[name] = _sha(p)
        return Path(p)

    seen = {r["key"] for r in read_jsonl(pin("seen_items", seen_items_path))}
    labels = {r["rid"]: r["final"] for r in read_jsonl(pin("labels", labels_path))}
    cells = cell_populations(
        json.loads(pin("draw_manifest", draw_manifest_path).read_text(encoding="utf-8")),
        json.loads(pin("topup_manifest", topup_manifest_path).read_text(encoding="utf-8")),
    )
    dropped: Counter[str] = Counter()
    items: list[Item] = []
    rids: set[str] = set()
    for draw, d in draws:
        lo = Path(d) / "local-only"
        rows = {r["pair_key"]: r for r in read_jsonl(pin(f"{draw}_items", lo / "items.jsonl"))}
        for k in read_jsonl(pin(f"{draw}_key", lo / "key.jsonl")):
            if k.get("canary"):
                dropped["canary"] += 1
                continue
            rid, pk = k["rid"], k["pair_key"]
            if rid in rids:
                raise ValueError("t3: a rid repeats across the draws")
            rids.add(rid)
            r = rows.get(pk)
            if r is None or r.get("reserve"):
                dropped["no_draw_row_or_reserve"] += 1
                continue
            final = labels.get(rid)
            if final not in ("SAME", "DIFFERENT"):
                dropped[f"label_{final or 'none'}"] += 1
                continue
            if pk in seen:
                dropped["pair_key_seen_by_d3"] += 1
                continue
            stack = OUTCOME_STACK.get(r.get("outcome"))
            cell = f"{r.get('stratum')}|{stack}"
            if stack is None or cell not in cells:
                dropped["no_cell_population"] += 1
                continue
            cls = final.lower()
            items.append(
                {
                    "id": rid,
                    "split": "heldout",
                    "lang": str(r.get("script_pair")),
                    "cluster": rid,
                    "cls": cls,
                    "gold": CLASSES[cls],
                    "left": side_name(r.get("left") or {}, name_field),
                    "right": side_name(r.get("right") or {}, name_field),
                    "stack": stack,
                    "certified": True,
                    "stratum": r["stratum"],
                    "cell": cell,
                    "cell_N": cells[cell],
                    "draw": draw,
                }
            )
    if dev_items_path is not None:
        # held-out isolation is carried by the ``pair_key in seen`` drop above (the seen file is the DEV file): the
        # two id spaces (held-out rids, DEV h16 keys) never meet, so no id comparison is made here (review r3 MINOR-3)
        items += dev_items(pin("dev_items", dev_items_path), name_field)
    bad = [it for it in items if item_check(it)]
    if bad:
        reasons = Counter(str(item_check(it)).split(" ", 1)[0] for it in bad)
        raise ValueError(f"t3: {len(bad)} built items fail the card's item check: {dict(reasons)}")
    items.sort(key=lambda it: it["id"])
    lo = Path(out_root) / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(it, ensure_ascii=False, sort_keys=True) + "\n" for it in items)
    (lo / "items.jsonl").write_bytes(data.encode("utf-8"))
    manifest: dict[str, Any] = {
        "pack": PACK_NAME,
        "trial": SPEC.trial,
        "store": "corpus",
        "items": {
            "path": "local-only/items.jsonl",
            "sha256": hashlib.sha256(data.encode("utf-8")).hexdigest(),
        },
        "splits": dict(sorted(Counter(it["split"] for it in items).items())),
        "name_field": name_field,
        "inputs_sha256": dict(sorted(inputs.items())),
        "dropped": dict(sorted(dropped.items())),
        "counts_by_cell_and_class": dict(
            sorted(
                Counter(
                    f"{it['cell']}|{it['cls']}" for it in items if it["split"] == "heldout"
                ).items()
            )
        ),
        "dev_counts_by_set_stack_and_class": dict(
            sorted(
                Counter(
                    f"{it['draw']}|{it['stack']}|{it['cls']}"
                    for it in items
                    if it["split"] == "dev"
                ).items()
            )
        ),
        "cell_N": dict(sorted(cells.items())),
    }
    if reader_agreement is not None:
        manifest["reader_agreement"] = float(reader_agreement)
        manifest["reader_agreement_source"] = reader_agreement_source
    (Path(out_root) / "manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


# ------------------------------------------------------------------------------------------------- the tag guard
class TagRefused(ValueError):
    """The T3 held-out leg has no PREREG tag that names this pack and this fit."""


def check_prereg_tag(
    repo: Path,
    tag: str | None,
    prereg_path: str | None,
    manifest_sha256: str,
    fit_sha256: str | None,
    *,
    trial: str = "T3",
    needs_fit: bool = True,
) -> str:
    """The tag guard of GOLD-SPECS.md section 5. Returns the tagged commit; raises :class:`TagRefused` unless ``tag``
    is a tag of ``repo`` whose tree holds ``prereg_path`` and that file names the pack manifest's sha256 and, when
    ``needs_fit``, the frozen fit's sha256. T0 (card Rev 4, review REVIEW-t0-prereg-fable D-4) uses it with
    ``needs_fit=False``: no threshold is fitted, the manifest pin is the one read."""
    if not tag or not prereg_path:
        raise TagRefused(
            f"{trial}: the held-out leg is the trial's one read: it needs --prereg-tag and --prereg-path (no d3 call "
            f"on the frozen pack outside its PREREG-tagged run)"
        )
    if needs_fit and not fit_sha256:
        raise TagRefused(f"{trial}: the held-out leg needs its frozen fit")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
        )

    ref = git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    if ref.returncode != 0 or not ref.stdout.strip():
        raise TagRefused(f"{trial}: {tag!r} is not a tag of {repo}")
    body = git("show", f"refs/tags/{tag}:{prereg_path}")
    if body.returncode != 0:
        raise TagRefused(f"{trial}: the tag {tag!r} holds no {prereg_path}")
    pins = [("manifest", manifest_sha256)] + ([("fit", fit_sha256 or "")] if needs_fit else [])
    missing = [n for n, h in pins if not h or h not in body.stdout]
    if missing:
        raise TagRefused(
            f"{trial}: the tagged PREREG does not name this {' and '.join(missing)} sha256: not the pre-registered "
            "read"
        )
    return ref.stdout.strip()
