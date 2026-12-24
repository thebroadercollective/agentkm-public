"""The scorer of DESIGN Rev 6 5.3: criteria F1 to F7, all exact, no model, no free-text reproduction; the ORACLE arm
of 5.5 (c); the stub harness of 5.2 (no DB: route, parse_eml, the marker half of F5).

A system reading of one message is a SysOut. score_message() returns, per criterion, PASS, FAIL or NOT_READ (with
what was not read), and for F5 a verdict per layer (ruled, ideal) and the forward regions reported unruled.
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eml_synth import locate
from eml_synth.htmlref import SEP_TEXT
from eml_synth.spec import DEFECTS_WHERE

PASS, FAIL, NOT_READ = "PASS", "FAIL", "NOT_READ"
LAYERS = ("ruled", "ideal")


@dataclass
class Child:
    filename: str
    sha256: str
    route: str | None = None
    handoff: str | None = None
    text: str | None = None


@dataclass
class SysOut:
    route: str | None
    headers: dict[str, str]
    doc_date: str | None
    encoding: str | None
    canonical: str
    #: the system's quoted spans; the oracle arm gives one set per layer
    quoted_spans: list[list[int]] | dict[str, list[list[int]]]
    children: list[Child] = field(default_factory=list)
    #: canonical texts of the parent's document family (F7); None: not read on this harness
    family_texts: list[str] | None = None
    #: None: not read on this harness (the stub; m-3)
    outcome_class: str | None = None


def _spans_for(s: SysOut, layer: str) -> list[list[int]]:
    q = s.quoted_spans
    return q[layer] if isinstance(q, dict) else q


def _frame(rec: dict[str, Any]) -> str:
    e = rec["expect"]
    return e["body_text"] if e["content_type"] == "text/plain" else e["html"]["oracle_text"]


HEADER_KEYS = ("from", "date", "subject", "message_id", "in_reply_to")


def _units(rec: dict[str, Any]) -> list[tuple[str, int, int, int]]:
    """What the locator searches, as (text, start, end, segment index) in the gold frame: for an HTML body the visible
    RUNS (m-1: R6 5.3 locates runs; a segment is derived from its runs), for a text/plain body the segments."""
    e = rec["expect"]
    segs = rec["segments"]
    if e["content_type"] != "text/html":
        return [(s["text"], s["start"], s["end"], j) for j, s in enumerate(segs)]
    h = e["html"]
    out: list[tuple[str, int, int, int]] = []
    pos = 0
    for i, run in enumerate(h["visible_segments"]):
        if i:
            pos += len(SEP_TEXT[h["separators"][i - 1]])
        j = next(
            (k for k, s in enumerate(segs) if s["start"] <= pos and pos + len(run) <= s["end"]), -1
        )
        if j < 0:
            raise ValueError(f"{rec['message_key']}: run {i} lies in no segment")
        out.append((run, pos, pos + len(run), j))
        pos += len(run)
    return out


def _locate_segments(
    rec: dict[str, Any], canonical: str
) -> tuple[list[dict[str, Any]], list[tuple[str, int, int, int]], list[dict[str, Any]]]:
    """Each gold segment's status in the system text (missing / ambiguous / empty / located with positions), from
    the located units; also the units and their own results (for fact positions)."""
    units = _units(rec)
    loc = locate.locate_amb([u[0] for u in units], canonical)
    res: list[dict[str, Any]] = []
    for j in range(len(rec["segments"])):
        mine = [r for u, r in zip(units, loc, strict=True) if u[3] == j]
        st = {r["status"] for r in mine}
        if not mine or st <= {"empty"}:
            res.append({"status": "empty"})
        elif "missing" in st:
            res.append({"status": "missing"})
        elif "ambiguous" in st:
            res.append({"status": "ambiguous"})
        else:
            pos = [p for r in mine if r["status"] == "located" for p in r["positions"]]
            res.append({"status": "located", "positions": pos})
    return res, units, loc


def f4(rec: dict[str, Any], s: SysOut) -> dict[str, Any]:
    e = rec["expect"]
    if e["content_type"] == "text/html":
        h = e["html"]
        out = locate.f4_html(
            h["visible_segments"],
            h["separators"],
            s.canonical,
            h["must_not_appear_ruled"],
            h["hidden_unruled"],
        )
        return {**out, "mode": "html-runs"}
    if rec["recipe"]["flowed"] != "none":
        ok = locate.logical_lines(s.canonical) == locate.logical_lines(e["body_text"])
        return {"verdict": PASS if ok else FAIL, "mode": "flowed-logical-lines"}
    return {"verdict": PASS if s.canonical == e["body_text"] else FAIL, "mode": "string"}


def f5(rec: dict[str, Any], s: SysOut) -> dict[str, Any]:
    e = rec["expect"]
    frame = _frame(rec)
    mode = locate.f5_mode(e["content_type"], s.canonical, e.get("body_text"))
    out: dict[str, Any] = {"mode": mode, "layers": {}, "unruled_forward": []}
    if mode == "exact":
        for layer in LAYERS:
            gold = e[f"quoted_spans_{layer}"]
            sys_spans = [tuple(x) for x in _spans_for(s, layer)]
            unruled_segs = [
                (i, x) for i, x in enumerate(rec["segments"]) if x[f"{layer}_quoted"] is None
            ]
            unruled = set().union(
                *[locate.kept_set(frame, [(x["start"], x["end"])]) for _i, x in unruled_segs]
            )
            if layer == "ruled":  # m-2: both readings of an unruled forward region are reported
                for i, x in unruled_segs:
                    pos = sorted(locate.kept_set(frame, [(x["start"], x["end"])]))
                    if pos:
                        out["unruled_forward"].append(
                            {"segment": i, "decision": locate.covered(pos, sys_spans)}
                        )
            gold_set = locate.kept_set(frame, [tuple(x) for x in gold]) - unruled
            sys_set = locate.kept_set(s.canonical, sys_spans) - unruled
            tp = len(gold_set & sys_set)
            out["layers"][layer] = {
                "verdict": PASS if sys_set == gold_set else FAIL,
                "precision": round(tp / len(sys_set), 4)
                if sys_set
                else (1.0 if not gold_set else 0.0),
                "recall": round(tp / len(gold_set), 4) if gold_set else 1.0,
            }
        out["facts"] = _fact_membership(rec, s.canonical, lambda layer: _spans_for(s, layer))
        return out
    segloc, units, uloc = _locate_segments(rec, s.canonical)
    if any(r["status"] == "missing" for r in segloc):
        return {
            "mode": mode,
            "verdict": NOT_READ,
            "missing": [i for i, r in enumerate(segloc) if r["status"] == "missing"],
        }
    for layer in LAYERS:
        spans = [tuple(x) for x in _spans_for(s, layer)]
        agree, read, ambiguous = 0, 0, []
        gold_pos, sys_pos = 0, 0
        tp = 0
        for i, (seg, r) in enumerate(zip(rec["segments"], segloc, strict=True)):
            if r["status"] == "empty":
                continue
            if r["status"] == "ambiguous":
                ambiguous.append(i)
                continue
            want = seg[f"{layer}_quoted"]
            if want is None:
                if layer == "ruled":
                    out["unruled_forward"].append(
                        {"segment": i, "decision": locate.covered(r["positions"], spans)}
                    )
                continue
            read += 1
            d = locate.covered(r["positions"], spans)
            agree += (d == "covered" and want) or (d == "uncovered" and not want)
            inside = sum(1 for p in r["positions"] if any(a <= p < b for a, b in spans))
            sys_pos += inside
            gold_pos += len(r["positions"]) if want else 0
            tp += inside if want else 0
        out["layers"][layer] = {
            "verdict": PASS
            if agree == read and not ambiguous
            else FAIL
            if agree < read
            else NOT_READ,
            "segments_read": read,
            "segments_agree": agree,
            "ambiguous": ambiguous,
            "precision": round(tp / sys_pos, 4) if sys_pos else (1.0 if not gold_pos else 0.0),
            "recall": round(tp / gold_pos, 4) if gold_pos else 1.0,
        }
    out["facts"] = _fact_membership_located(rec, s, units, uloc)
    return out


def _fact_membership_located(
    rec: dict[str, Any],
    s: SysOut,
    units: list[tuple[str, int, int, int]],
    uloc: list[dict[str, Any]],
) -> dict[str, Any]:
    """M-3: segment mode, each fact by its sentinel's OWN located position: the unit (run or segment) that holds the
    fact in the gold frame is located, the sentinel's kept characters are mapped through that unit's positions, and
    membership is read per layer; a fact whose unit is not located (missing or ambiguous) is reported unlocated."""
    res: dict[str, Any] = {}
    for f in rec["facts"]:
        k = next((i for i, u in enumerate(units) if u[1] <= f["start"] and f["end"] <= u[2]), None)
        r = uloc[k] if k is not None else None
        if r is None or r["status"] != "located":
            res[f["fact_id"]] = {"located": False}
            continue
        text, a = units[k][0], units[k][1]
        off = len(locate.normalize(text[: f["start"] - a])[0])
        n = len(locate.normalize(f["sentinel"])[0])
        pos = r["positions"][off : off + n]
        res[f["fact_id"]] = {
            layer: bool(pos) and all(any(x <= p < y for x, y in _spans_for(s, layer)) for p in pos)
            for layer in LAYERS
        } | {"located": True}
    return res


def _fact_membership(rec: dict[str, Any], text: str, spans_of: Any) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for f in rec["facts"]:
        k = text.find(f["sentinel"])
        if k < 0:
            res[f["fact_id"]] = {"located": False}
            continue
        res[f["fact_id"]] = {
            layer: any(a <= k and k + len(f["sentinel"]) <= b for a, b in spans_of(layer))
            for layer in LAYERS
        } | {"located": True}
    return res


def f6(rec: dict[str, Any], s: SysOut) -> dict[str, Any]:
    gold = {(c["filename"], c["payload_sha256"]): c for c in rec["children"]}
    got = {(c.filename, c.sha256): c for c in s.children}
    out: dict[str, Any] = {
        "set_equal": set(gold) == set(got),
        "routes": {},
        "handoffs": {},
        "facts": {},
    }
    for k, c in gold.items():
        sc = got.get(k)
        if sc is None:
            continue
        out["routes"][c["filename"]] = (
            sc.route == c["expect"]["route"] if sc.route is not None else None
        )
        out["handoffs"][c["filename"]] = (
            sc.handoff == c["expect"]["handoff"] if sc.handoff is not None else None
        )
        for f in c["facts"]:
            out["facts"][f["fact_id"]] = (
                None
                if sc.text is None
                else locate.normalize(f["sentinel"])[0] in locate.normalize(sc.text)[0]
            )
    vals = [
        out["set_equal"],
        *out["routes"].values(),
        *out["handoffs"].values(),
        *out["facts"].values(),
    ]
    out["verdict"] = FAIL if False in vals else NOT_READ if None in vals else PASS
    return out


def f7(rec: dict[str, Any], s: SysOut) -> dict[str, Any]:
    if not rec["forwarded"]:
        return {"verdict": "N/A"}
    texts = [s.canonical, *(s.family_texts or [])]
    found = {}
    for fw in rec["forwarded"]:
        for f in fw["facts"]:
            n = locate.normalize(f["sentinel"])[0]
            found[f["fact_id"]] = any(n in locate.normalize(t)[0] for t in texts)
    if all(found.values()):
        return {"verdict": PASS, "facts": found}
    return {
        "verdict": FAIL if s.family_texts is not None else NOT_READ,
        "facts": found,
    }


def _defects(rec: dict[str, Any], crit: str) -> list[str]:
    """m-3: the 1.8 ids whose "Where" names this row (and language) for this criterion; none -> "unattributed" (a
    FAIL nobody predicted, for the controller to file). This labels a FAIL; it never predicts a result (5.4)."""
    ids = [
        d
        for d, c, rows_, langs, not_langs in DEFECTS_WHERE
        if c == crit
        and rec["row"] in rows_
        and (langs is None or rec["language"] in langs)
        and rec["language"] not in not_langs
    ]
    return ids or ["unattributed"]


def score_message(rec: dict[str, Any], s: SysOut) -> dict[str, Any]:
    e = rec["expect"]
    # m-3: F2 compares every header of the convention, so a spurious value the gold lacks fails too
    hdr_ok = all(s.headers.get(k) == e["headers"].get(k) for k in HEADER_KEYS)
    canon = s.canonical
    enc_ok = (
        s.encoding == e["encoding"]
        and "\ufffd" not in canon
        and not any(0x80 <= ord(c) <= 0x9F for c in canon)
    )
    if s.outcome_class is None:
        outcome = NOT_READ  # m-3: the stub never reads the outcome class (5.2)
    else:
        outcome = PASS if s.outcome_class == e["outcome_class"] else FAIL
    out: dict[str, Any] = {
        "message_key": rec["message_key"],
        "F1": {"verdict": PASS if s.route == e["route"] else FAIL},
        "F2": {"verdict": PASS if hdr_ok and s.doc_date == e["doc_date"] else FAIL},
        "F3": {"verdict": PASS if enc_ok and outcome != FAIL else FAIL, "outcome": outcome},
        "F4": f4(rec, s),
        "F5": f5(rec, s),
        "F6": f6(rec, s),
        "F7": f7(rec, s),
    }
    for crit in ("F1", "F2", "F3", "F4", "F5", "F6", "F7"):
        cell = out[crit]
        failed = cell.get("verdict") == FAIL or any(
            v.get("verdict") == FAIL for v in cell.get("layers", {}).values()
        )
        if failed:
            cell["defect"] = _defects(rec, crit)
    return out


# ---------------------------------------------------------------- the oracle arm (5.5 (c))
def oracle(rec: dict[str, Any]) -> SysOut:
    """The gold's own intended outputs for every criterion: the ceiling, which must score 100%."""
    e = rec["expect"]
    kids = [Child(c["filename"], c["payload_sha256"], c["expect"]["route"], c["expect"]["handoff"],
                  " ".join(f["sentinel"] for f in c["facts"])) for c in rec["children"]]  # fmt: skip
    family = [fw["body_text"] for fw in rec["forwarded"]]
    return SysOut(
        route=e["route"],
        headers=dict(e["headers"]),
        doc_date=e["doc_date"],
        encoding=e["encoding"],
        canonical=_frame(rec),
        quoted_spans={layer: e[f"quoted_spans_{layer}"] for layer in LAYERS},
        children=kids,
        family_texts=family,
        outcome_class=e["outcome_class"],
    )


