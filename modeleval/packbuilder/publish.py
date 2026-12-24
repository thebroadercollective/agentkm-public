"""Publish the packs for one km pin (controller step): MANIFEST, judge spec, canaries, calibration.

Reads the finalized gold (``--gold``, default ``packs/local-only/`` beside this package; the gold exists
only in the main checkout) and writes ``<out>/<pack-id>/``. The questions and the gold never change here:
a re-pin gives the same ``items_sha256``. The merging pairs (``L3d``, ``packbuilder.build_link``) are the one
input km's own code packed beforehand: they are refused when the km of this tree packs them otherwise, and
without their labels the merging pack is left out, with the reason, and the other two are published. The pack
VERSION is raised at every re-pin, so the new packs get their own ids: the server keeps the old packs, their
calibration and every old run beside them, and picks the highest version for a new run. A new pack carries
the deployed pin as ``km_sha``, a kept one lists it in ``also_km_shas``; the server refuses any other.
``--calibration`` is a JSON file ``{suite: calibration block}``. No model and no network. Each pack is sent
once through the real runner against a stub, for its fingerprint (:mod:`kmeval.fingerprint`); ``--keep`` puts
an installed pack, id and calibration unchanged, in the place of the new one when the fingerprints are equal.

    PYTHONPATH=.:../src python -m packbuilder.publish --km-sha <sha> --version <n> --gold <dir> --out <dir> \\
        --calibration packbuilder/calibration/<file>.json
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from kmeval.fingerprint import differing, measure, pack_parts
from kmeval.packs import (
    AdjudicationItem,
    Deviation,
    ExtractItem,
    GenerateItem,
    JudgeSpec,
    KeptFor,
    Manifest,
    Pack,
    SuiteFingerprint,
    write_pack,
)
from packbuilder.build_link import ITEMS, REPORT, why_not_these

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLD = Path(__file__).resolve().parents[1] / "packs" / "local-only"
#: Written into the MANIFEST of packs published from now on. It enters neither ``items_sha256`` nor the pack
#: id; the packs already published keep the text (and the judge) they were made with.
JUDGE_LOCALITY = (
    "external API (km-verify -> anthropic/claude-opus-5-6; the text leaves the local network)"
    " — owner exception R-139-2 / R-139-6"
)

D = {
    "D1": Deviation(
        id="D1",
        title="Temperature 0 on every call",
        key="[composer].temperature",
        production="0.2",
        kmeval="0.0",
        reason="owner requirements 5 and 19 (determinism)",
    ),
    "D2": Deviation(
        id="D2",
        title="Three claims passes over ONE frozen production batch (owner ruling R-139-11)",
        key="[extraction.unit_indexed].claim_passes_min/claim_passes_max",
        production="3/3",
        kmeval="3/3",
        reason="the passes equal production's; the batch (up to 4 chunks of one document) is frozen",
    ),
    "D3": Deviation(
        id="D3",
        title="Prompts chosen by model (keywords) fixed to the live ones for every candidate root",
        reason="owner requirement 20",
    ),
    "D4": Deviation(
        id="D4", title="Gold evidence chunks forced into frozen contexts", reason="retrieval not under test"
    ),
    "D6": Deviation(
        id="D6",
        title="Unanswerable items are topic-adjacent only",
        reason="off-topic asks never reach the model in production",
    ),
    "D7": Deviation(
        id="D7",
        title="Uncertified adjudication endpoint permitted (identity recorded)",
        reason="candidates are uncertified",
    ),
    "D10": Deviation(
        id="D10",
        title="Router measured via its LLM fallback router._classify",
        reason="route() needs DB + embeddings",
    ),
    "D-ctx": Deviation(
        id="D-ctx",
        title="Frozen contexts built over the eval corpus pool (BM25 stand-in for FTS, no "
        "visual arm, pages by citation)",
        reason="retrieval not under test; see contexts.json. Document titles are those of the frozen "
        "contexts (file metadata, else the file name); production now shows the title read from the "
        "document's text",
    ),
    "D-conv": Deviation(
        id="D-conv",
        title="Only the first question of a conversation is asked",
        production="every /ask is a conversation turn; a follow-up is first read by the interpreter, and may "
        "be a reshape or a consolidation",
        kmeval="the first turn, through the conversation turn's own code (km.conversation.turn); the "
        "coverage line below an answer is left out, a title is only checked for being usable, and a "
        "streamed answer also asks the serve for its token count (stream_options)",
        reason="the 90 items have no earlier turn, and none is made up for them",
    ),
    "D-link": Deviation(
        id="D-link",
        title="Merge pairs carry what the frozen documents show of them",
        production="passages from every place that names the thing, and the things both sides are related to",
        kmeval="the graph link stage's own request, on passages that hold the pair's known facts (a sentence "
        "where the document is not in the frozen bundle); no related things; only pairs today's stage would "
        "ask about, without those found by comparing description vectors across scripts; the alias is "
        "km-adjudication, where an ingest sends the question to km-extract-1",
        reason="the frozen bundle holds no relation and no mention; a passage is never guessed from a name",
    ),
    "D-refplane": Deviation(
        id="D-refplane",
        title="Reference-plane (paper/textbook) documents excluded from the extract pack",
        reason="KNOWN_CONCEPTS not in the source bundle",
    ),
}


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_canaries(root: Path, canaries: list[Any]) -> None:
    (root / "judge").mkdir(parents=True, exist_ok=True)
    (root / "judge" / "canaries.jsonl").write_text(
        "".join(
            json.dumps(c.model_dump(mode="json"), ensure_ascii=False, sort_keys=True) + "\n" for c in canaries
        ),
        encoding="utf-8",
    )


def publish(
    km_sha: str,
    out: Path,
    *,
    version: int,
    gold: Path = GOLD,
    calibration: dict[str, dict[str, Any]] | None = None,
    keep: Mapping[str, Path] | None = None,
    fingerprint: bool = True,
    bundle: Path | None = None,
    check_pairs: bool = True,
    read: str | None = None,
) -> dict[str, Any]:
    """Write the packs of one pin; ``keep`` names suites that stay on their installed pack (:func:`_keep`),
    ``read`` says who read the files that changed behind them."""
    from kmeval.scoring import extract as sx
    from kmeval.scoring import generate as sg

    out.mkdir(parents=True, exist_ok=True)
    res: dict[str, Any] = {}
    cal = calibration or {}
    for name, given in (("calibration file", cal), ("--keep", keep or {})):
        if unknown := set(given) - {"extract", "generate", "adjudication"}:
            raise SystemExit(f"{name}: unknown suites {sorted(unknown)}")
    if keep and not fingerprint:
        raise ValueError("a pack is only kept on its fingerprint")

    # extract
    items_x = [ExtractItem.model_validate(r) for r in _jsonl(gold / "L3a" / "extract-final.jsonl")]
    rx = out / "_extract"
    shutil.rmtree(rx, ignore_errors=True)
    mx = write_pack(
        rx,
        {
            "pack_id": "pending",
            "suite": "extract",
            "version": version,
            "calibration": cal.get("extract", {}),
            "km_sha": km_sha,
            "prompt_shas": {"extract_judge_rubric": sx.rubric_sha()},
            "deviations": [D["D1"], D["D2"], D["D-refplane"]],
            "judge": JudgeSpec(
                model="km-verify",
                prompt_sha256=sx.rubric_sha(),
                rubric_sha256=sx.rubric_sha(),
                locality=JUDGE_LOCALITY,
            ),
            "budget_output_tokens": 260000,
            "notes": "72 chunks (24/language) in 18 frozen production batches; gold = 2 blind Opus authors + "
            "Fable "
            "reconcile (silver); ru has 8 legitimately empty chunks (bibliography/code/no facts).",
        },
        items_x,
    )
    _write_canaries(rx, sx.make_canaries(items_x))
    res["extract"] = _finish(rx, out, f"kmeval-extract-v{version}-{mx.items_sha256[:8]}")

    # generate
    items_g = [
        GenerateItem.model_validate(r) for r in _jsonl(gold / "L3b" / "final" / "generate-items.jsonl")
    ]
    # secondary small-call tasks (DESIGN §5.2): keywords, translate and title on every item (production sends
    # the title call with every first question), router on point/synthesis,
    # tier-3 map on the first 6 synthesis items per language (pack order), 18 in total.
    map_seen: dict[str, int] = {}
    with_sec: list[GenerateItem] = []
    for it in items_g:
        sec = ["keywords", "translate", "title"]
        if it.family in ("point", "synthesis"):
            sec.append("router")
        if it.family == "synthesis" and map_seen.get(it.language, 0) < 6:
            map_seen[it.language] = map_seen.get(it.language, 0) + 1
            sec.append("map")
        with_sec.append(it.model_copy(update={"secondary": sec}))
    items_g = with_sec
    rg = out / "_generate"
    shutil.rmtree(rg, ignore_errors=True)
    mg = write_pack(
        rg,
        {
            "pack_id": "pending",
            "suite": "generate",
            "version": version,
            "calibration": cal.get("generate", {}),
            "km_sha": km_sha,
            "prompt_shas": {"generate_judge_rubric": sg.rubric_sha()},
            "deviations": [D["D1"], D["D3"], D["D4"], D["D6"], D["D10"], D["D-ctx"], D["D-conv"]],
            "judge": JudgeSpec(
                model="km-verify",
                prompt_sha256=sg.rubric_sha(),
                rubric_sha256=sg.rubric_sha(),
                locality=JUDGE_LOCALITY,
            ),
            "budget_output_tokens": 240000,
            "notes": "30 questions per language (point 10, synthesis 10, unanswerable 6, cross-lingual 4); "
            "authored by "
            "Opus under claimvalue rules, Fable-audited; contexts frozen once (R-139-5/R-139-8).",
        },
        items_g,
    )
    _write_canaries(rg, sg.make_canaries(items_g))
    res["generate"] = _finish(rg, out, f"kmeval-generate-v{version}-{mg.items_sha256[:8]}")

    res["adjudication"] = _adjudication(
        km_sha, out, version, gold, cal.get("adjudication", {}), bundle, check_pairs
    )
    if not fingerprint:
        return res
    for suite, r in res.items():
        if "pack_id" not in r:
            if suite in (keep or {}):
                raise SystemExit(f"--keep {suite}: no pack of today to compare with: {r['left_out']}")
            continue
        root = out / r["pack_id"]
        work = out / "_fingerprint"  # holds corpus text, as the packs do
        man = Pack(root).manifest
        man = man.model_copy(update={"suite_fingerprint": measure(root, work, REPO_ROOT)})
        shutil.rmtree(work)
        _write_manifest(root, man)
        if suite in (keep or {}):
            r |= _keep(root, man, (keep or {})[suite], out, read)
        r["fingerprint"] = man.suite_fingerprint.sha[:12] if man.suite_fingerprint else None
    return res


def _write_manifest(root: Path, m: Manifest) -> None:
    (root / "MANIFEST.json").write_text(m.model_dump_json(indent=2) + "\n", encoding="utf-8")


def _keep(new: Path, m: Manifest, installed: Path, out: Path, read: str | None = None) -> dict[str, Any]:
    """Put the installed pack, unchanged but for one more pin, in the place of the new one: its id, its
    calibration and every run made on it stay good. Refused unless everything the suite asks, scores and
    judges is equal, and, when a file behind the suite changed, unless somebody read it: a rule for an answer
    the stubs never give moves no part of the fingerprint."""
    old = Pack(installed)  # validates the items sha and the canaries
    o, now = old.manifest, m.suite_fingerprint
    assert now is not None
    where = f"--keep {m.suite}: {o.pack_id}"
    if o.suite != m.suite:
        raise SystemExit(f"{where} is a {o.suite} pack")
    if o.suite_fingerprint is None:
        raise SystemExit(f"{where} was made before kmeval kept a fingerprint; publish a new version")
    if parts := differing(o.suite_fingerprint, now):
        raise SystemExit(f"{where} is not today's test: {', '.join(parts)} changed. Publish a new version")
    if pack_parts(installed, o) != {k: now.parts[k] for k in ("items", "canaries", "prompts")}:
        raise SystemExit(f"{where}: its files are not those its fingerprint was made of")
    last = (o.also_km_shas or [o.km_sha])[-1]
    files = [] if o.accepts(m.km_sha) else _changed(last, m.km_sha, [*o.suite_fingerprint.files, *now.files])
    read = (read or "").strip() or None
    if files and read is None:
        listed = "\n  ".join(files)
        raise SystemExit(
            f"{where}: these files behind the suite changed since the pin {last}:\n  {listed}\n"
            f"The fingerprint found no effect. Read them (git diff {last} {m.km_sha} -- <file>), then say who"
            ' did and what was found: --read "..."'
        )
    kept = out / o.pack_id
    shutil.rmtree(new)
    shutil.copytree(installed, kept)
    pins, why = list(o.also_km_shas), list(o.kept)
    if not o.accepts(m.km_sha):
        pins.append(m.km_sha)
        why.append(KeptFor(pin=m.km_sha, files=files, read=read if files else None))
    fp = SuiteFingerprint.of(o.suite_fingerprint.version, o.suite_fingerprint.parts, now.files)
    _write_manifest(kept, o.model_copy(update={"also_km_shas": pins, "kept": why, "suite_fingerprint": fp}))
    res: dict[str, Any] = {"pack_id": o.pack_id, "kept": True, "pins": [o.km_sha, *pins], "files_read": files}
    if [d.model_dump() for d in o.deviations] != [d.model_dump() for d in m.deviations]:
        res["note"] = "the texts of the declared differences changed; the installed ones stay"
    return res


def _adjudication(
    km_sha: str,
    out: Path,
    version: int,
    gold: Path,
    cal: dict[str, Any],
    bundle: Path | None = None,
    check_pairs: bool = True,
) -> dict[str, Any]:
    """The merging pack from the labelled link pairs, canary pairs included as ``canary`` items."""
    import tomllib

    from km.common.config import REPO_ROOT

    from kmeval.suites.adjudication import linkpack

    src = gold / "L3d"
    if not (src / ITEMS).is_file():
        return {
            "left_out": f"{src.name}/{ITEMS} does not exist: the link pairs have no labels yet (build_link)"
        }
    items = [AdjudicationItem.model_validate(r) for r in _jsonl(src / ITEMS)]
    report = json.loads((src / REPORT).read_text(encoding="utf-8"))
    toml = tomllib.loads((REPO_ROOT / "km.toml").read_text(encoding="utf-8"))
    for it in items:
        for p in it.pairs:
            if p.link is None:
                raise SystemExit(f"{p.item_id}: no link pack")
            if why := linkpack.why_stale(p.link["built"], toml):
                raise SystemExit(why)
    if check_pairs:
        if bundle is None:
            raise SystemExit(
                "labelled merging pairs need --bundle: they are packed again and must be the same"
            )
        if why := why_not_these(src, bundle, gold, toml):
            raise SystemExit(why)
    link_prompts = linkpack.sent_prompts(toml)
    n = {"main": 0, "canary": 0}
    for it in items:
        n["canary" if it.canary else "main"] += len(it.pairs)
    tmp = out / "_adjudication"
    shutil.rmtree(tmp, ignore_errors=True)
    m = write_pack(
        tmp,
        {
            "pack_id": "pending",
            "suite": "adjudication",
            "version": version,
            "km_sha": km_sha,
            "prompt_shas": {
                name: hashlib.sha256(text.encode("utf-8")).hexdigest()
                for name, text in zip(
                    ("link_first", "link_swapped", "link_containment"), link_prompts, strict=True
                )
                if text
            },
            "source_bundle_sha": report["source_bundle_sha"],
            "deviations": [D["D7"], D["D-link"]],
            "judge": None,
            "budget_output_tokens": report["budget_output_tokens"],
            "calibration": {**cal, "composition": report["kept"]},
            "notes": f"{n['main']} pairs of the former gold pool that today's link stage would ask about, "
            "labelled again by two blind Opus readers and an adjudicator on the link stage's own evidence "
            f"(silver). Canary sub-suite: {n['canary']} synthetic pairs (en/ru), never in the headline.",
        },
        items,
    )
    return _finish(tmp, out, f"kmeval-adjudication-v{version}-{m.items_sha256[:8]}")


def _finish(tmp: Path, out: Path, pack_id: str) -> dict[str, Any]:
    man = json.loads((tmp / "MANIFEST.json").read_text(encoding="utf-8"))
    man["pack_id"] = pack_id
    (tmp / "MANIFEST.json").write_text(json.dumps(man, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    final = out / pack_id
    shutil.rmtree(final, ignore_errors=True)
    tmp.rename(final)
    p = Pack(final)  # re-validate: items sha, item models, canaries
    langs: dict[str, int] = {}
    for it in p.items:
        langs[it.language] = langs.get(it.language, 0) + 1
    return {"pack_id": pack_id, "items": len(p.items), "by_language": langs, "canaries": len(p.canaries)}


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _not_the_pin(km_sha: str) -> str | None:
    """The fingerprint is measured on the km tree of THIS checkout, so it must be the pinned one, unedited."""
    head = _git("rev-parse", "HEAD")
    if len(km_sha) < 7 or not head.startswith(km_sha):
        return f"this checkout is at {head[:12]}, not at the pin {km_sha}"
    if edited := _git("status", "--short", "--untracked-files=no"):
        return f"this checkout has edited files:\n{edited}"
    return None


def _changed(old: str, new: str, files: Sequence[str]) -> list[str]:
    """Which of the files behind a suite changed between two pins."""
    try:
        return _git("diff", "--name-only", old, new, "--", *sorted(set(files))).splitlines()
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"cannot compare {old} with {new}: {e.stderr.strip()}") from e


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.publish")
    ap.add_argument("--km-sha", required=True)
    ap.add_argument(
        "--version", required=True, type=int, help="raised by one at every re-pin (v1 = 363fe5dac522)"
    )
    ap.add_argument("--gold", type=Path, default=GOLD)
    ap.add_argument("--out", type=Path, required=True, help="a new directory outside the repository")
    ap.add_argument(
        "--calibration", type=Path, help="JSON {suite: calibration block}; a kept pack keeps its own block"
    )
    ap.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="SUITE=PACK_DIR",
        help="keep this installed pack (a copy of the server's directory) if the suite is unchanged",
    )
    ap.add_argument("--read", help="who read the changed files behind the kept packs, and what was found")
    ap.add_argument(
        "--bundle",
        type=Path,
        help="with labelled merging pairs only: the frozen source bundle (and a km_test database)",
    )
    a = ap.parse_args(argv)
    if why := _not_the_pin(a.km_sha):
        raise SystemExit(why)
    cal = json.loads(a.calibration.read_text(encoding="utf-8")) if a.calibration else None
    keep = {k: Path(v) for k, _eq, v in (x.partition("=") for x in a.keep)}
    with contextlib.redirect_stdout(sys.stderr):  # the runner's log lines; stdout is the result alone
        res = publish(
            a.km_sha,
            a.out,
            version=a.version,
            gold=a.gold,
            calibration=cal,
            keep=keep,
            bundle=a.bundle,
            read=a.read,
        )
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
