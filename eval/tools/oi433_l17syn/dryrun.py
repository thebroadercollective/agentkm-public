"""OI-433 L17 synthetic re-test (owner ruling R-145-36): the DRY RUN — the whole chain with a STUB reader.

    PYTHONPATH=<checkout>/src:<checkout>/eval/tools python -m oi433_l17syn.dryrun --pack-root <pack A root>
        [--pack-root <pack B root>] --run-root <fresh dir> --profile good --params <params.json> [--width 8]
    ... python -m oi433_l17syn.dryrun --pack-root <one pack root> --capture-root <fresh dir> --list canary --profile good
        (ONE stub capture root in the place of one ``oi433_arms.py --legs L-433`` runline, and no replay: the sitting
        rehearsal, rehearse-sitting.sh, then types the sitting's own replay / canary / score / re-run lines)

No engine, no gateway, no database: the OCR client is :class:`StubReader`, which answers the reader's call with a dots
layout written FROM THE PACK'S TRUTH in one of the named ways a reader gets a merged-row table right or wrong. Everything
else is the real chain, unchanged: the reviewed L-433 capture leg (``oi433_arms.run_corpus_chain``: the lever forced
OFF, the emission of every page recorded), the reviewed replay (``oi433_l17.replay.build``: the production page loop
per arm over the recorded emission), then this kit's scorer and rule. It proves the plumbing and gives the rule its
known-good and known-worse OUTPUTS (R-139-13: a reader's outputs are synthesized; no input is changed).

EMISSION MODES (what the stub writes for a page's table):
  exact        the printed table, every merged cell with its rowspan (the oracle emission)
  flat         no rowspan: a merged cell is written once and its covered rows carry an EMPTY cell (the common reading)
  ragged       no rowspan and no empty cell: covered rows are one cell short
  short        every merged cell of three rows or more is one row short; the last covered row carries an empty cell
  long         the first merged cell swallows the NEXT group (its label is dropped): self-consistent, and wrong
  placeholder  the rowspan AND a redundant empty cell on every covered row (not a rectangle)
  dropped_row  one covered row is missing, the merged cell one row shorter
  phantom      (a table with no merged cell) a rowspan of 2 on a VALUE cell that is not merged, the cell under it dropped
  header_only  the header's row spans written, the body's not (as ``flat`` in the body): on a table with a spanned
               header the switch then changes header rows only
  key_phantom  the exact table, plus a rowspan of 2 on the second-last row's ROW-KEY cell, the last row's key cell
               dropped: the switch copies the key onto the last row (review r2 X1)
  fallback     not a layout at all: the page leaves the route under test
Right-to-left pages are, with ``mirror_share``, written in VISUAL column order (every row reversed).
``misread_share`` of the cells get one character replaced (the scorer's tolerance and its ``garbled`` class).

PROFILES map a page class to a mode mix; the stub draws each page's mode from a seed over (profile, page sha256).
"""

from __future__ import annotations

import argparse
import copy
import html as html_mod
import json
import random
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

from oi433_l17syn import pack as pack_mod
from oi433_l17syn import verdict

from km.common.jsonl import jsonl_lines

