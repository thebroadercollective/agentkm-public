"""E6 validator — the arms registry and the NON-MODEL bars freeze (Task 1).

``arms.json`` (one file per run root, shared by both serving windows) is the record of WHAT
was measured: which aliases, which weights the dispatcher saw, which placement, the owner's
serving attestation, and — from the first candidate onward — the sha256 of the pinned
``bars.toml`` and of the scorer-side alias overlay.

Why the freeze is here and not in the scorecard: "bars are pre-registered" has to be enforced
by a MECHANISM, not by a promise (D-IMPL-191). ``register_arm`` refuses to register a
CANDIDATE arm unless ``bars.toml`` says ``[meta].pinned = true`` and its recorded
``overlay_sha256`` matches the overlay file on disk, and refuses a later candidate whose bars
or overlay differ from the first candidate's. Registration is also refused once a tier has
already written a scored file for that arm (a tier that ran before registration was measured
against nothing).

ORDER OF REFUSALS inside ``register_arm``, which is part of the contract — the cheap, local
checks come first so a wrong runline costs a second and not a drain:

1. **usage (2)** — ``--soak-minutes`` missing where the window requires it, offered where it
   means nothing, or not a POSITIVE number of minutes. A flag error, not a measurement refusal.
2. **already registered (6)**, then **a tier already ran (6)**.
3. **attestation shape (7)** — not a JSON object, or unedited ``<bracket tokens>``.
4. **the five required keys (7)**, then the two cross-checks against tier 0's machine reads:
   ``max_model_len`` against the served window, and ``vllm_build`` against the ``/version``
   builds tier 0 confirmed off the served engines — the latter preceded by **build homogeneity
   (3)**: tier 0 confirming TWO builds is a serve nobody can attest (round-5 F5).
5. **the soak's NUMBERS (7)** — ``soak.json`` absent, or any refusal of lane E2's
   ``soak.soak_refusal`` (called by name; see ITS docstring for the current list — absent keys,
   the widths, the request tallies, the held span, the engine-down count and more).
6. **the dispatcher (3)** — no identity, an alias the dispatcher is not serving (``down``, or
   absent from ``engines``), an extract engine the dispatcher IS serving that ``--aliases``
   does not name (round-5 F4), engines carrying different weights, engines with no weights at
   all.
7. **the soak's BINDING to this serve (7)** — its ``window``/``arm`` stamp, its
   ``attested_extract_aliases`` vs the set this registration attests, that set's size against
   the PRE-REGISTERED engine count, and its ``engine_identity_after`` weights vs the
   dispatcher's — all of which need the read above.
8. **``served_name`` (7)** against the weights the dispatcher reports, then **placement (3)**,
   then **tier 0 present and not disqualified (3)**, then the candidate's bars/overlay freeze
   (4/5).

Exit codes (each is a distinct operator situation, so each gets its own number):

* **2** — a usage error: ``--soak-minutes`` is required for a schema-2 window (round 1b
  onwards), refused for a legacy one (``w1-ingestion``, whose frozen arms have no soak), and
  must be a POSITIVE, finite number of minutes — it is the only carrier of the PRE-REGISTERED
  duration at registration time, so ``0`` or a negative value would turn a zero-tolerance
  precondition into a pass-through that any stub ``soak.json`` discharges (fold F1). The value
  the door checked is RECORDED on the arm (``soak_minutes``), because a gate parameter that
  lives only in the operator's shell history leaves ``arms.json`` unable to say whether a
  120-minute precondition or a 1-minute one was enforced (fold-2 F2). PINNING that number —
  refusing a flag that differs from a pre-registered carrier, and comparing the scorecard's
  rendering against it — is cross-lane and open (see the lane report's open questions).
* **3** — the serving plane is not in a measurable state: no engine identity, one of the named
  aliases is not being served (``engines[alias].down``, a ``None`` identity, or an alias the
  dispatcher does not admit at all — round-4 F1: a mid-campaign DOWN leaves the START-UP
  fingerprint in ``engine_identity``, so reading that map alone registered an engine the
  dispatcher had taken out of rotation, on the day OI-289 fired three times), the served
  extract engines carry different weights, an extract engine the dispatcher IS SERVING is not
  named by ``--aliases`` (round-5 F4: the flag steers nothing — `km-dispatch` free-places
  extract work across every served engine — so an arm registered on a subset is measured on a
  machine its own record does not describe), tier 0 confirmed MORE THAN ONE ``/version`` build
  off the served engines (round-5 F5: two builds under one arm is the OI-289 crash class inside
  the measurement, and no attestation can describe such a serve), the served extract engines
  report NO weights at all (a serve that cannot be identified is not measurable — fold-2 F3),
  placement is not ``free``
  (an affinity-pinned dispatcher changes placement between arms, which changes the
  measurement), or **Tier 0 is missing or DISQUALIFIED**.
* **4** — a candidate arm with unpinned bars, an overlay that is not the one the bars were
  pinned against, a bars/overlay path that is not the canonical repo path, or a run root
  outside the repository. **In window 2 also** (`[OPEN-10]`, PREREG-e6-w2 §5.1): the OI-341
  pack cannot state its identity (``pack identity keys absent``), the pack identity differs
  from the other arm's, the serving pin cannot be recorded for all four aliases, or a
  RETRIEVAL-SIDE alias (`km-rerank`, the two retrieval embeds) moved between the arms — a
  ``km-generate`` swap is exempt, since swapping the generator is the experiment.
* **5** — a later candidate whose bars/overlay sha differ from the first candidate's.
* **6** — this window/arm is already registered, or a tier already ran for it.
* **7** — the owner's attestation does not describe THIS serve, or the serving soak does not
  discharge OI-289's precondition. The attestation half: it is not a JSON object (a quoting
  slip), it still carries the printed example's ``<bracket tokens>``, one of the FIVE required
  keys ``{vllm_build, served_name, quantization, max_model_len, max_tokens_cap}`` is absent or
  records nothing, its ``max_model_len`` disagrees with the value tier 0 read off the served
  engines, its ``vllm_build`` does not name EVERY build tier 0 confirmed off those engines'
  ``/version`` (round-4 F2; round-5 F5 made that containment ``all`` — over a confirmed set the
  exit-3 door above has already shown to be ONE build), or its ``served_name`` is not among the weights the DISPATCHER reports for the
  served extract engines (fold F2 — a typed string is not a mechanism where a machine read
  exists). Required keys are matched BY KEY NAME: a value under a renamed spelling
  (``vllm_version`` — what the w1 candidate record says — or ``served_model``) never satisfies
  the requirement, and the refusal names the rename, so one key name means one thing across
  every window's records (plan `[M11]`/`[W8]`/`[V18]`). The soak half has two doors. Its NUMBERS
  are lane E2's ``soak.soak_refusal``, CALLED by name (`_soak_refusal`; the copy this module
  once carried, and the parity test that pinned it, went at the S71 merge) — read its docstring
  for the current list, which is longer than the plan's `[W3]` triad: the artefact absent, not
  an object, malformed, ``exit_reason`` other than ``completed``, ``minutes_under_load`` (NOT
  wall ``minutes``, which GROWS with the drain tail — fold-2 F1) shorter than the pre-registered
  ``--soak-minutes``, a non-zero ``dispatch_engine_down_count``, a journal count above that
  audit count, a non-zero ``requests.errors``, and E2's own additions (the extract/OCR widths,
  the attested engine count and names, an identity that MOVED between before and after, threads
  that died before the deadline, a stage with zero requests). Its BINDING to this serve is
  arms-owned (`_soak_binding_refusal`, fold-3 F1): the body's ``window``/``arm`` stamp must name
  THIS registration and its ``engine_identity_after`` weights must equal the dispatcher's for
  every served extract engine, and its ``attested_extract_aliases`` must be the very set this
  registration attests, of at least the pre-registered size (``soak.REQUIRED_EXTRACT_ENGINES``,
  read by name) — round-5 F4: a bona-fide two-engine soak plus ``--aliases km-extract-1`` on the
  one-engine-down plane cleared every other door and registered a ONE-engine arm, the confounded
  reading `[N1]` this round exists to avoid. So a soak copied out of the sibling arm's directory — the default
  state on disk, since both 1b arms share one run root and ``soak`` will not overwrite without
  ``--force`` — is not a discharged precondition. The serving build is a NAMED confound of the
  E6 reading — the w1 incumbent's
  tiers 0-2 ran on ``0.11.2-dev`` and everything after it on ``0.19.1rc1.dev29`` — and the w1
  candidate's frozen record carries ``vllm_version: ""`` because of a shell-quoting error in the
  registration runline. Exit 6 forbids re-registration, so that record can never be fixed; prose
  in the PREREG did not prevent it, and a refusal at the door does (OI-289, plan `[M11]`).

Tier 0 is EXEMPT from both `load_arm` and the exit-6 glob (F6): tier 0 is what decides whether
registering is sane at all, so the order is ``tier0`` → ``arm-register`` → every other tier.
**And because it decides that, it is READ here** (`[M2]`, Fable review session 68). Before the
fold, a DISQUALIFIED tier 0 — an alias that does not resolve, two engines carrying different
weights, the wrong ``max_model_len``, constrained decoding broken — stopped nothing: the arm
registered, every tier ran, and the scorecard turned the disqualification into one line in a
``flags`` list that no verdict rule reads. "The serve is not measurable" now costs the operator
an exit 3 at the door, which is the only place refusing is cheap.

Why the freeze checks live HERE and not only in the scorecard: registration is the act that
attaches numbers to a pin. A candidate registered against ``--bars /tmp/softer.toml``, or into a
run root under ``/tmp`` that no commit will ever contain, produces a record whose ``bars_sha256``
is real and whose provenance is nothing. Both are exit 4 for a candidate. Dry runs keep working
because the INCUMBENT is exempt from the run-root rule: a baseline under ``/tmp`` is a rehearsal,
and no pin is set against a rehearsal.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NoReturn

from km.common.serving import (
    MODEL_INFO_PATH,
    MODELS_PATH,
    SERVING_READ_SOURCE,
    engine_weights,
    gateway_alias_engines,
    gateway_alias_routes,
    http_get_json,
)
from model_validator import REPO_ROOT
from model_validator import bars as bars_mod
from model_validator.common import (
    DEFAULT_WINDOW,
    W2_RETRIEVAL,
    WINDOWS,
    RunPaths,
    dispatch_snapshot,
    homogeneous_weights,
    served_extract_engines,
    sha256_file,
    utc_now,
    write_json,
)

__all__ = [
    "ArmMissing",
    "ArmRecord",
    "SOAK_WAIVERS",
    "SoakWaiver",
    "WAIVED_SOAK_DOORS",
    "soak_waiver_source_refusal",
    "PACK_IDENTITY_KEYS",
    "RETRIEVAL_PACK_MANIFEST_REL",
    "W2_RETRIEVAL_ALIASES",
    "W2_SERVING_PIN_ALIASES",
    "FROZEN_W1_ALIASES",
    "default_aliases",
    "attested_int",
    "bars_path_for",
    "build_under",
    "is_unfilled_token",
    "load_arm",
    "overlay_path_for",
    "read_pack_identity",
    "register_arm",
    "required_key_refusals",
    "serving_build",
    "SERVING_PIN_SOURCE",
    "engine_weights",
    "gateway_alias_engines",
    "read_serving_pin",
    "soak_required",
    "stamp",
    "tier0_confirmed_builds",
    "tier0_served_windows",
    "w2_arm_refusal",
]


def default_aliases() -> tuple[str, ...]:
    """``--aliases``' default: the CONFIGURED extract engines (OI-434, 2026-09-20).

    It was the module constant ``DEFAULT_ALIASES = ("km-extract-1", "km-extract-2")`` — true of
    the serve every PINNED window ran on and false the morning the owner re-served extraction as
    ONE tensor-parallel engine. A default that names an engine nothing answers on registers an
    arm whose alias set the dispatcher cannot confirm, which is exactly what round-5 F4's alias
    doors exist to refuse; reading `[extraction].endpoints` makes the default follow the serve.
    """
    from extract_engines import configured_extract_aliases

    return configured_extract_aliases()


#: The two-engine set every FROZEN window (w1, w1b) was registered on. A RECORD, not a default:
#: `arms.load_arm` reads those aliases back out of each arm's own ``arms.json``.
FROZEN_W1_ALIASES = ("km-extract-1", "km-extract-2")


def bars_path_for(window: str = DEFAULT_WINDOW) -> Path:
    """``window``'s canonical bars file `[B1]`.

    A FUNCTION, not the old module-level ``BARS_PATH`` constant: one path per campaign was what
    left round 1b with nowhere to pin, and an argparse default evaluated at import time cannot
    depend on ``--window``. Callers that read a bar (`tier2.resolve_min_decode_tps`,
    `scope_probe.pinned_directional_family_n`) pass the window they are running.
    """
    return bars_mod.canonical_bars(window, REPO_ROOT)


def overlay_path_for(window: str = DEFAULT_WINDOW) -> Path:
    """``window``'s canonical scope alias overlay `[B1]`/`[V5]`."""
    return bars_mod.canonical_overlay(window, REPO_ROOT)


#: The arm name that means "the model already in production". Everything else is a candidate,
#: and candidacy is DERIVED from the name — never operator-supplied (N-2b).
INCUMBENT = "incumbent"

#: The ONE attestation key that must carry the serving build. The plan names this spelling
#: (`[M11]`: "``vllm_build`` REQUIRED non-empty by ``arm-register``"), and one required name is
#: what makes the confound greppable across windows: an accept-either rule leaves half the
#: records under each spelling and every later reader guessing which one an arm used
#: (OI-289, plan `[M11]`; fold `[W8]`).
SERVING_BUILD_KEY = "vllm_build"

#: The older spelling a real record carries (session 69's candidate record). RECOGNISED so the
#: refusal can name the rename instead of reading as "your key is missing" to an operator who
#: can see it in the runline — never ACCEPTED. The frozen w1 records keep loading regardless:
#: only `register_arm` refuses (OI-289, fold `[W8]`).
LEGACY_BUILD_KEYS = ("vllm_version",)

#: Every spelling a record may carry, required one first — for the `<bracket token>` check and
#: for reporting what a refused attestation actually held.
SERVING_BUILD_KEYS = (SERVING_BUILD_KEY, *LEGACY_BUILD_KEYS)

#: The FULL required-key set of the owner's serving attestation (plan `[V18]`/`[M11]`, OI-289):
#: every one present, non-empty, non-placeholder — and matched BY KEY NAME. The w1 candidate
#: carried `vllm_version: ""` and no `vllm_build` at all, so a presence check on the wrong name
#: passes while nothing is recorded; that is why the set is a set of NAMES and a value under a
#: renamed key never satisfies its requirement.
REQUIRED_ATTESTATION_KEYS: tuple[str, ...] = (
    SERVING_BUILD_KEY,
    "served_name",
    "quantization",
    "max_model_len",
    "max_tokens_cap",
)

