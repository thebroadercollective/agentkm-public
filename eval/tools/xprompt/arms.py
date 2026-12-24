"""The xprompt ARM FILE: what each arm of the prompt test sends, frozen before the first call, and its doors (TASKPLAN-XB2
r2 section 3.1; pattern ``eval/tools/tcfa4/arms.py``; session 146 build B2, task XB2-A).

Two arms, ONE km.toml (the deployed one, read at launch: ``--deployed-toml``):

* ``T``: today's deployed extraction (no prompt variant in the file; the tools send the base by name, "r5a", since
  ADOPT-XP2A D1): the claims-pass and relation-step renders, the claim stamp
  and the guided-schema shas are what PRODUCTION's own functions say under the deployed km.toml
  (``xc2.run.extraction_profile``; ``km.claims.unit_extract.unit_schema`` / ``relstep_schema``);
* ``X``: the prompt variant ``xp1`` (``km.claims.unit_extract_xp1``, dark; selected only by ``prompt_variant``): the
  renders and the schema shas are READ from ``prompts/extractor/xp1-pins.json`` (the pins command's data), the claim
  stamp is the deployed one (the variant does not move it).

Nothing in the file is typed by hand: ``python -m xprompt.arms write`` computes it. The file holds, per arm,
``prompt_variant``, ``claims_rendered_sha256``, ``relation_step_rendered_sha256``, ``guided_schema_sha256`` {unit,
relation_step} on the pins' fixed reference shape (``unit_extract_xp1.REFERENCE_CHUNK_UNITS``), ``schema_names`` (the
guided-JSON names the arm's extraction calls carry: unit, relation step) and ``claim_stamp``; at file level ONLY
``xp1_pins_sha256`` (the deployed km.toml's sha256 and the lane head are a LAUNCH STAMP in run.json, never bytes of
this file: plan m2).

    # write (or re-write) the arm file from the tree and a deployed km.toml (prints every figure):
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.arms write \\
        --deployed-toml /home/user/source/agentkm/km.toml --out eval/tools/xprompt/arms/xp1-arms.json
    # check an arm file under a deployed km.toml (rc 0 ok, 1 problems):
    PYTHONPATH=... .venv/bin/python -m xprompt.arms check --arm-file F --deployed-toml T

API (section 3.1): ``load(path) -> Arms``; ``Arms.check(deployed_toml) -> list[str]`` (empty = each arm's prompts and
schemas, rendered under THAT km.toml by the same functions, hash to the file's values); ``Arms.arm(name)`` ->
``Arm`` (``.prompt_variant``); ``Arms.d3_problems(calls, arm)`` (per call: the system sha AND the schema name).

CANDIDATE ARM FILES (owner R-146-46; DESIGN-XC3 1.3; lane s146-xc3arms): ``write --variant xp2a`` writes
``arms/xp2a-arms.json``: the same two arms, T computed as above and X READ from ``prompts/extractor/xp2a-pins.json``
(the candidate's pins, :mod:`xprompt.xp1_pins` ``write --variant``); the file-level key is
``<variant>_pins_sha256`` (``xp1_pins_sha256`` for xp1, so xp1-arms.json is byte-identical). Arm X of such a file IS
the candidate: every runner and reader takes it exactly as it takes xp1's X (``--arm-file F --arm X``; the side rows
say run / arm X, run.json says ``prompt_variant`` xp2a and the arm file's sha256). ``check`` adds, for a candidate:
its two renders differ from xp1's, and its guided-schema sha256 and schema names EQUAL xp1's (a prompt-only
candidate). ``index`` writes ``arms/xc3-arms-index.json`` (DESIGN-XC3 1.3, the arms list): arm label -> variant, arm
file and its sha256, pins sha256, the two prompt files' sha256; it refuses unless every listed arm file checks clean
and the candidates' renders differ pairwise.

    PYTHONPATH=... .venv/bin/python -m xprompt.arms write --deployed-toml T --variant xp2b
    PYTHONPATH=... .venv/bin/python -m xprompt.arms index --deployed-toml T [--labels A=xp2a,B=xp2b,C=xp2c]

No model call, no DB, no network. Output: hashes and names only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "xp-arms/1"
ARM_NAMES: tuple[str, ...] = ("T", "X")
#: the call classes of ``xc2.run.call_class`` whose system prompt and schema name an arm fixes
CLAIMS, RELSTEP, JUDGE = "claims", "relation_step", "judge"
#: the per-arm keys a file must carry (section 3.1)
ARM_KEYS: tuple[str, ...] = (
    "prompt_variant",
    "claims_rendered_sha256",
    "relation_step_rendered_sha256",
    "guided_schema_sha256",
    "schema_names",
    "claim_stamp",
)
DEFAULT_PATH = Path(__file__).resolve().parent / "arms" / "xp1-arms.json"


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_text(s: str) -> str:
    return sha_bytes(s.encode("utf-8"))


def _schema_sha(o: Any) -> str:
    """sha256 of a guided schema serialised as the request body serialises it (no key sorting): the same rule as
    ``unit_extract_xp1.schema_sha256``."""
    return sha_text(json.dumps(o, ensure_ascii=False))


@dataclass(frozen=True)
class Arm:
    name: str
    prompt_variant: str | None
    claims_rendered_sha256: str
    relation_step_rendered_sha256: str | None
    guided_schema_sha256: dict[str, str]
    #: [unit schema name, relation-step schema name] (the guided-JSON names this arm's extraction calls carry)
    schema_names: tuple[str, ...]
    claim_stamp: str

    @property
    def unit_schema_name(self) -> str:
        return self.schema_names[0]

    @property
    def relation_step_schema_name(self) -> str | None:
        return self.schema_names[1] if len(self.schema_names) > 1 else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "prompt_variant": self.prompt_variant,
            "claims_rendered_sha256": self.claims_rendered_sha256,
            "relation_step_rendered_sha256": self.relation_step_rendered_sha256,
            "guided_schema_sha256": dict(self.guided_schema_sha256),
            "schema_names": list(self.schema_names),
            "claim_stamp": self.claim_stamp,
        }


# ======================================================================================================== computing


def _doc(deployed_toml: Path | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(deployed_toml, Mapping):
        return dict(deployed_toml)
    return tomllib.loads(Path(deployed_toml).read_text(encoding="utf-8"))


def pins_path(variant: str | None = None) -> Path:
    from km.claims import unit_extract_xp1 as xp1

    return Path(xp1.pins_path(variant or xp1.VARIANT))


def pins_key(variant: str) -> str:
    """The arm file's file-level key for arm X's pins: ``<variant>_pins_sha256`` (a name of the variant table)."""
    from km.claims import unit_extract_xp1 as xp1

    if str(variant) not in xp1.VARIANTS:
        raise ValueError(f"arm X's prompt variant {variant!r} is not in the variant table")
    return f"{variant}_pins_sha256"


def compute_arm_t(doc: Mapping[str, Any]) -> Arm:
    """Arm T by PRODUCTION's own functions under ``doc`` (the deployed km.toml, parsed): the base prompts BY NAME
    (``unit_extract.BASE_PROMPT``, "r5a"; ADOPT-XP2A D1), whatever the km.toml's claims-prompt lever says."""
    from xc2.run import extraction_profile

    from km.claims import unit_extract as ue
    from km.claims import unit_extract_xp1 as xp1
    from km.claims.prompt import load_extractor_output_schema

    prof = extraction_profile(doc, ue.BASE_PROMPT)
    if not prof["unit_indexed"]:
        raise ValueError(
            "arm T: the deployed km.toml does not run the unit-indexed mode (the variant is of that mode)"
        )
    ref = xp1.REFERENCE_CHUNK_UNITS
    return Arm(
        name="T",
        prompt_variant=None,
        claims_rendered_sha256=str(prof["claims_prompt_sha256"]),
        relation_step_rendered_sha256=prof["relation_step_prompt_sha256"],
        guided_schema_sha256={
            "unit": _schema_sha(ue.unit_schema(ref, load_extractor_output_schema())),
            "relation_step": _schema_sha(ue.relstep_schema([c for c, _ in ref])),
        },
        schema_names=(ue.UNIT_SCHEMA_NAME, ue.RELSTEP_SCHEMA_NAME),
        claim_stamp=str(prof["claim_stamp"]),
    )