def all_pass(sc: dict[str, Any]) -> bool:
    if any(sc[k]["verdict"] != PASS for k in ("F1", "F2", "F3")):
        return False
    if (
        sc["F4"]["verdict"] != PASS
        or sc["F6"]["verdict"] != PASS
        or sc["F7"]["verdict"] not in (PASS, "N/A")
    ):
        return False
    return all(v["verdict"] == PASS for v in sc["F5"]["layers"].values())


# ---------------------------------------------------------------- the stub harness (5.2: no DB)
def stub_read(raw: bytes, cfg: dict[str, Any]) -> SysOut:
    """F1 by km's sniff_format, F2/F3/F4 and the MARKER half of F5 by parse_eml (no DB); children by name and
    sha with their own sniffed route (handoff and family text are lane-DB readings: None here)."""
    from km.ingest.eml import parse_eml
    from km.ingest.identify import sniff_format

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "m.eml"
        p.write_bytes(raw)
        route = sniff_format(p, "eml", cfg)
        parsed = parse_eml(p)
        kids: list[Child] = []
        for a in parsed.attachments:
            ext = Path(a.filename).suffix.lstrip(".").lower()
            cp = Path(d) / f"child.{ext or 'bin'}"
            cp.write_bytes(a.content)
            try:
                cr: str | None = sniff_format(cp, ext, cfg)
            except Exception as exc:  # noqa: BLE001 - an identify failure is the child's outcome
                cr = f"fail:{type(exc).__name__}"
            kids.append(Child(a.filename, hashlib.sha256(a.content).hexdigest(), cr))
    return SysOut(
        route=route,
        headers=dict(parsed.headers),
        doc_date=parsed.doc_date,
        encoding=parsed.body_encoding,
        canonical=parsed.body_markdown,
        quoted_spans=[list(x) for x in parsed.quoted_spans],
        children=kids,
        family_texts=None,
    )
