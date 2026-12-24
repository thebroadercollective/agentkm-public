"""OI-433 L17 kit item (2): the PER-ARM CANON BUILDER and the SAFETY harness, model-free, from ONE captured dots
emission per page (session 142, lane s142-l17kit; card eval/reports/session-142/lanes/l17kit/L17-CARD.txt).

    python eval/tools/oi433_l17/replay.py --run-root <dir> [--capture-root <L-433 root> ...]
        [--source-derived <the clone's derived dir, read-only>] [--doc <sha256> ...]

INPUT: one or more L-433 capture roots (``oi433_arms.py --legs L-433``; the population root, then one root per widening
block — a page captured twice is refused): ``<root>/local-only/emissions/<sha>/<NNNN>.json`` (every call of the page,
bodies included, in call order), the leg's raw log (``result_markdown_sha256`` per page, the self-check below) and its
summary (capture completeness). The replay itself is written under ``--run-root``.

THE ARMS are WHAT THE PAGE LOOP WRITES: each captured page is put through the PRODUCTION ``km.ingest.ocr.ocr_document``
(normalize, the [NO_TEXT] sentinel, the near-blank floor, the OI-472 rule, the TeX-glyph rule under the clone's
``[ocr].dots_tex_glyph_normalize`` / ``dots_tex_glyph_rule``, the figure assembly, the ``write_pagetext`` typography
choke point) on a THROWAWAY derived root under ``<run root>/local-only/replay/<arm>/derived`` (text-bearing, LANE.09),
with the model replaced by :class:`ReplayLLM`, which serves the page's RECORDED calls in order and refuses anything
else (a call the capture did not make is a divergence, never a model call):

* ``legacy``  — ``[ocr].dots_structured_tables = false`` (today's writer; the known-worse arm, C3);
* ``align``   — the lever on with ``fill_max_chars = 0`` (the CONTROL arm: same grid, covered rows empty). km.toml has no
  key for the fill bound, so the ONE dots-route entry ``km.ingest.ocr.dots_route_render`` is substituted for the arm's
  run by a wrapper that calls ``render_dots_page(els, table_grid=<lever>, fill_max_chars=0)`` — the card's definition;
* ``grid``    — the lever on, production bounds (the switch).

Config per arm: the clone's km.toml (``KM_TOML`` / the repo km.toml) deep-copied, ``[ocr].hybrid_enabled = true``
(``auto``'s presence door needs a live plane; on a page the capture routed ``dots`` the route is the same) and
``capture_cut_bodies_dir`` removed (nothing is written outside the run root); both recorded in ``replay-header.json``.

SAFETY (the MAJOR-1 check, every captured dots page, not a rate; a difference is a BUILD DEFECT: exit 3, STOP, no owner
card): (a) every PageText verdict field (route, runaway quartet, escalation screen, abstained, near-blank, sentinel) of
the grid and align arms == the legacy arm's; (b) every arm consumed exactly the recorded calls in the recorded order;
(c) ``dots_route_render(els, lever on).screen_markdown`` == the legacy render byte for byte; (d)
``_runaway_reason`` / ``_escalation_screen`` on the lever-on OCRResult == lever-off. Report-only beside it: the largest
per-page byte ratio grid / legacy, every TABLE_GRID_OUTCOMES count per arm, PARSE_COVERAGE-relevant page bytes.

SELF-CHECK (before any arm is used): the legacy render of the page's FINAL dots body must hash to the capture row's
``result_markdown_sha256`` (catches a wrong emission picked after an escalate or an F6 retry). A miss excludes the page,
counted (``excluded.self_check``). Pages the capture did not route ``dots`` are excluded, counted by route.

THE KEY (the population, OI-446: read off the emission itself): per Table element in reading order, ``in_key`` = some cell
has rowspan > 1 (``html_table_has_rowspan``); ``merged_body`` = a row-spanned cell outside ``<thead>`` and outside the
table's first row. Each IN table's per-arm guard outcome (``counter_keys``), its per-arm block (the table text the arm
wrote, put through the page's text chain and LOCATED in that arm's PageText — a block not located is flagged), the
row-spanned cell profile (length, script; report-only, r2 MINOR-C). Written to ``<run root>/local-only/replay/tables.jsonl``
(text-bearing) and ``<run root>/replay-counts.json`` (COUNTS ONLY).

DOCUMENT CANON (``--source-derived``): each captured document's OTHER pages are copied read-only from the clone's derived
dir into each arm's derived root (and their renders linked), so ``<arm>/derived`` is a complete derived tree for those
documents, and ``build_canonical`` gives each arm's canon (``<arm>/canon/<sha>.md``, local-only; byte counts in the
counts file). That tree is what the clone's claim leg re-normalizes from (card CLAIMS; the clone mechanics are a runline
in the REPORT, NOT exercised by this tool). Refuses a run root under the production derived root.

No model, no network, no database.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import json
import shutil
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from km.common.jsonl import jsonl_lines

REPO_ROOT = Path(__file__).resolve().parents[3]
PRODUCTION_DERIVED = Path("/srv/km/derived")
ARMS = ("legacy", "align", "grid")
#: The PageText verdict fields that must be equal across the arms (SAFETY (a)).
VERDICT_FIELDS = (
    "hybrid_route",
    "hybrid_fallback_reason",
    "ocr_runaway",
    "ocr_runaway_reason",
    "ocr_runaway_finish_reason",
    "ocr_runaway_stop_reason",
    "ocr_escalation_screen",
    "hybrid_dots_cut_screen",
    "ocr_abstained",
    "ocr_sentinel_inline",
    "ocr_near_blank",
)
DOTS_ALIAS = "km-ocr-dots"


class ReplayDiverged(RuntimeError):
    """A call the capture did not record (or recorded differently): the arm's page is not a replay. NOT an LLMError, so
    no OCR fallback path can swallow it."""


class ReplayLLM:
    """Serves each page's RECORDED ``ocr_page`` calls in order (keyed by the render path's ``<sha>/<NNNN>.png``)."""

    def __init__(self, calls_by_page: dict[tuple[str, int], list[dict]]) -> None:
        self._queues = {k: list(v) for k, v in calls_by_page.items()}
        self.served: Counter[tuple[str, int]] = Counter()

    def ocr_page(self, image_path: Path, *, prompt: str, model: str = "km-ocr", **kw: Any) -> Any:
        from km.common.llm import OCRResult

        p = Path(image_path)
        key = (p.parent.name, int(p.stem))
        q = self._queues.get(key)
        if not q:
            raise ReplayDiverged(f"{key}: a call beyond the recorded {self.served[key]}")
        c = q.pop(0)
        if c.get("alias") != model:
            raise ReplayDiverged(f"{key}: asked {model}, recorded {c.get('alias')}")
        if c.get("max_tokens") is not None and kw.get("max_tokens") is not None:
            if int(c["max_tokens"]) != int(kw["max_tokens"]):
                raise ReplayDiverged(
                    f"{key}: budget {kw['max_tokens']} != recorded {c['max_tokens']}"
                )
        if c.get("error"):
            raise ReplayDiverged(
                f"{key}: the recorded call raised ({str(c['error']).split(':', 1)[0]})"
            )
        self.served[key] += 1
        return OCRResult(
            markdown=c.get("raw_content"),
            conf=c.get("conf"),
            finish_reason=c.get("finish_reason"),
            stop_reason=c.get("stop_reason"),
        )

    def left(self, key: tuple[str, int]) -> int:
        return len(self._queues.get(key) or [])


# ------------------------------------------------------------------------------------------------- emissions


def summary_complete(capture_root: Path) -> bool:
    """The L-433 leg's summary: every requested page done, no error row."""
    f = capture_root / "L-433-OCR" / "summary.json"
    if not f.is_file():
        return False
    s = json.loads(f.read_text(encoding="utf-8"))
    return s.get("n_errors") == 0 and s.get("n_done") == s.get("n_requested")


