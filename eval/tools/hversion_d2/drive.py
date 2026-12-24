"""Run ONE arm of the H-VERSION D2 before/after comparison ONCE (owner R-142-120; OI-303 D2 (a)).

    python eval/tools/hversion_d2/drive.py --arm B|C --run 1|2 --run-root <abs dir> [--fanout-k <K>] \
        [--gold-root eval/gold] [--target-file <local-only jsonl>] [--rehearse]

* ``B`` = ``prompts/extractor/v1.3-fa.md`` (the Farsi-only arm: the composed prompt WITHOUT the D2 sentence), through
  the live extraction adapter's arm seam (``set_extractor_prompt_path``: rendered by the production renderer);
* ``C`` = the deployed ``prompts/extractor/v1.md`` (Farsi + D2) through the SAME seam, so the arms differ by the file
  only; the driver refuses unless C's seam render equals the production loader's render.

Both arms go through ``km.evalx.adapters_live_claims.LiveExtractionClaimAdapter`` -> the production
``km.claims.extract.extract_chunks`` -> ``km.common.llm`` -> km-dispatch -> the LiteLLM gateway (PLANE.05; no
host-direct call, PLANE.10). The request is the candidate tree's own (``_extract_extra_body``: guided JSON per km.toml,
repetition detection, the cache bust, thinking stated OFF — OI-798); the driver REFUSES (exit 2, nothing spent) when
that body does not state ``enable_thinking: false``. The width is ``passrecall.drive.resolve_extract_width`` (the
reused OI-793 resolver: ``campaign.resolve_width`` over the configured extract aliases = the SUM of the dispatcher's own
per-engine caps, PLANE.02/13; ``--fanout-k`` may LOWER it and is refused above it; a width below 2 is refused — never a
serial driver on a live engine). Items fan out through the eval runner's own ``_predictions``
(``km.common.fanout.run_fanout``; admission stays at the dispatcher's /acquire, PLANE.06).

Identity (PLANE.24): the gateway's route for every ``[extraction].endpoints`` alias (``gateway_alias_routes``: the
api_base and the upstream served name, PLANE.07) is read at the run's start and end and both are written to the header;
the scorer VOIDS a run whose two reads differ or whose reads differ from the other runs'. It is a gateway read only
(the engine's own fields are the P-ING sitting's serve acceptance IDENTITY leg, run before this kit).

Output (LANE.09: model output is text-bearing): ``<run-root>/local-only/<arm><run>.json`` = ``{"header": ...,
"preds": {gold item id: prediction}, "target": {target id: prediction}}``. Nothing else is written; no DB is opened.
``--rehearse`` swaps the live adapter for the stub (``stub-perfect``) and writes ``<arm><run>.rehearse.json`` with
``adapter_kind = "stub"`` — the scorer refuses it as a reading (EVAL.25); it proves the plumbing at zero model cost.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
#: Both arms go through the SAME seam (set_extractor_prompt_path), so they differ by the file only; C's render through
#: the seam is asserted equal to the production loader's render (drive() refuses otherwise).
ARM_FILES = {
    "B": REPO / "prompts" / "extractor" / "v1.3-fa.md",
    "C": REPO / "prompts" / "extractor" / "v1.md",
}
EXIT_REFUSE = 2


class Refusal(Exception):
    pass


class CeilingReached(Exception):
    """The run's generation-call ceiling was reached: nothing past it is sent (review m8)."""


#: Worst case per item (review m8): the call, the D-IMPL-13 doubled re-send of an empty length-cut answer, the schema
#: repair, and a context-overflow bisect. The default ceiling is this x the items of the run.
CALLS_PER_ITEM_MAX = 4


