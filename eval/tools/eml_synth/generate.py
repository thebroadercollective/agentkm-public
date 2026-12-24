"""The B1 generator run (DESIGN Rev 6 section 8, step B1): the es group and zh's P01, P02, P07 and P09, written with
their gold records after every self-check gate passes. No model-plane call, no DB, nothing added to any manifest.

    python -m eml_synth.generate --out-root <dir> [--km-toml km.toml]
    python -m eml_synth.generate --floor --out-root <local-only dir> [--km-toml km.toml]

--floor (lane floor-eml, R-142-135): fa P01-P15, Other per spec.OTHER_SPLIT (one build per language), and zh's other
eleven P rows from the full zh list, continuing the B1 zh rows (rebuilt from zh-short exactly as B1 builds them: their
facts reserved, P01 the ancestor of zh P15). Writes the new set and messages-floor.jsonl only; never the B1 set.

A group whose build or self-check fails is regenerated from the next seed variant (up to MAX_VARIANTS); every
refusal is recorded in the run report with its reason.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eml_synth import attach, banks, rows, selfcheck, spec
from eml_synth.render import RunRefused
from eml_synth.world import load_world

PKG = Path(__file__).resolve().parent
REPO = PKG.parents[2]
WORLD = "eval/gold/eml-synth/world.json"
MAX_VARIANTS = 6
#: step B1's rows (section 8: the es group, four zh rows; tranche H and M are not in this build).
B1_ROWS: dict[str, tuple[str, str, list[str]]] = {
    "es": ("es", "eval/gold/eml-synth/banks/es.json",
           ["P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10", "P11", "P12", "P13", "P14", "P15"]),
    "zh": ("zh", "eval/gold/eml-synth/banks/zh-short.json", ["P01", "P02", "P07", "P09"]),
}  # fmt: skip
VERBATIM_ROWS = ("P07", "P08", "P15")


@dataclass(frozen=True)
class Unit:
    """One build of the floor run: a group in one language, its word list, its rows; ``prior`` names the B1 group
    whose rows this build continues."""

    group: str
    lang: str
    bank: str
    rows: list[str]
    prior: str | None = None


def _bank(lang: str) -> str:
    return f"eval/gold/eml-synth/banks/{lang}.json"


#: rows the full zh list cannot write (recorded, not built): P10's PDF page needs 480 characters of one fact sentence
#: and formal or unmarked fillers (3.3: 400 native characters a page), and the zh list's 17 such fillers hold about
#: 200 characters (every seed variant refuses "no formal filler left"). Written only after a zh list change.
ZH_NOT_BUILT = {"P10": "zh list: too little formal filler text for a 400-character PDF page (3.3)"}
#: the floor run's builds, in build order (Other: spec.OTHER_SPLIT's language order).
FLOOR_UNITS: list[Unit] = [
    Unit("fa", "fa", _bank("fa"), list(rows.ORDER)),
    *[Unit("other", lang, _bank(lang), [r for r in rows.ORDER if r in rs]) for lang, rs in spec.OTHER_SPLIT.items()],
    Unit("zh", "zh", _bank("zh"), [r for r in rows.ORDER if r not in B1_ROWS["zh"][2] and r not in ZH_NOT_BUILT],
         prior="zh"),
]  # fmt: skip
#: the rows whose promotion waits on EML-A2 (R-142-72; OI-918): they carry attachments
HOLD = "EML-A2 / OI-918: an attachment-bearing row is promoted only after the corpus tool counts its children by parse_eml's walk (R-142-72)"


#: the modules whose bytes make the generator (score.py, refset.py and coverage.py read, never write, the set).
GEN_MODULES = ("__init__", "spec", "world", "banks", "chain", "flowed", "htmlref", "render", "mime", "attach", "rows",
               "locate", "selfcheck", "generate")  # fmt: skip


def generator_sha() -> str:
    h = hashlib.sha256()
    for p in sorted(PKG / f"{m}.py" for m in GEN_MODULES):
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


#: m-5: the libraries whose output bytes the children carry (docx, xlsx, pptx, pdf, png, jpg; zlib for every zip and
#: png); a regeneration under other versions may differ, and the gold header says which ones made the set.
CHILD_LIBRARIES = ("python-docx", "openpyxl", "python-pptx", "PyMuPDF", "pillow")


def library_versions() -> dict[str, str]:
    import importlib.metadata as md
    import zlib

    out = {name: md.version(name) for name in CHILD_LIBRARIES}
    out["zlib"] = zlib.ZLIB_RUNTIME_VERSION
    return out


def _pdf_parts(raw: bytes) -> list[bytes]:
    import email
    import email.policy

    out: list[bytes] = []
    for part in email.message_from_bytes(raw, policy=email.policy.default).walk():
        if part.get_content_type() == "application/pdf":
            p = part.get_payload(decode=True)
            if isinstance(p, bytes):
                out.append(p)
    return out


def build_one_group(
    group: str, repo: Path, cfg: dict[str, Any], log: list[dict[str, Any]]
) -> list[rows.Built]:
    lang, bank_path, row_list = B1_ROWS[group]
    return build_unit(group, lang, bank_path, row_list, repo, cfg, log)


def build_unit(
    group: str,
    lang: str,
    bank_path: str,
    row_list: list[str],
    repo: Path,
    cfg: dict[str, Any],
    log: list[dict[str, Any]],
    prior: list[rows.Built] | None = None,
) -> list[rows.Built]:
    world = load_world(repo / WORLD)
    bank = banks.load_bank(repo / bank_path)
    prior_by_row = {b.row: b for b in prior or []}
    for variant in range(MAX_VARIANTS):
        g = rows.Group(group, lang, bank, world, WORLD, _sha(repo / WORLD), variant)
        g.reserve(list(prior_by_row.values()))
        try:
            built = rows.build_group(g, row_list, prior_by_row or None)
        except (rows.RowRefused, RunRefused) as exc:
            log.append({"group": group, "lang": lang, "variant": variant, "refused": str(exc)})
            continue
        fails: dict[str, list[str]] = {}
        by_row = {**prior_by_row, **{b.row: b for b in built}}
        for b in built:
            f = selfcheck.check_message(b.raw, b.record)
            f += selfcheck.check_fact_keys(b.record, world, bank)  # M-5
            f += selfcheck.check_children(b.raw, b.record, world, bank)  # m-6, n-5
            pb = selfcheck.km_parse(b.raw)
            ml = selfcheck.measured_language(pb.body_markdown, cfg)
            b.record["expect"]["measured_language"] = {"label_text": ml, "m07_gate": None}
            if ml != b.lang:
                f.append(f"measured language {ml} != declared {b.lang}")
            for pdf in _pdf_parts(b.raw):
                if not selfcheck.pdf_pages_have_text(pdf, cfg):
                    f.append("3.3: a PDF child page under 400 native characters or routed to OCR")
            if b.row in VERBATIM_ROWS:
                anc = by_row[{"P07": "P01", "P08": "P03", "P15": "P01"}[b.row]]
                qs = [x["sentinel"] for x in b.record["facts"] if x["region"] == "quote"]
                # m-4: the precondition covers EVERY quoted sentinel, not the first one only
                if not qs or not selfcheck.verbatim_precondition(b.raw, anc.raw, qs):
                    f.append("3.3: the verbatim pair precondition does not hold")
            if f:
                fails[b.row] = f
        if fails:
            log.append(
                {"group": group, "lang": lang, "variant": variant, "selfcheck_failures": fails}
            )
            continue
        log.append({"group": group, "lang": lang, "variant": variant, "ok": [b.row for b in built]})
        return built
    raise SystemExit(f"group {group} ({lang}): no variant passed the self-check in {MAX_VARIANTS}")


def run(out_root: Path, repo: Path, km_toml: Path) -> dict[str, Any]:
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    log: list[dict[str, Any]] = []
    gsha = generator_sha()
    all_built: list[rows.Built] = []
    for group in B1_ROWS:
        all_built += build_one_group(group, repo, cfg, log)
    recs = [b.record for b in all_built]
    for r in recs:
        r["generator_sha"] = gsha
    set_fails = selfcheck.check_promoted_set(
        recs, load_world(repo / WORLD), raws={b.record["message_key"]: b.raw for b in all_built}
    )
    if set_fails:
        raise SystemExit(f"promoted-set check failed: {set_fails}")
    for b in all_built:
        p = out_root / b.record["file"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b.raw)
    gold = out_root / "eval/gold/eml-synth/messages.jsonl"
    gold.parent.mkdir(parents=True, exist_ok=True)
    header = {
        "_header": "eml-synth gold (DESIGN Rev 6 3.1). SYNTHETIC TEXT BY CONSTRUCTION: every sentence is a bank frame, "
        "every name a world slot; no corpus text.",
        "generator_sha": gsha,
        "world_sha256": _sha(repo / WORLD),
        "bank_sha256": {g: _sha(repo / B1_ROWS[g][1]) for g in B1_ROWS},  # m-5
        "libraries": library_versions(),  # m-5
        "messages": len(recs),
    }
    lines = [json.dumps(header, ensure_ascii=False, sort_keys=True)]
    lines += [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in recs]
    gold.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"generator_sha": gsha, "messages": len(recs), "log": log}


def _floor_flags(b: rows.Built) -> dict[str, Any]:
    free = b.row in spec.ATTACHMENT_FREE
    anc = rows.ANC_OF.get(b.row)
    return {
        "attachment_free": free,
        "promotion_hold": None if free else HOLD,
        # an attachment-free reply whose ancestor carries attachments (P14 -> P06): promotable alone, but its quote
        # names a message held for EML-A2
        "anchor_attachment_row": anc
        if anc is not None and anc not in spec.ATTACHMENT_FREE
        else None,
    }


def build_floor(repo: Path, cfg: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    """The floor run's messages (no file written): ``built`` the new set, ``b1_zh`` the B1 zh rows it continues."""
    b1_zh = build_one_group("zh", repo, cfg, log)
    built: list[rows.Built] = []
    for u in FLOOR_UNITS:
        prior = b1_zh if u.prior == "zh" else None
        made = build_unit(u.group, u.lang, u.bank, u.rows, repo, cfg, log, prior)
        for b in made:
            b.record["floor"] = _floor_flags(b)
        built += made
    return {"built": built, "b1_zh": b1_zh}