def load_captures(
    roots: list[Path],
) -> tuple[dict[tuple[str, int], dict], dict[tuple[str, int], dict], bool]:
    """(emissions, capture rows, every capture complete) over one or more L-433 capture roots (the population root,
    then one root per WIDENING block, then at most one RETRY root of errored pages). A page captured in two roots is
    refused (one emission per page) UNLESS its earlier capture errored: a later root's capture of it supersedes it
    (MINOR-6). Completeness: every root complete, or its only failures superseded by a later root."""
    emissions: dict[tuple[str, int], dict] = {}
    rows: dict[tuple[str, int], dict] = {}
    complete = bool(roots)
    for root in roots:
        em = load_emissions(root)
        new_rows = load_capture_rows(root / "L-433-OCR" / "raw.jsonl")
        dup = sorted(
            k for k in set(em) & set(emissions) if not capture_errored(emissions[k], rows.get(k))
        )
        if dup:
            raise SystemExit(f"REFUSE: {len(dup)} page(s) captured in more than one capture root")
        emissions.update(em)
        rows.update({k: v for k, v in new_rows.items() if k in em})
        # a root is complete, or short ONLY by error rows (every requested page has a row; a retry root may follow)
        complete = complete and (summary_complete(root) or summary_errors_only(root))
    still_errored = sum(1 for k, e in emissions.items() if capture_errored(e, rows.get(k)))
    complete = complete and still_errored == 0
    return emissions, rows, complete


