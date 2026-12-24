"""The ONE pinned answer to "is this the certified configuration?" (RS-5 §1, D-IMPL-200).

`f8-attempt2` is **STAGE-1 CERTIFIED** (D-IMPL-198, session 45): rule 1a PASS, rule 1b PASS
at n=44 with bound 1, canaries PASS, pins PASS; rule 2 carried by D-IMPL-197 (b); rule 6
stage 2 waived by D-IMPL-199 (a); rule 1c seeded 0/44 and completed by the relight's QA
sampling. Nothing else on this plane is certified.

`CERTIFIED_CONFIG_SHA` is `CampaignConfig.scoring_sha()` over the nine scoring-active
fields exactly as the attempt-2 scoring row has them
(`eval/reports/session-45/cert-attempt-2/configs.toml`), which the scorecard's `pins` gate
asserted field-by-field against `eval/candidates/session-41/candidates.toml`. It is
PINNED, not computed at import: a constant that recomputes itself from whatever the config
currently says can never disagree with it, which makes it useless as a gate.

Three consumers:

* `km adjudicate run --apply` — refuses to write under any other configuration;
* every applied decision and, in W2, every QA verdict — the ref carries the sha, so a
  merge can be attributed to a configuration long after the run;
* `km status` — a live sha ≠ this one renders "configuration differs from the certified
  one; a QA sitting is owed before applies resume" (ruling 4, change-triggered QA).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass

from km.claims.adjudication.campaign import CampaignConfig
from km.common.lang import SCRIPT_READY, Script

#: The certified configuration's id, as `candidates.toml` and the scorecard spell it.
CERTIFIED_CONFIG_ID = "f8-attempt2"

#: Where the certificate lives. Quoted in the refusal message, so an operator hitting the
#: gate is one path away from the evidence.
CERTIFICATION_RECORD = (
    "D-IMPL-198 (session 45) · eval/reports/session-45/cert-attempt-2/scorecard.json"
)

#: sha256 of the canonical JSON of the nine scoring-active fields as the attempt-2
#: `configs.toml` row has them, prompt files by CONTENT sha. Recomputed and pinned by the
#: W1 executor; `tests/unit/claims/test_adjudication_certified_config.py` re-derives it
#: from `configs.toml` on every run, so this constant cannot silently rot.
CERTIFIED_CONFIG_SHA = "99732e68ddefd9ea97dd33ad8a8d7eb0b013acfccfdce866a9b6496d3ba597fe"
# The CANARY baseline (what the relight canary may read without halting) is a separate pin,
# ``canary.CERTIFIED_CANARY_BASELINE`` (R-143-101). It is not a scoring input, so re-taking it
# never moves this sha.


#: THE LANGUAGE SCOPE OF THE CERTIFICATE (owner ruling R-104-5, W8-5 lane Z). Which SCRIPTS the
#: certified plane may machine-accept — keyed by the script the fence resolves
#: (``campaign.pair_script``), the unit ``km.common.lang.SCRIPT_READY`` is keyed by.
#:
#: This is NOT ``SCRIPT_READY``. That table says the script MACHINERY is built (encoding,
#: letters, splitter, trigram sanity); this one says the machine ADJUDICATOR has certified
#: evidence on that script. The certificate (rule 1c, the QA sittings, the canaries) was
#: established on en/ru, so the SCRIPT baseline is Latin + Cyrillic — and, since R-143-104, the
#: unlifted plane ALSO admits only the en/ru LANGUAGE CODES (:data:`ADJUDICATION_LANGUAGES`,
#: :func:`scope_refusal`): Latin script alone is not the certificate's scope. D-IMPL-309 flipped
#: ``SCRIPT_READY[HAN]`` on 2026-09-22, and with the old ``SCRIPT_READY``-keyed fence that flip
#: silently admitted Han pairs to the certified pool with no Han rule-1c sample behind them —
#: the gap R-104-5 closes.
#:
#: Lifting a script here is a CODE change, like ``SCRIPT_READY`` and like
#: :data:`CERTIFIED_CONFIG_SHA` — never a km.toml key, never admin-editable — and it is the
#: act R-104-5 conditions on a recorded Han-script rule-1c PASS (an
#: ``adjudication.rule_1c_script`` record). Every True entry beyond the en/ru baseline must
#: name that record in :data:`ADJUDICATION_READINESS_EVIDENCE` (pinned by test).
ADJUDICATION_READY: dict[Script, bool] = {
    Script.LATIN: True,
    Script.CYRILLIC: True,
    Script.HAN: False,  # R-104-5: fenced until a Han-script rule 1c (n >= 150, owner-sat) passes
    Script.ARABIC: False,
    Script.OTHER: False,  # a BUCKET, never ready by construction
}

#: ``{script: "<audit_log id of the adjudication.rule_1c_script PASS record> · <D-IMPL>"}`` for
#: every script lifted beyond the en/ru baseline. Empty today.
ADJUDICATION_READINESS_EVIDENCE: dict[Script, str] = {}


#: THE LANGUAGE SCOPE OF THE CERTIFIED (UNLIFTED) PLANE (owner ruling R-143-104). The script
#: fence above admits by SCRIPT, and Latin + Cyrillic carried es/de/pt/fr/it/ca pairs into the
#: certified pool with no evidence for those languages. Since R-143-104 an unlifted draw, the
#: run-time screen, the QA draw and the rule-1c pool admit ONLY pairs that :func:`scope_refusal`
#: passes: English and Russian by LANGUAGE CODE. The other Latin-script languages wait for
#: their own pass. A code constant, like :data:`ADJUDICATION_READY` — never a km.toml key. It is
#: a POPULATION filter: it is not one of the nine scoring-active fields and cannot move
#: :data:`CERTIFIED_CONFIG_SHA` (pinned by ``test_adjudication_language_scope.py``).
ADJUDICATION_LANGUAGES: frozenset[str] = frozenset({"en", "ru"})

#: How records and messages name that scope (the rule-1c record's ``scope`` key).
ADJUDICATION_SCOPE_LABEL = "/".join(sorted(ADJUDICATION_LANGUAGES))

#: Scripts that may not appear in EITHER entity's canonical name or aliases of an admitted pair
#: (R-143-104): the script fence reads only the mention, so a Latin- or Cyrillic-language mention
#: against a Chinese- or Persian/Arabic-named entity was admitted.
FENCED_NAME_SCRIPTS: frozenset[Script] = frozenset({Script.HAN, Script.ARABIC})


@dataclass(frozen=True)
class ScopeSide:
    """What :func:`scope_refusal` reads about ONE entity of a pair (``campaign.load_scope_sides``).

    ``evidence_languages`` are the language codes of the entity's live (``superseded_by IS
    NULL``) claims — the evidence the sitting's claim sample is drawn from — AND of its aliases
    (``entity_aliases.language`` is the language of the mention that minted the alias: resolve
    writes the plan's language). A zero-claim provisional side, the common resolver shape, is
    therefore judged by its aliases rather than refused. ``live`` = the registry status is in
    ``features.LIVE_STATUSES``.
    """

    canonical_name: str
    aliases: tuple[str, ...] = ()
    evidence_languages: frozenset[str] = frozenset()
    live: bool = True


def _fenced_name_script(text_: str) -> Script | None:
    """The first FENCED_NAME_SCRIPTS script any letter of ``text_`` belongs to, else ``None``.

    ANY letter, not the dominant script: one Han or Arabic letter makes the name a fenced-script
    name (fail closed).
    """
    from km.common.lang import script_of

    for ch in text_:
        if ch.isalpha():
            sc = script_of(ch)
            if sc in FENCED_NAME_SCRIPTS:
                return sc
    return None


def normalise_language(code: object) -> str:
    """``ref.language`` as the scope compares it: stripped and lower-cased; ``""`` for none."""
    return str(code or "").strip().lower()


def scope_refusal(ref: dict, sides: Mapping[str, ScopeSide]) -> str | None:
    """THE R-143-104 SCOPE PREDICATE. ``None`` = the pair is IN scope; otherwise a reason code.

    A pair is IN iff ALL of:

    1. ``language:<code>`` — the item's (mention's) ``ref.language``, stripped and lower-cased,
       is EXACTLY one of :data:`ADJUDICATION_LANGUAGES`. ``""`` (twin_sweep), ``und``, ``mixed``,
       ``bg``, ``es`` … are OUT (``language:none`` for no code);
    2. ``entity:missing`` / ``entity:not_live`` — both ``left_entity_id`` and
       ``right_entity_id`` resolve to a row in ``sides`` whose status is live (a merged-away side
       would be screened on a hollowed row and then merged, by ``writeback.chase_live``, into a
       terminal this predicate never read);
    3. ``name:<script>`` / ``alias:<script>`` — no letter of either entity's canonical name or of
       any of its aliases is in :data:`FENCED_NAME_SCRIPTS`;
    4. ``evidence:none`` / ``evidence:<code>`` — each entity has at least one live claim or
       alias, and the language code of EVERY live claim and EVERY alias of each entity is in
       :data:`ADJUDICATION_LANGUAGES` (``mixed`` and ``und`` are OUT).

    Unknown or unreadable is OUT at every step (fail closed). The script fence
    (``campaign.script_unready_pair``) still applies beside this; this predicate never admits a
    pair the fence refuses. A LIFTED (named Han) campaign does not use it: its scope is its
    script, two-sided (R-104-5).
    """
    lang = normalise_language(ref.get("language"))
    if lang not in ADJUDICATION_LANGUAGES:
        return f"language:{lang or 'none'}"
    resolved: list[ScopeSide] = []
    for key in ("left_entity_id", "right_entity_id"):
        side = sides.get(str(ref.get(key) or "").strip().lower())
        if side is None:
            return "entity:missing"
        if not side.live:
            return "entity:not_live"
        resolved.append(side)
    for side in resolved:
        sc = _fenced_name_script(side.canonical_name)
        if sc is not None:
            return f"name:{sc.value}"
        for alias in side.aliases:
            sc = _fenced_name_script(alias)
            if sc is not None:
                return f"alias:{sc.value}"
    for side in resolved:
        if not side.evidence_languages:
            return "evidence:none"
        foreign = sorted(
            normalise_language(c) or "none"
            for c in side.evidence_languages
            if normalise_language(c) not in ADJUDICATION_LANGUAGES
        )
        if foreign:
            return f"evidence:{foreign[0]}"
    return None


def script_ready_for_adjudication(script: Script) -> bool:
    """True when the certified plane may machine-accept a pair of this script.

    BOTH tables must say so: adjudication readiness can never lift what script readiness
    fences (a script whose machinery is not built cannot have a certified adjudicator).
    """
    return bool(ADJUDICATION_READY.get(script, False) and SCRIPT_READY.get(script, False))


def liftable_scripts() -> frozenset[Script]:
    """Scripts a NAMED campaign may lift the fence for (``--lift-adjudication-fence``).

    Only a script whose machinery IS ready but whose adjudication is NOT certified: lifting an
    already-certified script is meaningless, and lifting a script with no machinery (Arabic,
    OTHER) is refused — there is nothing a sample could certify.
    """
    return frozenset(
        s for s in Script if SCRIPT_READY.get(s, False) and not ADJUDICATION_READY.get(s, False)
    )


def is_certified(cfg: CampaignConfig) -> bool:
    """True when ``cfg``'s nine scoring-active fields are the certified ones."""
    return cfg.scoring_sha() == CERTIFIED_CONFIG_SHA


