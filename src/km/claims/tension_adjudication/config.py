"""Configuration identity (``scoring_sha``) and contradiction-ENGINE identity (``producer_sha``).

``TensionConfig.scoring_sha`` is the tension plane's answer to "which configuration is this" — the
``CERTIFIED_CONFIG_SHA`` pattern of the entity-merge plane (``km.claims.adjudication.certified``): a
sha256 over the canonical JSON of every field that changes what the machine decides, the prompt by
CONTENT sha. It is compared with a PINNED constant, never recomputed at import.

``producer_sha`` answers a question the entity-merge plane never had: the certificate describes a
tension population minted by ONE contradiction engine (R-109-3: the E-final store under the
pre-Q2-switch engine). When the engine changes, the population the certificate was read on is no
longer the one being adjudicated, and applies must stop until a change-triggered re-certification
(R-109-32: stage 2 on the Wave 9 store). There is no engine version constant, so the identity is:

* the WHOLE ``[contradiction]`` and ``[claims]`` km.toml tables (deliberately over-inclusive — a false
  "engine changed" costs a re-read, a missed change costs a wrong certificate; r1 fold F-M4 keeps a key
  view primary, and whole tables are the key view that cannot go stale when a lever is added), and
* the CONTENT sha of every ``km.claims`` module statically reachable from ``km.claims.contradict``
  (computed by walking imports, so a new helper module joins automatically) — a code-only change to
  the engine moves the sha too (fold F-M4).
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from km.claims.tension_adjudication import packs as _packs
from km.claims.tension_adjudication import verdicts as V

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SRC_ROOT = _REPO_ROOT / "src"

DEFAULT_PROMPT_FILE = "prompts/adjudication/tension-v1.md"
#: The pack variant id: bump it whenever ``packs.model_payload`` changes shape.
PACK_VARIANT = "tension_pack_v1"
#: Lane T380 (PLAN rev 1.1 row 2d): the QUOTES-STRIPPED known-worse arm. Its pole-field list differs, so
#: its ordinary ``scoring_sha`` differs and ``campaign.assert_log_certifiable`` refuses its log.
PACK_VARIANT_STRIPPED = "tension_pack_v1_stripped"
_VARIANT_FIELDS: dict[str, tuple[str, ...]] = {
    PACK_VARIANT: _packs._MODEL_POLE_FIELDS,
    PACK_VARIANT_STRIPPED: tuple(f for f in _packs._MODEL_POLE_FIELDS if f != "quote"),
}
_VARIANT_NAMES = {"v1": PACK_VARIANT, "stripped": PACK_VARIANT_STRIPPED}


def variant_of(name: str) -> str:
    """The CLI's short variant name (``v1`` / ``stripped``) → the variant id; refuses anything else."""
    if name not in _VARIANT_NAMES:
        raise ValueError(
            f"unknown pack variant name {name!r} (expected one of {sorted(_VARIANT_NAMES)})"
        )
    return _VARIANT_NAMES[name]


PRODUCER_ROOT_MODULE = "km.claims.contradict"


def _sha(s: str | bytes) -> str:
    return hashlib.sha256(s.encode("utf-8") if isinstance(s, str) else s).hexdigest()


def resolve(rel: str) -> Path:
    p = Path(rel)
    return p if p.is_absolute() else _REPO_ROOT / rel


def prompt_body(rel: str) -> str:
    """The text SENT: everything after the first line that is exactly ``---``."""
    raw = resolve(rel).read_text(encoding="utf-8")
    lines = raw.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "---":
            return "\n".join(lines[i + 1 :]).strip()
    raise ValueError(f"{rel}: no '---' separator — the prompt body is undefined")


