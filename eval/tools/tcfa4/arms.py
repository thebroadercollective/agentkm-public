"""The arm file: which prompt and which km.toml each arm runs, frozen before the first call, and its checks.

Arms (TEST-CARD-TC-FA-4.md section 1; TEST-CARD-TC-FA-4-A0.md):

* ``A0`` today's deployed extractor prompt under today's km.toml (the R-142-120 "before");
* ``A``  the candidate's prompt WITHOUT the Farsi change, under the candidate km.toml without fa in first_class;
* ``B``  the candidate's prompt WITH the Farsi change, under the candidate km.toml with fa in first_class.

The Farsi change is one change in two places (lane fa-pkg handoff patches 0001 + 0002): the prompt file AND
``[languages].first_class`` (which the renderer reads for the chunk-tag language list, and which other extraction code
reads from the PROCESS configuration, ``km.common.lang.first_class(None)``). So an arm is a (prompt file, km.toml) pair
and ONE ARM RUNS PER PROCESS, with ``KM_TOML`` pointing at the arm's km.toml; the process asserts it before any call.

The arm file is JSON::

    {"arms": {"A": {"prompt": "<path>", "toml": "<path>", "first_class": ["en","ru","zh"],
                    "rendered_sha256": "<sha of the rendered system prompt>",
                    "toml_sha256": "<sha256 of the km.toml bytes>"}, "B": {...}, "A0": {...}}}

Checks (``check_arms``, zero cost, before the GO): each prompt renders under its own toml to its declared sha; the
declared first_class equals the toml's; A and B differ in rendered sha (a no-op B would pass "not worse"); A0 and A
differ (else the A0 verdict is vacuous); the km.toml files of two arms differ ONLY in the allowed keys.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "ARM_NAMES",
    "TOML_DIFF_ALLOWED",
    "Arm",
    "check_arms",
    "check_process_arm",
    "load_arms",
    "render_arm",
    "toml_diff",
]

ARM_NAMES: tuple[str, ...] = ("A0", "A", "B")

#: The only km.toml keys two arms may differ in. A and B: the Farsi change's own keys (patch 0002). A0 and A: none
#: beyond these is allowed either — every other difference between today's toml and the candidate's is NOT a prompt
#: arm and would confound the reading, so the operator writes A0's toml as the candidate's with today's values of
#: these keys only. ``extraction.extractor_version`` is the stamp the bump moves (it is not read by the call).
TOML_DIFF_ALLOWED: frozenset[str] = frozenset(
    {
        "languages.first_class",
        "retrieval.redesign.keyword_languages",
        "extraction.extractor_version",
    }
)


@dataclass(frozen=True)
class Arm:
    name: str
    prompt: Path
    toml: Path
    first_class: tuple[str, ...]
    rendered_sha256: str
    #: sha256 of the arm's km.toml BYTES; required in an arm file (``load_arms``), checked by both checks below
    toml_sha256: str = ""


def load_arms(path: Path) -> dict[str, Arm]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    arms_doc = doc.get("arms")
    if not isinstance(arms_doc, Mapping):
        raise ValueError("arm file: no 'arms' object")
    out: dict[str, Arm] = {}
    required = ("prompt", "toml", "first_class", "rendered_sha256", "toml_sha256")
    for name, a in arms_doc.items():
        if name not in ARM_NAMES:
            raise ValueError(f"arm file: unknown arm {name!r} (allowed {ARM_NAMES})")
        missing = [k for k in required if k not in a]
        if missing:
            raise ValueError(f"arm file: arm {name} lacks {missing}")
        out[name] = Arm(
            name=name,
            prompt=Path(a["prompt"]),
            toml=Path(a["toml"]),
            first_class=tuple(sorted(str(c) for c in a["first_class"])),
            rendered_sha256=str(a["rendered_sha256"]),
            toml_sha256=str(a["toml_sha256"]),
        )
    if not {"A", "B"} <= set(out):
        raise ValueError("arm file: arms A and B are required")
    return out


def _flatten(d: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, Mapping):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def toml_diff(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    """Dotted keys whose values differ (or exist in one only) between two parsed km.toml documents."""
    fa, fb = _flatten(a), _flatten(b)
    return sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))


def _toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


def render_arm(arm: Arm) -> tuple[str, str]:
    """(rendered system prompt, its sha256) for the arm's prompt under the arm's OWN toml (not the process's)."""
    from km.claims.prompt import render_extractor_prompt

    text = render_extractor_prompt(_toml(arm.toml), path=arm.prompt)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _first_class_of(toml: Mapping[str, Any]) -> tuple[str, ...]:
    from km.common.lang import first_class

    return tuple(sorted(first_class(dict(toml))))


def check_arms(arms: Mapping[str, Arm]) -> dict[str, Any]:
    """Zero-cost arm checks. ``problems`` empty = the arms may run."""
    problems: list[str] = []
    rendered: dict[str, str] = {}
    tomls: dict[str, dict[str, Any]] = {}
    for name, arm in arms.items():
        for p in (arm.prompt, arm.toml):
            if not Path(p).is_file():
                problems.append(f"{name}: {p} does not exist")
        if problems:
            continue
        tomls[name] = _toml(arm.toml)
        tsha = hashlib.sha256(Path(arm.toml).read_bytes()).hexdigest()
        if tsha != arm.toml_sha256:
            problems.append(
                f"{name}: km.toml sha256 {tsha} != declared {arm.toml_sha256 or '(none)'}"
            )
        _, sha = render_arm(arm)
        rendered[name] = sha
        if sha != arm.rendered_sha256:
            problems.append(f"{name}: rendered sha {sha} != declared {arm.rendered_sha256}")
        fc = _first_class_of(tomls[name])
        if fc != arm.first_class:
            problems.append(
                f"{name}: toml first_class {list(fc)} != declared {list(arm.first_class)}"
            )
    diffs: dict[str, list[str]] = {}
    for x, y in (("A", "B"), ("A0", "A"), ("A0", "B")):
        if x in rendered and y in rendered:
            if rendered[x] == rendered[y]:
                problems.append(
                    f"{x} and {y} render the SAME system prompt: the comparison is a no-op"
                )
            d = toml_diff(tomls[x], tomls[y])
            diffs[f"{x}-{y}"] = d
            bad = [k for k in d if k not in TOML_DIFF_ALLOWED]
            if bad:
                problems.append(f"{x} and {y} km.toml differ outside the allowed keys: {bad}")
    return {"rendered_sha256": rendered, "toml_diffs": diffs, "problems": problems}


def check_process_arm(arm: Arm, toml: Mapping[str, Any], toml_path: Path) -> list[str]:
    """The running process IS the arm: its km.toml path, its first-class set and the prompt it renders."""
    from km.claims.prompt import render_extractor_prompt
    from km.common.lang import first_class

    problems: list[str] = []
    tsha = hashlib.sha256(Path(toml_path).read_bytes()).hexdigest()
    if tsha != arm.toml_sha256:
        problems.append(
            f"process km.toml sha256 {tsha} != arm {arm.name}'s declared {arm.toml_sha256 or '(none)'}"
        )
    if Path(toml_path).resolve() != Path(arm.toml).resolve():
        problems.append(
            f"process km.toml {toml_path} is not arm {arm.name}'s {arm.toml} (set KM_TOML)"
        )
    fc = tuple(sorted(first_class(None)))
    if fc != arm.first_class:
        problems.append(
            f"process first_class {list(fc)} != arm {arm.name}'s {list(arm.first_class)}"
        )
    if tuple(sorted(first_class(dict(toml)))) != arm.first_class:
        problems.append("the loaded configuration's first_class differs from the arm's")
    sha = hashlib.sha256(render_extractor_prompt(None, path=arm.prompt).encode("utf-8")).hexdigest()
    if sha != arm.rendered_sha256:
        problems.append(
            f"the process renders {sha} for arm {arm.name}, declared {arm.rendered_sha256}"
        )
    return problems