def compute_arm_x(doc: Mapping[str, Any], variant: str | None = None) -> Arm:
    """Arm X READ from the pins file of ``variant`` (xp1 by default; a candidate, R-146-46) (renders, schema shas);
    the claim stamp is the deployed km.toml's."""
    from km.claims import unit_extract_xp1 as xp1

    v = xp1.check_variant(variant or xp1.VARIANT)
    assert v is not None
    pins = xp1.load_pins(variant=v)
    if pins.get("variant") != v:
        raise ValueError(
            f"{xp1.pins_path(v).name} names variant {pins.get('variant')!r}, not {v!r}"
        )
    return Arm(
        name="X",
        prompt_variant=str(pins["variant"]),
        claims_rendered_sha256=str(pins["prompts"]["unit"]["rendered_sha256"]),
        relation_step_rendered_sha256=str(pins["prompts"]["relation_step"]["rendered_sha256"]),
        guided_schema_sha256={
            "unit": str(pins["schema_sha256"]["unit"]),
            "relation_step": str(pins["schema_sha256"]["relation_step"]),
        },
        schema_names=(xp1.UNIT_SCHEMA_NAME, xp1.RELSTEP_SCHEMA_NAME),
        claim_stamp=_claim_stamp(doc),
    )


def _claim_stamp(doc: Mapping[str, Any]) -> str:
    """The deployed claim stamp by the stage's own [extraction] reader (no render: arm X's reading must not hang on
    arm T's prompt)."""
    from km.claims import extract as ex

    return str(ex._ext_cfg(dict(doc))["extractor_version"])


