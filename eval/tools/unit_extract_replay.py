"""D-378: offline BYTE-PARITY replay — production's unit-indexed mode against the pilot's R5-ae / R5-ae2 arm code.

No model call, no database. Both sides run the SAME document against the SAME deterministic stub client
(:class:`RecordingStub`: the answer is a pure function of the request bytes, so equal requests give equal answers and
the two trajectories stay together exactly as long as the requests do). Every request the client receives — the
innermost ``generate_verbose`` kwargs (messages, model, max_tokens, temperature, extra_body, read_timeout_s,
max_retry_tokens) — is serialised as JSON WITHOUT key sorting (key order is request bytes) and hashed; the two sides'
request MULTISETS must be equal (the fan-out makes the arrival order nondeterministic). The stored graph (entity and
relation keys per chunk with a payload) and the stored claims (claim_id per chunk) are compared too.

    # 1. the pilot side, in a process whose ``km`` is the BASE tree (main at the pilot's fork, unmodified) and whose
    #    ``extract_pilot`` is the pilot branch's (7eca01d31):
    PYTHONPATH=<base>/src:<pilot>/eval/tools:<this tree>/eval/tools \\
        python -m unit_extract_replay pilot --arm R5-ae --item-json <item.json> --pilot-prompts <pilot prompts dir> \\
        --out <a.json>
    # 2. the production side, in this tree:
    PYTHONPATH=<this tree>/src:<this tree>/eval/tools python -m unit_extract_replay prod --arm R5-ae \\
        --item-json <item.json> --out <b.json>
    # 3. compare (exit 1 on any difference):
    python -m unit_extract_replay compare <a.json> <b.json>

``--item-json`` is one ``passrecall.pack.PackItem`` as JSON (TEXT-BEARING for a real unit: keep it, and the full
request dumps ``--dump-requests`` writes, under ``local-only/``). The ``a.json`` / ``b.json`` summaries are text-free
(hashes, sizes, schema names, counts, claim ids, and the graph keys' sha256 — never a surface).
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import importlib
import json
import re
import sys
import threading
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: the stub's fault triggers (synthetic units only): a multi-chunk request holding a chunk with this text truncates
TRUNCATE_TRIGGER = "TRUNCATE-ME"
RELFAIL_TRIGGER = "RELFAIL"
ARMS = {"R5-ae": "known_subjects", "R5-ae2": "every_known_subject"}

_CHUNK_BLOCK = re.compile(
    r'<chunk id="([^"]+)" language="[^"]*" section="[^"]*">(.*?)</chunk>', re.S
)
_KNOWN = re.compile(r'<known_subjects chunk="([^"]+)">(.*?)</known_subjects>', re.S)
_MARK = re.compile(r"\[\[u(\d+)\]\] ")
_WORD = re.compile(r"[^\W_][\w.\-]*", re.U)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _schema_name(extra_body: Mapping[str, Any] | None) -> str | None:
    rf = (extra_body or {}).get("response_format")
    if not isinstance(rf, Mapping):
        return None
    return (rf.get("json_schema") or {}).get("name")


def _units_of_block(body: str) -> dict[int, str]:
    """unit index -> the unit's text as numbered in the request (marker removed)."""
    parts = _MARK.split(body)
    out: dict[int, str] = {}
    for i in range(1, len(parts) - 1, 2):
        out[int(parts[i])] = parts[i + 1]
    return out


def _claim(unit_text: str) -> dict[str, Any] | None:
    words = _WORD.findall(unit_text)
    if len(words) < 2:
        return None
    return {
        "entity_surface": words[0],
        "attribute_surface": words[1],
        "attribute_hint": "new",
        "value_type": "text",
        "value_raw": " ".join(words[1:4]),
        "value_norm": None,
        "modality": "specification",
        "polarity": "affirms",
        "scope": {},
        "source_confidence": "asserted",
        "extraction_conf": 0.9,
    }