def summary_errors_only(capture_root: Path) -> bool:
    f = capture_root / "L-433-OCR" / "summary.json"
    if not f.is_file():
        return False
    s = json.loads(f.read_text(encoding="utf-8"))
    return int(s.get("n_done", 0)) + int(s.get("n_errors", 0)) == int(s.get("n_requested", -1))


def capture_errored(emission: dict, row: dict | None) -> bool:
    """An errored capture page (MINOR-6): a recorded call raised, or the capture row names an error kind."""
    return any(c.get("error") for c in emission.get("calls") or []) or bool(
        (row or {}).get("error_kind")
    )


#: MINOR-10: the legacy arm's PageText fields that must equal the capture row's (read off the capture's own page loop).
CAPTURE_FIELDS = ("hybrid_route", "ocr_runaway", "ocr_near_blank", "ocr_abstained")


def load_rendered_list(path: Path | None) -> dict[tuple[str, int], dict[str, Any]]:
    """The RENDERED list (oi433_l17/rendered.py): (sha256, page) -> its SOURCE key counts (source_in, source_mb)."""
    if path is None or not path.is_file():
        return {}
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for i, ln in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if i == 0 or not ln.strip():
            continue
        sha, page, lang, fmt, s_in, s_mb = ln.split("\t")[:6]
        out[(sha, int(page))] = {
            "lang": lang,
            "format": fmt,
            "source_in": int(s_in),
            "source_mb": int(s_mb),
        }
    return out


def rendered_emission(
    rendered: dict[tuple[str, int], dict[str, Any]], tables: list[dict], pages: list[dict]
) -> dict[str, Any]:
    """R-142-173 (4), the CAPTURE-TIME CHECK, read before rating: of the SOURCE's merged-body tables on the replayed
    rendered pages, how many dots EMITTED as a merged-body table (the replay's key; per page capped at the source
    count). Pages the capture did not replay (excluded) are counted apart."""
    replayed = {(p["sha256"], p["page"]) for p in pages}
    src = emitted = 0
    for key, r in rendered.items():
        if key not in replayed:
            continue
        src += r["source_mb"]
        got = sum(1 for t in tables if (t["sha256"], t["page"]) == key and t["merged_body"])
        emitted += min(got, r["source_mb"])
    return {
        "pages": sum(1 for k in rendered if k in replayed),
        "pages_not_replayed": sum(1 for k in rendered if k not in replayed),
        "source_merged_body": src,
        "emitted_merged_body": emitted,
        "share": round(emitted / src, 4) if src else None,
    }


def table_exclusion(t: dict) -> str | None:
    """MINOR-1 / MINOR-6: why a key table cannot be shown — unlocated in EVERY arm (excluded, counted), its view rows
    not the rows the writers write (excluded, counted), or located in SOME arms only (a KIT DEFECT: STOP)."""
    loc = list(t["located"].values())
    if not any(loc):
        return "unlocated_all_arms"
    if not all(loc):
        return "KIT_DEFECT partial_locate"
    if not all(t.get("rows_ok", {}).values()):
        return "row_mismatch"
    return None


def load_emissions(run_root: Path) -> dict[tuple[str, int], dict]:
    out: dict[tuple[str, int], dict] = {}
    base = run_root / "local-only" / "emissions"
    for f in sorted(base.glob("*/*.json")):
        e = json.loads(f.read_text(encoding="utf-8"))
        out[(e["sha256"], int(e["page"]))] = e
    return out


def load_capture_rows(path: Path | None) -> dict[tuple[str, int], dict]:
    if path is None or not path.is_file():
        return {}
    out = {}
    for ln in jsonl_lines(path.read_text(encoding="utf-8")):
        r = json.loads(ln) if ln.strip() else {}
        if r.get("unit_id") and r.get("sha256"):
            out[(r["sha256"], int(r["page"]))] = r
    return out