class CallCeiling:
    """A delegating wrapper around the adapter's LLM client that counts generations and REFUSES past ``ceiling``.
    It forwards the caller's arguments unchanged (the extract call states its own thinking flag, OI-798)."""

    def __init__(self, inner: Any, *, ceiling: int) -> None:
        self._inner = inner
        self.ceiling = int(ceiling)
        self.calls = 0
        self._lock = threading.Lock()

    def generate_verbose(self, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            if self.calls >= self.ceiling:
                raise CeilingReached(
                    f"the run reached its call ceiling ({self.ceiling}); nothing more is sent"
                )
            self.calls += 1
        return self._inner.generate_verbose(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def thinking_state(body: dict[str, Any]) -> str:
    ctk = body.get("chat_template_kwargs")
    if not isinstance(ctk, dict) or "enable_thinking" not in ctk:
        return "absent"
    return "true" if ctk["enable_thinking"] else "false"


def candidate_thinking_state(toml: dict[str, Any]) -> str:
    """The thinking setting the candidate tree's extract body states (OI-798), read off the real body builder."""
    from km.claims.extract import _ext_cfg, _extract_extra_body

    return thinking_state(_extract_extra_body(_ext_cfg(toml)))


def rendered_sha(arm: str, toml: dict[str, Any]) -> str:
    from km.claims.prompt import render_extractor_prompt

    text = render_extractor_prompt(toml, path=ARM_FILES[arm])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def loader_sha(toml: dict[str, Any]) -> str:
    """The production loader's render (path None), for the C-arm equality check."""
    from km.claims.prompt import render_extractor_prompt

    return hashlib.sha256(render_extractor_prompt(toml).encode("utf-8")).hexdigest()


def resolve_width(toml: dict[str, Any], requested: int | None) -> int:
    """The reused OI-793 width resolver (eval/tools/passrecall/drive.py): the sum of the dispatcher's own caps over the
    configured extract aliases; ``requested`` may lower it and raises ``ValueError`` above it."""
    from passrecall.drive import resolve_extract_width

    return int(resolve_extract_width(toml, requested).k)


def read_identity(cfg: Any, aliases: list[str]) -> dict[str, Any]:
    from km.common.serving import gateway_alias_routes

    routes = gateway_alias_routes(cfg.llm_base_url, cfg.llm_api_key, timeout_s=8.0)
    return {
        a: (
            {"api_base": routes[a].api_base, "served_name": routes[a].served_name}
            if a in routes
            else None
        )
        for a in sorted(aliases)
    }


def load_target(path: Path | None) -> list[Any]:
    """The TARGET set: chunks without gold (``{"id", "text", "language", "source_type"}`` per line, local-only)."""
    from km.common.jsonl import jsonl_lines
    from km.evalx.goldset import ExtractionPassage

    if path is None:
        return []
    out = []
    # OI-740: split on "\n" only (a raw U+2028 / U+0085 inside a text value would cut a row under splitlines())
    for line in jsonl_lines(path.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        r = json.loads(line)
        out.append(
            ExtractionPassage(
                id=str(r["id"]),
                text=str(r["text"]),
                doc="target",
                doc_char_start=0,
                source_type=str(r.get("source_type") or "techdoc"),
                language=r["language"],
                entities=[],
                relations=[],
                claims=[],
            )
        )
    return out


def drive(
    *,
    arm: str,
    run: int,
    fanout_k: int | None,
    run_root: Path,
    gold_root: Path,
    target_file: Path | None,
    rehearse: bool,
    load_config: Callable[[], Any] | None = None,
    make_adapter: Callable[..., Any] | None = None,
    identity: Callable[[Any, list[str]], dict[str, Any]] | None = None,
    resolve: Callable[[dict[str, Any], int | None], int] | None = None,
    call_ceiling: int | None = None,
) -> Path:
    from km.evalx import runner
    from km.evalx.adapters import get_adapter
    from km.evalx.goldset import GoldSuite, load_suite

    if arm not in ARM_FILES or run not in (1, 2):
        raise Refusal(f"--arm {arm!r} --run {run!r}: B|C and 1|2")
    if not run_root.is_absolute():
        raise Refusal("--run-root must be absolute (resolved before any cd)")
    if load_config is None:
        from km.common.config import load_config as _load_config

        load_config = _load_config
    cfg = load_config()
    toml = cfg.toml
    if rendered_sha("C", toml) != loader_sha(toml):
        raise Refusal(
            "arm C's render through the seam is not the production loader's render (wrong v1.md?)"
        )
    think = candidate_thinking_state(toml)
    if think != "false":
        raise Refusal(
            f"the candidate's extract body states thinking {think!r}, not 'false' (OI-798; wrong tree?)"
        )
    aliases = list((toml.get("extraction") or {}).get("endpoints") or [])
    if not aliases and not rehearse:
        raise Refusal("[extraction].endpoints is empty")
    identity = identity or read_identity
    width = 1  # the stub adapter is not fanout_safe (a plumbing proof only)
    if not rehearse:
        try:
            width = (resolve or resolve_width)(toml, fanout_k)
        except ValueError as exc:
            raise Refusal(str(exc)) from exc
        if width < 2:
            raise Refusal(
                f"width {width}: a serial driver on a live engine is a defect (PLANE.13, OI-390)"
            )
    out_dir = run_root / "local-only"
    out_dir.mkdir(parents=True, exist_ok=True)
    suite = load_suite(gold_root, "extraction")
    adapter_name = "stub-perfect" if rehearse else "live"
    adapter = (make_adapter or get_adapter)("extraction", adapter_name, gold=suite)
    prompt_stamp = None
    if hasattr(adapter, "set_extractor_prompt_path"):
        prompt_stamp = adapter.set_extractor_prompt_path(ARM_FILES[arm])
    elif not rehearse:
        raise Refusal(f"the {adapter_name!r} adapter has no prompt seam: arm {arm} cannot be set")
    target_items = load_target(target_file)
    ceiling = None
    if not rehearse:
        inner = getattr(adapter, "llm", None) or getattr(adapter, "_llm", None)
        if inner is None:
            raise Refusal(
                "the adapter exposes no LLM client to cap (review m8: no run without a call ceiling)"
            )
        ceiling = CallCeiling(
            inner,
            ceiling=call_ceiling or CALLS_PER_ITEM_MAX * (len(suite.items) + len(target_items)),
        )
        adapter._llm = ceiling
    id_start = identity(cfg, aliases) if not rehearse else {"rehearse": True}
    started = datetime.now(UTC).isoformat()
    fan: dict[str, object] = {}
    preds = runner._predictions(
        "extraction",
        adapter,
        suite,
        suite_dir=gold_root / "extraction",
        k=10,
        fanout_k=width,
        fanout_out=fan,
    )
    tpreds: dict[str, Any] = {}
    if target_items:
        tsuite = GoldSuite(manifest=suite.manifest, items=target_items)
        tpreds = runner._predictions(
            "extraction", adapter, tsuite, suite_dir=gold_root / "extraction", k=10, fanout_k=width
        )
    id_end = identity(cfg, aliases) if not rehearse else {"rehearse": True}
    info = getattr(adapter, "info", None)
    header = {
        "arm": arm,
        "run": run,
        "adapter_kind": getattr(info, "kind", "unknown"),
        "adapter_name": getattr(info, "name", adapter_name),
        "rendered_sha256": rendered_sha(arm, toml),
        "prompt_stamp": prompt_stamp,
        "thinking": think,
        "extractor_version": (toml.get("extraction") or {}).get("extractor_version"),
        "gold_content_hash": suite.manifest.content_hash,
        "fanout": {
            k: v for k, v in fan.items() if isinstance(v, str | int | float | bool | type(None))
        },
        "identity_start": id_start,
        "identity_end": id_end,
        "started": started,
        "ended": datetime.now(UTC).isoformat(),
        "errors": 0,
        # ING.16: extract_chunks' own counters (the live adapter sums them); the scorer reads truncation_failures as
        # the PLANE-fault count and refuses a run above PLANE_FAULT_MAX of its items (NO READING, never missing claims)
        "extract_counters": (
            dict(sorted(adapter.extract_counters.items()))
            if hasattr(adapter, "extract_counters")
            else None
        ),
        "truncations_by_item": dict(sorted(getattr(adapter, "truncations_by_item", {}).items())),
        "items": len(preds) + len(tpreds),
        "calls": {"made": ceiling.calls, "ceiling": ceiling.ceiling}
        if ceiling is not None
        else None,
        "target_languages": {t.id: t.language for t in target_items},
    }
    body = {
        "header": header,
        "preds": {k: v.model_dump(mode="json") for k, v in sorted(preds.items())},
        "target": {k: v.model_dump(mode="json") for k, v in sorted(tpreds.items())},
    }
    path = out_dir / f"{arm}{run}{'.rehearse' if rehearse else ''}.json"
    path.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="One arm, one run of the H-VERSION D2 comparison (R-142-120)."
    )
    ap.add_argument("--arm", required=True, choices=sorted(ARM_FILES))
    ap.add_argument("--run", required=True, type=int, choices=(1, 2))
    ap.add_argument(
        "--fanout-k", type=int, default=None, help="LOWER the resolved width (never above it)"
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--gold-root", type=Path, default=REPO / "eval" / "gold")
    ap.add_argument("--target-file", type=Path, default=None)
    ap.add_argument("--rehearse", action="store_true")
    ap.add_argument(
        "--call-ceiling",
        type=int,
        default=None,
        help=f"hard cap on generations (default {CALLS_PER_ITEM_MAX} x items)",
    )
    a = ap.parse_args(argv)
    try:
        path = drive(
            arm=a.arm,
            run=a.run,
            fanout_k=a.fanout_k,
            run_root=a.run_root,
            gold_root=a.gold_root,
            target_file=a.target_file,
            rehearse=a.rehearse,
            call_ceiling=a.call_ceiling,
        )
    except CeilingReached as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        return EXIT_REFUSE
    except Refusal as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return EXIT_REFUSE
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