def render_now(doc: Mapping[str, Any], name: str, variant: str | None = None) -> Arm:
    """What THIS tree renders now for arm ``name`` under ``doc``, by the arm's own functions: T as
    :func:`compute_arm_t`; X (prompt variant ``variant``, xp1 by default) by the variant's renderer
    (``unit_extract_xp1.render_unchecked``: no pin check, so a moved render is SEEN, not refused) and the variant's
    schema builders (``schema_sha256``)."""
    if name == "T":
        return compute_arm_t(doc)
    from km.claims import extract as ex
    from km.claims import unit_extract as ue
    from km.claims import unit_extract_xp1 as xp1

    if ue.unit_mode(ex._ext_cfg(dict(doc))) is None:
        raise ValueError(
            "arm X: the km.toml does not run the unit-indexed mode (the variant refuses at run time)"
        )
    v = variant or xp1.VARIANT
    try:
        xp1.check_variant(v)
    except ValueError as exc:
        raise ValueError(f"arm X: {exc}") from exc
    shas = xp1.schema_sha256()
    return Arm(
        name="X",
        prompt_variant=v,
        claims_rendered_sha256=sha_text(xp1.render_unchecked(dict(doc), "unit", v)),
        relation_step_rendered_sha256=sha_text(xp1.render_unchecked(dict(doc), "relation_step", v)),
        guided_schema_sha256={"unit": shas["unit"], "relation_step": shas["relation_step"]},
        schema_names=(xp1.UNIT_SCHEMA_NAME, xp1.RELSTEP_SCHEMA_NAME),
        claim_stamp=_claim_stamp(doc),
    )