MODES = (
    "exact",
    "flat",
    "ragged",
    "short",
    "long",
    "placeholder",
    "dropped_row",
    "phantom",
    "header_only",
    "key_phantom",
    "fallback",
)
PROFILES: dict[str, dict[str, Any]] = {
    # reach ~0.6, a reader that writes row spans right when it writes them
    "good": {
        "body": {"exact": 0.6, "flat": 0.28, "ragged": 0.06, "placeholder": 0.03, "fallback": 0.03},
        "header": {"exact": 0.7, "flat": 0.3},
        "control": {"exact": 0.97, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # the reach ING-2 measured on clean renders (0.08): pack A alone cannot reach the floor, the extension can
    "lowreach": {
        "body": {"exact": 0.085, "flat": 0.8, "ragged": 0.085, "fallback": 0.03},
        "header": {"exact": 0.3, "flat": 0.7},
        "control": {"exact": 0.97, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # a reader that writes NO row span: nothing for the switch to act on
    "noreach": {
        "body": {"flat": 0.9, "ragged": 0.1},
        "header": {"flat": 1.0},
        "control": {"exact": 1.0},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # a reader whose row spans are often the wrong depth (known-worse emissions)
    "badspans": {
        "body": {
            "exact": 0.3,
            "long": 0.2,
            "short": 0.08,
            "dropped_row": 0.05,
            "flat": 0.3,
            "ragged": 0.04,
            "fallback": 0.03,
        },
        "header": {"exact": 0.7, "flat": 0.3},
        "control": {"exact": 0.85, "phantom": 0.12, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # a reader that repairs header row spans often and body row spans seldom, and badly when it does: the acted set
    # must not fill with header repairs (review r1 M1) — this reader reads FAIL
    "headerrepair": {
        "body": {
            "header_only": 0.62,
            "exact": 0.06,
            "long": 0.014,
            "flat": 0.276,
            "fallback": 0.03,
        },
        "header": {"exact": 0.7, "flat": 0.3},
        "control": {"exact": 0.97, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # a reader that writes a phantom row span on a ROW-KEY cell (review r2 X1): the switch copies the key onto the
    # next row, whose values then stand under the wrong key — on merged-row tables and on tables with none
    "keyspans": {
        "body": {"exact": 0.5, "key_phantom": 0.12, "flat": 0.35, "fallback": 0.03},
        "header": {"exact": 0.7, "flat": 0.3},
        "control": {"exact": 0.85, "key_phantom": 0.12, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # a careful reader that also repairs many headers on merged-row pages whose body it writes flat: PASS, with the
    # header-changed set at its minimum count — the base for that set's known-worse on a run's OWN outputs
    "headerfix": {
        "body": {"exact": 0.46, "header_only": 0.42, "flat": 0.09, "fallback": 0.03},
        "header": {"exact": 0.7, "flat": 0.3},
        "control": {"exact": 0.97, "fallback": 0.03},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # most pages leave the route under test
    "routeloss": {
        "body": {"exact": 0.4, "flat": 0.2, "fallback": 0.4},
        "header": {"exact": 0.6, "fallback": 0.4},
        "control": {"exact": 0.6, "fallback": 0.4},
        "mirror_share": 0.5,
        "misread_share": 0.01,
    },
    # every page exact: the ceiling (tests)
    "oracle": {
        "body": {"exact": 1.0},
        "header": {"exact": 1.0},
        "control": {"exact": 1.0},
        "mirror_share": 0.0,
        "misread_share": 0.0,
    },
}


def mode_of(profile: str, truth_row: dict[str, Any]) -> tuple[str, bool]:
    """(the page's emission mode, written in visual order) — a pure function of (profile, page sha256)."""
    p = PROFILES[profile]
    rng = random.Random(f"dryrun:{profile}:{truth_row['sha256']}")
    mix = p[truth_row["truth"]["klass"]]
    x, acc, mode = rng.random(), 0.0, next(iter(mix))
    for m, w in mix.items():
        acc += w
        if x < acc:
            mode = m
            break
    rtl = truth_row["truth"]["lang"] in ("fa", "ar")
    return mode, rtl and rng.random() < p["mirror_share"]


def emission_html(
    truth_row: dict[str, Any], mode: str, *, mirror: bool = False, misread: float = 0.0
) -> str:
    """The table HTML a reader in ``mode`` writes for the page (see the module text)."""
    t = truth_row["truth"]
    hdr = t["header_rows"]
    cells = [list(c) for c in truth_row["cells"]]  # [row, col, rowspan, colspan, text]
    rows: dict[int, list[list[Any]]] = {r: [] for r in range(t["n_rows"])}
    body_spans = sorted((c for c in cells if c[2] > 1 and c[0] >= hdr), key=lambda c: (c[0], c[1]))
    extra: list[list[Any]] = []
    drop: set[tuple[int, int]] = set()
    dropped_row: int | None = None
    if mode in ("flat", "ragged"):
        for c in cells:
            if c[2] > 1:
                if mode == "flat":
                    extra += [[c[0] + k, c[1], 1, c[3], ""] for k in range(1, c[2])]
                c[2] = 1
    elif mode == "header_only":  # header row spans written, body row spans not (review r1 M1)
        for c in body_spans:
            extra += [[c[0] + k, c[1], 1, c[3], ""] for k in range(1, c[2])]
            c[2] = 1
    elif mode == "short":
        for c in body_spans:
            if c[2] >= 3:
                extra.append([c[0] + c[2] - 1, c[1], 1, c[3], ""])
                c[2] -= 1
    elif mode == "long" and body_spans:
        first = body_spans[0]
        nxt = next((c for c in cells if c[1] == first[1] and c[0] == first[0] + first[2]), None)
        if nxt is not None:
            drop.add((nxt[0], nxt[1]))
            first[2] += nxt[2]
    elif mode == "placeholder":
        for c in body_spans:
            extra += [[c[0] + k, c[1], 1, c[3], ""] for k in range(1, c[2])]
    elif mode == "dropped_row" and body_spans:
        first = body_spans[0]
        dropped_row = first[0] + first[2] - 1
        first[2] -= 1
    elif mode == "key_phantom" and t["n_rows"] - hdr >= 2:
        # the last two body rows: the upper key cell spans both, the lower key cell is not written (X1)
        kc, last = t["key_col"], t["n_rows"] - 1
        top = next((c for c in cells if c[0] == last - 1 and c[1] == kc), None)
        under = next((c for c in cells if c[0] == last and c[1] == kc), None)
        if top is not None and under is not None and top[2] == 1 and under[2] == 1:
            top[2] = 2
            drop.add((under[0], under[1]))
    elif mode == "phantom" and not body_spans and t["n_rows"] - hdr >= 2:
        col = max(c for c in range(t["n_cols"]) if c != t["key_col"] and c not in t["label_cols"])
        top = next(c for c in cells if c[0] == hdr and c[1] <= col < c[1] + c[3])
        under = next(
            (c for c in cells if c[0] == hdr + 1 and c[1] == top[1] and c[3] == top[3]), None
        )
        if under is not None and top[2] == 1:
            top[2] = 2
            drop.add((under[0], under[1]))
    rng = random.Random(f"misread:{truth_row['sha256']}")
    for c in cells + extra:
        if (c[0], c[1]) in drop or c[0] == dropped_row:
            continue
        text = c[4]
        if misread and text and rng.random() < misread:
            i = rng.randrange(len(text))
            text = text[:i] + "#" + text[i + 1 :]
        rows[c[0]].append([c[1], c[2], c[3], text])
    out = ["<table>"]
    for r in range(t["n_rows"]):
        if r == dropped_row:
            continue
        if r == 0 and hdr:
            out.append("<thead>")
        if r == hdr:
            out.append("<tbody>")
        tds = sorted(rows[r], key=lambda c: c[0], reverse=mirror)
        out.append(
            "<tr>"
            + "".join(
                "<td"
                + (f' rowspan="{rs}"' if rs > 1 else "")
                + (f' colspan="{cs}"' if cs > 1 else "")
                + f">{html_mod.escape(text, quote=False)}</td>"
                for _col, rs, cs, text in tds
            )
            + "</tr>"
        )
        if hdr and r == hdr - 1:
            out.append("</thead>")
    out.append("</tbody></table>")
    return "".join(out)


class StubReader:
    """The ``ocr_page`` surface the capture leg touches, answered from the pack's truth. Thread-safe."""

    def __init__(
        self,
        truth: dict[tuple[str, int], dict[str, Any]],
        profile: str,
        fail: frozenset[str] = frozenset(),
    ) -> None:
        if profile not in PROFILES:
            raise SystemExit(f"REFUSE: unknown profile {profile!r} (one of {sorted(PROFILES)})")
        self.truth = truth
        #: page sha256 ids whose layout call RAISES (a transport error: the retry path of the sitting)
        self.fail = fail
        self.profile = profile
        self.modes: Counter[str] = Counter()
        self.calls: Counter[str] = Counter()
        self._lock = threading.Lock()
        self.last_usage: dict[str, Any] | None = {"completion_tokens": 10}

    def ocr_page(
        self, image_path: Path, *, prompt: str, model: str = "km-ocr", **kwargs: Any
    ) -> Any:
        from PIL import Image

        from km.common.llm import OCRResult
        from km.ingest.dots_geometry import smart_resize

        p = Path(image_path)
        row = self.truth[(p.parent.name, int(p.stem))]
        mode, mirror = mode_of(self.profile, row)
        with self._lock:
            self.calls[model] += 1
            if model == "km-ocr-dots":
                self.modes[mode] += 1
        if model != "km-ocr-dots":
            return OCRResult(markdown="stub incumbent page text", conf=0.9, finish_reason="stop")
        if p.parent.name in self.fail:
            raise ConnectionError("stub transport error")
        if mode == "fallback":
            return OCRResult(markdown="this is not a layout", conf=0.5, finish_reason="stop")
        with Image.open(p) as im:
            w, h = im.size
        ch, cw = smart_resize(h, w)
        kx, ky = cw / w, ch / h
        x0, y0, x1, y1 = row["table_bbox"]
        box = [round(x0 * kx), round(y0 * ky), round(x1 * kx), round(y1 * ky)]
        els = [
            {
                "bbox": [box[0], max(0, box[1] - 60), box[2], max(1, box[1] - 20)],
                "category": "Text",
                "text": "stub page heading",
            },
            {
                "bbox": box,
                "category": "Table",
                "text": emission_html(
                    row, mode, mirror=mirror, misread=PROFILES[self.profile]["misread_share"]
                ),
            },
            {"bbox": [box[0], ch - 40, box[2], ch - 10], "category": "Page-footer", "text": "1"},
        ]
        return OCRResult(
            markdown=json.dumps(els, ensure_ascii=False), conf=0.9, finish_reason="stop"
        )


def stub_identity(alias: str) -> dict[str, Any]:
    roots = {"km-ocr": "Qwen/Qwen3-VL-8B-Instruct", "km-ocr-dots": "dots-studio/dots.mocr"}
    return {
        "alias": alias,
        "root": roots[alias],
        "vllm_version": "stub",
        "max_model_len": 32768,
        "cache_dtype": "auto",
        "block_size": "16",
        "enable_prefix_caching": "True",
        "unread_fields": [],
    }


def offline_config() -> Any:
    """km.toml as shipped, with no database, no gateway and no engine-side lever that the stub cannot answer."""
    from km.common.config import Config, load_config

    toml = copy.deepcopy(load_config().toml)
    toml["ocr"]["hybrid_dots_certified_root"] = "dots-studio/dots.mocr"
    toml["ocr"].pop("repetition_detection", None)
    toml["ocr"].pop("llm_read_timeout_s", None)
    return Config(database_url=None, llm_base_url=None, llm_api_key=None, paths={}, toml=toml)


def run_chain(
    pack_roots: list[Path],
    run_root: Path,
    profile: str,
    *,
    width: int = 8,
    lists: tuple[str, ...] = ("canary", "main"),
) -> dict[str, Any]:
    """Capture (stub) every listed page of every pack, then replay. Returns the replay counts plus the stub's tallies."""
    import oi433_arms as arms
    from oi433_l17 import replay

    if run_root.exists() and any(run_root.iterdir()):
        raise SystemExit(f"REFUSE: {run_root} is not empty (a dry run writes a fresh root)")
    cfg = offline_config()
    modes: Counter[str] = Counter()
    roots: list[Path] = []
    rendered_lines: list[str] = []
    for root in pack_roots:
        truth = pack_mod.load_truth(root)
        name = json.loads((root / "pack-counts.json").read_text(encoding="utf-8"))["pack"]
        derived = root / "rendered"
        refusal = arms.l433_rendered_refusal(derived, root / "rendered-counts.json")
        if refusal:
            raise SystemExit(f"REFUSE: {refusal}")
        tsv = jsonl_lines((derived / "rendered.tsv").read_text(encoding="utf-8"))
        rendered_lines += tsv if not rendered_lines else tsv[1:]
        for lst in lists:
            rows = arms.load_l433_pages(derived / f"{lst}.tsv", derived)
            if not rows:
                continue
            stub = StubReader(truth, profile)
            cap = run_root / f"cap-{name.lower()}-{lst}"
            chain = arms.run_corpus_chain(
                cap,
                leg="L-433",
                width=width,
                ocr_rows=rows,
                figure_rows=[],
                client_factory=lambda _cfg, s=stub: s,
                identity_reader=stub_identity,
                base_config=cfg,
            )
            if "stopped_at" in chain:
                raise SystemExit(f"REFUSE: the capture chain stopped at {chain['stopped_at']}")
            modes.update(stub.modes)
            roots.append(cap)
    (run_root / "rendered-all.tsv").write_text("\n".join(rendered_lines) + "\n", encoding="utf-8")
    counts = replay.build(
        run_root,
        base_toml=cfg.toml,
        capture_roots=roots,
        rendered_list=run_root / "rendered-all.tsv",
    )
    return {
        "replay": counts,
        "stub_modes": dict(sorted(modes.items())),
        "capture_roots": len(roots),
    }


def stub_capture(
    pack_root: Path,
    cap_root: Path,
    profile: str,
    lst: str | Path,
    *,
    width: int = 8,
    fail_pages: int = 0,
) -> dict[str, int]:
    """ONE capture root, as one ``oi433_arms.py --legs L-433`` runline of the sitting leaves it (the stub in the
    engine's place) and NOTHING else: no replay. The sitting rehearsal types the replay, canary, score and re-run
    lines themselves against roots made this way."""
    import oi433_arms as arms

    if cap_root.exists() and any(cap_root.iterdir()):
        raise SystemExit(f"REFUSE: {cap_root} is not empty")
    derived = pack_root / "rendered"
    refusal = arms.l433_rendered_refusal(derived, pack_root / "rendered-counts.json")
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    tsv = lst if isinstance(lst, Path) else derived / f"{lst}.tsv"
    rows = arms.load_l433_pages(tsv, derived)
    fail = frozenset(sorted(r["sha256"] for r in rows)[:fail_pages])
    stub = StubReader(pack_mod.load_truth(pack_root), profile, fail)
    chain = arms.run_corpus_chain(
        cap_root,
        leg="L-433",
        width=width,
        ocr_rows=rows,
        figure_rows=[],
        client_factory=lambda _cfg: stub,
        identity_reader=stub_identity,
        base_config=offline_config(),
    )
    if "stopped_at" in chain:
        raise SystemExit(f"REFUSE: the capture chain stopped at {chain['stopped_at']}")
    return {"pages_listed": len(rows), "stub_reads": sum(stub.modes.values()), "raised": len(fail)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_l17syn.dryrun", description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack-root", required=True, type=Path, action="append")
    ap.add_argument("--run-root", type=Path, default=None)
    ap.add_argument(
        "--capture-root", type=Path, default=None, help="capture ONE list into this root and stop"
    )
    ap.add_argument(
        "--list",
        default="rendered",
        help="with --capture-root: canary | main | rendered, or a page-list file",
    )
    ap.add_argument(
        "--fail-pages", type=int, default=0, help="with --capture-root: this many pages raise"
    )
    ap.add_argument("--profile", required=True, choices=sorted(PROFILES))
    ap.add_argument("--params", type=Path, default=None)
    ap.add_argument("--width", type=int, default=8)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    if a.capture_root is not None:
        if len(a.pack_root) != 1 or a.run_root is not None:
            ap.error("--capture-root takes exactly one --pack-root and no --run-root")
        lst: str | Path = (
            a.list if a.list in ("canary", "main", "rendered") else Path(a.list).resolve()
        )
        got = stub_capture(
            a.pack_root[0].resolve(),
            a.capture_root.resolve(),
            a.profile,
            lst,
            width=a.width,
            fail_pages=a.fail_pages,
        )
        print("L17SYN DRYRUN stub capture " + json.dumps(got, sort_keys=True))
        return 0
    if a.run_root is None:
        ap.error("--run-root is required without --capture-root")
    params = verdict.load_params(a.params)
    done = run_chain(
        [p.resolve() for p in a.pack_root], a.run_root.resolve(), a.profile, width=a.width
    )
    rc = done["replay"]
    head = [
        f"L17SYN DRYRUN profile {a.profile}; packs {len(a.pack_root)}; capture roots {done['capture_roots']}; STUB reader "
        "(no engine, no gateway, no database)",
        "L17SYN DRYRUN stub emission modes " + json.dumps(done["stub_modes"], sort_keys=True),
        "L17SYN DRYRUN replay "
        + json.dumps(
            {
                k: rc[k]
                for k in (
                    "pages_captured",
                    "pages_replayed",
                    "excluded",
                    "safety_defects",
                    "kit_defects",
                    "capture_complete",
                    "pages_bytes_changed_grid",
                    "outcomes",
                )
            },
            sort_keys=True,
        ),
    ]
    d, _rows, lines = verdict.score_run(
        a.run_root.resolve(),
        [p.resolve() for p in a.pack_root],
        params,
    )
    text = "\n".join(head + lines) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return verdict.EXIT[d["verdict"]]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