def run_floor(out_root: Path, repo: Path, km_toml: Path) -> dict[str, Any]:
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    log: list[dict[str, Any]] = []
    gsha = generator_sha()
    res = build_floor(repo, cfg, log)
    built: list[rows.Built] = res["built"]
    recs = [b.record for b in built]
    for r in recs:
        r["generator_sha"] = gsha
    # the new set together with the B1 zh rows it continues (one value per (entity, attribute), names, no group's
    # name in another group's text); the es group's rows add only es names, checked by B1's own run
    allb = built + res["b1_zh"]
    set_fails = selfcheck.check_promoted_set(
        [b.record for b in allb], load_world(repo / WORLD), raws={b.key: b.raw for b in allb}
    )
    if set_fails:
        raise SystemExit(f"promoted-set check failed: {set_fails}")
    for b in built:
        p = out_root / b.record["file"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b.raw)
    gold = out_root / "eval/gold/eml-synth/messages-floor.jsonl"
    gold.parent.mkdir(parents=True, exist_ok=True)
    header = {
        "_header": "eml-synth FLOOR gold (lane floor-eml; DESIGN Rev 6 3.1). SYNTHETIC TEXT BY CONSTRUCTION: every "
        "sentence is a bank frame, every name a world slot; no corpus text. Continues the B1 zh rows (not repeated "
        "here).",
        "generator_sha": gsha,
        "world_sha256": _sha(repo / WORLD),
        "bank_sha256": {f"{u.group}/{u.lang}": _sha(repo / u.bank) for u in FLOOR_UNITS},
        "libraries": library_versions(),
        # the host font file the Arabic-script PDF children are written in (attach.ARABIC_PDF_FONT)
        "pdf_fonts": {str(attach.ARABIC_PDF_FONT): attach.ARABIC_PDF_FONT_SHA256},
        "messages": len(recs),
        "attachment_free": sum(r["floor"]["attachment_free"] for r in recs),
    }
    lines = [json.dumps(header, ensure_ascii=False, sort_keys=True)]
    lines += [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in recs]
    gold.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"generator_sha": gsha, "messages": len(recs), "log": log}