def assert_certified(cfg: CampaignConfig) -> None:
    """Raise ``ValueError`` naming BOTH shas unless ``cfg`` is the certified configuration.

    Both shas, because "not certified" is unactionable on its own: the operator needs to
    see what the live configuration hashes to in order to find what moved. The per-field
    diff follows, for the same reason.
    """
    if is_certified(cfg):
        return
    live = cfg.scoring_config()
    lines = [
        "this configuration is NOT the certified one — refusing to apply.",
        f"  live      sha {cfg.scoring_sha()}",
        f"  certified sha {CERTIFIED_CONFIG_SHA}  ({CERTIFIED_CONFIG_ID})",
        f"  certificate:  {CERTIFICATION_RECORD}",
        "  live scoring-active fields:",
    ]
    lines += [f"    {k} = {live[k]!r}" for k in sorted(live)]
    lines.append(
        "  Fix km.toml [adjudication], or — if the change is intended — a QA sitting is "
        "owed before applies resume (RS-5 ruling 4) and this pin is re-derived from a NEW "
        "certification."
    )
    raise ValueError("\n".join(lines))


def assert_scoring_certified(cfg: CampaignConfig) -> None:
    """The NINE SCORING-ACTIVE fields must be certified; an uncertified SERVE is permitted.

    Dev-mode, owner ruling R-D2 (session 81): the campaign runs against a serve the
    certificate's leg (c) never proved agreement on. ⚠ The original case — "``km-generate``,
    the same weights as ``km-extract-1``" — is DEAD (D-IMPL-288 swapped those weights, and
    D-IMPL-289 pinned the retrieval-phase plane to ``km-adjudication``): what the certificate
    covers is now decided by the ENGINE-REPORTED ROOT (``campaign.screen_serve``), and a
    matching root is the certified plane whatever the alias is called. What is being relaxed
    here is the SERVE and nothing else — the verifier, both prompts, the payload variant, the floors and the two
    thresholds must still hash to :data:`CERTIFIED_CONFIG_SHA`, and a config that fails
    that raises here exactly as it does for an ordinary run (the diff printed is the BASE
    config's, so the operator sees which of the nine moved and is not distracted by the
    endpoint marker).

    This is NOT a certification: :meth:`CampaignConfig.scoring_sha` still moves, so every
    row the run writes says so. The relaxation lives in ONE named function for the reason
    ``light_gate``'s docstring gives — a screen that only exists in the CLI is a screen
    that is bypassed by calling the library one layer lower.
    """
    if not (cfg.uncertified_endpoint or cfg.fence_lifted):
        assert_certified(cfg)
        return
    # W8-5 lane Z (R-104-5): the fence-lift marker is relaxed the same way — it is a marker on
    # the certified nine (it MOVES the sha so no lifted row can join the certified pool), never
    # a change to what the machine scores.
    assert_certified(dataclasses.replace(cfg, uncertified_endpoint="", fence_lifted=()))


__all__ = [
    "ADJUDICATION_LANGUAGES",
    "ADJUDICATION_READINESS_EVIDENCE",
    "ADJUDICATION_READY",
    "ADJUDICATION_SCOPE_LABEL",
    "CERTIFICATION_RECORD",
    "CERTIFIED_CONFIG_ID",
    "CERTIFIED_CONFIG_SHA",
    "FENCED_NAME_SCRIPTS",
    "ScopeSide",
    "assert_certified",
    "assert_scoring_certified",
    "is_certified",
    "liftable_scripts",
    "normalise_language",
    "scope_refusal",
    "script_ready_for_adjudication",
]
