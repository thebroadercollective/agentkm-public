"""Named, PURE merge-side floor predicates for the session-41 candidate loop.

Why this file exists in ``eval/`` and not in ``src/``: these are *experimental* floors.
The failure analysis (``eval/reports/session-40/failure-analysis-mechanism.md`` §F4) found
that gate rule 3 — zero confident false merges — was protected by nothing but the prompt,
because every deterministic floor in ``verdict.py`` guards the REJECT side. The candidates
here are the merge-side mirror. A winner is promoted into ``src/`` only after
certification, as a separate reviewed change (test-loop design §2 build item 4).

A floor is a pure predicate over ``(features, left_name, right_name)`` returning True when
the pair must NOT be confidently merged by the machine (it demotes to abstain, which falls
through to a human item or — below ``residue_max_combined_claims`` — a keep-split residue).
Floors NEVER cause a merge and never cause a reject: the only direction they move a
decision is toward abstention.

Registry ids are the strings ``candidates.toml`` uses. A spec may carry parameters after a
colon: ``M1_token_subset:year,number,version_word``. Unknown ids and unknown parameters
RAISE — a typo in a candidate spec must not silently score an unfloored candidate as if it
were floored.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from km.claims.adjudication.features import normalize_name

# --------------------------------------------------------------------------- token classes
#: A 4-digit token in a plausible publication-year range. «Sarkar» ↔ «Sarkar 2006».
_YEAR_RE = re.compile(r"^(1[0-9]{3}|2[0-9]{3})$")
#: A bare number or a number with a single trailing letter ("1", "2", "1a"). After
#: ``normalize_name`` a version like "1.0" is already two tokens ("1", "0").
_NUMBER_RE = re.compile(r"^[0-9]+[a-z]?$")
#: Words that introduce a version/edition designator, RU (GOST-romanized) and EN.
_VERSION_WORDS: frozenset[str] = frozenset(
    {
        "v",
        "ver",
        "vers",
        "version",
        "versiya",
        "versii",
        "rev",
        "revision",
        "red",
        "redakciya",
        "izd",
        "izdanie",
        "edition",
        "ed",
        "release",
        "no",
        "nomer",
        "num",
    }
)

TOKEN_CLASSES: dict[str, Callable[[str], bool]] = {
    "year": lambda t: bool(_YEAR_RE.match(t)),
    "number": lambda t: bool(_NUMBER_RE.match(t)),
    "version_word": lambda t: t in _VERSION_WORDS,
}


def _tokens(name: str) -> list[str]:
    return [t for t in normalize_name(name).split(" ") if t]


# --------------------------------------------------------------------------- URI literals
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", flags=re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"^(?:https?://)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}(?:/\S*)?$",
    flags=re.IGNORECASE,
)


def is_uri_literal(name: str) -> bool:
    """True when the SURFACE is a machine identifier rather than a human name.

    Deliberately computed on the RAW surface, not on ``normalize_name`` output:
    normalization strips exactly the punctuation (``:``, ``//``, ``.``) that makes a URN,
    a URL or a bare domain recognizable. «urn:ietf:params:oauth:token-type:jwt» and
    «kuka-robotics.com» are both literals; «OAuth URI» and «KUKA Robotics Corp» are not.
    """
    s = (name or "").strip()
    if not s or " " in s:
        # A URI literal never contains a space; "OAuth URI" mentions one, it is not one.
        return False
    if s.lower().startswith(("urn:", "http://", "https://", "doi:", "isbn:")):
        return True
    if _DOMAIN_RE.match(s):
        return True
    # Any other scheme-prefixed literal (mailto:, ftp:, tag:) — but not "Ratio 3:4".
    return bool(_SCHEME_RE.match(s)) and "/" in s


# --------------------------------------------------------------------------- the predicates
def m1_token_subset(
    features: Any,  # noqa: ARG001 - pure lexical floor; signature is the registry contract
    left_name: str,
    right_name: str,
    *,
    classes: Sequence[str] = ("year", "number", "version_word"),
) -> bool:
    """NARROW containment: one name's tokens ⊂ the other's, extras all in ``classes``.

    Measured (test-loop design §0): catches «Sarkar»↔«Sarkar 2006» and
    «OpenDocument, versiya 1.0»↔«OpenDocument», and demotes exactly ONE correct confident
    merge on the s40b stream. A BLANKET containment floor (any extra tokens) demotes five —
    which is why the narrow form is the candidate and the blanket one is not.
    """
    preds = [TOKEN_CLASSES[c] for c in classes]
    lt, rt = _tokens(left_name), _tokens(right_name)
    if not lt or not rt:
        return False
    ls, rs = set(lt), set(rt)
    if ls == rs:
        return False  # equality is not containment; the name-equal path owns that pair
    if ls < rs:
        extra = rs - ls
    elif rs < ls:
        extra = ls - rs
    else:
        return False
    return all(any(p(t) for p in preds) for t in extra)


def m2_uri_literal_asymmetry(
    features: Any,  # noqa: ARG001 - see m1
    left_name: str,
    right_name: str,
) -> bool:
    """EXACTLY ONE side is a URN/URL/bare-domain literal.

    Measured: catches «urn:…:jwt»↔«OAuth URI» and «KUKA Robotics Corp»↔«kuka-robotics.com»,
    and demotes ZERO correct confident merges on the s40b stream. A literal and a name are
    at different levels of description — the registry entry for the literal is a value, the
    other is the thing that has it.
    """
    return is_uri_literal(left_name) != is_uri_literal(right_name)


def m3_zero_claim_side_no_identity(
    features: Any,
    left_name: str = "",  # noqa: ARG001 - registry contract
    right_name: str = "",  # noqa: ARG001
) -> bool:
    """One side carries ZERO claims and no deterministic identity signal.

    The mechanism report's 6/6 floor (option 1b/1c): five of the six false merges have a
    zero-claim provisional side whose description was extracted from the other entity's own
    sentence, so the pack's evidence asserts co-reference by construction. With no
    name-equality, no shared alias and no shared identifier, nothing deterministic supports
    the merge and the only voice arguing for it is contaminated evidence.

    Cost, disclosed: 12 of 48 correct confident merges diverted on the s40b stream.
    """
    zero_side = min(int(features.left_claims), int(features.right_claims)) == 0
    identity = (
        bool(features.name_equal)
        or bool(features.alias_intersection)
        or bool(features.identifier_overlap)
    )
    return zero_side and not identity


def name_blanket_containment(left_name: str, right_name: str) -> bool:
    """Blanket token-subset (either direction) ∪ URI-literal asymmetry, names only.

    NOT a floor (measured 4:1 adverse as a demoter — session-43 decision packet §2).
    This is the F7 hypernym verifier's GATE: it selects which confident merges get the
    second-pass hypernym question; the QUESTION decides, the gate only scopes.
    """
    lt, rt = set(_tokens(left_name)), set(_tokens(right_name))
    fires = bool(lt) and bool(rt) and (lt < rt or rt < lt)
    return fires or (is_uri_literal(left_name) != is_uri_literal(right_name))


def m6_single_token_containment(
    features: Any,  # noqa: ARG001 - see m1
    left_name: str,
    right_name: str,
) -> bool:
    """One side normalizes to a SINGLE token that is a strict subset of the other's.

    The session-43 diagnostic-sitting FM class (decision packet §1/§2): catches
    «latency»↔«Latency / E2E» and «V90»↔«turbiny 3 MVt (V90)» at a measured cost of
    2 accept-fires / 23 reject-fires on the 270 gold and 16 of 492 winner merges at
    slice volume (coverage 0.8307 → 0.8253). The multi-token contained shape (Japan
    Times ↔ Japan Times Online) is deliberately excluded — blanket containment
    measured 4:1 adverse (12 correct demoted per 3 caught); that shape rides the
    containment-gated hypernym verifier instead.
    """
    lt, rt = set(_tokens(left_name)), set(_tokens(right_name))
    if not lt or not rt or lt == rt:
        return False
    return (lt < rt and len(lt) == 1) or (rt < lt and len(rt) == 1)


# --------------------------------------------------------------------------- the registry
@dataclass(frozen=True)
class Floor:
    """One resolved floor: its spec string, its predicate, its parameters."""

    floor_id: str
    name: str
    params: tuple[str, ...]
    fn: Callable[[Any, str, str], bool]

    def fires(self, features: Any, left_name: str, right_name: str) -> bool:
        return bool(self.fn(features, left_name, right_name))


def _build_m1(params: tuple[str, ...]) -> Callable[[Any, str, str], bool]:
    classes = params or ("year", "number", "version_word")
    unknown = [c for c in classes if c not in TOKEN_CLASSES]
    if unknown:
        raise ValueError(f"unknown M1 token class(es) {unknown}; known {sorted(TOKEN_CLASSES)}")

    def _fn(features: Any, left_name: str, right_name: str) -> bool:
        return m1_token_subset(features, left_name, right_name, classes=classes)

    return _fn


def _build_noparam(fn: Callable[..., bool], name: str) -> Callable[[tuple[str, ...]], Any]:
    def _build(params: tuple[str, ...]):
        if params:
            raise ValueError(f"{name} takes no parameters (got {list(params)})")
        return fn

    return _build


#: id -> builder. The ids are the strings ``candidates.toml`` writes.
REGISTRY: dict[str, Callable[[tuple[str, ...]], Callable[[Any, str, str], bool]]] = {
    "M1_token_subset": _build_m1,
    "M2_uri_literal_asymmetry": _build_noparam(
        m2_uri_literal_asymmetry, "M2_uri_literal_asymmetry"
    ),
    "M3_zero_claim_side_no_identity": _build_noparam(
        m3_zero_claim_side_no_identity, "M3_zero_claim_side_no_identity"
    ),
    "M6_single_token_containment": _build_noparam(
        m6_single_token_containment, "M6_single_token_containment"
    ),
}


#: Label namespaces that are EMITTED into ``DecisionRecord.override`` by a seam, by the
#: verifier or by a PRODUCTION guard, and are therefore NOT resolvable as registry floors
#: (session-41 plan, advisory 8): ``M0_*`` is the replay seam probe, ``M4_*`` the F3
#: distinction seam's own demotion inside ``verdict.decide``, ``M5_*`` the F4 swap
#: verifier's, ``M7_*`` the hypernym stage's, and ``M8_*``/``M9_*`` the two production
#: merge guards inside ``verdict.merge_guard`` (D-IMPL-197 (a)(1)/(2)) — those two are
#: unconditional properties of the deployed plane, so a candidate declaring one as its own
#: floor would be claiming credit for a change it did not make. They share the merge-floor
#: label namespace on purpose (so ``_floor_fires`` attributes them on the leaderboard) —
#: which is exactly why a candidate listing one as a floor must get a category error, not a
#: ``KeyError`` that reads like a typo.
RESERVED_LABEL_PREFIXES: tuple[str, ...] = ("M0_", "M4_", "M5_", "M7_", "M8_", "M9_")


def resolve_floor(spec: str) -> Floor:
    """``"M1_token_subset:year,number"`` -> a :class:`Floor`. Unknown ids RAISE."""
    raw = (spec or "").strip()
    name, _, param_str = raw.partition(":")
    name = name.strip()
    params = tuple(p.strip() for p in param_str.split(",") if p.strip())
    if name.startswith(RESERVED_LABEL_PREFIXES):
        raise ValueError(
            f"{name!r} is a reserved demotion label, not a registry floor: "
            f"{RESERVED_LABEL_PREFIXES} are labels EMITTED into DecisionRecord.override by "
            "the replay seam probe (M0), the F3 distinction seam inside verdict.decide (M4), "
            "the F4 swap verifier (M5), the hypernym stage (M7) and the production merge "
            "guards in verdict.merge_guard (M8/M9). They cannot be resolved as merge-side floors; "
            f"known floors {sorted(REGISTRY)}"
        )
    if name not in REGISTRY:
        raise KeyError(f"unknown floor id {name!r}; known {sorted(REGISTRY)}")
    return Floor(floor_id=raw, name=name, params=params, fn=REGISTRY[name](params))


def resolve_floors(specs: Sequence[str]) -> list[Floor]:
    return [resolve_floor(s) for s in specs or ()]


def compose(floors: Sequence[Floor]) -> Callable[[Any, str, str], str]:
    """Fold floors into ``(features, left, right) -> floor_id | ""``.

    First firing floor wins, in DECLARATION order, so a stack's reported attribution is
    stable across runs — the same reason ``verdict._reject_floor`` fixes its order.
    """
    ordered = list(floors)

    def _first(features: Any, left_name: str, right_name: str) -> str:
        for f in ordered:
            if f.fires(features, left_name, right_name):
                return f.floor_id
        return ""

    return _first