def final_dots_elements(emission: dict) -> list[dict] | None:
    """The page's emission: the LAST km-ocr-dots body (the one the page was rendered from), parsed; None if unusable."""
    from km.ingest.ocr import _strip_json_fence

    bodies = [
        c.get("raw_content") for c in emission.get("calls") or [] if c.get("alias") == DOTS_ALIAS
    ]
    if not bodies or not isinstance(bodies[-1], str):
        return None
    try:
        els = json.loads(_strip_json_fence(bodies[-1]), strict=False)
    except json.JSONDecodeError:
        return None
    if not isinstance(els, list) or not all(isinstance(e, dict) for e in els):
        return None
    return els


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------------- the key


def merged_body(html: str) -> bool:
    """A row-spanned cell outside ``<thead>`` and outside the table's first row (the card's MERGED-BODY key)."""
    from km.evalx.ocr_normalize import _cell_rowspan

    soup = BeautifulSoup(html, "html.parser")
    trs = soup.find_all("tr")
    for i, tr in enumerate(trs):
        if i == 0 or tr.find_parent("thead") is not None:
            continue
        if any(_cell_rowspan(c) > 1 for c in tr.find_all(["td", "th"])):
            return True
    return False


def table_htmls(els: list[dict]) -> list[str]:
    """The page's Table HTML in the order ``render_dots_page`` writes them (its reading order and its filter)."""
    from km.evalx.ocr_normalize import _DROP, _reading_order, page_direction

    out = []
    for el in _reading_order(els, page_direction(els)):
        cat = el.get("category", "Text")
        text = (el.get("text") or "").strip()
        if cat in _DROP or not text:
            continue
        if cat == "Table" and "<table" in text.lower():
            out.append(text)
    return out


def arm_render(els: list[dict], arm: str) -> Any:
    from km.evalx.ocr_normalize import GRID_FILL_MAX_CHARS, render_dots_page

    if arm == "legacy":
        return render_dots_page(els, table_grid=False)
    return render_dots_page(
        els, table_grid=True, fill_max_chars=0 if arm == "align" else GRID_FILL_MAX_CHARS
    )


def arm_blocks(els: list[dict], arm: str) -> list[tuple[str, tuple[str, ...]]]:
    """Per table (reading order): (the block the arm's writer wrote, its counter keys) — exactly render_dots_table's
    choice: the grid render of a ``grid`` plan, else the legacy render."""
    from km.evalx.ocr_normalize import GRID_FILL_MAX_CHARS, _render_grid, html_table_to_gfm

    htmls = table_htmls(els)
    if arm == "legacy":
        return [(html_table_to_gfm(h), ()) for h in htmls]
    r = arm_render(els, arm)
    fill = 0 if arm == "align" else GRID_FILL_MAX_CHARS
    if len(r.plans) != len(htmls):
        raise AssertionError(f"plans {len(r.plans)} != tables {len(htmls)}")
    out = []
    for h, plan in zip(htmls, r.plans, strict=True):
        g = _render_grid(plan, fill)
        out.append((html_table_to_gfm(h) if g is None else g, plan.counter_keys(fill)))
    return out


def page_chain(block: str, toml: dict) -> str:
    """A table block put through the page's text chain (normalize, typography, the TeX-glyph rule under the toml), so it
    can be LOCATED in the arm's PageText."""
    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest import tex_glyph
    from km.ingest.pagetext import PageText, normalize_pagetext

    pt = normalize_pagetext(
        PageText(page=1, source="ocr", markdown=normalize_ocr_markdown(block), hybrid_route="dots")
    )
    if tex_glyph.lever_enabled(toml):
        pt = tex_glyph.apply_to_pagetext(pt, tex_glyph.rule_selected(toml))
    return normalize_pagetext(pt).markdown


# ------------------------------------------------------------------------------------------------- the page loop


def arm_toml(base: dict, arm: str) -> dict:
    toml = copy.deepcopy(base)
    ocr = toml.setdefault("ocr", {})
    ocr["hybrid_enabled"] = True
    ocr.pop("capture_cut_bodies_dir", None)
    ocr["keep_cut_bodies"] = False  # OI-1336: nothing is written outside the run root
    ocr["dots_structured_tables"] = arm != "legacy"
    return toml


