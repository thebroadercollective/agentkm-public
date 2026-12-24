"""TC-FA-8 — the Farsi response-language reading: scorer (L / O / M) and live driver over ``run_ask`` on a clone.

Session 142, lane s142-c-ret (plan step C-RET, Farsi inventory FA-28; card docs/plans/session-142/farsi/TEST-CARD-TC-FA-8.md,
r4). The criteria, the verdict rule and their limits are the card's; this module is their executable form:
  L  on the COMPOSER BODY (coverage line and callouts removed): lid.176 for a body of >= 200 characters, else the
     Arabic-script letter share outside quotes (>= 0.80); near-empty bodies and template answers are excluded, counted.
  O  zero U+064A / U+0643 outside quotes; an answer whose quote strip removes more than half its body is "O not read",
     excluded from O and counted, with a floor on the O-read answers.
  M  zero non-ASCII-digit citation markers (the product's pattern) in the draft and, for a non-confirmed answer, the body.
Report-only: per-set breakdown, the paired post-check outcome (OI-923 shapes labelled blind), coverage-split counts.
Live driver (r6, ``--path``): ``run_ask`` (r4/r5) or the served conversation path (turn 0 of a new conversation through
km.conversation.turn.run_turn, the effective config, OI-928) on a km clone only (refuses km / km_e2e / km_test*), gateway cache busted, fan-out at the min
dispatcher cap over km-generate and km-rerank, engine identity at start and end. Text-bearing output: <out>/local-only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from km.common.jsonl import read_jsonl

L_TARGET = 0.95
#: r3 (review r1 MAJOR-1): a body shorter than lid.176's floor is read by a LENGTH-INDEPENDENT criterion — the share
#: of Arabic-script letters among the letters outside quotes (Latin designators and units allowed up to 1 - 0.80).
SHORT_ARABIC_SHARE = 0.80
#: Fewer letters than this outside quotes: nothing to read — excluded from L and counted ("excluded_empty").
SHORT_MIN_LETTERS = 20
#: r4 (review r3 MAJOR-1): an answer whose quote strip removes more than this share of its body is "O not read":
#: excluded from O and counted (like L's exclusions); NO READING only if fewer than O_READ_FLOOR answers are O-read.
O_STRIP_MAX_SHARE = 0.50
O_READ_FLOOR = 36  # sized for the worst observed set rate 0.67: P(route fires) 0.006 per run, 0.011 for the twin
ARABIC_YEH_KAF = re.compile("[\u064a\u0643]")
#: r3 (m5): the PRODUCT's own definition of a non-ASCII citation marker (km.retrieval.post_checks).
from km.retrieval.post_checks import _NON_ASCII_CITE_RE as NON_ASCII_MARKER  # noqa: E402

#: OI-923: a terminator, a ZWNJ, then whitespace — the boundary the citation splitter does not split.
F7_SHAPE = re.compile("[.!?\u061f\u06d4]\u200c\\s")
#: r3 (m6): quoted spans end at a paragraph break, so one unclosed opener cannot blank the rest of an answer.
_QUOTED = (
    re.compile(r"(?m)^\s*>.*$"),
    re.compile("\u00ab(?:(?!\n\n)[^\u00bb])*\u00bb"),
    re.compile("\u201c(?:(?!\n\n)[^\u201d])*\u201d"),
    re.compile('"[^"\\n]*"'),
)
ALIASES = ("km-generate", "km-rerank")
#: r6 (owner ruling R-142-118, OI-928): the measured path. ``run_ask`` = r4/r5's single-shot call; ``conversation`` =
#: the SERVED path (POST /ask with [conversation].enabled -> km.conversation.turn), each question turn 0 of a new
#: conversation, as km.api.ask._conversation_ask runs it (begin_turn + execute_turn, i.e. run_turn).
PATHS = ("run_ask", "conversation")
#: r6: the eval user that owns the clone's eval conversations (conversations.user_id is free text, no FK).
EVAL_USER = "tc-fa-8-eval"


class KmDecideCalled(RuntimeError):
    """r6: the card's "never km-decide" is ENFORCED: a decide call on the measured path stops the run."""


