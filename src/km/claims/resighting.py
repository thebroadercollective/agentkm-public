"""OI-487 lane R row R.2 (session 109) — THE SEMANTIC RE-SIGHTING KEY (owner ruling R-108-8).

**What it replaces.** ``single_sighting`` demotes a claim sighted in ONE saturation pass at a per-chunk effective-N
>= 3. The shipped vote keys a clustered claim by its cluster id (entity, attribute_id, norm_key) — and ``attribute_id``
is casefold-exact on the LLM's attribute WORDING — so the same source span re-extracted in another pass under a
reworded attribute counts as a different assertion: claims S1 measured >= 66.5 % of sampled demotions as such
re-sightings (``eval/reports/session-108/exactmatch/claims-SITES.txt`` S1). That is the exact-match flaw (OI-487).

**The key.** Inside ONE chunk, two staged claims are the same assertion when:

  * same modality, same polarity (fold-aware when ``[resolution].polarity_fold_enabled``), same value_type;
  * their spans overlap by a range-Jaccard >= ``span_jaccard_floor`` (0.5 default — the OI-80 strict key's and lane
    T0's floor; the W1 matcher's own anchor rule accepts ANY shared character, lane R p02 (c));
  * the W1 matcher (``km.claims.fact_match``, policy X: anchor + value + entity + attribute) says MATCH.

Groups are the connected components (union-find); votes = distinct pass ordinals over the group. TWO counts:
``lower`` pools only MATCH pairs — the GOVERNING count (a false pooling of two facts inflates votes and hides a
fabricated singleton) — and ``upper`` also pools UNDECIDED pairs, reported beside it, never governing.

**Pre-M4 it is STRICTER than the shipped key** (lane R plan R.2 (viii), Fable r1 MAJOR-2): with policy X's bands
unpinned, every paraphrased attribute label and every paraphrased text value is UNDECIDED, so ``lower`` splits it —
MORE singletons, MORE demotion. :func:`sighting_key` therefore REFUSES ``"semantic"`` while the band is unpinned, and
``km worker --stage resolve`` calls it at start-up. With the band unpinned the embedder is never consulted (a cosine
cannot move a verdict then).

Pure: no DB. The embedder is injected (``fact_match.Embedder``); :func:`t0_key` builds a gateway one lazily for lane
T0's offline reading, only when the band is pinned.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from km.claims import fact_match as fm
from km.claims.scope_vote import eff_polarity

SIGHTING_KEY_KEY = "sighting_key"
SIGHTING_KEYS = ("shipped", "semantic")
SIGHTING_KEY_DEFAULT = "shipped"
DEMOTE_KEY = "single_sighting_demote"
DEMOTE_DEFAULT = True
FLOOR_KEY = "sighting_span_jaccard_floor"
FLOOR_DEFAULT = 0.5
POLICY_ID = "X"
VERSION = "semantic-resighting-v1"
AUDIT_ACTION = "claim.sighting_key"
#: km.claim_sightings.assertion_key prefix of a semantic group (the column is TEXT, migration 0012).
ASSERTION_PREFIX = "s1:"


class ResightingRefused(RuntimeError):
    """The configuration asks for a key that would compute demotions under the flaw class."""


def _claims(cfg: Any) -> dict:
    toml = getattr(cfg, "toml", cfg)
    node = toml.get("claims") if isinstance(toml, dict) else None
    return node if isinstance(node, dict) else {}


def band_pinned(policies: Mapping[str, fm.Policy] | None = None) -> bool:
    pol = (policies or fm.load_policies())[POLICY_ID]
    return pol.attribute_band.pinned


def sighting_key(cfg: Any, *, policies: Mapping[str, fm.Policy] | None = None) -> str:
    """``[claims].sighting_key`` from the RAW toml. REFUSES an unknown value, and ``"semantic"`` while policy X's
    attribute band is unpinned (the pre-M4 key would raise singletons — R.2 (viii)). Called at worker start-up and on
    every resolve job, so no path computes demotions under it silently."""
    val = _claims(cfg).get(SIGHTING_KEY_KEY, SIGHTING_KEY_DEFAULT)
    if val not in SIGHTING_KEYS:
        raise ResightingRefused(
            f"[claims].{SIGHTING_KEY_KEY} = {val!r}; expected one of {SIGHTING_KEYS}"
        )
    if val == "semantic" and not band_pinned(policies):
        raise ResightingRefused(
            f"[claims].{SIGHTING_KEY_KEY} = 'semantic' refused: fact_match policy {POLICY_ID}'s attribute band is "
            "UNPINNED (M4), and the unpinned semantic key splits every paraphrased re-sighting into singletons — "
            "MORE demotion under the exact-match flaw class (OI-487; lane R R.2 (viii))"
        )
    return val


def demote_enabled(cfg: Any) -> bool:
    val = _claims(cfg).get(DEMOTE_KEY, DEMOTE_DEFAULT)
    if not isinstance(val, bool):
        raise ResightingRefused(f"[claims].{DEMOTE_KEY} must be a boolean, got {val!r}")
    return val


def span_floor(cfg: Any) -> float:
    val = _claims(cfg).get(FLOOR_KEY, FLOOR_DEFAULT)
    if isinstance(val, bool) or not isinstance(val, int | float) or not 0.0 <= float(val) <= 1.0:
        raise ResightingRefused(f"[claims].{FLOOR_KEY} must be a number in [0, 1], got {val!r}")
    return float(val)


# ------------------------------------------------------------------------------------------ the key


def span_jaccard(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    if inter <= 0:
        return 0.0
    union = (a[1] - a[0]) + (b[1] - b[0]) - inter
    return inter / union if union > 0 else 0.0


def _span(r: Mapping[str, Any]) -> tuple[int, int]:
    if r.get("span") is not None:
        s = r["span"]
        return int(s[0]), int(s[1])
    return int(r["char_start"]), int(r["char_end"])


def _side(r: Mapping[str, Any]) -> fm.Side:
    if "attribute_surface" not in r:
        # lane T0's frame joins entity_surface + value_raw only (hand-off H-1): an absent label would read as
        # "unknown" and silently turn every pair UNDECIDED — refuse instead.
        raise KeyError("re-sighting record carries no attribute_surface (lane R hand-off H-1)")
    eid = r.get("entity_id")
    return fm.Side(
        entity=str(r.get("entity_surface") or ""),
        attribute=str(r.get("attribute_surface") or ""),
        value_raw=str(r.get("value_raw") or ""),
        span=_span(r),
        entity_id=str(eid) if eid else None,
        value_type=r.get("value_type"),
        language=r.get("language"),
    )


@dataclass(frozen=True)
class Votes:
    lower: int
    upper: int
    group: str  # the lower-group's assertion key ("s1:" + smallest claim_id of the group)


def _find(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def key(
    records: Sequence[Mapping[str, Any]],
    *,
    policy: fm.Policy | None = None,
    embedder: fm.Embedder | None = None,
    span_jaccard_floor: float = FLOOR_DEFAULT,
    fold: bool = False,
    lexicon: fm.Lexicon | None = None,
) -> dict[str, Votes]:
    """Votes per claim_id for the records of ONE chunk (the caller groups by chunk)."""
    pol = policy or fm.load_policies()[POLICY_ID]
    if not pol.attribute_band.pinned:
        embedder = None  # a cosine cannot move a verdict under an unpinned band (F-1)
    lex = lexicon or fm.load_lexicon()
    n = len(records)
    lo = list(range(n))
    up = list(range(n))
    spans = [_span(r) for r in records]
    sides: list[fm.Side | None] = [None] * n

    def side(i: int) -> fm.Side:
        s = sides[i]
        if s is None:
            s = sides[i] = _side(records[i])
        return s

    def pol_of(r: Mapping[str, Any]) -> str:
        p = str(r.get("polarity") or "")
        return eff_polarity(p, r.get("value_raw")) if fold else p

    for i in range(n):
        ri = records[i]
        for j in range(i + 1, n):
            rj = records[j]
            if (
                ri.get("modality") != rj.get("modality")
                or pol_of(ri) != pol_of(rj)
                or (ri.get("value_type") or "") != (rj.get("value_type") or "")
                or span_jaccard(spans[i], spans[j]) < span_jaccard_floor
            ):
                continue
            v = fm.match_pair(side(i), side(j), policy=pol, embedder=embedder, lexicon=lex).verdict
            if v == "NO_MATCH":
                continue
            up[_find(up, i)] = _find(up, j)
            if v == "MATCH":
                lo[_find(lo, i)] = _find(lo, j)
    passes_lo: dict[int, set[int]] = {}
    passes_up: dict[int, set[int]] = {}
    members_lo: dict[int, list[str]] = {}
    for i, r in enumerate(records):
        ps = {int(p) for p in (r.get("sighting_passes") or r.get("passes") or [])}
        passes_lo.setdefault(_find(lo, i), set()).update(ps)
        passes_up.setdefault(_find(up, i), set()).update(ps)
        members_lo.setdefault(_find(lo, i), []).append(str(r["claim_id"]))
    out: dict[str, Votes] = {}
    for i, r in enumerate(records):
        g = _find(lo, i)
        out[str(r["claim_id"])] = Votes(
            len(passes_lo[g]), len(passes_up[_find(up, i)]), ASSERTION_PREFIX + min(members_lo[g])
        )
    return out


def key_by_chunk(records: Iterable[Mapping[str, Any]], **kw: Any) -> dict[str, Votes]:
    """:func:`key` over records of MANY chunks (grouped by ``chunk_id``)."""
    by: dict[str, list[Mapping[str, Any]]] = {}
    for r in records:
        by.setdefault(str(r["chunk_id"]), []).append(r)
    out: dict[str, Votes] = {}
    for recs in by.values():
        out.update(key(recs, **kw))
    return out


# ------------------------------------------------------------------------------ lane T0's seam


def stated_root_reader(alias: str, base_url: str | None, api_key: str | None) -> list[str]:
    """fact_match's :data:`RootReader` seam, answered from the endpoint -> model record (``km.common.modelmap.stated``):
    ``[root]`` when the owner states one, ``[]`` otherwise (the door then refuses). No engine host and no gateway is
    read; ``base_url`` / ``api_key`` are unused (the seam's shape)."""
    from km.common import modelmap

    model = modelmap.stated(alias).model
    return [model] if model else []


def make_embedder(cfg: Any, llm: Any) -> fm.GatewayEmbedder:
    """The gateway embedder on the PHASE-AWARE text alias, behind fact_match's engine-root door and sentinels."""
    from km.common.config import embed_text_model

    emb = fm.embedder_settings()
    return fm.GatewayEmbedder(
        llm,
        alias=embed_text_model(cfg),
        pinned_root=emb["root"],
        # OI-1320 (R-147-263 / R-147-264): the door's root is the owner's STATEMENT, never an engine-host read.
        # Injected here because km/claims/fact_match.py is byte-pinned (eval/packs/fact-match/module-pin-r3.json).
        root_reader=stated_root_reader,
        sentinels=emb["sentinels"],
        sentinel_tolerance=emb["sentinel_tolerance"],
    )


_T0_EMBEDDER: list[fm.GatewayEmbedder] = []


def _t0_embedder() -> fm.GatewayEmbedder | None:
    """Built lazily and ONLY when the band is pinned (before M4 a cosine cannot move a verdict)."""
    if not band_pinned():
        return None
    if not _T0_EMBEDDER:
        from km.common.config import load_config
        from km.common.llm import LLMClient

        cfg = load_config()
        _T0_EMBEDDER.append(make_embedder(cfg, LLMClient(cfg, purpose="eval")))
    return _T0_EMBEDDER[0]


class _T0Key:
    """lane T0's KeyFn (``records of ONE chunk -> {claim_id: votes}``), carrying the two labels its seam reads
    (``is_interim`` / ``key_name``, ``eval/tools/sighting_precision.py`` resolve_key).

    Inputs are INJECTABLE (lane M4 plan rev 1.1, Fable r1 MAJOR-1): ``policy`` (default: the shipped policy file, read
    per call) and ``embedder_factory`` (default: :func:`_t0_embedder`, resolved at CALL time). The factory is called
    ONLY when the policy's attribute band is pinned, so a caller that injects an unpinned policy never reaches the live
    gateway builder, whatever the shipped policy.toml says. :meth:`with_inputs` returns a copy with the same labels."""

    is_interim = False

    def __init__(
        self,
        *,
        upper: bool,
        key_name: str,
        policy: fm.Policy | None = None,
        embedder_factory: Callable[[], fm.Embedder | None] | None = None,
    ) -> None:
        self.upper = upper
        self.key_name = key_name
        self.policy = policy
        self.embedder_factory = embedder_factory

    def with_inputs(
        self,
        *,
        policy: fm.Policy | None = None,
        embedder_factory: Callable[[], fm.Embedder | None] | None = None,
    ) -> _T0Key:
        return _T0Key(
            upper=self.upper,
            key_name=self.key_name,
            policy=policy,
            embedder_factory=embedder_factory,
        )

    def __call__(self, records: list[dict[str, Any]]) -> dict[str, int]:
        pol = self.policy or fm.load_policies()[POLICY_ID]
        emb = None
        if pol.attribute_band.pinned:
            emb = (self.embedder_factory or _t0_embedder)()
        votes = key(records, policy=pol, embedder=emb)
        return {c: (v.upper if self.upper else v.lower) for c, v in votes.items()}


#: the GOVERNING (MATCH-only) count — the reading of record for R-108-21
t0_key = _T0Key(upper=False, key_name="semantic_lower")
#: MATCH-or-UNDECIDED — reported beside it, never governing
t0_key_upper = _T0Key(upper=True, key_name="semantic_upper")
