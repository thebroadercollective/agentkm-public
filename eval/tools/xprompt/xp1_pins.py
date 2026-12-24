"""The re-render / re-hash command of the extraction prompt variant xp1 (session 146 build B1; no model, no DB).

The two prompt files are DATA: ``prompts/extractor/unit-xp1.md`` and ``prompts/extractor/relation-step-xp1.md`` are
the bodies of the two design drafts (everything after the draft's ``=== PROMPT TEXT BEGINS BELOW THIS LINE ===``
line, byte for byte), and ``prompts/extractor/xp1-pins.json`` records, per prompt, the file sha256, the RENDERED sha256
(production's renderer on this tree's km.toml) and the source draft's sha256, plus the variant's guided-schema
sha256 on a fixed reference shape. ``km.claims.unit_extract_xp1`` refuses a render that differs from the pins, so a
byte change of a prompt is: edit the draft, run ``write``, run the xp1 tests, commit. No code change.

    # copy the two draft bodies in, render, hash, write the pins (prints every figure):
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.xp1_pins write \\
        --drafts-dir /home/user/source/agentkm-wt/s146c/eval/reports/session-146/xprompt --status FROZEN \\
        --note "owner R-146-19..21 as drafted; D-1287"
    # check files, render and schema against the pins (and, given --drafts-dir, against the drafts); exit 1 on any
    # difference:
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.xp1_pins check [--drafts-dir <dir>]

CANDIDATE VARIANTS (owner R-146-46; DESIGN-XC3 1.4 B-VAR; lane s146-xc3arms): ``--variant xp2a`` (a candidate of
``unit_extract_xp1.VARIANTS``) takes the two prompt FILES the table names, as they are, from ``--source-dir``
(``unit-<name>.md`` and ``relation-step-<name>.md``, both required), copies them byte for byte into
``prompts/extractor/`` and writes the table's pins file ``prompts/extractor/<name>-pins.json`` in xp1's shape (the
source keys are ``source_file`` / ``source_file_sha256``). A source file that holds the drafts' delimiter line, is
empty or is not UTF-8 refuses (it would be sent to the model). The guided schema is xp1's: ``schema_sha256`` must
equal xp1's pins (else it refuses).

    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.xp1_pins write --variant xp2a \\
        --source-dir /home/user/km-runs/s146/xc3/cand --status CANDIDATE --note "R-146-46 candidate a"
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.xp1_pins check --variant xp2a [--source-dir <dir>]

Output: hashes, sizes and paths only (the drafts hold synthetic or public example names, never corpus text).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

DELIM = "=== PROMPT TEXT BEGINS BELOW THIS LINE ===\n"
#: prompt key -> (draft file name, prompt file name)
DRAFTS: dict[str, tuple[str, str]] = {
    "unit": ("DRAFT-unit-xp1.txt", "unit-xp1.md"),
    "relation_step": ("DRAFT-relation-step-xp1.txt", "relation-step-xp1.md"),
}
#: the draft directory's path inside a records checkout (stated in the pins file; the drafts are not in a lane tree)
DRAFTS_REL = "eval/reports/session-146/xprompt"


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def draft_body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if text.count(DELIM) != 1:
        raise SystemExit(f"{path}: expected exactly one delimiter line, found {text.count(DELIM)}")
    return text.split(DELIM, 1)[1]


def _prompt_file(repo: Path, key: str, variant: str) -> Path:
    """The prompt file of ``variant`` for ``key`` under ``repo`` (xp1: DRAFTS' file names; a candidate: the variant
    module's own resolution, :func:`km.claims.unit_extract_xp1.prompt_path`, re-rooted at ``repo``)."""
    from km.claims import unit_extract_xp1 as xp1

    if variant == xp1.VARIANT:
        return repo / "prompts" / "extractor" / DRAFTS[key][1]
    return repo / "prompts" / "extractor" / xp1.prompt_path(key, variant).name


def compute(repo: Path, variant: str | None = None) -> dict[str, Any]:
    """What the tree renders now: per prompt the file and rendered sha256, and the schema sha256."""
    from km.claims import unit_extract_xp1 as xp1
    from km.common.config import load_config

    v = variant or xp1.VARIANT
    toml = load_config().toml
    out: dict[str, Any] = {"prompts": {}, "schema_sha256": xp1.schema_sha256()}
    for key in DRAFTS:
        path = _prompt_file(repo, key, v)
        rendered = xp1.render_unchecked(toml, key, v)
        out["prompts"][key] = {
            "path": f"prompts/extractor/{path.name}",
            "file_sha256": sha_bytes(path.read_bytes()),
            "file_bytes": len(path.read_bytes()),
            "rendered_sha256": sha_bytes(rendered.encode("utf-8")),
            "rendered_bytes": len(rendered.encode("utf-8")),
        }
    return out


def candidate_sources(variant: str) -> dict[str, str]:
    """A candidate's two prompt file names (the table's), the same in ``--source-dir`` and in prompts/extractor/."""
    from km.claims import unit_extract_xp1 as xp1

    return {k: xp1.prompt_path(k, variant).name for k in ("unit", "relation_step")}


def cmd_write_candidate(repo: Path, variant: str, source_dir: Path, status: str, note: str) -> int:
    """Copy a candidate's two prompt files in (byte for byte) and write its pins (module docstring)."""
    from km.claims import unit_extract_xp1 as xp1

    if variant == xp1.VARIANT or variant not in xp1.VARIANTS:
        raise SystemExit(
            f"--variant {variant!r}: a candidate name of the variant table {sorted(set(xp1.VARIANTS) - {xp1.VARIANT})}"
        )
    srcs = candidate_sources(variant)
    copied = {k: source_dir / name for k, name in srcs.items()}
    for src in copied.values():
        if not src.is_file():
            raise SystemExit(f"{src}: the candidate's prompt file is missing")
        data = src.read_bytes()
        if DELIM.encode("utf-8") in data:
            raise SystemExit(
                f"{src}: holds the drafts' delimiter line: a prompt file is sent whole (pass the body only)"
            )
        if not data.strip():
            raise SystemExit(f"{src}: empty")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SystemExit(f"{src}: not UTF-8 text ({exc})") from exc
    for key, src in copied.items():
        (repo / "prompts" / "extractor" / srcs[key]).write_bytes(src.read_bytes())
    now = compute(repo, variant)
    base = xp1.load_pins()
    if now["schema_sha256"] != base.get("schema_sha256"):
        raise SystemExit(
            f"the guided schema differs from xp1's pins ({now['schema_sha256']} vs {base.get('schema_sha256')}): "
            "a candidate keeps xp1's schema"
        )
    pins: dict[str, Any] = {
        "variant": variant,
        "status": status,
        "note": note,
        "rendered_under": base["rendered_under"],
        "schema_reference_shape": [[c, list(u)] for c, u in xp1.REFERENCE_CHUNK_UNITS],
        "schema_sha256": now["schema_sha256"],
        "prompts": {},
    }
    for key in DRAFTS:
        entry = dict(now["prompts"][key])
        entry["source_file"] = str(copied[key].resolve())
        entry["source_file_sha256"] = sha_bytes(copied[key].read_bytes())
        pins["prompts"][key] = entry
    path = xp1.pins_path(variant)
    path.write_text(json.dumps(pins, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(pins, indent=1, ensure_ascii=False))
    print(
        f"WROTE {path.relative_to(repo)} and {', '.join(srcs.values())}; write the arm file, run the tests, "
        "then commit"
    )
    return 0


def cmd_write(repo: Path, drafts_dir: Path, status: str, note: str) -> int:
    from km.claims import unit_extract_xp1 as xp1

    sources: dict[str, str] = {}
    for key, (draft, fname) in DRAFTS.items():
        dpath = drafts_dir / draft
        body = draft_body(dpath)
        (repo / "prompts" / "extractor" / fname).write_text(body, encoding="utf-8")
        sources[key] = sha_bytes(dpath.read_bytes())
    now = compute(repo)
    pins = {
        "variant": xp1.VARIANT,
        "status": status,
        "note": note,
        "rendered_under": "this tree's km.toml [languages] (production's renderer: the chunk-tag anchor substitution "
        "and strip)",
        "schema_reference_shape": [[c, list(u)] for c, u in xp1.REFERENCE_CHUNK_UNITS],
        "schema_sha256": now["schema_sha256"],
        "prompts": {},
    }
    for key, (draft, _fname) in DRAFTS.items():
        pins["prompts"][key] = {
            **now["prompts"][key],
            "source_draft": f"{DRAFTS_REL}/{draft}",
            "source_draft_sha256": sources[key],
        }
    xp1.PINS_PATH.write_text(
        json.dumps(pins, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(pins, indent=1, ensure_ascii=False))
    print(
        f"WROTE {xp1.PINS_PATH.relative_to(repo)} and the two prompt files; run the xp1 tests, then commit"
    )
    return 0


def problems(repo: Path, drafts_dir: Path | None, variant: str | None = None) -> list[str]:
    """Differences between the pins of ``variant`` (default xp1) and what the tree renders now; with ``drafts_dir``
    (xp1: the drafts; a candidate: its ``--source-dir``) also against the sources."""
    from km.claims import unit_extract_xp1 as xp1

    v = variant or xp1.VARIANT
    try:
        xp1.check_variant(v)
    except ValueError as exc:
        return [str(exc)]
    pins = xp1.load_pins(variant=v)
    now = compute(repo, v)
    out: list[str] = []
    if pins.get("variant") != v:
        out.append(f"the pins name variant {pins.get('variant')!r}, not {v!r}")
    if pins.get("schema_sha256") != now["schema_sha256"]:
        out.append(
            f"schema sha differs: pins {pins.get('schema_sha256')} now {now['schema_sha256']}"
        )
    for key, (draft, _fname) in DRAFTS.items():
        pin = pins["prompts"][key]
        cur = now["prompts"][key]
        for field in ("path", "file_sha256", "rendered_sha256"):
            if pin.get(field) != cur[field]:
                out.append(f"{key} {field}: pins {pin.get(field)} now {cur[field]}")
        if drafts_dir is None:
            continue
        if v == xp1.VARIANT:
            dpath = drafts_dir / draft
            if sha_bytes(dpath.read_bytes()) != pin.get("source_draft_sha256"):
                out.append(f"{key}: the draft's sha256 is not the pinned source_draft_sha256")
            path = repo / pin["path"]
            if draft_body(dpath) != path.read_text(encoding="utf-8"):
                out.append(f"{key}: the prompt file is not the draft's body")
            continue
        spath = drafts_dir / candidate_sources(v)[key]
        if not spath.is_file() or sha_bytes(spath.read_bytes()) != pin.get("source_file_sha256"):
            out.append(f"{key}: the source file is missing or not the pinned source_file_sha256")
        elif spath.read_bytes() != (repo / pin["path"]).read_bytes():
            out.append(f"{key}: the prompt file is not the source file")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xp1_pins")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument(
        "--variant", default="xp1", help="xp1 (the drafts) or a candidate name (R-146-46)"
    )
    w.add_argument("--drafts-dir", type=Path, default=None, help="xp1: the drafts' directory")
    w.add_argument(
        "--source-dir", type=Path, default=None, help="a candidate: its prompt files' directory"
    )
    w.add_argument("--status", required=True, choices=["PROVISIONAL", "FROZEN", "CANDIDATE"])
    w.add_argument("--note", required=True)
    c = sub.add_parser("check")
    c.add_argument("--variant", default="xp1")
    c.add_argument("--drafts-dir", type=Path, default=None)
    c.add_argument("--source-dir", type=Path, default=None)
    args = ap.parse_args(argv)
    from km.common.config import REPO_ROOT

    repo = Path(REPO_ROOT)
    xp1_named = args.variant == "xp1"
    if args.cmd == "write":
        if xp1_named:
            if args.drafts_dir is None or args.source_dir is not None or args.status == "CANDIDATE":
                raise SystemExit(
                    "write --variant xp1 takes --drafts-dir and a PROVISIONAL / FROZEN status"
                )
            return cmd_write(repo, args.drafts_dir, args.status, args.note)
        if args.source_dir is None or args.drafts_dir is not None:
            raise SystemExit(
                f"write --variant {args.variant} takes --source-dir (the candidate's prompt files)"
            )
        return cmd_write_candidate(repo, args.variant, args.source_dir, args.status, args.note)
    if args.drafts_dir is not None and args.source_dir is not None:
        raise SystemExit("check: --drafts-dir (xp1) or --source-dir (a candidate), not both")
    found = problems(repo, args.drafts_dir or args.source_dir, args.variant)
    for p in found:
        print("MISMATCH", p)
    print(
        ("PINS-OK" if not found else f"PINS-MISMATCH {len(found)}")
        + ("" if xp1_named else f" variant={args.variant}")
    )
    return 0 if not found else 1


if __name__ == "__main__":
    sys.exit(main())