def build(deployed_toml: Path | Mapping[str, Any], variant: str | None = None) -> dict[str, Any]:
    """The arm file's document (schema xp-arms/1) for ``deployed_toml``; arm X is ``variant`` (xp1 by default; a
    candidate, R-146-46)."""
    from km.claims import unit_extract_xp1 as xp1

    v = variant or xp1.VARIANT
    doc = _doc(deployed_toml)
    t, x = compute_arm_t(doc), compute_arm_x(doc, v)
    written_by = (
        "python -m xprompt.arms write (TASKPLAN-XB2 3.1: arm T by production's own functions under the "
        f"deployed km.toml; arm X read from prompts/extractor/{pins_path(v).name}; nothing typed by hand)"
    )
    if v != xp1.VARIANT:
        written_by += f" [candidate {v}, owner R-146-46: arm X of this file is the candidate]"
    return {
        "schema": SCHEMA,
        "written_by": written_by,
        pins_key(v): sha_bytes(pins_path(v).read_bytes()),
        "arms": {"T": t.as_dict(), "X": x.as_dict()},
    }


def default_out(variant: str | None) -> Path:
    """xp1: :data:`DEFAULT_PATH`; a candidate: ``arms/<variant>-arms.json`` beside it."""
    from km.claims import unit_extract_xp1 as xp1

    v = variant or xp1.VARIANT
    return DEFAULT_PATH if v == xp1.VARIANT else DEFAULT_PATH.parent / f"{v}-arms.json"


# ======================================================================================================== the file