@contextlib.contextmanager
def arm_entry(arm: str) -> Iterator[None]:
    """The align arm only: the ONE dots-route entry with fill_max_chars = 0 (serial use; restored on exit)."""
    from km.evalx.ocr_normalize import render_dots_page
    from km.ingest import ocr as ocr_mod

    if arm != "align":
        yield
        return
    real = ocr_mod.dots_route_render

    def align(elements: list[dict], toml: dict) -> Any:
        return render_dots_page(
            elements, table_grid=ocr_mod.dots_tables_enabled(toml), fill_max_chars=0
        )

    setattr(ocr_mod, "dots_route_render", align)  # noqa: B010 - the arm's seam, restored below
    try:
        yield
    finally:
        setattr(ocr_mod, "dots_route_render", real)  # noqa: B010


def _link_render(root: Path, sha: str, page: int, source_pages: Path | None) -> None:
    dest = root / "pages" / sha / f"{page:04d}.png"
    if dest.exists() or dest.is_symlink():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = source_pages / sha / f"{page:04d}.png" if source_pages else None
    if src is not None and src.is_file():
        dest.symlink_to(src.resolve())
    else:
        dest.write_bytes(b"\x89PNG replay placeholder")  # the replay model never reads the image


def run_arm_page(
    root: Path,
    sha: str,
    page: int,
    calls: list[dict],
    toml: dict,
    arm: str,
    source_pages: Path | None,
) -> dict:
    """One captured page through the production page loop for one arm. Returns the PageText fields + call accounting."""
    from km.common.config import Config
    from km.ingest import ocr as ocr_mod
    from km.ingest.pagetext import read_pagetexts
    from km.orchestrator.core import StageContext

    _link_render(root, sha, page, source_pages)
    llm = ReplayLLM({(sha, page): calls})
    cfg = Config(database_url=None, llm_base_url=None, llm_api_key=None, paths={}, toml=toml)
    ctx = StageContext(
        config=cfg, llm=llm, derived_dir=root, raw_dir=root / "raw", heartbeat=lambda: None
    )
    out: dict[str, Any] = {"arm": arm, "recorded_calls": len(calls)}
    try:
        with arm_entry(arm):
            prep = ocr_mod.ocr_document(sha, {"pages": [page]}, ctx)
    except ReplayDiverged as exc:
        out["diverged"] = str(exc)
        return out
    pt = next(p for p in read_pagetexts(root, sha) if p.page == page)
    out.update(
        {
            "served": llm.served[(sha, page)],
            "left": llm.left((sha, page)),
            "markdown": pt.markdown,
            "markdown_sha256": _sha(pt.markdown),
            "bytes": len(pt.markdown.encode("utf-8")),
            "verdicts": {f: getattr(pt, f, None) for f in VERDICT_FIELDS},
            "table_grid_counts": dict(prep.table_grid_counts),
        }
    )
    return out


def screen_parity(els: list[dict], toml_on: dict) -> dict[str, bool]:
    """SAFETY (c) + (d) on the emission itself (the r1 test's check, per captured page)."""
    from km.common.llm import OCRResult
    from km.evalx.ocr_normalize import dots_json_to_markdown
    from km.ingest import ocr as ocr_mod

    off = dots_json_to_markdown(els)
    r = ocr_mod.dots_route_render(els, toml_on)
    res_on = OCRResult(
        markdown=r.markdown,
        conf=0.9,
        finish_reason="stop",
        screen_markdown=r.screen_markdown if r.markdown != off else None,
    )
    res_off = OCRResult(markdown=off, conf=0.9, finish_reason="stop")
    esc = all(
        ocr_mod._escalation_screen(res_on, why) == ocr_mod._escalation_screen(res_off, why)
        for why in ("length", "repetition_detected")
    )
    return {
        "screen_equals_legacy": r.screen_markdown == off,
        "runaway_reason_equal": ocr_mod._runaway_reason(res_on) == ocr_mod._runaway_reason(res_off),
        "escalation_screen_equal": esc,
    }


# ------------------------------------------------------------------------------------------------- the build


def refuse_root(run_root: Path) -> str | None:
    rr = run_root.resolve()
    if rr == PRODUCTION_DERIVED or PRODUCTION_DERIVED in rr.parents:
        return f"the run root {rr} is under the production derived root {PRODUCTION_DERIVED}"
    return None