#: The two required keys whose value is a NUMBER, not prose, and which must be POSITIVE — both
#: are counts of tokens, and `0`/`-1` is not a served window or an output cap (fold F4).
#: `max_model_len` is CROSS-CHECKED against tier 0's machine read of the served window;
#: `max_tokens_cap` is the owner's ONE symmetric output cap and is RECORDED, not gated — no
#: reader outside this module compares it today, and it stays a declaration until tier 0 reads
#: the served output cap. Either way `"65 535"` or `65535.5` recorded as a "value" is a reading
#: nobody can compare. Accepted forms are documented on :func:`attested_int`.
INTEGER_ATTESTATION_KEYS: tuple[str, ...] = ("max_model_len", "max_tokens_cap")

#: Older spellings ACTUALLY found in this repo's own records and runlines, per required key.
#: `vllm_version` is the w1 candidate's frozen spelling (`eval/reports/session-69/e6/arms.json`);
#: `served_model` is the spelling the Task-1 build plan's dry-run runline printed
#: (`docs/plans/evolution-2/e6-validator-build-plan.md`) and the one the arms test fixture
#: carried. RECOGNISED so a refusal can name the rename — never ACCEPTED (fold `[W8]`): one key
#: name means one thing across every window's records. Evidence-based, not imagined: a hint for
#: a spelling no record uses would teach an operator a key that never existed.
LEGACY_ATTESTATION_KEYS: dict[str, tuple[str, ...]] = {
    SERVING_BUILD_KEY: LEGACY_BUILD_KEYS,
    "served_name": ("served_model",),
}

#: What the refusal ADDS for a key whose legitimate value can look like a placeholder. An
#: unquantized serve is a real case (a BF16 candidate), and `"none"` cannot be told apart from
#: an unfilled field — so it stays refused and the message names the spellings that record the
#: same fact unambiguously (fold F3). One key, one sentence: a per-key placeholder set would
#: make `"none"` mean "unquantized" in one column and "hole" in every other.
PLACEHOLDER_HINTS: dict[str, str] = {
    "quantization": (
        "; an UNQUANTIZED serve attests a SPELLED value — 'bf16', 'fp16' or 'unquantized' — "
        "never 'none'/'null', which no reader can tell apart from a field nobody filled in"
    ),
}

#: Values that LOOK filled in and record nothing. `""` is the failure that actually happened;
#: these are the same hole with text in it, and a build string nobody can look up is worth no
#: more than a blank one for a confound the scorecard has to name (OI-289, plan `[M11]`).
#: Compared casefolded, after stripping whitespace.
BUILD_PLACEHOLDERS = frozenset(
    {"", "-", "--", "?", "??", "n/a", "na", "none", "null", "tbd", "tbc", "todo", "unknown", "xxx"}
)

#: The shape the refusal prints. One line, copy-pasteable AS A SHAPE, with the quoting that the
#: w1 registration got wrong: single quotes around the whole JSON object. The two values that
#: are properties of THIS serve — the served name and the build — are `<bracket tokens>`, and
#: :func:`is_unfilled_token` refuses them: an example carrying a plausible literal build (and
#: the candidate's served_name, printed at the incumbent too) teaches the operator to register a
#: TRUTHFUL-LOOKING wrong record, which exit 6 then freezes — the same [M11] failure with text in
#: the hole instead of nothing (OI-289, Fable review of this lane).
ATTESTATION_EXAMPLE = (
    # No apostrophes inside: the whole object is wrapped in SHELL single quotes, and an
    # apostrophe in a token would close them — printing an example that cannot be run.
    # The key set is the plan's required one — {vllm_build, served_name, quantization,
    # max_model_len, max_tokens_cap}, ALL FIVE enforced by `required_key_refusals` (`[V18]`),
    # with the two integers as JSON numbers — and it is byte-comparable with the README's step-1b
    # runline (`test_e6_scripts`): two canonical shapes is how an operator learns a third.
    '--attestation-json \'{"served_name": "<the weights value from tier0 engine_identity>", '
    '"quantization": "FP8", "max_model_len": 65535, "max_tokens_cap": 30720, '
    '"temperature_override": true, '
    '"thinking_parser": false, '
    '"vllm_build": "<paste the /version output of each served engine>", '
    '"attested_by": "owner (AskUserQuestion, session N)"}\''
)

#: Attestation keys whose value is a property of THIS serve and therefore cannot be carried over
#: from an example or a previous arm. Checked for unedited `<bracket tokens>` at registration.
PER_SERVE_KEYS = ("served_name", "served_model", *SERVING_BUILD_KEYS)

#: Where the soak artefact lives, relative to the arm directory. Lane E2's `soak.SOAK_REL` and
#: `scorecard.SOAK_REL` name the same file; `test_the_soak_file_name_is_the_one_the_scorecard_reads`
#: pins the three equal. (Not imported: `soak` imports `ocr_arm`, which imports this module.)
SOAK_REL = "soak.json"

#: The dispatcher alert the soak's zero-tolerance count is over. Equal to `soak.ALERT_KIND`.
ALERT_KIND = "DISPATCH_ENGINE_DOWN"


# --------------------------------------------------- the OWNER SOAK WAIVER (R11, session 88)


@dataclass(frozen=True)
class SoakWaiver:
    """ONE owner ruling waiving the serving soak for ONE ``(window, arm)`` pair.

    Frozen because it is a record of something already decided: the row is the ruling's carrier
    inside the harness, and a mutable one would let a caller re-point the citation at run time,
    which is the whole class the design exists to exclude (R11's own words: "the waiver needs a
    NON-MODEL carrier … never a relaxed refusal").
    """

    #: The ruling id the OPERATOR must name on the runline (`--soak-waived-by-owner R11`).
    ruling: str
    #: As the source row states it — "~04:30Z", not a false-precision timestamp (MINOR-4).
    ruled_utc: str
    #: Repo-relative path to the document carrying the ruling's own row.
    source: str
    #: A substring of the ruling's row that must still be there. LOAD-BEARING: it makes a
    #: re-worded ruling refuse until this registry row is re-reviewed, which is the correct
    #: behaviour — a changed ruling is a changed waiver.
    quote: str


#: Owner soak waivers — one row per ``(window, arm)``. Adding a row is a REVIEWED COMMIT citing
#: an owner ruling; no flag, env var or config key can add one at run time, and an arm or a
#: window WITHOUT a reviewed row has none by construction (session 89 added a second row, S89-R3). `test_the_waiver_registry_has_exactly_one_row…`
#: pins both the count and that the cited row still reads as it did.
SOAK_WAIVERS: dict[tuple[str, str], SoakWaiver] = {
    (W2_RETRIEVAL, INCUMBENT): SoakWaiver(
        ruling="R11",
        ruled_utc="2026-09-14 ~04:30Z",
        source="eval/reports/session-87/owner-rulings.md",
        quote=(
            "no need whatsoever for a 120-minute soak, or any soak, on a retrieval stack "
            "that has been used extensively already"
        ),
    ),
    # Session 89, owner ruling S89-R3: the reasoning-effort "low" RE-SERVE of the same 27B weights
    # (`Qwen/Qwen3.8-27B-FP8`, TP-2, --max-num-seqs 12) — waived after those weights held the
    # 120.00-minute width-12 soak of arm `qwen38-27b` (567 requests, 0 empties, 0 errors) the
    # same day; the effort setting is the ONE untested difference, and the harness cannot read
    # it (the identity is the weights root; the fingerprint and the three-way probe read IDENTICAL
    # to the medium serve), so ONLY the arm LABEL, the attestation NOTE and `registered_utc`
    # distinguish the two arms — operator-asserted, never a machine read (Fable, s89-r3 MAJOR-1).
    (W2_RETRIEVAL, "qwen38-27b-low"): SoakWaiver(
        ruling="S89-R3",
        ruled_utc="2026-09-15 ~05:15Z",
        source="eval/reports/session-89/owner-rulings.md",
        quote="I waive the soak, no need for that.",
    ),
}

#: The three exit-7 doors a matched waiver stands down, BY NAME — printed to stderr at
#: registration and recorded on the arm. The usage door is NOT among them: it is entered and
#: SATISFIED on the waived path (round-1 NOTE-1), and `soak_required` is untouched.
WAIVED_SOAK_DOORS: tuple[str, ...] = ("soak_json_exists", "soak_refusal", "soak_binding_refusal")


def soak_waiver_source_refusal(repo_root: Path | str, waiver: SoakWaiver) -> str | None:
    """Does ``waiver.source`` still carry THIS ruling's row? The reason, or None.

    The tamper evidence, and it is deliberately a ONE-ROW match (round-1 MINOR-4): a growing
    rulings table carries many ``| RN |`` rows and the word WAIVED somewhere, so "the file
    contains both tokens" passes on two unrelated rows. What is asserted is that a SINGLE LINE
    carries the ruling id, the word ``WAIVED`` and the pinned :attr:`SoakWaiver.quote`.

    Pure — it reads a file and returns a string — so both the registration door and the
    scorecard's render-time re-check call the same reader rather than keeping two copies.
    """
    path = Path(repo_root) / waiver.source
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return (
            f"the owner ruling {waiver.ruling} is cited from {path}, and that file does not "
            "exist or could not be read. A waiver whose citation cannot be opened is a "
            "precondition nobody can check"
        )
    pattern = rf"^\| {re.escape(waiver.ruling)} \|.*WAIVED.*{re.escape(waiver.quote)}.*$"
    if re.search(pattern, text, flags=re.MULTILINE) is None:
        return (
            f"{path} carries no row matching the registered waiver: ONE row must name "
            f"{waiver.ruling}, say WAIVED and quote {waiver.quote!r}. Either the ruling was "
            "re-worded — in which case `arms.SOAK_WAIVERS` needs a REVIEWED update, not a "
            "relaxed check — or this is not the document the registry cites"
        )
    return None


def is_unfilled_token(value: object) -> bool:
    """True for an unedited `<…>` placeholder token out of :data:`ATTESTATION_EXAMPLE`.

    WHY a shape test and not a literal list: the trap is an operator pasting the printed example
    without substituting the per-serve values, and the example's wording will drift. Anything
    wrapped in angle brackets is by construction something the example could not know
    (OI-289, plan `[M11]`).
    """
    return isinstance(value, str) and value.strip().startswith("<") and value.strip().endswith(">")


def serving_build(attestation: dict) -> str | None:
    """The attested serving build, or ``None`` when the attestation records none.

    Only :data:`SERVING_BUILD_KEY` is read. ``None`` covers every shape that records nothing:
    the key absent (including the legacy ``vllm_version`` spelling ALONE), a non-STRING value
    (``True`` or a dict would otherwise be stringified into a "build"), the value empty or
    whitespace-only (the w1 candidate's ``vllm_version: ""``), an unedited `<bracket token>`
    from the printed example, and a placeholder from :data:`BUILD_PLACEHOLDERS`. Pure: only
    `register_arm` turns a ``None`` here into a refusal. `load_arm` never calls it, because the
    frozen w1 records — one of which HAS no build — must keep loading for every tier that stamps
    through them (OI-289, plan `[M11]`; fold `[W8]`).
    """
    return build_under(attestation, SERVING_BUILD_KEY)


def build_under(attestation: object, key: str) -> str | None:
    """The real build string stored at ``key``, or ``None`` when that key records nothing.

    Split out of :func:`serving_build` so the refusal can ask the SAME question of the legacy
    spelling — "does this key hold a build a human could look up?" — without a second, drifting
    copy of the placeholder rules (fold `[W8]`).
    """
    if not isinstance(attestation, dict):
        return None
    raw = attestation.get(key)
    if not isinstance(raw, str) or is_unfilled_token(raw):
        return None
    value = raw.strip()
    if not value or value.casefold() in BUILD_PLACEHOLDERS:
        return None
    return value


def attested_int(attestation: object, key: str) -> int | None:
    """The integer recorded at ``key``, or ``None`` when that key records no integer.

    ACCEPTED: a JSON integer (``65535``) and a decimal-integer STRING (``"65535"``, surrounding
    whitespace stripped, an optional leading sign). The string form is accepted deliberately:
    the attestation reaches the tool through a shell single-quoted JSON literal, and an operator
    quoting a number there is making a typo of syntax, not of fact — refusing it would cost a
    re-registration that exit 6 makes expensive, for a value that is unambiguous.

    REFUSED (``None``): a missing key, ``True``/``False`` (``bool`` is an ``int`` subclass in
    Python and ``True`` would otherwise read as the window 1), a float (``65535.0`` is a
    measurement, not a served window; and ``65535.5`` is nothing), a non-decimal string, and
    the empty string. The refusal is per-KEY-NAME like every other required-key rule.
    """
    if not isinstance(attestation, dict):
        return None
    raw = attestation.get(key)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if text and (text.lstrip("+-").isdigit()):
            return int(text)
    return None


def required_key_refusals(attestation: object) -> dict[str, str]:
    """``{key: why}`` for every REQUIRED attestation key this attestation does not satisfy.

    Empty dict = the five-key set is satisfied. Each ``why`` is the operator's diagnosis, so it
    distinguishes "absent" from "present and records nothing" from "present under the RENAMED
    key" — the last being the w1 failure (`vllm_version: ""`), which a presence check on the
    wrong name would have passed (plan `[V18]`, OI-289).
    """
    body = attestation if isinstance(attestation, dict) else {}
    why: dict[str, str] = {}
    for key in REQUIRED_ATTESTATION_KEYS:
        if key in INTEGER_ATTESTATION_KEYS:
            value = attested_int(body, key)
            if value is not None and value > 0:
                continue
            if value is not None:
                # fold F4: a token count of 0 or less describes no serve. Refused with the
                # number named, so the operator sees WHICH value is impossible rather than
                # "records no integer" for a key that plainly holds one.
                reason = (
                    f"records {value} — a served window and an output cap are POSITIVE counts "
                    "of tokens; 0 or a negative value describes no serve"
                )
            else:
                reason = (
                    "absent — it must be a POSITIVE INTEGER (or a decimal-integer string)"
                    if key not in body
                    else f"records no integer (found {body.get(key)!r})"
                )
        else:
            if build_under(body, key) is not None:
                continue
            reason = (
                "absent"
                if key not in body
                else f"records nothing (found {body.get(key)!r} — empty, a placeholder, a "
                "<bracket token> or not a string)" + PLACEHOLDER_HINTS.get(key, "")
            )
            if key == SERVING_BUILD_KEY:
                # The `[M11]` refusal's own words, kept verbatim inside the five-key message:
                # it is the phrase the README, the run-arm pre-flight hint and this file's
                # older tests all name, and the build is the confound the whole door exists for.
                reason = f"no serving BUILD string — {reason}"
        renamed = [
            legacy
            for legacy in LEGACY_ATTESTATION_KEYS.get(key, ())
            if (
                attested_int(body, legacy) is not None
                if key in INTEGER_ATTESTATION_KEYS
                else build_under(body, legacy) is not None
            )
        ]
        if renamed:
            reason += (
                f"; the value IS here, under {renamed} — that key was RENAMED to {key!r}, so "
                f"re-send the same value under {key!r}"
            )
        why[key] = reason
    return why