@dataclass(frozen=True)
class Arms:
    path: Path
    sha256: str
    #: the file-level ``<variant>_pins_sha256`` of arm X's variant (``xp1_pins_sha256`` for xp1)
    pins_sha256: str
    arms: dict[str, Arm]

    @property
    def xp1_pins_sha256(self) -> str:
        """The name of :attr:`pins_sha256` before candidate files (an xp1 arm file's key)."""
        return self.pins_sha256

    @property
    def variant(self) -> str:
        """Arm X's prompt variant (xp1, or a candidate)."""
        return str(self.arms["X"].prompt_variant)

    def arm(self, name: str) -> Arm:
        if name not in self.arms:
            raise KeyError(f"arm file {self.path}: no arm {name!r} (arms {sorted(self.arms)})")
        return self.arms[name]

    def other(self, name: str) -> Arm:
        (o,) = [a for n, a in self.arms.items() if n != name]
        return o

    def check(self, deployed_toml: Path | Mapping[str, Any]) -> list[str]:
        """Problems (empty = ok): each arm's prompts and schemas, rendered under ``deployed_toml`` by the arm's own
        functions, hash to the file's values; the pins file is the one the arm file was written from; the two arms
        differ in both renders and both schema names (a no-op X would read 'no difference' by construction)."""
        from km.claims import unit_extract_xp1 as xp1

        out: list[str] = []
        try:
            doc = _doc(deployed_toml)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return [f"the deployed km.toml cannot be read: {exc}"]
        v = self.variant
        try:
            pins_sha = sha_bytes(pins_path(v).read_bytes())
        except OSError as exc:
            return [f"{pins_key(v)}: the pins file cannot be read: {exc}"]
        if pins_sha != self.pins_sha256:
            out.append(
                f"{pins_key(v)}: file {self.pins_sha256[:12]} now {pins_sha[:12]} (the pins moved)"
            )
        for name, arm in sorted(self.arms.items()):
            try:
                now = render_now(doc, name, arm.prompt_variant if name == "X" else None)
            except ValueError as exc:
                out.append(f"arm {name}: production refuses to render it under this km.toml: {exc}")
                continue
            for key in ARM_KEYS:
                have, want = getattr(arm, key), getattr(now, key)
                if have != want:
                    out.append(f"arm {name} {key}: file {have!r} now {want!r}")
        if set(self.arms) == set(ARM_NAMES):
            t, x = self.arms["T"], self.arms["X"]
            if t.claims_rendered_sha256 == x.claims_rendered_sha256:
                out.append("arms T and X render the same claims prompt (a vacuous comparison)")
            if t.relation_step_rendered_sha256 == x.relation_step_rendered_sha256:
                out.append(
                    "arms T and X render the same relation-step prompt (a vacuous comparison)"
                )
            if set(t.schema_names) & set(x.schema_names):
                out.append(
                    f"arms T and X share a schema name {sorted(set(t.schema_names) & set(x.schema_names))}"
                )
            if v != xp1.VARIANT:
                out += candidate_problems(x)
        return out

    def d3_problems(self, calls: Sequence[Mapping[str, Any]], arm: str | Arm) -> list[str]:
        """Per call (rows of ``xc2.run.RecordingLLM``: class, unit, system_sha256, schema_name): a claims call must
        carry the arm's claims render AND its unit schema name, a relation-step call the arm's relation-step render AND
        its relation-step schema name; a call of any class that carries the OTHER arm's system prompt or schema name,
        or a call of an unknown class, is a problem (the run is VOID)."""
        a = self.arm(arm) if isinstance(arm, str) else arm
        o = self.other(a.name)
        other_sha = {o.claims_rendered_sha256, o.relation_step_rendered_sha256} - {None}
        other_names = set(o.schema_names)
        out: list[str] = []
        for c in calls:
            cls, unit = c.get("class"), c.get("unit")
            sha, name = c.get("system_sha256"), c.get("schema_name")
            if cls not in (CLAIMS, RELSTEP, JUDGE):
                out.append(
                    f"call of unknown class {cls!r} (unit {unit!r}): the arm door cannot read it"
                )
                continue
            if sha in other_sha:
                out.append(
                    f"{cls} call {unit}: carries arm {o.name}'s system prompt {str(sha)[:12]}"
                )
            if name in other_names:
                out.append(f"{cls} call {unit}: carries arm {o.name}'s schema name {name!r}")
            if cls == CLAIMS:
                if sha != a.claims_rendered_sha256:
                    out.append(
                        f"claims call {unit}: system sha {str(sha)[:12]} is not arm {a.name}'s render"
                    )
                if name != a.unit_schema_name:
                    out.append(
                        f"claims call {unit}: schema name {name!r} is not arm {a.name}'s {a.unit_schema_name!r}"
                    )
            elif cls == RELSTEP:
                if sha != a.relation_step_rendered_sha256:
                    out.append(
                        f"relation-step call {unit}: system sha {str(sha)[:12]} is not arm {a.name}'s render"
                    )
                if name != a.relation_step_schema_name:
                    out.append(
                        f"relation-step call {unit}: schema name {name!r} is not arm {a.name}'s "
                        f"{a.relation_step_schema_name!r}"
                    )
        return out


def candidate_problems(x: Arm) -> list[str]:
    """DESIGN-XC3 1.3's doors on a candidate's arm X against xp1's pins: both renders differ from xp1's (else a
    vacuous candidate); the guided-schema sha256 and the schema names equal xp1's (a prompt-only candidate)."""
    from km.claims import unit_extract_xp1 as xp1

    try:
        base = xp1.load_pins()
    except (OSError, ValueError) as exc:
        return [f"xp1's pins cannot be read for the candidate doors: {exc}"]
    out: list[str] = []
    for key, have in (
        ("unit", x.claims_rendered_sha256),
        ("relation_step", x.relation_step_rendered_sha256),
    ):
        if have == base["prompts"][key]["rendered_sha256"]:
            out.append(
                f"arm X ({x.prompt_variant}) renders xp1's {key} prompt (a vacuous candidate)"
            )
    if x.guided_schema_sha256 != dict(base["schema_sha256"]):
        out.append(
            f"arm X ({x.prompt_variant}) guided_schema_sha256 is not xp1's (a prompt-only candidate)"
        )
    if x.schema_names != (xp1.UNIT_SCHEMA_NAME, xp1.RELSTEP_SCHEMA_NAME):
        out.append(f"arm X ({x.prompt_variant}) schema_names {list(x.schema_names)} are not xp1's")
    return out