def build(
    run_root: Path,
    *,
    base_toml: dict,
    capture_roots: list[Path] | None = None,
    capture_rows: dict[tuple[str, int], dict] | None = None,
    source_derived: Path | None = None,
    docs: set[str] | None = None,
    rendered_list: Path | None = None,
) -> dict[str, Any]:
    """Every captured page through every arm; the key; SAFETY; the per-arm document canon. Returns the counts record.
    ``capture_roots`` (default: ``run_root`` itself) are the L-433 roots read; the replay is written under ``run_root``.
    A page with no capture row is replayed but counted ``self_check_unchecked`` (the scorer reads NO READING on any)."""
    refusal = refuse_root(run_root)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    rendered = load_rendered_list(rendered_list)
    roots = capture_roots or [run_root]
    emissions, rows_found, capture_complete = load_captures(roots)
    capture_rows = {**rows_found, **(capture_rows or {})}
    if docs:
        emissions = {k: v for k, v in emissions.items() if k[0] in docs}
    lo = run_root / "local-only" / "replay"
    if lo.exists():
        shutil.rmtree(lo)  # a rebuild is from the frozen emissions only
    lo.mkdir(parents=True)
    source_pages = source_derived / "pages" if source_derived else None
    tomls = {a: arm_toml(base_toml, a) for a in ARMS}
    excluded: Counter[str] = Counter()
    safety_fail: list[dict] = []
    pages_out: list[dict] = []
    tables_out: list[dict] = []
    outcome_counts: dict[str, Counter[str]] = {a: Counter() for a in ARMS}
    ratios: list[float] = []
    by_doc: dict[str, list[int]] = {}
    unchecked = self_checked = 0
    excluded_tables: Counter[str] = Counter()
    kit_defects: list[str] = []
    for (sha, page), em in sorted(emissions.items()):
        pid = f"{sha[:12]}-p{page:04d}"
        if capture_errored(em, capture_rows.get((sha, page))):
            excluded["capture_error"] += (
                1  # MINOR-6: a retry root (a fresh capture of these pages) supersedes it
            )
            continue
        if em.get("hybrid_route") != "dots":
            excluded[f"route:{em.get('hybrid_route')}"] += 1
            continue
        els = final_dots_elements(em)
        if els is None:
            excluded["emission_unreadable"] += 1
            continue
        from km.evalx.ocr_normalize import dots_json_to_markdown

        want = (capture_rows.get((sha, page)) or {}).get("result_markdown_sha256")
        if want is None:
            unchecked += 1
        elif _sha(dots_json_to_markdown(els)) != want:
            excluded["self_check"] += 1
            continue
        else:
            self_checked += 1
        res = {
            a: run_arm_page(lo / a / "derived", sha, page, em["calls"], tomls[a], a, source_pages)
            for a in ARMS
        }
        div = [a for a in ARMS if "diverged" in res[a]]
        parity = screen_parity(els, tomls["grid"])
        checks = {
            "no_divergence": not div,
            "all_calls_consumed": all(
                res[a].get("served") == res[a]["recorded_calls"] and res[a].get("left") == 0
                for a in ARMS
            )
            if not div
            else False,
            "verdicts_equal": (not div)
            and all(res[a]["verdicts"] == res["legacy"]["verdicts"] for a in ("align", "grid")),
            # MINOR-10: the replayed legacy arm reads what the capture's own page loop read
            "legacy_equals_capture": (not div)
            and all(
                res["legacy"]["verdicts"].get(f, None if f == "hybrid_route" else False)
                == (capture_rows.get((sha, page)) or {}).get(f)
                for f in CAPTURE_FIELDS
                if f in (capture_rows.get((sha, page)) or {})
            ),
            **parity,
        }
        if not all(checks.values()):
            safety_fail.append(
                {"page_id": pid, "failed": sorted(k for k, v in checks.items() if not v)}
            )
            if div:
                continue
        by_doc.setdefault(sha, []).append(page)
        lb = res["legacy"]["bytes"]
        ratios.append(res["grid"]["bytes"] / lb if lb else 1.0)
        for a in ARMS:
            outcome_counts[a].update(res[a].get("table_grid_counts") or {})
        blocks = {a: arm_blocks(els, a) for a in ARMS}
        htmls = table_htmls(els)
        n_in = 0
        for t, html in enumerate(htmls):
            from km.evalx.ocr_normalize import html_table_has_rowspan, spanned_cell_profile

            if not html_table_has_rowspan(html):
                continue
            n_in += 1
            shown: dict[str, str] = {}
            located: dict[str, bool] = {}
            rows_ok: dict[str, bool] = {}
            from oi433_l17.instrument import covered_rows, gfm_rows, kept_rows, label_groups

            for a in ARMS:
                chained = page_chain(blocks[a][t][0], tomls[a])
                shown[a] = chained
                located[a] = chained in (res[a].get("markdown") or "")
                rows_ok[a] = len(gfm_rows(chained)) == kept_rows(html)
            rec = {
                "stratum": "rendered" if (sha, page) in rendered else "scanned",
                "rendered_lang": (rendered.get((sha, page)) or {}).get("lang"),
                "table_id": f"{pid}-t{t:02d}",
                "sha256": sha,
                "page": page,
                "table_index": t,
                "merged_body": merged_body(html),
                "keys": {a: list(blocks[a][t][1]) for a in ("align", "grid")},
                "spanned_profile": spanned_cell_profile(html),
                "blocks": shown,
                "located": located,
                "rows_ok": rows_ok,
                "own_rows": sorted({g["own"] for g in label_groups(html)}),
                "covered_rows": covered_rows(html),
                "bbox": next(
                    (
                        el.get("bbox")
                        for el in els
                        if el.get("category") == "Table" and (el.get("text") or "").strip() == html
                    ),
                    None,
                ),
            }
            why = table_exclusion(rec)
            if why is None:
                tables_out.append(rec)
            elif why.startswith("KIT_DEFECT"):
                kit_defects.append(rec["table_id"])
            else:
                excluded_tables[why] += 1
        pages_out.append(
            {
                "page_id": pid,
                "sha256": sha,
                "page": page,
                "in_tables": n_in,
                "bytes": {a: res[a]["bytes"] for a in ARMS},
                "markdown_sha256": {a: res[a]["markdown_sha256"] for a in ARMS},
                "safety": checks,
            }
        )
    canon: dict[str, dict[str, int]] = {}
    if source_derived is not None:  # MINOR-13: only the documents with at least one IN table
        # D-207 MINOR-7: the claims leg reads the SCANNED stratum only (a rendered document is not in the store)
        in_docs = {t["sha256"] for t in tables_out if t["stratum"] == "scanned"}
        canon = build_doc_canon(
            lo, source_derived, {k: v for k, v in by_doc.items() if k in in_docs}
        )
    with (lo / "tables.jsonl").open("w", encoding="utf-8") as fh:
        for r in tables_out:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    with (lo / "pages.jsonl").open("w", encoding="utf-8") as fh:
        for r in pages_out:
            fh.write(json.dumps(r, sort_keys=True) + "\n")
    counts = {
        "instrument": "oi433_l17.replay",
        "header": {
            "hybrid_enabled_forced": True,
            "capture_cut_bodies_dir_removed": True,
            "tex_glyph_lever": (base_toml.get("ocr") or {}).get("dots_tex_glyph_normalize"),
            "tex_glyph_rule": (base_toml.get("ocr") or {}).get("dots_tex_glyph_rule"),
        },
        "capture_roots": len(roots),
        "capture_complete": capture_complete,
        "pages_captured": len(emissions),
        "self_checked": self_checked,
        "self_check_unchecked": unchecked,
        "pages_replayed": len(pages_out),
        "excluded": dict(sorted(excluded.items())),
        "safety_defects": len(safety_fail),
        "safety_defect_classes": dict(
            sorted(Counter(c for f in safety_fail for c in f["failed"]).items())
        ),
        "in_tables": len(tables_out),
        "strata": {
            st: {
                "in_tables": sum(1 for t in tables_out if t["stratum"] == st),
                "merged_body_tables": sum(
                    1 for t in tables_out if t["stratum"] == st and t["merged_body"]
                ),
                "pages": sum(
                    1
                    for p in pages_out
                    if ((p["sha256"], p["page"]) in rendered) == (st == "rendered")
                ),
            }
            for st in ("scanned", "rendered")
        },
        "rendered_emission": rendered_emission(rendered, tables_out, pages_out),
        "excluded_tables": dict(sorted(excluded_tables.items())),
        "kit_defects": len(kit_defects),
        "retry_pages": excluded.get("capture_error", 0),
        # REV.10 (c) of the WRONG FILL term: how many covered rows the grid arm FILLED (merged-body tables it wrote)
        "grid_filled_covered_rows": sum(
            len(t["covered_rows"])
            for t in tables_out
            if t["merged_body"] and "grid" in t["keys"]["grid"]
        ),
        "grid_written_merged_body_tables": sum(
            1 for t in tables_out if t["merged_body"] and "grid" in t["keys"]["grid"]
        ),
        "in_pages": sum(1 for p in pages_out if p["in_tables"]),
        "merged_body_tables": sum(1 for t in tables_out if t["merged_body"]),
        "blocks_not_located": {a: sum(1 for t in tables_out if not t["located"][a]) for a in ARMS},
        "outcomes": {a: dict(sorted(outcome_counts[a].items())) for a in ("align", "grid")},
        "max_page_byte_ratio_grid_over_legacy": round(max(ratios), 4) if ratios else None,
        "pages_bytes_changed_grid": sum(
            1 for p in pages_out if p["markdown_sha256"]["grid"] != p["markdown_sha256"]["legacy"]
        ),
        "document_canon_bytes": canon,
    }
    (run_root / "replay-counts.json").write_text(
        json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return counts


def build_doc_canon(
    lo: Path, source_derived: Path, by_doc: dict[str, list[int]]
) -> dict[str, dict[str, int]]:
    """Each arm's derived root completed with the documents' OTHER pages (read-only copies), then each arm's canon."""
    from km.ingest.normalize import build_canonical
    from km.ingest.pagetext import read_pagetexts

    out: dict[str, dict[str, int]] = {a: {"documents": 0, "canon_bytes": 0} for a in ARMS}
    for sha, pages in sorted(by_doc.items()):
        src_dir = source_derived / "pagetext" / sha
        for a in ARMS:
            root = lo / a / "derived"
            dst = root / "pagetext" / sha
            for f in sorted(src_dir.glob("*.json")) if src_dir.is_dir() else []:
                if int(f.stem) in pages:
                    continue
                shutil.copyfile(f, dst / f.name)
                _link_render(root, sha, int(f.stem), source_derived / "pages")
            text, _spanmap, _figs = build_canonical(read_pagetexts(root, sha), sha256=sha)
            cdir = lo / a / "canon"
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / f"{sha}.md").write_text(text, encoding="utf-8")
            out[a]["documents"] += 1
            out[a]["canon_bytes"] += len(text.encode("utf-8"))
    return out