def tier0_served_windows(paths: RunPaths) -> list[int]:
    """The served ``max_model_len`` values tier 0 read off this arm's engines, if it recorded any.

    Read from ``tier0.json``'s ``window`` checks (``tier0.py`` writes
    ``detail = {"alias", "expected_window", "max_model_len", …}`` for each alias), which is the
    MACHINE read of what the engine reports — never the attestation and never the pinned config.
    Returns the distinct values, sorted; empty when tier 0 has not run, is unreadable, or
    recorded no such row (a w1 record, or a `--allow-undisqualified-skip` rehearsal).
    """
    body = _read_json_or_none(paths.arm_dir / "tier0" / "tier0.json")
    if not isinstance(body, dict):
        return []
    found: set[int] = set()
    for check in body.get("checks") or []:
        if not isinstance(check, dict) or check.get("name") != "window":
            continue
        detail = check.get("detail")
        if not isinstance(detail, dict):
            continue
        value = detail.get("max_model_len")
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        found.add(value)
    return sorted(found)


def tier0_confirmed_builds(paths: RunPaths) -> list[str]:
    """The vLLM builds tier 0 CONFIRMED off this arm's served engines, if it recorded any.

    Read from ``tier0.json``'s ``versions`` block — ``tier0.engine_versions`` writes
    ``{alias: {build, build_raw, served_ids, identity_confirmed, served, error}}``, the engine's
    own ``/version`` string, kept only when ``/v1/models`` answered as that alias
    (``identity_confirmed``; a shared-port cross-phase read leaves ``build`` at ``None``). The
    scorecard's `[X11]` build-equality withhold reads the same block.

    Returns the distinct confirmed builds, sorted; empty when tier 0 has not run, is unreadable,
    recorded no ``versions`` (a w1 record, a `--allow-undisqualified-skip` rehearsal), or
    confirmed none of them — "unread" is never "agreed" (round-4 F2).
    """
    body = _read_json_or_none(paths.arm_dir / "tier0" / "tier0.json")
    if not isinstance(body, dict):
        return []
    versions = body.get("versions")
    if not isinstance(versions, dict):
        return []
    found: set[str] = set()
    for row in versions.values():
        if not isinstance(row, dict) or not row.get("identity_confirmed"):
            continue
        build = row.get("build")
        if isinstance(build, str) and build.strip():
            found.add(build.strip())
    return sorted(found)


def _pin_norm(pin: Any) -> dict[str, list[str]]:
    """A serving pin in comparable form: ``{alias: sorted(weights)}`` (see `read_serving_pin`)."""
    if not isinstance(pin, dict):
        return {}
    return {str(k): sorted(str(x) for x in (v or [])) for k, v in pin.items()}


def _tier0_serving_pin(paths: RunPaths) -> dict | None:
    """The serving pin tier 0 recorded for this arm, or None when it recorded none.

    Written only by the WINDOW-2 form (`tier0._run_tier0_w2`); a w1/w1b body has no such key,
    and neither does a rehearsal that skipped tier 0. None therefore means "not read", which is
    never "agreed" — the caller stands the drift door down by name rather than refusing.
    """
    body = _read_json_or_none(paths.arm_dir / "tier0" / "tier0.json")
    if not isinstance(body, dict):
        return None
    pin = body.get("serving_pin")
    return dict(pin) if isinstance(pin, dict) else None


def _unserved_aliases(snap: dict, aliases: Sequence[str]) -> list[str]:
    """Lane E2's `soak.unserved_aliases`, called by name — the aliases the dispatcher is NOT
    serving right now, reading BOTH ``engines[alias].down`` and a ``None`` identity.

    Deferred import for the same reason as :func:`_soak_refusal`: `soak` imports `ocr_arm`,
    which imports this module. Called rather than re-derived because "unserved" must mean ONE
    thing across the campaign: the soak refuses a serve this function names, so a door that
    computed it differently could admit an arm the soak would have refused (round-4 F1).
    """
    from model_validator import soak as soak_mod

    return soak_mod.unserved_aliases(snap, list(aliases))


def _unattested_aliases(snap: dict, aliases: Sequence[str]) -> list[str]:
    """Lane E2's `soak.unattested_extract_aliases`, called by name — the extract engines the
    dispatcher IS serving that this registration's ``--aliases`` does not name (round-5 F4).

    ``--aliases`` steers nothing: `km-dispatch` free-places extract work across every served
    extract engine, so a registration narrower than the serve records a machine other than the
    one that will answer. E2 applies the same predicate to the soak's flag for the same reason,
    and calling ITS function is what keeps "which engines does this set attest" meaning one
    thing on both sides of the precondition. Deferred import: `soak` imports `ocr_arm`, which
    imports this module.
    """
    from model_validator import soak as soak_mod

    return soak_mod.unattested_extract_aliases(snap, list(aliases))


def _attested_aliases(snap: dict, aliases: Sequence[str]) -> list[str]:
    """Lane E2's `soak.attested_extract_aliases`, called by name — the extract engines THIS
    registration attests it is measured on: ``--aliases`` ∩ the dispatcher's served
    ``engine_identity`` set, de-duplicated (round-5 F4).

    Derived from the SNAPSHOT, never from the length of the flag: `--aliases km-extract-1,
    km-extract-1` is one engine named twice, and E2 found that exact manoeuvre attesting a
    one-engine serve as the two-engine machine. Deferred import, as above.
    """
    from model_validator import soak as soak_mod

    return soak_mod.attested_extract_aliases(snap, list(aliases))


def _window_plane(window: str) -> str:
    """Which PLANE this window's serve is (`soak.PLANE_INGESTION` / `PLANE_GENERATION`).

    Round-1 MAJOR-1: three of this module's dispatcher doors are keyed on the dispatcher's
    ``engine_identity`` map, which is EXTRACT-ONLY by design (`km/dispatch/server.py` builds it
    under ``capability == "extract"`` and the S72 incident is why the recovery path refuses to
    grow it). On the real window-2 plane ``/status`` carries all four aliases under ``engines``
    and NONE under ``engine_identity``, so ``arm-register --window w2-retrieval`` died at
    ``exit 3`` — "reported no engine identity" — before any of the pre-step's own doors ran.
    Widening the dispatcher's map is NOT the fix (the soak's served-extract read and that
    incident both depend on it staying extract-only); reading the plane is.

    An UNRULED window resolves to ingestion, which is deliberately the conservative answer:
    `_soak_refusal` has already refused such a window by name, so nothing reaches these doors,
    and a window with no ruling must never take the relaxed path by default.
    """
    from model_validator import soak as soak_mod

    try:
        return soak_mod.window_load(window).plane
    except soak_mod.LoadUnruled:
        return soak_mod.PLANE_INGESTION


def _attested_serving_aliases(snap: dict, aliases: Sequence[str]) -> list[str]:
    """Lane E2's `soak.attested_serving_aliases`, called by name — the GENERATION plane's
    attested set, derived from the dispatcher's ``engines`` map because ``engine_identity`` names
    none of these aliases. Deferred import, as with its extract sibling."""
    from model_validator import soak as soak_mod

    return soak_mod.attested_serving_aliases(snap, list(aliases))


def _required_extract_engines(window: str | None = None) -> int:
    """Lane E2's `soak.REQUIRED_EXTRACT_ENGINES` — the PRE-REGISTERED number of extract engines
    an arm in this campaign may be read on (plan Rev 8.1 §5 row 10). Read by NAME so the two
    doors that carry it (E2's numbers door, over the soak's recorded count; this module's
    binding door, over the serve being registered) cannot drift apart, and so lowering it is one
    owner waiver in one place rather than a flag an operator can choose.

    ``window`` (`[OPEN-2]`) reads it out of `soak.WINDOW_LOAD` instead, which for the two
    ingestion windows IS `REQUIRED_EXTRACT_ENGINES` and for a generation window is that
    window's own ``[soak].attested_engines``. An UNRULED window falls back to the constant and
    `_soak_refusal` has already refused by then with the act-13 message — the count is never
    invented here.
    """
    from model_validator import soak as soak_mod

    if window is not None:
        try:
            load = soak_mod.window_load(window)
        except soak_mod.LoadUnruled:
            return int(soak_mod.REQUIRED_EXTRACT_ENGINES)
        if load.plane == soak_mod.PLANE_GENERATION:
            return int(load.attested_engines)
        return int(load.extract_engines)
    return int(soak_mod.REQUIRED_EXTRACT_ENGINES)