def answer(req: Mapping[str, Any]) -> tuple[str, str, str | None]:
    """The stub's deterministic answer to one request: (text, finish_reason, stop_reason)."""
    name = _schema_name(req.get("extra_body"))
    user = next((m["content"] for m in req["messages"] if m.get("role") == "user"), "")
    blocks = _CHUNK_BLOCK.findall(user)
    if name == "d334_unit_extract":
        if len(blocks) > 1 and any(TRUNCATE_TRIGGER in b for _, b in blocks):
            return '{"chunks": {"', "length", None
        chunks: dict[str, Any] = {}
        for cid, body in blocks:
            units = _units_of_block(body)
            words = _WORD.findall(_MARK.sub("", body))
            ents = (
                [
                    {
                        "surface": words[0],
                        "entity_class": "instance",
                        "type_guess": "thing",
                        "identifiers": {},
                    }
                ]
                if words
                else []
            )
            rels = (
                [
                    {
                        "subj_surface": words[0],
                        "predicate": "uses",
                        "obj_surface": words[1],
                        "quote": f"{words[0]}",
                    }
                ]
                if len(words) > 1
                else []
            )
            entry: dict[str, Any] = {"entities": ents, "relations": rels}
            for k in sorted(units):
                c = _claim(units[k])
                entry[f"u{k}"] = {"verdict": "fact" if c else "none", "claims": [c] if c else []}
            chunks[cid] = entry
        return json.dumps({"chunks": chunks}, ensure_ascii=False), "stop", None
    if name == "km_pilot_relstep":
        if len(blocks) > 1 and any(RELFAIL_TRIGGER in b for _, b in blocks):
            return '{"chunks": {', "length", None
        known = dict(_KNOWN.findall(user))
        chunks = {}
        for cid, body in blocks:
            subj = [s for s in (known.get(cid) or "").split("; ") if s]
            words = _WORD.findall(body)
            ents = [
                {
                    "surface": s,
                    "entity_class": "concept",
                    "type_guess": "subject",
                    "identifiers": {},
                }
                for s in subj
            ]
            if len(words) > 2:
                ents.append(
                    {
                        "surface": words[2],
                        "entity_class": "instance",
                        "type_guess": "other",
                        "identifiers": {},
                    }
                )
            rels = (
                [
                    {
                        "subj_surface": words[1],
                        "predicate": "part_of",
                        "obj_surface": words[2],
                        "quote": words[1],
                    }
                ]
                if len(words) > 2
                else []
            )
            chunks[cid] = {"entities": ents, "relations": rels}
        return json.dumps({"chunks": chunks}, ensure_ascii=False), "stop", None
    # the support judge (or anything else): a deterministic non-answer
    return "{}", "stop", None


class RecordingStub:
    """A thread-safe ExtractorLLM stand-in: records every request's bytes and answers with :func:`answer`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests: list[str] = []
        self.last_endpoint: str | None = None
        self.last_usage: dict[str, Any] | None = None

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
        temperature: float,
        extra_body: Mapping[str, Any] | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> tuple[str, str | None, str | None]:
        req = {
            "messages": messages,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "extra_body": extra_body,
            "read_timeout_s": read_timeout_s,
            "max_retry_tokens": max_retry_tokens,
        }
        blob = json.dumps(req, ensure_ascii=False)
        with self._lock:
            self.requests.append(blob)
        return answer(json.loads(blob))


def _summary(stub: RecordingStub, payloads: Mapping[str, Any]) -> dict[str, Any]:
    reqs = []
    for blob in stub.requests:
        r = json.loads(blob)
        reqs.append(
            {
                "sha256": _sha(blob),
                "chars": len(blob),
                "schema": _schema_name(r.get("extra_body")),
                "max_tokens": r.get("max_tokens"),
                "n_chunks": len(
                    _CHUNK_BLOCK.findall(
                        next((m["content"] for m in r["messages"] if m.get("role") == "user"), "")
                    )
                ),
                "system_sha256": _sha(r["messages"][0]["content"]) if r["messages"] else None,
            }
        )
    reqs.sort(key=lambda x: x["sha256"])
    graph: dict[str, Any] = {}
    for cid in sorted(payloads):
        p = payloads[cid]
        graph[cid] = {
            "claims": sorted(str(c.get("claim_id")) for c in p.get("claims") or []),
            "entities": sorted(
                _sha(
                    json.dumps(
                        [e.get("surface"), e.get("entity_class"), e.get("type_guess")],
                        ensure_ascii=False,
                    )
                )
                for e in p.get("entities") or []
            ),
            "relations": sorted(
                _sha(
                    json.dumps(
                        [
                            r.get("subj_surface"),
                            r.get("predicate"),
                            r.get("obj_surface"),
                            r.get("quote"),
                        ],
                        ensure_ascii=False,
                    )
                )
                for r in p.get("relations") or []
            ),
        }
    return {
        "n_requests": len(reqs),
        "by_schema": dict(Counter(str(r["schema"]) for r in reqs)),
        "requests": reqs,
        "graph": graph,
    }


def _load_item(path: str) -> Any:
    from passrecall.pack import PackItem

    return PackItem.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def run_pilot(arm: str, item: Any, pilot_prompts: Path) -> tuple[RecordingStub, dict[str, Any]]:
    """The pilot's own arm code (extract_pilot.r5.run, as the confirmation ran it) against the stub."""
    # the pilot package lives on branch s142-extract-pilot (not in this tree): imported by name, from the PYTHONPATH
    # the runline gives this process
    AR: Any = importlib.import_module("extract_pilot.arms")
    R5: Any = importlib.import_module("extract_pilot.r5")
    W: Any = importlib.import_module("extract_pilot.wire")
    PilotItem: Any = importlib.import_module("extract_pilot.packs").PilotItem

    from km.claims.prompt import render_extractor_prompt
    from km.common.config import load_config

    cfg = load_config()
    prompts = {
        "R5a": render_extractor_prompt(cfg.toml, path=pilot_prompts / "r5a.md"),
        "RELONLY": render_extractor_prompt(cfg.toml, path=pilot_prompts / "relonly.md"),
        "RELONLY2": render_extractor_prompt(cfg.toml, path=pilot_prompts / "relonly2.md"),
    }
    stub = RecordingStub()
    ledger = W.Ledger(width=64, max_calls=1_000_000)
    pi = PilotItem(pack="replay", language=item.language, item=item, facts=())
    rec: dict[str, Any] = {"arm": arm, "item_id": item.item_id}
    cu = AR.chunk_units(pi)
    rec = R5.run(
        arm, pi, rec, cu, f"{arm}|{item.item_id}#1", cfg, ledger, lambda: stub, prompts, ""
    )
    # the pilot's STORED graph: h_union (claims are steps 1-3's); only chunks the loop gave a payload are compared
    loop = rec["output"].get("payloads") or {}
    stored = {cid: p for cid, p in (rec.get("h_union") or loop).items() if cid in loop}
    return stub, stored