INDEX_PATH = DEFAULT_PATH.parent / "xc3-arms-index.json"
INDEX_SCHEMA = "xp-arms-index/1"
#: DESIGN-XC3 0.1 / 0.3: the arm labels of the candidates
DEFAULT_LABELS = {"A": "xp2a", "B": "xp2b", "C": "xp2c"}


def build_index(
    deployed_toml: Path | Mapping[str, Any], labels: Mapping[str, str]
) -> dict[str, Any]:
    """The arms list (DESIGN-XC3 1.3): per label the candidate's arm file (``default_out``) checked under
    ``deployed_toml``, its sha256, its pins sha256 and its two prompt files' sha256; refuses (ValueError) a problem,
    a missing file, or two candidates that share a render."""
    from km.claims import unit_extract_xp1 as xp1

    arms_out: dict[str, Any] = {}
    renders: dict[str, list[str]] = {}
    for label, variant in sorted(labels.items()):
        path = default_out(variant)
        a = load(path)
        if a.variant != variant:
            raise ValueError(f"{path.name}: arm X is {a.variant!r}, not {variant!r}")
        problems = a.check(deployed_toml)
        if problems:
            raise ValueError(f"{path.name}: " + "; ".join(problems[:5]))
        x = a.arm("X")
        pins = xp1.load_pins(variant=variant)
        for r in (x.claims_rendered_sha256, x.relation_step_rendered_sha256):
            renders.setdefault(str(r), []).append(label)
        arms_out[label] = {
            "variant": variant,
            "arm_file": f"eval/tools/xprompt/arms/{path.name}",
            "arm_file_sha256": a.sha256,
            "pins_file": f"prompts/extractor/{xp1.pins_path(variant).name}",
            "pins_sha256": a.pins_sha256,
            "prompt_files_sha256": {
                k: pins["prompts"][k]["file_sha256"] for k in ("unit", "relation_step")
            },
            "claims_rendered_sha256": x.claims_rendered_sha256,
            "relation_step_rendered_sha256": x.relation_step_rendered_sha256,
        }
    shared = {r[:12]: ls for r, ls in renders.items() if len(ls) > 1}
    if shared:
        raise ValueError(f"candidates share a render {shared}")
    return {
        "schema": INDEX_SCHEMA,
        "written_by": "python -m xprompt.arms index (DESIGN-XC3 1.3: every arm file checked under the deployed km.toml; "
        "nothing typed by hand)",
        "arms": arms_out,
    }