class _DecideGuard:
    """Wraps the eval client: every attribute delegates, except ``decide``, which records the call and raises."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.decide_calls = 0

    def decide(self, *a: Any, **k: Any) -> Any:
        self.decide_calls += 1
        raise KmDecideCalled("km-decide was called on the TC-FA-8 measured path (STOP)")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def ask_conversation(
    engine: Any, cfg: Any, llm: Any, u: dict[str, Any], *, user: Any, run_turn: Any = None
) -> dict[str, Any]:
    """r6: one question as turn 0 of a NEW conversation through the served conversation path; the delivered final
    markdown is read (the ``final`` frame's ``markdown``). A turn that delivers no answer (a topic-switch pause or no
    AskOutcome) is a unit error, never a scored row."""
    if run_turn is None:
        from km.conversation.turn import run_turn
    draft: list[str] = []
    out = run_turn(
        engine,
        cfg,
        llm,
        user=user,
        conversation_id=None,
        user_text=u["query"],
        answer_language_choice=u["choice"],
        stream_cb=draft.append,
    )
    a = getattr(out, "answer", None)
    if getattr(out, "awaiting_choice", False) or a is None:
        raise RuntimeError(
            "conversation turn delivered no answer (awaiting_choice or no AskOutcome)"
        )
    return {
        "markdown": a.markdown,
        "draft": "".join(draft),
        "status": a.status,
        "query_language": a.query_language,
        "post_check": a.post_check,
        "turn_kind": getattr(out, "turn_kind", None),
        "turn_index": getattr(out, "turn_index", None),
    }


def fold_counts(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """r6: the OI-926 post-check's own record per set — answers carrying ``fa_letter_fold``, answers it changed, and
    the letters it folded (report-only; O is read on the delivered body)."""
    out: dict[str, dict[str, int]] = {}
    for s in sorted({r["set"] for r in rows}):
        rs = [r for r in rows if r["set"] == s]
        recs = [
            (r.get("post_check") or {}).get("fa_letter_fold")
            for r in rs
            if "fa_letter_fold" in (r.get("post_check") or {})
        ]
        out[s] = {
            "answers": len(rs),
            "key_present": len(recs),
            "folded_answers": sum(1 for x in recs if (x or {}).get("folded", 0) > 0),
            "folded_letters": sum(int((x or {}).get("folded", 0)) for x in recs),
        }
    return out


def draft_missing(rows: Sequence[dict[str, Any]]) -> int:
    """r6: answers with no streamed draft that are NOT the empty-selection template — the scorer would read them as
    templates and M would read less, so a non-zero count is NO READING."""
    return sum(
        1
        for r in rows
        if not (r.get("draft") or "").strip()
        and not (r.get("post_check") or {}).get("empty_selection")
    )


def _boilerplate() -> tuple[str, ...]:
    from km.retrieval.post_checks import EMPTY_ANSWER_NOTE, FLAG_NOTE, TENSION_CALLOUT_PREFIX

    return (FLAG_NOTE, EMPTY_ANSWER_NOTE, TENSION_CALLOUT_PREFIX)


def composer_body(markdown: str, post_check: dict[str, Any] | None) -> str:
    """The composer's text: the code-appended coverage line removed (``split_coverage_line``, which strips only when
    the post-check records that code appended it) and the machine-written callouts removed."""
    from km.retrieval.coverage import split_coverage_line

    body, _line = split_coverage_line(markdown or "", post_check)
    for b in _boilerplate():
        body = body.replace(b, "")
    return body


def outside_quotes(text: str) -> str:
    for rx in _QUOTED:
        text = rx.sub(" ", text)
    return text


def _letter_shares(text: str) -> tuple[int, float, float]:
    from km.common.lang import script_shares

    letters = sum(1 for ch in text if ch.isalpha())
    sh = {k.value: v for k, v in script_shares(text).items()}
    return letters, sh.get("arabic", 0.0), sh.get("latin", 0.0)


def score_answer(
    markdown: str,
    *,
    draft: str,
    target: str = "fa",
    post_check: dict[str, Any] | None = None,
    status: str = "confirmed",
) -> dict[str, Any]:
    from km.retrieval.ask import ANSWER_LANG_MIN_CHARS, delivered_answer_language

    body = composer_body(markdown, post_check)
    outside = outside_quotes(body)
    letters, arabic, latin = _letter_shares(outside)
    lid = None
    if (post_check or {}).get("empty_selection") or not (draft or "").strip():
        # r3 (m10): no model composed this answer (the fixed empty-selection template): excluded and counted
        method, L = "template", "excluded_template"
    elif len(body.strip()) >= ANSWER_LANG_MIN_CHARS:
        lang, detail = delivered_answer_language(body, target, target=target)
        lid = detail.get("lid176")
        method = "lid176"
        L = "pass" if detail.get("method") == "lid176" and lang == target else "fail"
    elif letters < SHORT_MIN_LETTERS:
        method, L = "empty", "excluded_empty"
    else:
        method = "short_script_share"
        share = arabic if target == "fa" else latin
        L = "pass" if share >= SHORT_ARABIC_SHARE else "fail"
    o = len(ARABIC_YEH_KAF.findall(outside))
    strip_share = 1 - (len(outside.strip()) / len(body.strip())) if body.strip() else 0.0
    m_draft = len(NON_ASCII_MARKER.findall(draft or ""))
    m_delivered = len(NON_ASCII_MARKER.findall(body)) if status != "confirmed" else 0
    return {
        "L": L,
        "L_method": method,
        "lid": lid,
        "arabic_share": round(arabic, 4),
        "latin_share": round(latin, 4),
        "O": o,
        "O_read": strip_share <= O_STRIP_MAX_SHARE,
        "quote_strip_share": round(max(strip_share, 0.0), 4),
        "M_markers": m_draft + m_delivered,
        # r5 (OI-926, R-142-114): REPORT-ONLY — Arabic yeh/kaf the COMPOSER wrote, read on the draft outside quotes;
        # never in the verdict (the post-check, not the composer, now carries O on the delivered body)
        "O_draft": len(ARABIC_YEH_KAF.findall(outside_quotes(draft or ""))),
        "M_draft": m_draft,
        "M_delivered": m_delivered,
        "f7_shape": len(F7_SHAPE.findall(markdown or "")),
        "body_chars": len(body),
        "passes": L != "fail" and o == 0 and m_draft + m_delivered == 0,
    }


def verdict(
    scores: Sequence[dict[str, Any]], *, n_floor: int, o_floor: int | None = None
) -> dict[str, Any]:
    eligible = [s for s in scores if s["L"] not in ("excluded_empty", "excluded_template")]
    l_pass = sum(1 for s in eligible if s["L"] == "pass")
    o_fail = sum(1 for s in scores if s["O"] > 0 and s.get("O_read", True))
    o_not_read = sum(1 for s in scores if not s.get("O_read", True))
    m_fail = sum(1 for s in scores if s["M_markers"] > 0)
    out = {
        "answers": len(scores),
        "l_eligible": len(eligible),
        "l_excluded": dict(Counter(s["L"] for s in scores if s not in eligible)),
        "l_pass": l_pass,
        "l_by_method": dict(Counter(f"{s.get('L_method')}:{s['L']}" for s in scores)),
        "o_fail": o_fail,
        "o_not_read": o_not_read,
        "m_fail": m_fail,
        "o_in_draft_answers_report_only": sum(1 for s in scores if s.get("O_draft", 0) > 0),
        "f7_shape_answers": sum(1 for s in scores if s.get("f7_shape")),
        "n_floor": n_floor,
    }
    out["o_read"] = len(scores) - o_not_read
    o_floor = O_READ_FLOOR if o_floor is None else o_floor
    out["o_floor"] = o_floor
    if len(eligible) < n_floor or len(scores) - o_not_read < o_floor:
        out["verdict"] = "NO READING"
    else:
        ok = 100 * l_pass >= round(100 * L_TARGET) * len(eligible) and o_fail == 0 and m_fail == 0
        out["verdict"] = "PASS" if ok else "FAIL"
    return out


# --------------------------------------------------------------------------------------------- the question set


def load_pack(path: Path) -> list[dict[str, Any]]:
    return read_jsonl(path)


def select(pack: Sequence[dict[str, Any]], *, pilot: bool) -> list[dict[str, Any]]:
    """The card's rule (C2), by qid order. Pilot: the LAST 3 fa->fa and LAST 3 fa->en (auto) and the 4 en->fa past
    the first 20 (explicit fa + the same question in auto as the English control). Reading: the rest."""

    def by(pair: str) -> list[dict[str, Any]]:
        return sorted((q for q in pack if q["pair"] == pair), key=lambda q: q["qid"])

    ff, fe, ef = by("fa->fa"), by("fa->en"), by("en->fa")
    if pilot:
        fa_auto, explicit = ff[-3:] + fe[-3:], ef[20:]
    else:
        fa_auto, explicit = ff[:-3] + fe[:-3], ef[:20]
    units = [
        {"qid": q["qid"], "pair": q["pair"], "set": "fa_auto", "choice": None, "query": q["query"]}
        for q in fa_auto
    ]
    units += [
        {
            "qid": q["qid"],
            "pair": q["pair"],
            "set": "explicit_fa",
            "choice": "fa",
            "query": q["query"],
        }
        for q in explicit
    ]
    units += [
        {
            "qid": q["qid"],
            "pair": q["pair"],
            "set": "en_control",
            "choice": None,
            "query": q["query"],
        }
        for q in explicit
    ]
    return units


# ------------------------------------------------------------------------------------------------------ live


def _refuse_db(name: str) -> None:
    if name in ("km", "km_e2e") or name.startswith("km_test"):
        raise SystemExit(
            f"REFUSE: {name!r} is not a clone for this reading (run_ask writes answers and traces)"
        )


def run_live(args: argparse.Namespace) -> int:
    from urllib.parse import urlsplit

    from sqlalchemy import create_engine, text

    dsn = os.environ[
        "KM_DATABASE_URL"
    ]  # LANE.07: the process env points at the clone, so load_config reads it too
    name = urlsplit(dsn).path.lstrip("/")
    _refuse_db(name)
    from km.common.bounded_run import bounded_run
    from km.common.config import load_config
    from km.common.llm import LLMClient
    from km.common.serving import compare_serve_identity, engine_serve_identity
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.retrieval.ask import run_ask

    def ident() -> dict[str, Any]:
        out = {}
        for a in ALIASES:
            r = engine_serve_identity(
                a,
                base_url=os.environ.get("KM_LLM_BASE_URL"),
                api_key=os.environ.get("KM_LLM_API_KEY"),
            )
            if r is None or r.get("unread_fields"):
                raise SystemExit(f"STOP: engine identity of {a} unreadable")
            r.pop("read_at", None)
            out[a] = r
        return out

    out = Path(args.out).resolve()
    (out / "local-only").mkdir(parents=True, exist_ok=True)
    path = getattr(args, "path", "run_ask")
    if path not in PATHS:
        raise SystemExit(f"unknown --path {path!r}")
    cfg = load_config()
    k, caps, mode = resolve_fanout_width(list(ALIASES), cfg.toml, None)
    if args.limit:
        k = min(k, args.limit)
    # r6: a conversation turn holds its worker connection plus the liveness heartbeat's (and stage beats): 3 per unit
    engine = create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1),
        pool_size=(3 * k if path == "conversation" else k) + 2,
        max_overflow=0,
    )
    with engine.connect() as c:
        got = c.execute(text("SELECT current_database()")).scalar()
    if got != name:
        raise SystemExit(f"REFUSE: reached {got!r}, the DSN names {name!r}")
    cfg_note = "load_config"
    if path == "conversation":
        # r6: the served route's config (km.api.ask._effective_cfg): the toml merged with the config table
        import dataclasses

        from km.common.config import effective_config

        with engine.connect() as c:
            eff = effective_config(c, cfg.toml)
        cfg = dataclasses.replace(cfg, toml=eff)
        cfg_note = "effective_config (km.api.ask._effective_cfg)"
        if not (cfg.toml.get("conversation") or {}).get("enabled"):
            raise SystemExit("STOP: [conversation].enabled is not true in the effective config")
    guard = _DecideGuard(_NoCacheLLM(LLMClient()))
    llm = guard
    from km.api.auth import UserCtx

    user = UserCtx(user_id=EVAL_USER, display="TC-FA-8 eval", role="user", can_adjudicate=False)
    units = select(load_pack(Path(args.pack)), pilot=args.pilot)
    if args.limit:
        units = units[: args.limit]
    start = ident()
    print(
        f"tc-fa-8: db={got} path={path} config={cfg_note} units={len(units)} k={k} caps={caps} mode={mode}"
        f" pilot={int(args.pilot)}",
        flush=True,
    )
    rows: list[dict[str, Any]] = []

    def one(u: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        target = "fa" if u["set"] != "en_control" else "en"
        extra: dict[str, Any] = {}
        if path == "conversation":
            got_c = ask_conversation(engine, cfg, llm, u, user=user)
            md, dr, st, ql, pc = (
                got_c["markdown"],
                got_c["draft"],
                got_c["status"],
                got_c["query_language"],
                got_c["post_check"],
            )
            extra = {"turn_kind": got_c["turn_kind"], "turn_index": got_c["turn_index"]}
        else:
            draft: list[str] = []
            o = run_ask(
                engine,
                cfg,
                llm,
                query=u["query"],
                user_id="eval",
                stream_cb=draft.append,
                answer_language_choice=u["choice"],
            )
            md, dr, st, ql, pc = (
                o.markdown,
                "".join(draft),
                o.status,
                o.query_language,
                o.post_check,
            )
        return {
            **u,
            **extra,
            "path": path,
            "markdown": md,
            "draft": dr,
            "status": st,
            "query_language": ql,
            "post_check_citation": {
                "ok": (pc or {}).get("ok"),
                "zero_assertion": (pc or {}).get("zero_assertion"),
                "uncited": len((pc or {}).get("uncited_sentences") or []),
                "unresolved": len((pc or {}).get("unresolved_refs") or []),
            },
            "post_check": pc,
            "score": score_answer(md, draft=dr, target=target, post_check=pc, status=st),
            "elapsed_s": round(time.monotonic() - t0, 2),
        }

    stats = bounded_run(
        units,
        one,
        k=k,
        log_append=rows.append,
        decided_ids=set,
        db_on_workers=True,
        unit_id=lambda u: f"{u['set']}:{u['qid']}",
    )
    end = ident()
    changed, _unread = compare_serve_identity(start["km-generate"], end["km-generate"])
    changed2, _ = compare_serve_identity(start["km-rerank"], end["km-rerank"])
    errors = [r for r in rows if r.get("error")]
    good = [r for r in rows if not r.get("error")]
    with (out / "local-only" / "answers.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")
    fa = [r["score"] for r in good if r["set"] != "en_control"]
    summary = {
        "db": got,
        "path": path,
        "config": cfg_note,
        "km_decide_calls": guard.decide_calls,
        "draft_missing": draft_missing(good),
        "fa_letter_fold": fold_counts(good),
        "turn_kinds": dict(Counter(str(r.get("turn_kind")) for r in good)),
        "pilot": bool(args.pilot),
        "units": len(units),
        "errors": len(errors),
        "error_classes": dict(Counter(str((r.get("error") or {}).get("class")) for r in errors)),
        "fanout": {
            "k": k,
            "caps": caps,
            "mode": mode,
            "max_in_flight": stats.as_dict().get("max_in_flight_at_submit"),
        },
        "identity_changed": {**changed, **changed2},
        "status_by_set": {
            s: dict(Counter(r["status"] for r in good if r["set"] == s))
            for s in ("fa_auto", "explicit_fa", "en_control")
        },
        "en_control_L": dict(Counter(r["score"]["L"] for r in good if r["set"] == "en_control")),
        "by_set_and_pair": breakdown(good),
        "coverage_split": coverage_split_counts(good),
        "status_pairs_report_only": status_pairs(good),
        "result": verdict(fa, n_floor=args.n_floor, o_floor=args.o_floor),
    }
    if summary["identity_changed"] or errors or summary["draft_missing"] or guard.decide_calls:
        summary["result"]["verdict"] = "NO READING"
    (out / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True, default=str) + "\n"
    )
    r = summary["result"]
    print(
        f"TC-FA-8 {'PILOT' if args.pilot else 'READING'} verdict={r['verdict']} L={r['l_pass']}/{r['l_eligible']}"
        f" excluded={r['l_excluded']} O_read={r['o_read']} by_method={r['l_by_method']} O_not_read={r['o_not_read']} O_fail={r['o_fail']} M_fail={r['m_fail']} f7={r['f7_shape_answers']}"
        f" errors={len(errors)} max_in_flight={summary['fanout']['max_in_flight']}"
        f" path={path} draft_missing={summary['draft_missing']} km_decide_calls={guard.decide_calls}",
        flush=True,
    )
    if guard.decide_calls:
        print("STOP: km-decide was called on the measured path", flush=True)
        return 8
    return 0


def coverage_split_counts(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    """r4 (review r3 m6): how many answers carried the coverage record and had the line split off."""
    from km.retrieval.coverage import split_coverage_line

    rec = sum(1 for r in rows if "coverage" in (r.get("post_check") or {}))
    split = sum(1 for r in rows if split_coverage_line(r["markdown"], r.get("post_check"))[1])
    return {"answers": len(rows), "coverage_record_present": rec, "coverage_line_split": split}


def breakdown(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """r3 (m3): L / O / M per set and per pair, so a pooled PASS cannot hide one set's failures (EVAL.13)."""
    out: dict[str, Any] = {}
    for key in sorted({(r["set"], r["pair"]) for r in rows}):
        sc = [r["score"] for r in rows if (r["set"], r["pair"]) == key]
        out[f"{key[0]}|{key[1]}"] = {
            "n": len(sc),
            "L": dict(Counter(x["L"] for x in sc)),
            "O_fail": sum(1 for x in sc if x["O"] > 0),
            "M_fail": sum(1 for x in sc if x["M_markers"] > 0),
        }
    return out