def harm_bound(quotes: list[str], legacy_canon: str, grid_canon: str) -> dict[str, int]:
    """CLAIMS (i), the noise-free harm bound: of the quotes UNIQUELY locatable in the legacy canon, how many are not
    uniquely locatable in the grid canon (absent, or ambiguous — the grounding rule refuses a non-unique quote). The
    quotes are the legacy arm's minted table-chunk quotes on the clone (OPEN until ING-2); pure."""
    out = {
        "quotes": len(quotes),
        "unique_in_legacy": 0,
        "absent_in_grid": 0,
        "ambiguous_in_grid": 0,
    }
    for q in quotes:
        if not q or legacy_canon.count(q) != 1:
            continue
        out["unique_in_legacy"] += 1
        n = grid_canon.count(q)
        if n == 0:
            out["absent_in_grid"] += 1
        elif n > 1:
            out["ambiguous_in_grid"] += 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument(
        "--capture-root",
        type=Path,
        action="append",
        default=None,
        help="an L-433 capture root (repeat: the population root, then each widening block's); default --run-root",
    )
    ap.add_argument("--source-derived", type=Path, default=None)
    ap.add_argument("--doc", action="append", default=None)
    ap.add_argument(
        "--rendered-list",
        type=Path,
        default=None,
        help="the RENDERED list (rendered.py's rendered.tsv)",
    )
    a = ap.parse_args(argv)
    from km.common.config import load_config

    counts = build(
        a.run_root,
        base_toml=load_config().toml,
        capture_roots=a.capture_root,
        source_derived=a.source_derived,
        docs=set(a.doc) if a.doc else None,
        rendered_list=a.rendered_list,
    )
    print(
        "REPLAY "
        + json.dumps(
            {
                k: counts[k]
                for k in (
                    "pages_replayed",
                    "in_tables",
                    "merged_body_tables",
                    "safety_defects",
                    "excluded",
                )
            },
            sort_keys=True,
        )
    )
    if counts["safety_defects"]:
        print("SAFETY DEFECT: a build defect — STOP, file it, no owner card", file=sys.stderr)
        return 3
    if counts["kit_defects"]:
        print("KIT DEFECT: a table located in some arms only — STOP, fix the kit", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