@dataclasses.dataclass(frozen=True)
class TensionConfig:
    prompt_file: str = DEFAULT_PROMPT_FILE
    replicates: int = 2
    batch_size: int = 8
    max_tokens: int = 2048
    #: Phase-resolved (``km.claims.adjudication.campaign.phase_endpoints``) — NOT scoring-active: the
    #: SERVE is screened by the engine-reported root, and recorded on every run.
    endpoints: tuple[str, ...] = ()
    phase: str = ""
    #: The SHARED door's root (``[adjudication].certified_root``). Apply ALSO compares the live root
    #: with the certificate's OWN recorded root (``certified.TENSION_CERTIFIED_ROOT``, fold F-M3).
    door_root: str = ""
    #: Scoring-active: which pole fields reach the model (row 2d). Default = the shipped variant, whose
    #: ``scoring_config`` bytes are unchanged, so the shipped sha does not move.
    pack_variant: str = PACK_VARIANT

    def model_pole_fields(self) -> tuple[str, ...]:
        if self.pack_variant not in _VARIANT_FIELDS:
            raise ValueError(f"unknown pack variant {self.pack_variant!r}")
        return _VARIANT_FIELDS[self.pack_variant]

    @classmethod
    def load(cls, toml: Mapping[str, Any], **overrides: Any) -> TensionConfig:
        from km.claims.adjudication.campaign import phase_endpoints

        phase, eps = phase_endpoints(dict(toml))
        root = str((dict(toml.get("adjudication") or {})).get("certified_root") or "")
        return cls(endpoints=tuple(eps), phase=phase, door_root=root, **overrides)

    def scoring_config(self) -> dict[str, Any]:
        return {
            "prompt_sha256": _sha(prompt_body(self.prompt_file)),
            "replicates": self.replicates,
            "batch_size": self.batch_size,
            "verdict_action": dict(sorted(V.VERDICT_ACTION.items())),
            "pack_variant": self.pack_variant,
            "model_pole_fields": list(self.model_pole_fields()),
        }

    def scoring_sha(self, *, uncertified_serve: Mapping[str, str] | None = None) -> str:
        """The configuration identity. ``uncertified_serve`` (r2 MAJOR-1) = the engine roots READ when
        the door was lifted for a KNOWN different serve: it enters the hash, so every record scored under
        a lifted door carries a MOVED sha that can never equal a pinned certificate's (the entity-merge
        ``uncertified_endpoint`` pattern). ``None`` / empty ⇒ the ordinary identity."""
        cfg = self.scoring_config()
        if uncertified_serve:
            cfg = {**cfg, "uncertified_serve": dict(sorted(uncertified_serve.items()))}
        return _sha(json.dumps(cfg, sort_keys=True, separators=(",", ":")))

    def stamped_sha(self, roots: Mapping[str, str]) -> str:
        """The sha a run under the serve reading ``roots`` stamps: ordinary iff every resolved endpoint
        reported ``door_root``; otherwise MOVED by the reading itself."""
        foreign = {
            ep: roots.get(ep, "") for ep in self.endpoints if roots.get(ep) != self.door_root
        }
        return self.scoring_sha(uncertified_serve=foreign or None)


def _module_path(mod: str) -> Path | None:
    base = _SRC_ROOT / Path(*mod.split("."))
    for cand in (base.with_suffix(".py"), base / "__init__.py"):
        if cand.is_file():
            return cand
    return None


def producer_modules(root: str = PRODUCER_ROOT_MODULE) -> list[str]:
    """Every ``km.claims`` module statically reachable from ``root`` (sorted), ``root`` included."""
    seen: set[str] = set()
    todo = [root]
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        path = _module_path(mod)
        if path is None:
            continue
        seen.add(mod)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                if node.module == "km.claims":
                    todo += [f"km.claims.{a.name}" for a in node.names]
                elif node.module.startswith("km.claims."):
                    todo.append(node.module)
            elif isinstance(node, ast.Import):
                todo += [a.name for a in node.names if a.name.startswith("km.claims.")]
    return sorted(seen)


def producer_identity(toml: Mapping[str, Any]) -> dict[str, Any]:
    mods = {}
    for m in producer_modules():
        p = _module_path(m)
        assert p is not None
        mods[m] = _sha(p.read_bytes())
    return {
        "contradiction": dict(toml.get("contradiction") or {}),
        "claims": dict(toml.get("claims") or {}),
        "modules": mods,
    }


def producer_sha(toml: Mapping[str, Any]) -> str:
    canon = json.dumps(producer_identity(toml), sort_keys=True, separators=(",", ":"), default=str)
    return _sha(canon)