def floor_root_refusal(out_root: Path, repo: Path) -> str | None:
    """D-112 B-3: the floor set (synthetic text, not promoted) is written outside the repository, or inside it only
    under a git-ignored path (git check-ignore on the gold file it would write); else the reason it is refused."""
    out, rp = out_root.resolve(), repo.resolve()
    if not out.is_relative_to(rp):
        return None
    probe = out / "eval/gold/eml-synth/messages-floor.jsonl"
    r = subprocess.run(
        ["git", "-C", str(rp), "check-ignore", "-q", str(probe.relative_to(rp))], check=False
    )
    return None if r.returncode == 0 else f"{out}: inside the repository and not git-ignored"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="eml-synth step B1 generator")
    ap.add_argument("--out-root", type=Path, default=REPO)
    ap.add_argument("--km-toml", type=Path, default=REPO / "km.toml")
    ap.add_argument(
        "--floor", action="store_true", help="the floor run (fa, Other, zh's other rows)"
    )
    a = ap.parse_args(argv)
    why = floor_root_refusal(a.out_root, REPO) if a.floor else None
    if why is not None:
        raise SystemExit(
            f"--floor writes outside the repository or under a git-ignored path: {why}"
        )
    res = run_floor(a.out_root, REPO, a.km_toml) if a.floor else run(a.out_root, REPO, a.km_toml)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