def run_prod(arm: str, item: Any) -> tuple[RecordingStub, dict[str, Any]]:
    """Production's prepare half (passrecall's run_unit_output -> prepare_extract) with the mode ON."""
    from passrecall.capture import run_unit_output

    from km.common.config import load_config

    cfg = load_config()
    toml = copy.deepcopy(cfg.toml)
    toml["extraction"].pop("relation_check", None)  # its own calls, after extraction (OI-1394)
    tbl = toml["extraction"]["unit_indexed"]
    tbl["enabled"] = True
    tbl["relation_step"] = True
    tbl["relation_step_prompt"] = ARMS[arm]
    # ADOPT-XP2A (R-146-47; DESIGN-ADOPT-XP2A T10): the pilot arms ARE Version 2's prompts, so the claims-prompt lever
    # is STATED at the base with its paired stamp (RV-ADOPT m2), never the shipped lever value (DEP.03)
    from km.claims.unit_extract import BASE_PROMPT, PROMPT_STAMPS

    tbl["prompt_variant"] = BASE_PROMPT
    tbl["claim_extractor_version"] = (
        str(tbl["claim_extractor_version"]).split("/", 1)[0] + "/" + PROMPT_STAMPS[BASE_PROMPT]
    )
    stub = RecordingStub()
    out = run_unit_output(item, dataclasses.replace(cfg, toml=toml), stub)
    return stub, out["payloads"]


def _write(out: str, stub: RecordingStub, payloads: Mapping[str, Any], dump: str | None) -> None:
    Path(out).write_text(
        json.dumps(_summary(stub, payloads), indent=1, sort_keys=True), encoding="utf-8"
    )
    if dump:
        Path(dump).write_text("\n".join(sorted(stub.requests)) + "\n", encoding="utf-8")


def compare(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    """Differences between two summaries (empty = byte parity on every request + equal stored graph and claims)."""
    diffs: list[str] = []
    ca = Counter(r["sha256"] for r in a["requests"])
    cb = Counter(r["sha256"] for r in b["requests"])
    if ca != cb:
        only_a = sum((ca - cb).values())
        only_b = sum((cb - ca).values())
        diffs.append(
            f"requests differ: {only_a} only in A, {only_b} only in B (A {sum(ca.values())}, B {sum(cb.values())})"
        )
    if a["graph"] != b["graph"]:
        ks = sorted(set(a["graph"]) | set(b["graph"]))
        bad = [k for k in ks if a["graph"].get(k) != b["graph"].get(k)]
        diffs.append(f"stored graph / claims differ on {len(bad)} of {len(ks)} chunks")
    return diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="unit_extract_replay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pilot", "prod"):
        p = sub.add_parser(name)
        p.add_argument("--arm", choices=sorted(ARMS), required=True)
        p.add_argument("--item-json", required=True)
        p.add_argument("--out", required=True)
        p.add_argument(
            "--dump-requests", default=None, help="TEXT-BEARING: write under local-only/"
        )
        if name == "pilot":
            p.add_argument("--pilot-prompts", required=True)
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    args = ap.parse_args(argv)
    if args.cmd == "compare":
        a = json.loads(Path(args.a).read_text(encoding="utf-8"))
        b = json.loads(Path(args.b).read_text(encoding="utf-8"))
        diffs = compare(a, b)
        print(
            f"A {a['n_requests']} requests {a['by_schema']}; B {b['n_requests']} requests {b['by_schema']}"
        )
        for d in diffs:
            print("DIFF", d)
        print("PARITY" if not diffs else "NO PARITY")
        return 0 if not diffs else 1
    item = _load_item(args.item_json)
    if args.cmd == "pilot":
        stub, payloads = run_pilot(args.arm, item, Path(args.pilot_prompts))
    else:
        stub, payloads = run_prod(args.arm, item)
    _write(args.out, stub, payloads, args.dump_requests)
    print(f"{args.cmd} {args.arm} {item.item_id}: {len(stub.requests)} requests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