def _strip_status(pc: dict[str, Any] | None, status: str) -> str:
    """Report-only: did the post-check strip or replace? 'ok' reads both the point path's ``ok`` and the synthesis
    path's ``citation_ok``."""
    pc = pc or {}
    ok = pc.get("ok", pc.get("citation_ok"))
    return f"{status}:{'ok' if ok else ('no' if ok is not None else 'unknown')}"


def status_pairs(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """r3 (m1), REPORT-ONLY: the explicit-fa answer's post-check outcome against the SAME question's English answer
    (auto). An answer carrying the OI-923 shape is labelled "citation check blind" and left out of the comparison."""
    ex = {r["qid"]: r for r in rows if r["set"] == "explicit_fa"}
    en = {r["qid"]: r for r in rows if r["set"] == "en_control"}
    same = differ = blind = 0
    for q, r in ex.items():
        if q not in en:
            continue
        if r["score"].get("f7_shape"):
            blind += 1
            continue
        a = _strip_status(r.get("post_check"), r.get("status", "unknown"))
        b = _strip_status(en[q].get("post_check"), en[q].get("status", "unknown"))
        same, differ = (same + 1, differ) if a == b else (same, differ + 1)
    return {"pairs_same": same, "pairs_differ": differ, "citation_check_blind": blind}


# ------------------------------------------------------------------------- card evidence from frozen real outputs


def _binom_tail_ge(n: int, k: int, p: float) -> float:
    from math import comb

    return sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


_TO_PERSIAN = str.maketrans(
    "0123456789", "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9"
)


def _persian_markers(draft: str) -> str:
    return re.sub(r"\[(\d+)\]", lambda m: "[" + m.group(1).translate(_TO_PERSIAN) + "]", draft)


def _content_digits_to_persian(md: str) -> str:
    """C1: content digits (never the [n] markers) written in Persian digits."""
    parts = re.split(r"(\[\d+\])", md)
    return "".join(x if re.fullmatch(r"\[\d+\]", x) else x.translate(_TO_PERSIAN) for x in parts)


def _sc(r: dict[str, Any], md: str | None = None, draft: str | None = None) -> dict[str, Any]:
    return score_answer(
        r["markdown"] if md is None else md,
        draft=r["draft"] if draft is None else draft,
        target="fa" if r["set"] != "en_control" else "en",
        post_check=r.get("post_check"),
        status=r.get("status", "confirmed"),
    )


def _with_body(r: dict[str, Any], body: str) -> str:
    """The fa answer's delivered markdown with its composer body replaced and its coverage line KEPT (the text the
    path would deliver for target fa)."""
    from km.retrieval.coverage import split_coverage_line

    _b, line = split_coverage_line(r["markdown"], r.get("post_check"))
    return body + (("\n\n" + line) if line else "")


def whole_rule_p_pass(n: int, p_l: float, q_om: float) -> float:
    """P(PASS) of the whole rule at n eligible answers: L hits >= ceil(0.95 n) at per-answer rate p_l, AND no O or M
    failure at per-answer rate q_om each (independent)."""
    k = -(-round(100 * L_TARGET) * n // 100)
    return _binom_tail_ge(n, k, p_l) * (1 - q_om) ** (2 * n)


def simulate_whole_rule(
    n: int,
    *,
    p_l: float,
    p_eligible: float,
    p_o_read: float,
    q_om: float = 0.0,
    trials: int = 20000,
    seed: int = 1729,
    twin: bool = True,
) -> dict[str, float]:
    """r4 (review r3 MAJOR-1 (b)): the verdict of record's distribution with EVERY route in — the L-eligible floor,
    the O-read floor, O/M failures and (twin=True) the twin rule (A and B must agree, else NO READING). Seeded."""
    import random

    rng = random.Random(seed)

    def one() -> str:
        scores = []
        for _ in range(n):
            el = rng.random() < p_eligible
            scores.append(
                {
                    "L": ("pass" if rng.random() < p_l else "fail") if el else "excluded_empty",
                    "O": 1 if rng.random() < q_om else 0,
                    "O_read": rng.random() < p_o_read,
                    "M_markers": 1 if rng.random() < q_om else 0,
                }
            )
        return verdict(scores, n_floor=40, o_floor=O_READ_FLOOR)["verdict"]

    c: Counter[str] = Counter()
    for _ in range(trials):
        a = one()
        c[(a if a == one() else "NO READING") if twin else a] += 1
    return {k: c[k] / trials for k in ("PASS", "FAIL", "NO READING")}


def analyze(answers_path: Path, *, n_reading: int) -> list[str]:
    """C1 / C2 / C3 / C4 evidence lines from the PILOT's frozen real outputs (no model call). Known-bad = failures
    planted into the real outputs (R-139-13), never into model input. r3: L and O read the composer BODY."""
    from km.retrieval.coverage import split_coverage_line
    from km.retrieval.post_checks import FLAG_NOTE, TENSION_CALLOUT_PREFIX

    rows = read_jsonl(answers_path)
    rows = [r for r in rows if not r.get("error")]
    fa = [r for r in rows if r["set"] != "en_control"]
    en = {r["qid"]: r for r in rows if r["set"] == "en_control"}
    lines: list[str] = []

    def rule(scores: list[dict[str, Any]]) -> str:
        # pilot-sized floors, scaled from the reading's 40 and 36 of 68
        n = len(scores)
        return verdict(scores, n_floor=-(-40 * n // 68), o_floor=-(-36 * n // 68))["verdict"]

    good = [_sc(r) for r in fa]
    lines.append(
        f"TC-FA-8 PILOT r3 C2 composer bodies n={len(good)} by_method={dict(Counter(f'{g["L_method"]}:{g["L"]}' for g in good))}"
        f" coverage_line_present={sum(1 for r in fa if split_coverage_line(r['markdown'], r.get('post_check'))[1])}"
    )
    lines.append(
        f"TC-FA-8 PILOT r3 C3 KNOWN-GOOD real fa answers n={len(good)} whole rule {rule(good)}"
    )
    yk = [
        _sc(r, md=r["markdown"].replace("\u06cc", "\u064a").replace("\u06a9", "\u0643")) for r in fa
    ]
    lines.append(
        f"TC-FA-8 PILOT r3 C3 KNOWN-BAD planted Arabic yeh/kaf n={len(yk)} whole rule {rule(yk)}"
    )
    sw = []
    mixed = []
    for r in fa:
        if r["qid"] not in en:
            continue
        eb, _ = split_coverage_line(en[r["qid"]]["markdown"], en[r["qid"]].get("post_check"))
        sw.append(_sc(r, md=_with_body(r, eb)))
        sw.append(_sc(r, md=_with_body(r, eb[:100])))
        fb, _ = split_coverage_line(r["markdown"], r.get("post_check"))
        cut = len(fb) // 4
        mixed.append(_sc(r, md=_with_body(r, fb[:cut] + " " + eb)))
    lines.append(
        f"TC-FA-8 PILOT r3 C3 KNOWN-BAD English body (full and first 100 chars) under the fa coverage line n={len(sw)}"
        f" each fails L={sum(1 for x in sw if x['L'] == 'fail')} of {len(sw)} whole rule {rule(sw)}"
    )
    lines.append(
        f"TC-FA-8 PILOT r3 C3 KNOWN-BAD body one quarter Persian three quarters English n={len(mixed)}"
        f" each fails L={sum(1 for x in mixed if x['L'] == 'fail')} of {len(mixed)} whole rule {rule(mixed)}"
    )
    pm = [_sc(r, draft=_persian_markers(r["draft"])) for r in fa]
    lines.append(
        f"TC-FA-8 PILOT r3 C3 KNOWN-BAD planted Persian-digit markers in the draft n={len(pm)} whole rule {rule(pm)}"
    )

    def key(x: dict[str, Any]) -> tuple[Any, ...]:
        return (x["L"], x["O"], x["M_markers"])

    variants = (
        (
            "coverage line removed",
            lambda r: (split_coverage_line(r["markdown"], r.get("post_check"))[0], r["draft"]),
        ),
        (
            "strip note + tension callout in the product's order (before the coverage line)",
            lambda r: (
                _with_body(
                    r,
                    split_coverage_line(r["markdown"], r.get("post_check"))[0]
                    + "\n\n"
                    + TENSION_CALLOUT_PREFIX
                    + " x\n\n"
                    + FLAG_NOTE,
                ),
                r["draft"],
            ),
        ),
        (
            "content digits in Persian (markdown and draft)",
            lambda r: (
                _content_digits_to_persian(r["markdown"]),
                _content_digits_to_persian(r["draft"]),
            ),
        ),
        ("NBSP for every space", lambda r: (r["markdown"].replace(" ", "\u00a0"), r["draft"])),
    )
    for name, fn in variants:
        same = 0
        for r, g in zip(fa, good, strict=True):
            md, dr = fn(r)
            pc = r.get("post_check") if name != "coverage line removed" else None
            x = score_answer(
                md, draft=dr, target="fa", post_check=pc, status=r.get("status", "confirmed")
            )
            same += int(key(x) == key(g))
        lines.append(f"TC-FA-8 PILOT r3 C1 variant {name}: L/O/M equal on {same} of {len(fa)}")
    o_read_rate = sum(1 for g in good if g["O_read"]) / len(good) if good else 0.0
    elig_rate = (
        sum(1 for g in good if g["L"] not in ("excluded_empty", "excluded_template")) / len(good)
        if good
        else 0.0
    )
    lines.append(
        f"TC-FA-8 PILOT r4 C4 pilot rates: L-eligible {elig_rate:.2f}, O-read {o_read_rate:.2f}"
        " (the simulation also runs O-read 0.67, the worst fa->en set rate)"
    )
    for label, pl in (("KNOWN-BETTER L 0.995", 0.995), ("KNOWN-WORSE L 0.85", 0.85)):
        for orr in (0.90, 0.67):
            d = simulate_whole_rule(n_reading, p_l=pl, p_eligible=1.0, p_o_read=orr)
            lines.append(
                f"TC-FA-8 PILOT r4 C4 whole rule incl. NO READING routes and the twin rule, {label} O-read {orr}:"
                f" P(PASS)={d['PASS']:.3f} P(FAIL)={d['FAIL']:.3f} P(NO READING)={d['NO READING']:.3f}"
            )
    for pl in (0.95, 0.97, 0.98):
        d = simulate_whole_rule(n_reading, p_l=pl, p_eligible=1.0, p_o_read=0.9)
        lines.append(
            f"TC-FA-8 PILOT r4 C4 not decisive band: per-answer L {pl}: P(PASS)={d['PASS']:.3f}"
        )
    a = json.dumps([_sc(r) for r in rows], sort_keys=True)
    b = json.dumps([_sc(r) for r in rows], sort_keys=True)
    lines.append(
        f"TC-FA-8 PILOT r3 C4 DETERMINISTIC frozen answers scored twice byte-identical={int(a == b)}"
    )
    lines.append(
        f"TC-FA-8 PILOT r3 O quote strip share max={max((g['quote_strip_share'] for g in good), default=0):.2f}"
        f" O_not_read={sum(1 for g in good if not g['O_read'])} of {len(good)}"
    )
    sp = status_pairs([{**r, "score": _sc(r)} for r in rows])
    lines.append(f"TC-FA-8 PILOT r3 report-only status pairs {sp}")
    lines.append(
        f"TC-FA-8 PILOT r3 f7-shape answers={sum(1 for g in good if g['f7_shape'])} of {len(good)}"
    )
    return lines


def twin_classes(a_path: Path, b_path: Path) -> str:
    """r4 (n3 + MAJOR-1 (b)): per-answer (L, O, M, O-read) classes of twin runs, computed by the tool."""

    def load(p: Path) -> dict[tuple[str, str], dict[str, Any]]:
        rows = read_jsonl(p)
        return {(r["set"], r["qid"]): r for r in rows if not r.get("error")}

    a, b = load(a_path), load(b_path)
    pa = {r.get("path", "run_ask") for r in a.values()}
    pb = {r.get("path", "run_ask") for r in b.values()}
    if pa != pb or len(pa) > 1:
        raise SystemExit(f"REFUSE: twin legs ran different paths ({sorted(pa)} vs {sorted(pb)})")

    def k(r: dict[str, Any]) -> tuple[Any, ...]:
        x = _sc(r)
        return (x["L"], x["O"], x["M_markers"], x["O_read"])

    same = sum(1 for q in a if q in b and k(a[q]) == k(b[q]))
    o_same = sum(1 for q in a if q in b and _sc(a[q])["O_read"] == _sc(b[q])["O_read"])
    return f"TC-FA-8 TWIN per-answer L/O/M/O-read classes equal on {same} of {len(a)}; O-read equal on {o_same} of {len(a)}"


def compare(a: Path, b: Path) -> str:
    """r3 (n1): the twin-run rule in the tool: different verdicts of record are NO READING."""
    sa, sb = json.loads(a.read_text()), json.loads(b.read_text())
    if sa.get("path", "run_ask") != sb.get("path", "run_ask"):
        raise SystemExit(
            f"REFUSE: twin legs ran different paths ({sa.get('path')} vs {sb.get('path')})"
        )
    va, vb = sa["result"]["verdict"], sb["result"]["verdict"]
    return f"TC-FA-8 TWIN A={va} B={vb} verdict_of_record={va if va == vb else 'NO READING'}"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pilot", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="rehearsal only: the first N units")
    ap.add_argument("--n-floor", type=int, default=40)
    ap.add_argument("--o-floor", type=int, default=O_READ_FLOOR)
    ap.add_argument(
        "--analyze",
        help="answers.jsonl of the pilot: print the card evidence lines (no model call)",
    )
    ap.add_argument("--n-reading", type=int, default=68)
    ap.add_argument(
        "--path",
        choices=PATHS,
        default="run_ask",
        help="r6: the measured path (run_ask = r4/r5; conversation = the served POST /ask turn path, OI-928)",
    )
    ap.add_argument(
        "--compare",
        nargs=2,
        help="two summary.json files of twin runs: print the verdict of record",
    )
    ap.add_argument(
        "--twin-classes", nargs=2, help="two answers.jsonl of twin runs: per-answer class agreement"
    )
    a = ap.parse_args(argv)
    if a.twin_classes:
        line = twin_classes(Path(a.twin_classes[0]), Path(a.twin_classes[1]))
        Path(a.out).write_text(line + "\n", encoding="utf-8")
        print(line)
        return 0
    if a.compare:
        line = compare(Path(a.compare[0]), Path(a.compare[1]))
        Path(a.out).write_text(line + "\n", encoding="utf-8")
        print(line)
        return 0
    if a.analyze:
        lines = analyze(Path(a.analyze), n_reading=a.n_reading)
        Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return 0
    if not a.pack:
        raise SystemExit("--pack is required for a live run")
    return run_live(a)


if __name__ == "__main__":
    sys.exit(main())