def load(path: Path | str = DEFAULT_PATH) -> Arms:
    """The arm file (refuses a wrong schema, an unknown or missing arm, a missing key)."""
    p = Path(path)
    raw = p.read_bytes()
    doc = json.loads(raw.decode("utf-8"))
    if doc.get("schema") != SCHEMA:
        raise ValueError(f"arm file {p}: schema {doc.get('schema')!r}, expected {SCHEMA!r}")
    arms_doc = doc.get("arms")
    if not isinstance(arms_doc, Mapping) or set(arms_doc) != set(ARM_NAMES):
        raise ValueError(f"arm file {p}: arms must be exactly {list(ARM_NAMES)}")
    x_variant = (arms_doc.get("X") or {}).get("prompt_variant")
    try:
        key = pins_key(str(x_variant))
    except ValueError as exc:
        raise ValueError(f"arm file {p}: {exc}") from exc
    pins = doc.get(key)
    if not isinstance(pins, str) or len(pins) != 64:
        raise ValueError(f"arm file {p}: {key} missing or malformed")
    stray = sorted(k for k in doc if k.endswith("_pins_sha256") and k != key)
    if stray:
        raise ValueError(
            f"arm file {p}: pins keys {stray} name no arm of the file (arm X is {x_variant!r})"
        )
    arms: dict[str, Arm] = {}
    for name, a in arms_doc.items():
        missing = [k for k in ARM_KEYS if k not in a]
        if missing:
            raise ValueError(f"arm file {p}: arm {name} lacks {missing}")
        gs = a["guided_schema_sha256"]
        if not isinstance(gs, Mapping) or set(gs) != {"unit", "relation_step"}:
            raise ValueError(
                f"arm file {p}: arm {name} guided_schema_sha256 must hold unit and relation_step"
            )
        names = a["schema_names"]
        if (
            not isinstance(names, list)
            or len(names) != 2
            or not all(isinstance(n, str) for n in names)
        ):
            raise ValueError(f"arm file {p}: arm {name} schema_names must be [unit, relation_step]")
        arms[name] = Arm(
            name=name,
            prompt_variant=a["prompt_variant"],
            claims_rendered_sha256=str(a["claims_rendered_sha256"]),
            relation_step_rendered_sha256=a["relation_step_rendered_sha256"],
            guided_schema_sha256={k: str(v) for k, v in gs.items()},
            schema_names=tuple(names),
            claim_stamp=str(a["claim_stamp"]),
        )
    if arms["T"].prompt_variant is not None:
        raise ValueError(f"arm file {p}: arm T must carry no prompt variant")
    if arms["X"].prompt_variant is None:
        raise ValueError(f"arm file {p}: arm X must name its prompt variant")
    return Arms(path=p, sha256=sha_bytes(raw), pins_sha256=pins, arms=arms)


def dumps(doc: Mapping[str, Any]) -> str:
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xprompt.arms")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--deployed-toml", required=True, type=Path)
    w.add_argument(
        "--variant", default=None, help="arm X's variant: xp1 (default) or a candidate (R-146-46)"
    )
    w.add_argument("--out", type=Path, default=None, help="default: arms/<variant>-arms.json")
    c = sub.add_parser("check")
    c.add_argument("--arm-file", type=Path, default=DEFAULT_PATH)
    c.add_argument("--deployed-toml", required=True, type=Path)
    ix = sub.add_parser("index")
    ix.add_argument("--deployed-toml", required=True, type=Path)
    ix.add_argument(
        "--labels",
        default=",".join(f"{k}={v}" for k, v in DEFAULT_LABELS.items()),
        help="label=variant pairs, comma separated (default A=xp2a,B=xp2b,C=xp2c)",
    )
    ix.add_argument("--out", type=Path, default=None, help="default: arms/xc3-arms-index.json")
    a = ap.parse_args(argv)
    if a.cmd == "index":
        try:
            labels = dict(x.split("=", 1) for x in a.labels.split(",") if x)
            doc = build_index(a.deployed_toml, labels)
        except (OSError, ValueError) as exc:
            print(f"XPARMS INDEX REFUSED {exc}")
            return 2
        out = a.out or INDEX_PATH
        out.write_text(dumps(doc), encoding="utf-8")
        print(dumps(doc), end="")
        print(
            f"XPARMS INDEX WROTE {out} sha256={sha_bytes(out.read_bytes())} arms={sorted(doc['arms'])}"
        )
        return 0
    if a.cmd == "write":
        doc = build(a.deployed_toml, a.variant)
        out = a.out or default_out(a.variant)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(dumps(doc), encoding="utf-8")
        print(dumps(doc), end="")
        print(f"XPARMS WROTE {out} sha256={sha_bytes(out.read_bytes())}")
        return 0
    try:
        arms = load(a.arm_file)
    except (OSError, ValueError) as exc:
        print(f"XPARMS REFUSED {exc}")
        return 2
    problems = arms.check(a.deployed_toml)
    for p in problems:
        print(f"XPARMS MISMATCH {p}")
    print(
        f"XPARMS {'OK' if not problems else f'MISMATCH {len(problems)}'} arm_file={a.arm_file} "
        f"sha256={arms.sha256} deployed_toml_sha256={sha_bytes(Path(a.deployed_toml).read_bytes())}"
    )
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