def _read_json_or_none(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _soak_refusal(
    body: object, minutes_required: float, *, window: str | None = None
) -> str | None:
    """Lane E2's `soak.soak_refusal`, called by name — the numbers-only door (S71 merge).

    While the lanes ran in parallel this module carried a COPY of that reader and a parity test
    kept the two equal; at the merge the copy was deleted so the writer and this door cannot
    drift. The import is deferred because `soak` imports `ocr_arm`, which imports this module.
    `_soak_binding_refusal` below stays arms-owned: WHOSE soak this is is this door's question.

    ``window`` (`[OPEN-2]`, W8-2-P0) hands the door THIS window's pre-registered load — the
    widths and the engine count that used to be `soak_refusal`'s module-level defaults and are
    now `soak.WINDOW_LOAD`'s rows. It is resolved here rather than inside the door so an UNRULED
    window refuses at `arm-register` with the act-13 message instead of falling back to the
    ingestion constants; the ingestion windows resolve to exactly the numbers the defaults
    carried, so their verdicts do not move. Omitting it keeps the old call shape for any caller
    that has no window in hand.
    """
    from model_validator import soak as soak_mod

    if window is None:
        return soak_mod.soak_refusal(body, minutes_required)
    try:
        load = soak_mod.window_load(window)
    except soak_mod.LoadUnruled as err:
        return str(err)
    return soak_mod.soak_refusal(body, minutes_required, load=load)


def _waived_generate_cap(snap: dict, window: str) -> tuple[int | None, int | None, str | None]:
    """Refusal 15 FOR A WAIVED ARM: ``(cap, width, refusal)`` off the dispatcher snapshot.

    MAJOR-1. `soak._generate_cap_refusal` — refusal 15 — reads ``engine_caps`` off ``soak.json``
    and is reached only through `soak.soak_refusal`, so an arm registering WITHOUT a soak drops
    it silently. What it exists to enforce is R6 consequence (a), "both arms run under cap 12":
    every load thread self-admits at `/acquire` (OI-390), so a dispatcher admitting fewer than
    the pre-registered generate width means the concurrency actually reached is the CAP. That is
    a D-IMPL-191 rule and it needs a NON-MODEL mechanism whichever way the arm registers; here
    the mechanism is the SAME cap, read off the one `/status` snapshot `register_arm` already
    holds instead of off an artefact that does not exist.

    E2's own text is not reused: its every sentence names ``soak.json`` as the thing that
    records the cap, and on this path nothing does — the reading is live. The NUMBER and the
    rule are E2's (`soak.window_load(window).generate_width`, the same reader `_soak_refusal`
    resolves), which is what keeps the two doors on one pre-registration.
    """
    from model_validator import soak as soak_mod

    try:
        load = soak_mod.window_load(window)
    except soak_mod.LoadUnruled as err:
        return None, None, str(err)
    width = int(load.generate_width)
    row = (snap.get("engines") or {}).get(soak_mod.GENERATE_ALIAS)
    cap = row.get("cap") if isinstance(row, dict) else None
    if isinstance(cap, bool) or not isinstance(cap, int):
        return (
            None,
            width,
            f"the dispatcher reports cap={cap!r} for {soak_mod.GENERATE_ALIAS!r} (engines), not "
            "an integer — the per-engine admission cap is the ceiling on the concurrency this "
            "arm's legs can actually reach, and an unread cap is not an adequate one. "
            "Restart km-dispatch (job-idle first) and re-probe",
        )
    if int(cap) < width:
        return (
            int(cap),
            width,
            f"the dispatcher admits {int(cap)} on {soak_mod.GENERATE_ALIAS!r} against a "
            f"PRE-REGISTERED generate width of {width}. Every request self-admits via /acquire, "
            f"so {width - int(cap)} of them would queue and the concurrency held would be "
            f"{int(cap)}, not {width} (refusal 15; R6 consequence (a): both arms run under cap "
            f"{width}). The cap follows the owner's STATED serve (R-142-98): ask the owner to restate "
            "it, then `km serve-arrangement set` + `km dispatch reload`, then register",
        )
    return int(cap), width, None


def _weights_of(block: object) -> list[str]:
    """The ``weights`` list off one per-alias identity block, normalised for comparison.

    Sorted strings, because neither the dispatcher's order nor the JSON round trip is meaningful
    — the same rule `common._fingerprint` uses when it decides what "the same engine" means.
    """
    if not isinstance(block, dict):
        return []
    return sorted(str(w) for w in (block.get("weights") or ()))


def _soak_binding_refusal(
    body: object,
    *,
    window: str,
    arm: str,
    identity: dict,
    served: Sequence[str],
    attested: Sequence[str] | None = None,
) -> str | None:
    """Is THIS ``soak.json`` a soak OF THIS serve, in THIS arm directory? (fold-3 F1, OI-289)

    `_soak_refusal` — lane E2's reader, which this module must not diverge from — reads the
    soak's NUMBERS and nothing else: how long it held, how many requests failed, how many
    engines went down. It never asks whose soak it is, and neither did this door until now, so
    the reading did not move at all with WHICH serve was soaked. Construct validity (a): the
    property the gate exists for is "the serve being registered held for N minutes"; a file
    that satisfies the numbers satisfies it whatever model produced it.

    That is not a hypothetical in round 1b. Both arms share ONE run root and the PRODUCTION
    aliases; the incumbent soaks first; `soak` refuses to overwrite an existing artefact
    without `--force`, so a stale or copied `soak.json` sitting in the arm dir is the DEFAULT
    state on disk when the candidate is served — and exit 6 then freezes the record. Demonstrated
    live by the round-3 reviewer: an E2-shaped body naming `Qwen/Qwen3.8-27B-FP8` registered
    against a live `Qwen/Qwen3.6-35B-A3B-FP8` serve, exit 0.

    So the binding is checked against the two machine reads already in hand:

    * ``window``/``arm`` — E2's writer stamps both (`soak.run_soak`'s return). A body naming
      another arm is a file that was MOVED, and a moved file is not this arm's evidence.
    * ``attested_extract_aliases`` — WHICH engines the soak says it covered — vs the set THIS
      registration attests (``--aliases`` ∩ the dispatcher's served set). Round-5 F4: a
      bona-fide two-engine soak plus ``--aliases km-extract-1`` on the one-engine-down plane
      cleared every door above and registered a ONE-engine arm, exit 0 — the confounded reading
      (`[N1]`) the round exists to avoid, one character away from the F1 refusal. Construct (a):
      the property the gate exists for is "the serve being registered is the serve that held",
      and nothing compared the soak's own claim of which serve that was.
    * the attested count against `soak.REQUIRED_EXTRACT_ENGINES`, read by NAME: the number of
      extract engines an arm may be read on is PRE-REGISTERED (plan Rev 8.1 §5 row 10), so it is
      not a property of an operator flag. A second, independent carrier of E2's constant.
    * ``engine_identity_after[alias]["weights"]`` vs the dispatcher's
      ``engine_identity[alias]["weights"]``, for every served extract engine. AFTER, not
      before: the question is what the serve was at the END of the hold, which is the serve
      the arm is about to measure. Both values are NAMED, as with the tier-0 window and
      served_name checks, because the tool cannot know which side is wrong.

    Absent keys are a refusal, not a pass: E2 always writes them on a schema-2 window, and this
    door only runs on those windows. The same analogue already exists one tier down —
    `scorecard.tier0_identity_matches_arm_record` compares tier 0's identity to the arm
    record's for exactly this reason.

    ``attested`` is the set THIS registration attests (E2's `attested_extract_aliases` over the
    dispatcher snapshot: ``--aliases`` ∩ the served extract engines, de-duplicated).
    `register_arm` always passes it; it defaults to ``served``, which is the same set whenever
    the caller has already applied the unserved/unattested doors, so a cross-lane caller holding
    only the served list still gets both round-5 F4 checks rather than none.

    Returns the refusal text, or None when the soak is bound to this serve, arm and window.
    """
    if not isinstance(body, dict):
        # `_soak_refusal` has already refused a non-object body; nothing to add.
        return None
    for key, expected in (("window", window), ("arm", arm)):
        recorded = body.get(key)
        if recorded is None:
            return (
                f"{SOAK_REL} records no {key!r} — lane E2's soak writer stamps the window and "
                "the arm it ran for, so a body without them is not a soak this campaign wrote, "
                "and an unstamped file cannot be told apart from one copied out of another arm"
            )
        if str(recorded) != expected:
            return (
                f"{SOAK_REL} was recorded for {key} {str(recorded)!r}, but this registration is "
                f"for {expected!r} — the soak in this arm directory is another arm's evidence "
                "(both 1b arms share one run root and the production aliases, so a copied or "
                "left-behind file is the easy mistake). Run the soak for THIS serve"
            )
    attested_set = sorted({str(a) for a in (served if attested is None else attested)})
    # `[OPEN-2]`: a GENERATION soak has no extract engines to name and records its attested set
    # under `attested_aliases` (the dispatcher publishes no `engine_identity` in the retrieval
    # phase, so there is no weights read to compare either). The binding questions are the same
    # — is this THIS arm's file, and does it attest the plane being registered — so the key is
    # resolved and the weights comparison below is scoped to the engines the record identifies.
    generation = body.get("plane") == "generation"
    soaked_set = body.get("attested_aliases" if generation else "attested_extract_aliases")
    if not isinstance(soaked_set, list):
        return (
            f"{SOAK_REL} carries no "
            f"{'attested_aliases' if generation else 'attested_extract_aliases'} list — "
            "that is the soak's own "
            "claim of WHICH engines it held, and without it the numbers describe an unnamed "
            "machine"
        )
    soaked_names = sorted({str(a) for a in soaked_set})
    if soaked_names != attested_set:
        return (
            f"{SOAK_REL} attests {soaked_names}, but this registration names "
            f"{attested_set} (--aliases, intersected with the engines the dispatcher "
            "is serving). The soak is evidence about the serve it HELD; registering a NARROWER "
            "set on the same soak reads the arm on a different machine — a two-engine soak plus "
            "`--aliases km-extract-1` on a one-engine-down plane clears every other door and "
            "records a one-engine arm (round-5 F4). Register the serve that was soaked, or "
            "re-run the soak against the serve you mean to measure"
        )
    required = _required_extract_engines(window)
    if len(attested_set) < required:
        # NOTE-4: the noun and the reason are plane-specific. On the ingestion plane the count
        # is extract ENGINES and the argument is the 16-wide queue behind a per-engine cap of 8;
        # on the generation plane it is the retrieval ALIASES a composed answer crosses, and
        # borrowing the extract prose there would be a refusal explaining the wrong machine.
        noun = "serving alias(es)" if generation else "extract engine(s)"
        because = (
            (
                "a window-2 answer is composed across km-generate, km-rerank and both retrieval "
                "embedders, so an arm read on fewer of them is read on a different stack than "
                "the one the pool was labelled on"
            )
            if generation
            else (
                "the 1b legs are taken on the multi-engine serve — 16 wide over one engine is a "
                "queue behind a cap of 8, not concurrency"
            )
        )
        return (
            f"this registration is read on {len(attested_set)} {noun} "
            f"{attested_set}, below the PRE-REGISTERED "
            f"{required} (soak.WINDOW_LOAD[{window!r}]). {because} — so the count is "
            "pre-registered, never a property of `--aliases`. Restore the serve (owner-owned) "
            "and re-run tier 0 and the soak"
        )
    after = body.get("engine_identity_after")
    if not isinstance(after, dict):
        return (
            f"{SOAK_REL} carries no 'engine_identity_after' object — that block is how the soak "
            "says WHICH serve it held, and without it the numbers describe an unnamed model"
        )
    for alias in served:
        soaked = _weights_of(after.get(alias))
        serving = _weights_of(identity.get(alias))
        if generation and not soaked and not serving:
            # The retrieval plane publishes no `engine_identity` at all (probed 2026-09-13), so
            # BOTH sides are empty for every alias and there is nothing to compare. Empty on one
            # side only is still the refusal below — that would be a real disagreement.
            continue
        if not soaked:
            return (
                f"{SOAK_REL} names no weights for served extract engine {alias!r} in "
                "'engine_identity_after' — the soak did not identify the engine this arm is "
                "measured on"
            )
        if soaked != serving:
            return (
                f"{SOAK_REL} soaked {soaked} on {alias}, but the dispatcher reports {serving} "
                f"serving there now. The soak (OI-289) is evidence about the serve it HELD; a "
                "soak of another model is not a passed precondition for this one, and exit 6 "
                "would freeze the record. Re-run the soak against this serve, or serve the "
                "model that was soaked"
            )
    return None


def soak_required(window: str, bars_path: Path) -> bool:
    """Does this window's reading need a `soak.json`? `[W3]`/`[Y4]`

    The predicate is `bars.reader_rules_apply(window, bars)` — round 1b's NEW reader refusals
    apply to schema-2 / non-legacy windows only, because no w1 arm has a soak and the w1 records
    are frozen. A window outside the legacy set needs no bars file to answer (the rule applies
    whichever schema its file is written in), which matters because the incumbent commonly
    registers before its window's bars file has any content at all.
    """
    if window not in bars_mod.LEGACY_READER_WINDOWS:
        return True
    try:
        loaded = bars_mod.load(bars_path)
    except (bars_mod.BarsInvalid, OSError, ValueError):
        return False
    return bars_mod.reader_rules_apply(window, loaded)


def _opt_str(value: Any) -> str | None:
    return None if value is None else str(value)


def _opt_float(value: Any) -> float | None:
    """A recorded duration as a float, or None when the row does not carry one (an `arms.json`
    written before `soak_minutes` existed, or a legacy-window arm that has no soak)."""
    if value is None or isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _repo_rel(path: Path, repo_root: Path = REPO_ROOT) -> str:
    """``path`` relative to the repo root when it is inside it, else its absolute form."""
    resolved = Path(path).resolve()
    try:
        return str(resolved.relative_to(Path(repo_root).resolve()))
    except ValueError:
        return str(resolved)


class ArmMissing(RuntimeError):
    """No arm record for this window/arm — every tier except tier 0 requires one."""


@dataclass
class ArmRecord:
    arm: str
    window: str
    aliases: list[str]
    identity: dict
    placement: str
    attestation: dict
    registered_utc: str
    commit: str
    bars_sha256: str | None
    overlay_sha256: str | None
    bars_pinned: bool
    #: m9: WHICH files those shas were taken from, repo-relative when they live in the repo.
    #: A sha alone is not diagnosable — a reader who finds a mismatch has nothing to open.
    #: Defaulted so an `arms.json` written before this field still loads.
    bars_path: str | None = None
    overlay_path: str | None = None
    #: `M1`: the pin TAG OBJECT's sha at registration. The tag itself is a mutable ref, so
    #: "the anchor still holds" needs a value frozen at the moment the first candidate
    #: registered; the scorecard re-reads the tag and compares. None for the incumbent and for
    #: any arm registered before the tag existed.
    pin_tag_object: str | None = None
    #: fold-2 F2: the PRE-REGISTERED soak duration (minutes) this registration was checked
    #: against — the `--soak-minutes` value that `_soak_refusal` compared `minutes_under_load`
    #: to. Without it the door's own parameter lived only in the operator's shell history, so
    #: `arms.json` — which this module's docstring calls THE record of what was measured —
    #: could not say whether a 120-minute precondition or a 1-minute one was enforced, and no
    #: later reader could tell the two records apart. None for a legacy window (`w1-ingestion`,
    #: whose arms have no soak) and for any record written before this field.
    soak_minutes: float | None = None
    #: R11 (session 88): the OWNER WAIVER this arm registered under, when it registered with no
    #: soak at all. `soak_minutes` stays None on such a record, so the two fields are mutually
    #: exclusive by construction and a reader can always tell a soaked arm from a waived one —
    #: forever, which is the point: the waiver is recorded, never applied and forgotten. Keys:
    #: ``ruling``, ``ruled_utc``, ``source``, ``source_sha256_at_registration`` (RECORDED, never
    #: compared — the cited document is a table that grows, so equality would refuse a later,
    #: unrelated row), ``quote``, ``arm``, ``window``, ``doors_skipped`` (`WAIVED_SOAK_DOORS`),
    #: ``dispatcher_generate_cap`` and ``generate_width`` (refusal 15's carrier for this arm).
    #: ⚠ That cap is a REGISTRATION-TIME read: a later `km-dispatch` restart is not seen by this
    #: door. E2's soak has the same gap (its ``engine_caps`` is the BEFORE snapshot), so this is
    #: not a regression — but the record says so rather than leaving a reader to assume the
    #: number held for the legs, and the operator re-reads `/status` before the first leg.
    #: None for every soaked arm and for any record written before this field.
    soak_waiver: dict | None = None
    #: `[OPEN-10]` (PREREG-e6-w2 §5.1): the OI-341 pack's own identity — ``pool_sha256`` and
    #: ``silver_sha256`` as the pack manifest states them — recorded on EVERY window-2 arm so
    #: "one pack, both arms" is a comparison a later reader can make rather than a sentence in
    #: a pre-registration. There is NO serve term in it, deliberately. None for every other
    #: window and for any record written before this field.
    pack_identity: dict | None = None
    #: `[OPEN-10]`: this arm's SERVING PIN — the weights each of `W2_SERVING_PIN_ALIASES` was
    #: serving at registration. RE-RECORDED per arm, which is how refusal 10 ("no re-run
    #: against a changed serve without re-freezing the pack") is satisfied while the pack
    #: identity stays fixed: the generation alias is ALLOWED to move between arms and the three
    #: retrieval-side ones are not.
    serving_pin: dict | None = None
    #: `[OPEN-10]` (r1 MAJOR-3): WHICH machine read produced `serving_pin` — the gateway's
    #: `/model/info` routing table and each engine's `/v1/models`, with the URLs and the read
    #: time. A pin whose provenance is not written down is a number nobody can re-take, and the
    #: first version of this field read the DISPATCHER, which cannot see these four aliases at
    #: all. Recording the source is what makes that class of error visible in `arms.json`.
    serving_pin_source: dict | None = None

    @property
    def is_candidate(self) -> bool:
        return self.arm != INCUMBENT

    @property
    def key(self) -> str:
        return f"{self.window}/{self.arm}"

    def to_json(self) -> dict:
        body = asdict(self)
        body["is_candidate"] = self.is_candidate
        return body

    @classmethod
    def from_json(cls, body: dict) -> ArmRecord:
        """Rebuild a record from ``arms.json``. Written field-by-field rather than
        ``cls(**{k: body.get(k) ...})`` so pyright can check it without a `# type: ignore`
        — and so a row written by an older version simply gets the defaults."""
        return cls(
            arm=str(body.get("arm") or ""),
            window=str(body.get("window") or ""),
            aliases=list(body.get("aliases") or []),
            identity=dict(body.get("identity") or {}),
            placement=str(body.get("placement") or ""),
            attestation=dict(body.get("attestation") or {}),
            registered_utc=str(body.get("registered_utc") or ""),
            commit=str(body.get("commit") or ""),
            bars_sha256=_opt_str(body.get("bars_sha256")),
            overlay_sha256=_opt_str(body.get("overlay_sha256")),
            bars_pinned=bool(body.get("bars_pinned")),
            bars_path=_opt_str(body.get("bars_path")),
            overlay_path=_opt_str(body.get("overlay_path")),
            pin_tag_object=_opt_str(body.get("pin_tag_object")),
            soak_minutes=_opt_float(body.get("soak_minutes")),
            soak_waiver=(
                dict(body["soak_waiver"]) if isinstance(body.get("soak_waiver"), dict) else None
            ),
            pack_identity=(
                dict(body["pack_identity"]) if isinstance(body.get("pack_identity"), dict) else None
            ),
            serving_pin=(
                dict(body["serving_pin"]) if isinstance(body.get("serving_pin"), dict) else None
            ),
            serving_pin_source=(
                dict(body["serving_pin_source"])
                if isinstance(body.get("serving_pin_source"), dict)
                else None
            ),
        )


def _die(code: int, message: str) -> NoReturn:
    """Print the reason and exit. Typed `NoReturn` so the checker knows control stops here —
    without it, every value assigned before a `_die` in an `except` branch reads as possibly
    unbound at its use site, which is a warning about a path that does not exist."""
    print(f"arm-register: {message}", file=sys.stderr)
    raise SystemExit(code)


def _git_commit(repo_root: Path | str = REPO_ROOT) -> str:
    """``HEAD`` in ``repo_root``, or ``"unknown"``.

    `M7`: this took no argument, so ``register_arm(repo_root=…)`` — whose whole purpose is to
    exercise the freeze against a fixture repository — recorded the AGENTKM checkout's HEAD into
    a fixture arm record. Every rule downstream (``pinned_commit`` ancestry, tag containment)
    was then asked of the wrong repository, which is why no test could reach them.
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001 — the caller decides what an unreadable HEAD means
        return "unknown"


def _load_arms(paths: RunPaths) -> dict[str, dict]:
    if not paths.arms_json.exists():
        return {}
    body = json.loads(paths.arms_json.read_text(encoding="utf-8"))
    return dict(body.get("arms") or {})


def _tier_outputs(paths: RunPaths) -> list[Path]:
    """Files whose existence means a tier already ran for this arm — tier0.json EXCLUDED (F6).

    m8: ``raw.jsonl`` counts too. A probe that crashed after burning model time but before
    scoring leaves only a raw log; registering over it would attach an arm record to numbers
    that were produced before the record existed — exactly what exit 6 is for. Tier 0 stays
    exempt for free: it writes no ``raw.jsonl`` and its ``tier0.json`` is not matched.
    """
    arm_dir = paths.arm_dir
    if not arm_dir.exists():
        return []
    found = list(arm_dir.glob("**/scored.json"))
    found.extend(arm_dir.glob("**/raw.jsonl"))
    for sub in ("tier2", "tier3"):
        found.extend(sorted((arm_dir / sub).glob("*.json")))
    return sorted(set(found))


def _read_bars(bars_path: Path) -> dict:
    if not Path(bars_path).exists():
        return {}
    with Path(bars_path).open("rb") as fh:
        return tomllib.load(fh)


def _check_tier0(paths: RunPaths, *, allow_skip: bool) -> None:
    """`[M2]`: a missing or DISQUALIFIED tier 0 is exit 3 — the serve is not measurable.

    ``allow_skip`` is for the INCUMBENT in a dry run only (``--allow-undisqualified-skip``): a
    rehearsal that has not run tier 0 is still worth rehearsing. It never applies to a
    candidate, and it never waives an ACTUAL disqualification — a tier 0 that ran and said no
    is exit 3 whatever the flag says.
    """
    t0_path = paths.arm_dir / "tier0" / "tier0.json"
    if not t0_path.exists():
        if allow_skip:
            print(
                f"arm-register: {t0_path} is absent and --allow-undisqualified-skip was given — "
                "registering the incumbent WITHOUT a serving-sanity reading (dry runs only)",
                file=sys.stderr,
            )
            return
        _die(
            3,
            f"{t0_path} does not exist — tier 0 decides whether registering is sane at all, so "
            "the order is `tier0` -> `arm-register` -> every other tier (PREREG §2)",
        )
        return
    try:
        body = json.loads(t0_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _die(3, f"{t0_path} is unreadable: {exc}")
        return
    disqualified = (body or {}).get("disqualified")
    if disqualified:
        _die(
            3,
            f"tier 0 DISQUALIFIED this arm on {disqualified!r} ({t0_path}). A disqualifier means "
            "the serve is not measurable — an alias that does not resolve, two engines carrying "
            "different weights, the wrong max_model_len, constrained decoding broken. Fix the "
            "serve and re-run tier 0; do not register over it",
        )


# ------------------------------------------------ window 2: pack identity vs the serve [OPEN-10]

#: The RETRIEVAL-SIDE aliases of window 2. PREREG-e6-w2 §5.1: PREREG-oi341 refusal 10 refuses a
#: re-run against a CHANGED SERVE without re-freezing the pack identity, and a candidate arm IS a
#: changed serve — but only on the GENERATION side. These three are the aliases whose movement
#: would invalidate the pool itself (§2's re-pool rule arriving from the other direction): a
#: different reranker or a different retrieval embedder retrieves a different candidate set, so
#: the labelled pool no longer describes what either arm saw.
W2_RETRIEVAL_ALIASES: tuple[str, ...] = (
    "km-rerank",
    "km-embed-text-retrieval",
    "km-embed-visual-retrieval",
)

#: The four aliases whose served identity window 2 records as the arm's SERVING PIN. The pack
#: identity carries NO serve term (§5.1), so the pin is a separate, PER-ARM field — that is
#: exactly what makes "one pack, both arms" and "a candidate is a changed serve" compatible.
#: `km-generate` is FIRST and is the one that is ALLOWED to move: swapping it is the experiment.
#: The generation alias — the one window-2 alias that is ALLOWED to move between arms, and so
#: the one whose weights the attestation has to be crossed against. Equal to
#: `soak.GENERATE_ALIAS` (not imported: `soak` imports `ocr_arm`, which imports this module);
#: `test_this_modules_soak_reader_is_lane_e2s` pins the two.
GENERATE_ALIAS = "km-generate"

W2_SERVING_PIN_ALIASES: tuple[str, ...] = (GENERATE_ALIAS, *W2_RETRIEVAL_ALIASES)

#: The OI-341 retrieval pack's manifest — the pack identity's own carrier.
RETRIEVAL_PACK_MANIFEST_REL = "eval/real/gold/retrieval/manifest.json"

#: The two shas that ARE the pack identity (§5.1: ``oi341-retrieval-silver:<pool sha[:12]>:
#: <YYYY-MM-DD>:<silver-final sha[:12]>``). Read from the manifest rather than retyped, so the
#: arms compare what the pack says about itself.
PACK_IDENTITY_KEYS: tuple[str, ...] = ("pool_sha256", "silver_sha256")


def read_pack_identity(
    repo_root: Path = REPO_ROOT, rel: str = RETRIEVAL_PACK_MANIFEST_REL
) -> tuple[dict[str, str], str]:
    """``({key: sha}, "")`` — or ``({}, <refusal>)`` naming exactly what is missing.

    ⚠ **As of 2026-09-14 the committed manifest carries NEITHER key.** The session-86 re-pool
    added `repool_of` and `content_hash` but not these two; the values exist in the fold's own
    artefact (`oi341_gold_fold.py` writes `pool_sha256`/`silver_sha256` into
    `silver-final/fold-report.json`) and the window-2 prep plan (§ lane F step 2, plan line 217)
    is what puts them into `manifest.json` top-level. So THE FOLD MUST ADD THE TWO KEYS; until
    it does, a window-2 arm cannot register — and that is not a crash and not a silent pass, it
    is the NAMED refusal "pack identity keys absent".

    Reading `content_hash` or `repool_of` INSTEAD would be the defect this door exists to
    prevent: §5.1's identity is the POOL sha and the SILVER-FINAL sha, `content_hash` is the
    manifest's hash of itself and `repool_of` is a lineage pointer to the OLD pool. §13 point 1's
    rule is that both arms read ONE pack, and a substitute identity cannot witness that.
    """
    path = Path(repo_root) / rel
    body = _read_json_or_none(path)
    if not isinstance(body, dict):
        return {}, (
            f"pack identity keys absent: {path} is missing or is not a JSON object, so the "
            "OI-341 pack cannot state its own identity. PREREG-e6-w2 §5.1 requires the pool and "
            "silver shas to be EQUAL across the two arms, and there is nothing to compare"
        )
    found = {k: str(body.get(k) or "").strip() for k in PACK_IDENTITY_KEYS}
    missing = sorted(k for k, v in found.items() if not v)
    if missing:
        return {}, (
            f"pack identity keys absent: {path} carries no {missing}. PREREG-e6-w2 §5.1 / "
            "PREREG-oi341 refusal 10 make the POOL sha and the SILVER-FINAL sha the pack's "
            "identity; the fold computes both (they are in silver-final/fold-report.json) and "
            "lane F's pack step must write them into this manifest top-level. Until it does, a "
            "window-2 arm has no pack identity to freeze — and none may be invented from "
            "another field: `content_hash` is the manifest's hash of ITSELF and `repool_of` "
            "points at the OLD pool. One pack, both arms, is the rule these two shas witness"
        )
    return found, ""


#: How the window-2 serving pin is READ, recorded on the arm beside the pin itself.
#:
#: ⚠ **NOT the dispatcher** (r1 MAJOR-3). `km-dispatch`'s ``engine_identity`` map is an
#: EXTRACT-ONLY concept by design and by incident record (`km/dispatch/server.py`: the start-up
#: map is built under ``if spec.capability == "extract"``, and the recovery path refuses to grow
#: it — "a recovering embed/OCR engine answering /v1/models is liveness, nothing more", the S72
#: live incident). On the real window-2 plane `/status` carries all four aliases under
#: ``engines`` and NONE of them under ``engine_identity``, so a pin read from that map is empty
#: for every alias, always. Widening the dispatcher's map is NOT the fix: the soak's
#: "served extract set" read and that incident both depend on it staying extract-only.
#:
#: The real per-alias source is two machine reads, neither of which the validator owns:
#: the gateway's ``/model/info`` says which ENGINE URL each stable alias routes to
#: (``litellm_params.api_base``), and that engine's own ``/v1/models`` names the WEIGHTS it is
#: serving (``data[].root``, with ``data[].id`` the alias) — the same probe the dispatcher runs
#: for the extract engines. Verified live on 2026-09-14 against the retrieval set.
SERVING_PIN_SOURCE = SERVING_READ_SOURCE

#: The two machine reads themselves live in ``km.common.serving`` (W8-2 session 90 lane R):
#: the per-endpoint prompt registry (``km.common.prompts``) asks the SAME question of the SAME
#: plane, and one reader is the only way the two answers cannot drift. Behaviour is unchanged —
#: these are re-exports, not wrappers, and ``test_arms.py`` pins the identities
#: (``arms.gateway_alias_engines is serving.gateway_alias_engines``), so every existing CALLER
#: keeps working.
#:
#: ⚠ What does NOT carry over is patching these names: the moved functions close over
#: ``km.common.serving``'s globals, so a ``monkeypatch.setattr(arms, "_http_get_json", ...)`` is
#: now a no-op. Patch ``km.common.serving`` instead (no test does this today; the ``get=``
#: injection seam on each reader is the supported way in).
_MODEL_INFO_PATH = MODEL_INFO_PATH
_MODELS_PATH = MODELS_PATH
_http_get_json = http_get_json


def read_serving_pin(
    aliases: Sequence[str] = W2_SERVING_PIN_ALIASES,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
) -> tuple[dict[str, list[str]], dict[str, Any]]:
    """``(pin, source)`` — this arm's SERVING PIN, read per alias from the plane itself.

    One entry per alias, ALWAYS: an alias nothing answers for maps to ``[]``, a RECORDED absence
    rather than a missing key that later reads as agreement. ``source`` is stored beside the pin
    on the arm record, so a later reader knows WHICH machine read produced it — a pin whose
    provenance is not written down is a number that cannot be re-taken.
    """
    base_url = base_url if base_url is not None else os.environ.get("KM_LLM_BASE_URL")
    api_key = api_key if api_key is not None else os.environ.get("KM_LLM_API_KEY")
    # Session 130 lane SERVENAME: the engine row is matched on the gateway route's UPSTREAM
    # served name (one embed engine now serves both phase aliases as km-embed-text /
    # km-embed-visual), never on the alias.
    routes = gateway_alias_routes(base_url, api_key, get=get, timeout_s=timeout_s)
    pin: dict[str, list[str]] = {}
    for alias in aliases:
        route = routes.get(alias)
        pin[alias] = (
            engine_weights(
                route.api_base, alias, served_name=route.served_name, get=get, timeout_s=timeout_s
            )
            if route
            else []
        )
    source = {
        "source": SERVING_PIN_SOURCE,
        "gateway": str(base_url or ""),
        "api_base": {a: (routes[a].api_base if a in routes else "") for a in aliases},
        "served_name": {a: (routes[a].served_name if a in routes else "") for a in aliases},
        "read_utc": utc_now(),
        "note": (
            "NOT the dispatcher: km-dispatch's engine_identity is extract-only by design "
            "(server.py, S72 incident), so it names none of these four aliases"
        ),
    }
    return pin, source


def w2_arm_refusal(
    *,
    pack_identity: dict[str, str],
    pack_reason: str,
    pin: dict[str, list[str]],
    prior: Sequence[tuple[str, ArmRecord]],
) -> str:
    """PREREG-e6-w2 §5.1 as a CODE assertion. ``""`` when this arm may register.

    Three checks, in the order their failures are cheapest to fix:

    (a) **pack identity present and EQUAL across the arms.** §13 point 1: one pack, both arms,
        no re-draw and no re-labelling between them.
    (b) **the serving pin RE-RECORDED for this arm** — every one of the four aliases answering
        with weights, read by `read_serving_pin` from the GATEWAY and the engines (never the
        dispatcher, which cannot see them — r1 MAJOR-3). The pin is per-arm by construction,
        which is how refusal 10 is satisfied without touching the pack identity.
    (c) **no RETRIEVAL-SIDE alias moved between the arms.** A generation swap must NOT trip
        this: `km-generate` is excluded from the comparison because swapping it IS the
        experiment. A reranker or retrieval embedder that moved means the two arms retrieved
        from different stacks, so the labelled pool describes neither of them.

    The caller turns a non-empty return into exit 4 — the code for an INADMISSIBLE reading.
    """
    if pack_reason:
        return pack_reason
    unserved = sorted(a for a in W2_SERVING_PIN_ALIASES if not pin.get(a))
    if unserved:
        return (
            f"the window-2 serving pin cannot be recorded: no weights came back for "
            f"{unserved}. The pin is read alias by alias — the gateway's /model/info names each "
            "alias's engine and that engine's /v1/models names the weights it serves "
            f"({SERVING_PIN_SOURCE}) — and PREREG-e6-w2 §5.1 records ONE serving pin PER ARM "
            f"over {list(W2_SERVING_PIN_ALIASES)}, so an alias nothing answers for makes the "
            "pin a partial description of the stack that answered. Check that the retrieval set "
            "is served and that KM_LLM_BASE_URL / KM_LLM_API_KEY are in the environment"
        )
    for key, rec in prior:
        other = dict(rec.pack_identity or {})
        if other != pack_identity:
            return (
                f"pack identity differs from {key}: this arm reads {pack_identity} and that arm "
                f"recorded {other or 'none'}. PREREG-e6-w2 §5.1 / PREREG-oi341 §13 point 1: ONE "
                "pack, BOTH arms, no re-draw and no re-labelling between them — two arms scored "
                "on different packs are not a comparison, whatever the scorecard prints"
            )
        other_pin = dict(rec.serving_pin or {})
        moved = sorted(
            a
            for a in W2_RETRIEVAL_ALIASES
            if list(other_pin.get(a) or []) != list(pin.get(a) or [])
        )
        if moved:
            detail = "; ".join(
                f"{a}: {key} served {other_pin.get(a) or []}, this arm serves {pin.get(a) or []}"
                for a in moved
            )
            return (
                f"a RETRIEVAL-SIDE alias moved between the arms: {moved}. {detail}. That is "
                "PREREG-oi341 refusal 10 and §2's re-pool rule, which are one fact read from "
                "two directions: the pool was drawn and labelled on ONE retrieval stack, so a "
                "reranker or retrieval embedder that moved makes the labels describe neither "
                "arm. A km-generate swap is EXEMPT and does not reach this check — swapping the "
                "generator is the experiment; re-serve the retrieval side as it was, or re-pool "
                "and re-label, which is a new pack identity and a new pre-registration"
            )
    return ""


def register_arm(
    paths: RunPaths,
    *,
    aliases: list[str],
    #: `Any`, not `dict`: a quoting slip makes `--attestation-json` parse to a list or a scalar,
    #: and this function's first job is REFUSING that (exit 7) rather than tracebacking (OI-289).
    attestation: Any,
    dispatch_url: str | None,
    bars_path: Path,
    overlay_path: Path,
    allow_undisqualified_skip: bool = False,
    repo_root: Path = REPO_ROOT,
    allow_unpushed_tag: bool = False,
    #: `[W3]`: the PRE-REGISTERED soak duration in minutes. REQUIRED for a schema-2 window and
    #: refused (exit 2) for a legacy one — see `soak_required`.
    soak_minutes: float | None = None,
    #: R11: the owner ruling id waiving THIS ``(window, arm)``'s soak, and nothing else. It
    #: SELECTS a `SOAK_WAIVERS` row written in a reviewed commit; it never creates one, and it
    #: is mutually exclusive with `soak_minutes` (argparse enforces it for the CLI, the exit-2
    #: check below for a library caller).
    soak_waiver_ruling: str | None = None,
    #: `[OPEN-10]`: the injection seam `read_serving_pin` uses for its two HTTP reads (window 2
    #: only). None in production — the module's own httpx reader answers. No CLI flag sets it.
    serving_pin_get: Any = None,
) -> ArmRecord:
    """Record this arm, or exit 3/4/5/6/7 with the reason. See the module docstring.

    ``allow_unpushed_tag`` reaches `bars.check_git_freeze` and is for the test fixture's
    remote-less repository ONLY — no CLI flag sets it `[M1]`.
    """
    # USAGE first (exit 2): whether a soak is required is a property of the WINDOW, so a
    # runline that omits it — or offers it where it means nothing — is wrong before any state is
    # read. It is not a measurement refusal and does not take one of those exit codes.
    needs_soak = soak_required(paths.window, Path(bars_path))
    # R11 (session 88): the OWNER WAIVER. It is resolved here, among the usage checks, because
    # every refusal it can raise at this point is about the RUNLINE — two carriers at once, a
    # pair the registry does not cover, a ruling id that is not the registered one. Nothing is
    # relaxed: `soak_required` is untouched (it stays `run-arm.sh`'s predicate), the usage door
    # below is still ENTERED, and the only thing a matched waiver does is SATISFY it.
    if soak_minutes is not None and soak_waiver_ruling is not None:
        _die(
            2,
            "--soak-minutes and --soak-waived-by-owner are mutually exclusive: a soak that ran "
            "and a waiver of the soak are two different records of this arm's precondition, and "
            "a registration carrying both says nothing about which one held. Register the soak "
            "that ran, or the waiver — never both",
        )
    waiver: SoakWaiver | None = None
    if soak_waiver_ruling is not None:
        known = SOAK_WAIVERS.get((paths.window, paths.arm))
        if known is None:
            meaningless = (
                f" It is meaningless for window {paths.window!r} besides: no arm in it has a "
                f"{SOAK_REL} and its records are frozen, so nothing would be waived."
                if not needs_soak
                else ""
            )
            _die(
                2,
                f"--soak-waived-by-owner {soak_waiver_ruling!r} names no owner waiver for "
                f"{paths.window}/{paths.arm}: the registry `arms.SOAK_WAIVERS` carries "
                f"{sorted(SOAK_WAIVERS)} and nothing else. A waiver is a REVIEWED COMMIT citing "
                "an owner ruling for ONE (window, arm) pair — never a flag value, and never a "
                f"relaxed refusal (R11's own words).{meaningless}",
            )
        if known.ruling != soak_waiver_ruling:
            _die(
                2,
                f"--soak-waived-by-owner {soak_waiver_ruling!r} is not the ruling registered for "
                f"{paths.window}/{paths.arm}: `arms.SOAK_WAIVERS` records {known.ruling!r}. The "
                "operator NAMES the ruling, so a near miss is a runline citing a ruling this "
                "pair does not have",
            )
        waiver = known
    if needs_soak and soak_minutes is None and waiver is None:
        _die(
            2,
            f"--soak-minutes is REQUIRED for window {paths.window!r}: OI-289's serving soak is a "
            "PRE-REGISTERED precondition of every arm in this window, and its duration is part "
            f"of the pre-registration. Pass the pinned duration (e.g. --soak-minutes 120) and "
            f"run `python -m model_validator soak … --minutes <the same number>` first. (If an "
            "OWNER RULING waived this arm's soak, the carrier is --soak-waived-by-owner "
            "<ruling-id>, and it works only for a (window, arm) pair `arms.SOAK_WAIVERS` "
            "already carries)",
        )
    if not needs_soak and soak_minutes is not None:
        _die(
            2,
            f"--soak-minutes is meaningless for window {paths.window!r}: no arm in it has a "
            f"{SOAK_REL} and its records are frozen, so nothing would be read. Drop the flag",
        )
    # fold F1: the flag is the ONLY carrier of the pre-registered duration at registration time
    # — the tool cannot know the number. Unfloored, `--soak-minutes 0` (or a negative, or a NaN
    # from `--soak-minutes nan`) makes every soak.json long enough, including the stub an
    # interrupted soak leaves behind: the operator alone would move a zero-tolerance
    # precondition to "always passes". A duration is a positive, finite number of minutes.
    if soak_minutes is not None and not (
        math.isfinite(float(soak_minutes)) and float(soak_minutes) > 0
    ):
        _die(
            2,
            f"--soak-minutes {soak_minutes!r} is not a duration: OI-289's precondition is that "
            "this serve HELD for the PRE-REGISTERED number of minutes, and this flag is the only "
            "place that number exists at registration time. A value of zero or less (or a NaN) "
            "makes any soak.json long enough — including one an interrupted run left behind. "
            "Pass the pinned duration (e.g. --soak-minutes 120)",
        )

    existing = _load_arms(paths)
    if paths.arms_json.exists() and f"{paths.window}/{paths.arm}" in existing:
        _die(6, f"{paths.window}/{paths.arm} is already registered in {paths.arms_json}")
    ran = _tier_outputs(paths)
    if ran:
        _die(6, f"a tier already ran for {paths.window}/{paths.arm}: {[str(p) for p in ran]}")

    # `[M11]` (OI-289): checked HERE, before the dispatcher is even probed, because the failure
    # is a quoting error in the operator's own runline — the cheapest place to catch it is the
    # first second, and exit 6 means the record it would produce is unfixable forever.
    if not isinstance(attestation, dict):
        _die(
            7,
            f"--attestation-json for {paths.window}/{paths.arm} is not a JSON OBJECT "
            f"(parsed as {type(attestation).__name__}) — a shell-quoting slip is exactly the "
            "failure this door exists to catch. Expected shape:\n"
            f"    {ATTESTATION_EXAMPLE}",
        )
    unedited = sorted(k for k in PER_SERVE_KEYS if is_unfilled_token(attestation.get(k)))
    if unedited:
        _die(
            7,
            f"the attestation for {paths.window}/{paths.arm} still carries the EXAMPLE's "
            f"<bracket tokens> in {unedited}. Those values are properties of THIS serve — read "
            "the served name off the machine read this window HAS — on an ingestion window the "
            "`weights` value of this arm's tier0 engine_identity, and on a generation window the "
            "`serving_pin` tier 0 recorded for km-generate (the dispatcher's identity map names "
            "no retrieval alias). Its "
            "`served` list is the ALIAS list, not the model) and the build from each served "
            "engine's /version, and substitute them. The example is a shape, never data: a "
            "record made of it looks true and describes another serve, and exit 6 freezes it",
        )
    # `[V18]`: the FULL required-key set, matched BY KEY NAME. The serving BUILD is only one
    # of the five; a record that names the weights but not the window, or the window but not
    # the output cap, describes a serve nobody can reconstruct — and exit 6 freezes it.
    refusals = required_key_refusals(attestation)
    if refusals:
        named = ", ".join(f"{k}: {why}" for k, why in sorted(refusals.items()))
        _die(
            7,
            f"the attestation for {paths.window}/{paths.arm} does not describe THIS serve. "
            f"Required keys {list(REQUIRED_ATTESTATION_KEYS)}, each present, non-empty and "
            f"non-placeholder, matched BY KEY NAME. Failing: {named}. "
            "The serving build is a NAMED confound of this reading — w1's incumbent tiers 0-2 "
            "ran on 0.11.2-dev and everything after on 0.19.1rc1.dev29 — and w1's candidate "
            "record carries an EMPTY vllm_version from a shell-quoting error that exit 6 makes "
            "permanent (see that arm's SERVING-NOTE.md). Read each served engine's /version "
            "output and register with this SHAPE, substituting every <bracket token> for a value "
            "read off THIS serve:\n"
            f"    python -m model_validator arm-register --run-root {paths.root} "
            f"--window {paths.window} "
            f"--arm {paths.arm} \\\n      {ATTESTATION_EXAMPLE}\n"
            f"Placeholders are refused too ({sorted(BUILD_PLACEHOLDERS - {''})}) — a value "
            "nobody can look up records nothing",
        )
    # The one required value tier 0 can CHECK: the served window. `max_model_len` is the
    # 65535-not-65536 class of silent degradation, and an attestation that says 65536 while the
    # engine serves 65535 is a record about a serve that did not happen. Cross-checked only when
    # tier 0 recorded the machine read (w1 records and rehearsals without tier 0 have none), and
    # the numbers are BOTH named so the operator can see which one to fix.
    attested_window = attested_int(attestation, "max_model_len")
    served_windows = tier0_served_windows(paths)
    if attested_window is not None and served_windows and attested_window not in served_windows:
        _die(
            7,
            f"the attestation for {paths.window}/{paths.arm} says max_model_len "
            f"{attested_window}, but tier 0 read {served_windows} off the served engine(s) "
            f"({paths.arm_dir / 'tier0' / 'tier0.json'}). The attestation is the operator's "
            "declaration and tier 0 is the machine read; when they disagree the record would "
            "describe a serve that did not happen. Fix whichever is wrong and re-run tier 0",
        )
    # The SECOND required value tier 0 can CHECK: the serving build — the named confound this
    # whole door exists for (`[M11]`, OI-289). Until round-4 F2 the rule was SHAPE-only
    # (non-empty, non-placeholder, not a `<bracket token>`), so the value's truth moved nothing
    # and last window's build pasted forward — the w1 failure with text in the hole — read as a
    # pass. tier 0 already carries the MACHINE read in the same file this door opened three
    # lines up: each served engine's own `/version`, kept only where `/v1/models` confirmed who
    # answered. A typed string is not a mechanism where a machine read exists.
    #
    # Containment, not equality: the printed example asks for "the /version output of each
    # served engine", so a truthful attestation on a two-engine serve is one string carrying
    # both builds. It is satisfied when a build tier 0 CONFIRMED appears in the attested string;
    # a build from another serve does not appear in it, which is the case the rule exists to
    # separate. Skipped entirely when tier 0 confirmed none (a w1 record, a rehearsal without
    # tier 0, an engine whose /version was unreadable) — unread is never agreement, and this
    # door refuses on evidence, never on its absence.
    #
    # round-5 F5: containment is asked of ALL of tier 0's confirmed builds, not of ANY one —
    # and BEFORE that, the confirmed set must BE one build. Two engines running two builds is
    # the OI-289 crash class inside a single arm, tier 0 has no build-homogeneity disqualifier
    # of its own, and `any` let an attestation naming either one register. That refusal is
    # exit 3, not 7: no attestation can fix it — the SERVE is not measurable, the same class as
    # two engines carrying different weights.
    attested_build = serving_build(attestation)
    confirmed_builds = tier0_confirmed_builds(paths)
    if len(confirmed_builds) > 1:
        _die(
            3,
            f"tier 0 confirmed more than one build off this arm's served engines: "
            f"{confirmed_builds} ({paths.arm_dir / 'tier0' / 'tier0.json'}, `versions`) — two "
            "different builds under ONE arm is the OI-289 crash class inside the measurement "
            "(w1's incumbent ran tiers 0-2 on 0.11.2-dev and everything after on "
            "0.19.1rc1.dev29, and that is a NAMED confound of the whole reading). No "
            "attestation can describe such a serve: re-serve one build on every extract engine "
            "(owner-owned serving) and re-run tier 0",
        )
    missing_builds = (
        [b for b in confirmed_builds if b not in attested_build]
        if attested_build is not None
        else []
    )
    if attested_build is not None and confirmed_builds and missing_builds:
        _die(
            7,
            f"the attestation for {paths.window}/{paths.arm} says {SERVING_BUILD_KEY} "
            f"{attested_build!r}, but tier 0 read {confirmed_builds} off the served engine(s)' "
            f"own /version ({paths.arm_dir / 'tier0' / 'tier0.json'}, `versions`). The "
            "attestation is the operator's declaration and tier 0 is the machine read; the "
            "serving build is THE named confound of this reading (w1's incumbent ran tiers 0-2 "
            "on 0.11.2-dev and everything after on 0.19.1rc1.dev29), and exit 6 would freeze a "
            "record naming a build this serve is not running. Paste each served engine's "
            "/version output, or re-run tier 0 against the serve you mean to measure",
        )
    # `[W3]` (OI-289): the soak is read BEFORE the dispatcher is probed — like the attestation,
    # its failure is a missing precondition, and the cheapest place to refuse is the first
    # second. Absent for a schema-2 window is a refusal, not a warning.
    soak_path: Path | None = None
    soak_body: Any = None
    if soak_minutes is not None:
        soak_path = paths.arm_dir / SOAK_REL
        if not soak_path.exists():
            _die(
                7,
                f"{soak_path} does not exist — the pre-registered {soak_minutes:g}-minute "
                "serving soak (OI-289) is the evidence that this serve held under 16-wide "
                "extract + 8-wide OCR with zero DISPATCH_ENGINE_DOWN rows. Run "
                f"`python -m model_validator soak --run-root {paths.root} --window "
                f"{paths.window} --arm {paths.arm} --minutes {soak_minutes:g}` before "
                "registering; un-run, the precondition is not a passed one",
            )
        soak_body = _read_json_or_none(soak_path)
        why = _soak_refusal(soak_body, soak_minutes, window=paths.window)
        if why:
            _die(7, f"{soak_path} does not discharge the serving precondition: {why}")
    elif waiver is not None:
        # R11's carrier, at the place the soak's own doors sit. The citation must be READABLE
        # and must still say what the registry says it says (`soak_waiver_source_refusal`), and
        # a `soak.json` in the arm dir contradicts the claim outright — evidence and a waiver of
        # evidence are not both true. Then, and only then, the three doors stand down BY NAME,
        # on stderr, so the run log of a waived registration says exactly what was not asked.
        why = soak_waiver_source_refusal(repo_root, waiver)
        if why:
            _die(7, f"the owner waiver ({waiver.ruling}) does not hold: {why}")
        if (paths.arm_dir / SOAK_REL).exists():
            _die(
                7,
                f"{paths.arm_dir / SOAK_REL} exists while owner ruling {waiver.ruling} is "
                "claimed: a soak was run — register it with --soak-minutes, or remove the "
                "artefact; a waived arm carries no soak evidence",
            )
        for door in WAIVED_SOAK_DOORS:
            print(
                f"soak door {door} SKIPPED — waived by owner ruling {waiver.ruling} "
                f"({waiver.source})",
                file=sys.stderr,
            )

    # ONE `/status` read, and every dispatcher-side refusal below is taken off it (round-4 F1).
    # Two probes could disagree — and, worse, `engine_identity` alone cannot say whether an
    # engine is still serving: the map is written at START-UP (`server.py:242-246`), while an
    # engine that dies mid-campaign is marked in `engines[alias].down` (`server.py:155-163`,
    # DISPATCH_ENGINE_DOWN) and KEEPS its start-up fingerprint. That is not hypothetical: it is
    # the OI-289 crash class, and on the day it fired three times this door read "2 served
    # extract engines" off the stale map while the soak — which reads `down` — refused the same
    # plane exit 3.
    snap = dispatch_snapshot(dispatch_url)
    identity = dict(snap.get("engine_identity") or {})
    # Round-1 MAJOR-1: which PLANE this window serves decides which of the doors below can be
    # asked at all. On a GENERATION window the dispatcher's `engine_identity` is empty for every
    # alias BY DESIGN (see `_window_plane`), so the identity-keyed doors — the emptiness exit 3,
    # the weights homogeneity cross, the served_name/weights cross and the attested set — have
    # no source here and must read the `engines` map or stand down NAMED, never refuse a serve
    # they cannot see. The per-alias weights read that WOULD identify this plane is the arm's
    # SERVING PIN (the gateway's /model/info -> each engine's /v1/models), which is
    # PREREG-e6-w2 `[OPEN-10]`'s and is recorded on the arm record, not here.
    generation = _window_plane(paths.window) == "generation"
    if not identity and not generation:
        _die(3, f"the dispatcher at {dispatch_url} reported no engine identity")
    unserved = _unserved_aliases(snap, aliases)
    if unserved:
        rows = {a: dict((snap.get("engines") or {}).get(a) or {}) for a in unserved}
        named = ", ".join(
            f"{a} (down={rows[a].get('down')!r}"
            + ("" if rows[a] else ", not admitted by the dispatcher at all")
            + f", engine_identity={'null' if identity.get(a) is None else 'present'})"
            for a in unserved
        )
        _die(
            3,
            f"the dispatcher at {dispatch_url} is NOT serving {unserved}: {named}. A serve with "
            "an engine the dispatcher has taken out of rotation is not measurable — the soak "
            "(OI-289) refuses exactly this plane, and so must this door, or the arm registers "
            "against a start-up fingerprint that outlived the engine and exit 6 freezes it. "
            "Restart the engine (owner-owned serving), re-run tier 0 and the soak, then register",
        )
    # round-5 F4, the dispatcher half: `--aliases` does not steer the load — `km-dispatch`
    # free-places extract work across EVERY served extract engine — so a registration narrower
    # than the serve records a machine other than the one that will answer, and the record's
    # identity would carry engines nobody attested. E2 refuses the same shape at soak time.
    unattested = _unattested_aliases(snap, aliases)
    if unattested:
        _die(
            3,
            f"the dispatcher at {dispatch_url} is SERVING extract engine(s) {unattested} that "
            f"--aliases {list(aliases)} does not name. `--aliases` steers nothing: the "
            "dispatcher free-places extract work across every served extract engine, so an arm "
            "registered on a subset is measured on a machine its own record does not describe. "
            "Name every served extract engine, or take the others out of rotation "
            "(owner-owned serving) and re-run tier 0 and the soak",
        )
    if not generation:
        ok, why = homogeneous_weights(identity, aliases)
        if not ok:
            _die(3, f"served extract engines are not homogeneous: {why}")
    elif not _attested_serving_aliases(snap, aliases):
        # The generation plane's counterpart of the emptiness refusal: there is no identity map
        # to be empty, so the question is whether the DISPATCHER reports any of this window's
        # aliases serving at all. A dark dispatcher must refuse here rather than register an arm
        # against nothing and let exit 6 freeze it.
        _die(
            3,
            f"the dispatcher at {dispatch_url} reports none of {list(aliases)} serving under "
            "its `engines` map — on a generation window that map is the only served-set read "
            "there is (`engine_identity` is extract-only by design), so an arm registered here "
            "would describe no serve. Serve the retrieval set (owner-owned) and re-probe",
        )
    # fold F2 (plan `[W8]`): the served name is the ONE attested string the dispatcher can be
    # asked about directly — `identity[alias]["weights"]` is the machine read, three lines up and
    # already the basis of the homogeneity check. Left un-crossed, an operator who copies the
    # candidate's runline registers the CANDIDATE's weights on the INCUMBENT arm, exit 6 freezes
    # it, and every later reader believes it: a typed string is not a mechanism where a machine
    # read exists. BOTH values are named, as with the tier-0 window check, because the tool
    # cannot know which one is the typo.
    served_weights = sorted(
        {
            str(w)
            for alias in served_extract_engines(identity, aliases)
            for w in (identity[alias].get("weights") or ())
        }
    )
    # fold-2 F3: a dispatcher that reports served extract engines but NO weights for any of
    # them is not "nothing to compare against" — it is a serve that cannot be identified at all
    # (`server.py` emits `weights: []` when an engine's `/v1/models` comes back with an empty
    # `data`). The tier-0 analogy does not carry: an absent tier 0 is NOT YET MEASURED, while a
    # served engine with no weights is NOT MEASURABLE, which is what exit 3 means in this
    # module. Left fail-open, the cross-check silently stands down exactly when the machine read
    # is missing, and exit 6 freezes a record whose identity names no model.
    served_engines = served_extract_engines(identity, aliases)
    if served_engines and not served_weights:
        _die(
            3,
            f"the dispatcher at {dispatch_url} reports served extract engine(s) "
            f"{served_engines} with NO weights — the serve is not identifiable, so the "
            "attestation's served_name cannot be checked against anything and the record's "
            "identity would name no model. Restart km-dispatch (job-idle first) and re-probe "
            "once `/v1/models` answers on each engine",
        )
    # fold-3 F1 (OI-289): the soak's NUMBERS were read above, before any round trip; its
    # BINDING to this serve needs the dispatcher read, so it lands here — the first point at
    # which both halves are in hand. Without it a soak recorded on another model, or copied out
    # of the sibling arm's directory, discharges the precondition and exit 6 freezes it.
    if soak_minutes is not None and soak_path is not None:
        why = _soak_binding_refusal(
            soak_body,
            window=paths.window,
            arm=paths.arm,
            identity=identity,
            served=served_engines,
            # round-5 F4: DERIVED from the snapshot (E2's reader), never `len(aliases)` — a
            # repeated name is one engine attested twice. MAJOR-1: on a generation window the
            # reader is the `engines`-map one, because `attested_extract_aliases` intersects
            # with `engine_identity` and returns [] for every retrieval alias — which would
            # refuse a correct four-alias soak as attesting a different machine.
            attested=(
                _attested_serving_aliases(snap, aliases)
                if generation
                else _attested_aliases(snap, aliases)
            ),
        )
        if why:
            _die(7, f"{soak_path} does not discharge the serving precondition: {why}")
    waiver_cap: int | None = None
    waiver_width: int | None = None
    if waiver is not None:
        # MAJOR-1, and it sits HERE rather than at the snapshot read a few lines up on purpose:
        # the exit-3 plane doors above ask whether the alias is being served AT ALL, and their
        # diagnosis is the better one when it is not — a dark dispatcher should read "km-generate
        # is not serving", never "its cap is unreadable". Once the alias IS served, the cap is
        # the question refusal 15 asks, and this is the first point at which it can be asked.
        waiver_cap, waiver_width, why = _waived_generate_cap(snap, paths.window)
        if why:
            _die(7, f"the owner waiver ({waiver.ruling}) does not discharge refusal 15: {why}")
    attested_served = build_under(attestation, "served_name")
    if served_weights and attested_served not in served_weights:
        _die(
            7,
            f"the attestation for {paths.window}/{paths.arm} says served_name "
            f"{attested_served!r}, but the dispatcher at {dispatch_url} reports weights "
            f"{served_weights} on the served extract engine(s) "
            f"{served_engines}. The attestation is the operator's "
            "declaration and the dispatcher is the machine read; when they disagree the record "
            "names a serve that is not the one being measured, and exit 6 freezes it. Register "
            "the `weights` value this serve reports, or serve the model the attestation names",
        )
    # From the SAME snapshot as the identity (round-4 F1): a placement read a second later is a
    # different picture of the dispatcher, and the record must describe one read.
    place = None if snap.get("placement") is None else str(snap.get("placement"))
    if place != "free":
        _die(
            3,
            f"placement is {place!r}, not 'free' — restart km-dispatch (job-idle first) so the "
            "engine fingerprint is re-baselined; affinity changes placement between arms",
        )

    is_candidate = paths.arm != INCUMBENT
    _check_tier0(paths, allow_skip=allow_undisqualified_skip and not is_candidate)

    bars_body = _read_bars(Path(bars_path))
    meta = dict(bars_body.get("meta") or {})
    pinned = bool(meta.get("pinned"))
    bars_sha: str | None = None
    overlay_sha: str | None = None
    pin_tag_object: str | None = None
    commit = _git_commit(repo_root)
    if is_candidate:
        bars_rel = bars_mod.bars_rel(paths.window)
        overlay_rel = bars_mod.overlay_rel(paths.window)
        if not bars_mod.is_canonical(bars_path, bars_rel, repo_root):
            _die(
                4,
                f"a candidate must read the CANONICAL bars file for window {paths.window!r} "
                f"({repo_root / bars_rel}), not {Path(bars_path).resolve()}. The "
                "pin is anchored in git (a tag over that path); a copy elsewhere is compared to "
                "nothing, and its sha is whatever the copy happens to say",
            )
        if not bars_mod.is_canonical(overlay_path, overlay_rel, repo_root):
            _die(
                4,
                f"a candidate must read the CANONICAL overlay for window {paths.window!r} "
                f"({repo_root / overlay_rel}), not "
                f"{Path(overlay_path).resolve()} — the comparator is part of the pin (N-5)",
            )
        try:
            paths.root.resolve().relative_to(Path(repo_root).resolve())
        except ValueError:
            _die(
                4,
                f"a candidate's run root must live inside the repository (eval/reports/...), not "
                f"{paths.root.resolve()}. `arms.json` IS the sha freeze's record, so a run root "
                "no commit can ever contain is a freeze with no provenance. Dry-run roots under "
                "/tmp stay valid for the INCUMBENT only",
            )
        if not pinned:
            _die(
                4,
                f"candidate arm {paths.arm!r} needs PINNED bars: {bars_path} is missing or has "
                "[meta].pinned != true (pin at the D-IMPL-183 pre-execution review, after the "
                "incumbent baseline exists and before any candidate registers)",
            )
        if not Path(overlay_path).exists():
            _die(4, f"the alias overlay {overlay_path} does not exist")
        try:
            loaded = bars_mod.load(bars_path)
            anchor = bars_mod.check_git_freeze(
                loaded,
                window=paths.window,
                repo_root=repo_root,
                allow_unpushed_tag=allow_unpushed_tag,
            )
        except (bars_mod.GitFreezeBroken, bars_mod.BarsInvalid) as exc:
            _die(4, f"the pin's git anchor does not hold: {exc}")
        pin_tag_object = str(anchor.get("pin_tag_object") or "") or None
        # m2: the checkout this candidate is being measured FROM must contain the pin. The
        # scorecard checked `pinned_commit` ancestry after the fact; checking it here means a
        # wrong checkout is refused before any model time is spent, and the tag-containment
        # half — `HEAD` descends from the TAG, not merely from its parent — is new: registering
        # from a branch that forked BEFORE the pin commit passed the parent test happily.
        if commit == "unknown":
            _die(
                4,
                "HEAD could not be read in "
                f"{repo_root} — a candidate's arm record IS the freeze's provenance, and "
                "'unknown' records nothing. Register from a git checkout",
            )
        if not bars_mod.is_ancestor(loaded.meta.pinned_commit, commit, repo_root):
            _die(
                4,
                f"HEAD {commit} does not descend from [meta].pinned_commit "
                f"{loaded.meta.pinned_commit!r} — this checkout does not contain the pin, so the "
                "bars it reads are not the bars that were pre-registered",
            )
        tag_commit = bars_mod.commit_of(loaded.meta.pin_tag, repo_root)
        if tag_commit and not bars_mod.is_ancestor(tag_commit, commit, repo_root):
            _die(
                4,
                f"HEAD {commit} does not contain the pin tag {loaded.meta.pin_tag!r} "
                f"({tag_commit}) — a checkout that forked before the pin commit still descends "
                "from its PARENT, so the parent test alone lets the wrong tree register",
            )
        overlay_sha = sha256_file(overlay_path)
        if meta.get("overlay_sha256") != overlay_sha:
            _die(
                4,
                f"overlay sha mismatch: {overlay_path} is {overlay_sha}, bars [meta]."
                f"overlay_sha256 is {meta.get('overlay_sha256')}",
            )
        bars_sha = sha256_file(bars_path)
        for key, body in sorted(existing.items()):
            prior = ArmRecord.from_json(body)
            if not prior.is_candidate or prior.bars_sha256 is None:
                continue
            # `[B1]`: one pre-registration PER WINDOW. `arms.json` is shared by every window in
            # a run root, so an unscoped sweep compared a w1b candidate's bars against the w1
            # candidate's — two different files by construction — and refused the second window
            # for doing exactly what the map exists to allow. The rule is "the bars did not move
            # after a candidate registered", and "the bars" is this window's file.
            if prior.window != paths.window:
                continue
            if prior.bars_sha256 != bars_sha or prior.overlay_sha256 != overlay_sha:
                _die(
                    5,
                    f"bars/overlay moved after {key} registered "
                    f"(bars {prior.bars_sha256} -> {bars_sha}, overlay {prior.overlay_sha256} -> "
                    f"{overlay_sha}); pre-registered bars never move mid-campaign",
                )
    elif pinned and Path(overlay_path).exists():
        # The incumbent usually registers BEFORE the pin exists (F3) and its shas are then
        # None, which is expected. When it registers after, recording them costs nothing and
        # makes the baseline row self-describing.
        bars_sha = sha256_file(bars_path)
        overlay_sha = sha256_file(overlay_path)

    # `[OPEN-10]` (PREREG-e6-w2 §5.1), LAST because it is the only door that needs BOTH a read
    # of the plane and the other arm's record: pack identity EQUAL across the arms, the serving
    # pin RE-RECORDED for this one, and a refusal when a RETRIEVAL-SIDE alias moved between
    # them. Exit 4 — an INADMISSIBLE reading, the same code the bars/overlay freeze uses,
    # because it is the same kind of fact: the thing this arm is measured against is not the
    # thing the other arm was measured against.
    #
    # The pin is read from the GATEWAY + the engines, never from `identity` (r1 MAJOR-3): the
    # dispatcher's map is extract-only and names none of these four aliases.
    pack_identity: dict[str, str] = {}
    pin: dict[str, list[str]] = {}
    pin_source: dict[str, Any] = {}
    if paths.window == W2_RETRIEVAL:
        pack_identity, pack_reason = read_pack_identity(repo_root)
        pin, pin_source = read_serving_pin(get=serving_pin_get)
        why = w2_arm_refusal(
            pack_identity=pack_identity,
            pack_reason=pack_reason,
            pin=pin,
            # This window's arms only: `arms.json` is shared by every window in a run root, and
            # a w1 record has no pack identity to compare against — the same scoping `[B1]`
            # applies to the bars-sha sweep above.
            prior=[
                (key, rec)
                for key, body in sorted(existing.items())
                for rec in (ArmRecord.from_json(body),)
                if rec.window == paths.window
            ],
        )
        if why:
            _die(4, why)
        # Session 88, the served_name cross-check WINDOW 2 never had. The cross above
        # (`attested_served not in served_weights`) reads the DISPATCHER, whose `engine_identity`
        # is extract-only by design — on a generation window `served_weights` is `[]` and the
        # check stands down, so the owner's attested `served_name` was compared to nothing here.
        # THE INCIDENT: at this session's plane probe `km-generate` was found serving the
        # CANDIDATE while every record said the incumbent, and an attestation naming the
        # incumbent would have registered against a pin recording the 27B — the attestation
        # being the ONLY weights carrier in window 2 (no identity map, no per-alias weights at
        # the gateway). The `[OPEN-10]` pin IS the machine read: each engine's own `/v1/models`
        # `data[].root`, just read, three lines up.
        #
        # FAIL-CLOSED on an empty pin (round-1 MINOR-2). `w2_arm_refusal` above normally exits 4
        # first on any `W2_SERVING_PIN_ALIASES` entry with no weights, so an empty
        # `km-generate` entry should be unreachable here — but "should be unreachable" is not a
        # door, and a stand-down on NO WEIGHTS is precisely the shape OI-415 records: this
        # window's attestation is its only weights carrier, so an unread pin means the
        # registration was checked against nothing at all. Both branches therefore refuse.
        # Session 88 (lane T2): tier 0 reads the SAME pin, through this module's own
        # `read_serving_pin`, minutes before this door runs. A pin that MOVED between the two is
        # a serve that moved mid-registration — the window-2 counterpart of the identity drift
        # the scorecard flags on an ingestion window, and the one drift door this window lacked.
        # Exit 7: a precondition failure, like a missing soak, not an inadmissible reading.
        # Skipped entirely when tier 0 recorded no pin (a w1-form record, or a rehearsal
        # registered with `--allow-undisqualified-skip`): unread is never disagreement.
        t0_pin = _tier0_serving_pin(paths)
        if t0_pin is not None and _pin_norm(t0_pin) != _pin_norm(pin):
            _die(
                7,
                f"the `[OPEN-10]` serving pin MOVED between tier 0 and this registration for "
                f"{paths.window}/{paths.arm}: tier 0 read "
                f"{json.dumps(_pin_norm(t0_pin), sort_keys=True)} "
                f"({paths.arm_dir / 'tier0' / 'tier0.json'}, `serving_pin`) and this door reads "
                f"{json.dumps(_pin_norm(pin), sort_keys=True)} ({SERVING_PIN_SOURCE}). On this "
                "window the pin is the only machine read of WHICH WEIGHTS each alias serves, so "
                "a serve that moved between the two makes tier 0's sanity reading describe "
                "another stack. Re-serve as it was, or re-run tier 0 against the serve you mean "
                "to measure",
            )
        pinned_generate = list(pin.get(GENERATE_ALIAS) or [])
        if not pinned_generate:
            _die(
                7,
                f"the `[OPEN-10]` serving pin reports NO weights for {GENERATE_ALIAS!r}, so the "
                f"attestation's served_name ({attested_served!r}) for {paths.window}/{paths.arm} "
                "cannot be crossed against any machine read. On this window the attestation is "
                "the ONLY carrier of WHICH WEIGHTS an arm measured — the dispatcher's identity "
                "map is extract-only and names none of these aliases — so an unread pin is a "
                "registration checked against nothing, and exit 6 freezes it. (This normally "
                "refuses one door earlier, exit 4, where `w2_arm_refusal` finds the unserved "
                f"alias.) Serve {GENERATE_ALIAS!r}, check KM_LLM_BASE_URL / KM_LLM_API_KEY are "
                f"exported, and re-read the pin ({SERVING_PIN_SOURCE})",
            )
        if attested_served not in pinned_generate:
            _die(
                7,
                f"the attestation for {paths.window}/{paths.arm} says served_name "
                f"{attested_served!r}, but the `[OPEN-10]` serving pin reports "
                f"{pinned_generate} on {GENERATE_ALIAS!r} — read off that engine's own "
                f"/v1/models ({SERVING_PIN_SOURCE}). The attestation is the operator's "
                "declaration and the pin is the machine read; on this window the attestation is "
                "the ONLY carrier of WHICH WEIGHTS an arm measured, so when the two disagree the "
                "record names a model that is not the one answering, and exit 6 freezes it. "
                "Register the weights this serve reports, or serve the model the attestation "
                "names (owner-owned serving) and re-run tier 0",
            )

    record = ArmRecord(
        arm=paths.arm,
        window=paths.window,
        aliases=list(aliases),
        identity=identity,
        placement=str(place),
        attestation=dict(attestation),
        registered_utc=utc_now(),
        commit=commit,
        bars_sha256=bars_sha,
        overlay_sha256=overlay_sha,
        bars_pinned=bool(bars_sha is not None and pinned),
        bars_path=_repo_rel(Path(bars_path), repo_root) if bars_sha is not None else None,
        overlay_path=(
            _repo_rel(Path(overlay_path), repo_root) if overlay_sha is not None else None
        ),
        pin_tag_object=pin_tag_object,
        soak_minutes=None if soak_minutes is None else float(soak_minutes),
        soak_waiver=(
            None
            if waiver is None
            else {
                "ruling": waiver.ruling,
                "ruled_utc": waiver.ruled_utc,
                "source": waiver.source,
                # RECORDED, never compared — see the field's docstring on `ArmRecord`.
                "source_sha256_at_registration": sha256_file(Path(repo_root) / waiver.source),
                "quote": waiver.quote,
                "arm": paths.arm,
                "window": paths.window,
                "doors_skipped": list(WAIVED_SOAK_DOORS),
                "dispatcher_generate_cap": waiver_cap,
                "generate_width": waiver_width,
            }
        ),
        pack_identity=pack_identity or None,
        serving_pin=pin or None,
        serving_pin_source=pin_source or None,
    )
    existing[record.key] = record.to_json()
    write_json(paths.arms_json, {"arms": existing})
    return record


def load_arm(paths: RunPaths) -> ArmRecord:
    """The arm record for this window/arm. Every tier EXCEPT tier 0 calls this first."""
    body = _load_arms(paths).get(f"{paths.window}/{paths.arm}")
    if body is None:
        raise ArmMissing(
            f"no arm record for {paths.window}/{paths.arm} in {paths.arms_json} — run "
            "`python -m model_validator arm-register` first (tier0 runs before it, everything "
            "else after)"
        )
    return ArmRecord.from_json(body)


def stamp(
    paths: RunPaths,
    scored: dict,
    *,
    overlay_used_sha: str | None = None,
    raw_sha256: str | None = None,
) -> dict:
    """Stamp a ``scored.json`` body with its arm provenance. Returns the same dict.

    ``overlay_used_sha`` is the overlay the SCORER actually read (F4) and wins over the arm
    record's, so a re-score under a different overlay can never be read as the registered one.
    ``tier0.json`` cannot be stamped — it is written before any arm record exists (F6).
    """
    record = load_arm(paths)
    scored["arm"] = record.arm
    scored["window"] = record.window
    scored["bars_sha256"] = record.bars_sha256
    scored["overlay_sha256"] = overlay_used_sha or record.overlay_sha256
    scored["registered_utc"] = record.registered_utc
    scored["scored_utc"] = utc_now()
    if raw_sha256 is not None:
        scored["raw_sha256"] = raw_sha256
    return scored


# ------------------------------------------------------------------------------- CLI


def _parse_attestation(raw: str | None) -> Any:
    """`--attestation-json` as Python, refusing UNPARSEABLE JSON with the shape hint.

    WHY at the door: the [M11] failure class is a quoting slip in this very flag, and a slip
    yields either invalid JSON or a non-object. Invalid JSON is refused here; a valid non-object
    is refused by `register_arm`, which is also the path a library caller takes (OI-289).
    """
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        _die(
            7,
            f"--attestation-json is not valid JSON ({exc}) — quote the WHOLE object in single "
            f"quotes. Expected shape:\n    {ATTESTATION_EXAMPLE}",
        )


def _soak_summary(record: ArmRecord) -> str:
    """How this arm's serving precondition was discharged, for the one-line run log.

    `waived(R11)` and `120min` are different registrations and the operator's terminal says
    which — a summary line that could not tell them apart would be the one place a waived arm
    looked like a soaked one.
    """
    if record.soak_waiver:
        return f"waived({record.soak_waiver.get('ruling')})"
    if record.soak_minutes is None:
        return "none (legacy window)"
    return f"{record.soak_minutes:g}min"


def _cmd_register(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    # `[B1]`: resolved HERE, not as an argparse default — the default is computed when the
    # parser is built, before `--window` has been read, so a per-window default is impossible
    # there and `--bars`/`--overlay` would silently keep pointing at window 1's frozen files.
    bars = Path(args.bars) if args.bars else bars_path_for(paths.window)
    overlay = Path(args.overlay) if args.overlay else overlay_path_for(paths.window)
    attestation = _parse_attestation(args.attestation_json)
    aliases = [
        a.strip() for a in str(args.aliases or ",".join(default_aliases())).split(",") if a.strip()
    ]
    record = register_arm(
        paths,
        aliases=aliases,
        attestation=attestation,
        dispatch_url=args.dispatch_url,
        bars_path=bars,
        overlay_path=overlay,
        allow_undisqualified_skip=bool(args.allow_undisqualified_skip),
        soak_minutes=args.soak_minutes,
        soak_waiver_ruling=args.soak_waived_by_owner,
    )
    print(json.dumps(record.to_json(), ensure_ascii=False, indent=2, sort_keys=True))
    served = served_extract_engines(record.identity, record.aliases)
    print(
        f"registered {record.key}: {len(served)} served extract engine(s) {served}, "
        f"placement={record.placement}, candidate={record.is_candidate}, "
        f"bars_pinned={record.bars_pinned}, soak={_soak_summary(record)}",
        file=sys.stderr,
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("arm-register", help="record an arm (aliases, identity, bars freeze)")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True, help="incumbent | qwen38-27b | … (a LABEL, not weights)")
    p.add_argument(
        "--aliases",
        default=None,
        help="the extract engines to read. DEFAULT: `[extraction].endpoints` from km.toml (OI-434, 2026-09-20 — it was the literal km-extract-1,km-extract-2, and that alias is now retired). Resolved when the command RUNS, never when the parser is built: an argparse default that reads config makes every sibling subcommand and --help hostage to it.",
    )
    p.add_argument("--dispatch-url", default=None, help="KM_DISPATCH_URL (…:4100/v1)")
    p.add_argument("--attestation-json", default="{}", help="the owner's serving attestation")
    # The two carriers of ONE precondition, so argparse refuses both at once (exit 2) before
    # `register_arm`'s own library-caller check is reached.
    soak = p.add_mutually_exclusive_group()
    soak.add_argument(
        "--soak-minutes",
        type=float,
        default=None,
        help="the PRE-REGISTERED serving-soak duration (OI-289). Required for a schema-2 "
        "window, refused (exit 2) for w1-ingestion, which has no soak.json [W3]",
    )
    soak.add_argument(
        "--soak-waived-by-owner",
        default=None,
        metavar="RULING-ID",
        help="register with NO soak under an owner ruling that waived it (R11). Refused unless "
        "`arms.SOAK_WAIVERS` carries a REVIEWED row for this exact (window, arm) naming this "
        "ruling, and the ruling's own row still reads as registered",
    )
    p.add_argument("--bars", default=None, help="default: this --window's canonical bars file")
    p.add_argument("--overlay", default=None, help="default: this --window's canonical overlay")
    p.add_argument(
        "--allow-undisqualified-skip",
        action="store_true",
        help="INCUMBENT dry runs only: register without a tier0/tier0.json reading. Never "
        "waives an actual disqualification, and never applies to a candidate [M2]",
    )
    p.set_defaults(func=_cmd_register)
