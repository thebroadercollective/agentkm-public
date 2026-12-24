"""E6 round 1b — the `ceiling_probe` scripts: every gated bar's ceiling, from the incumbent's logs.

The owner's construct-validity rule (session 70, D-IMPL-246) makes "what is this bar's
ceiling/floor under the arms' REAL emissions" a question answered by a COMMITTED SCRIPT before
a bar is pinned, not by prose at the sitting. `bars.require_pinned` refuses a threshold beyond
its recorded ``ceiling_probe.value`` and `scorecard._verify_ceiling_probes` RE-RUNS this script
and re-compares, so a probe value typed to make a bar pinnable does not survive the sitting it
was typed for (plan §2.5 `[M10]`, the OI-287 lesson: window 1's recall floor was pinned at 0.20
against a structural ceiling near 0.10).

Two entry points, one behaviour::

    python eval/tools/model_validator/ceiling_probe.py --run-root R --window W --arm A --bar L
    python -m model_validator ceiling-probe --run-root R --window W --arm A --bar L

The first is `scorecard._run_ceiling_probe`'s contract, EXACTLY (a bare script path, four
flags, ONE JSON object on stdout with a numeric ``value``). The probe→file map gives one
subcommand to a bar GROUP, so ``--bar`` — the bar's own label — is the identity a shared
script answers for.

WHICH SCALE EACH VALUE IS ON, and why — the direction is `bars.GatedBar.stricter_is_higher`
and the refusal is ``bound > value`` for a stricter-is-higher bar, ``bound < value`` otherwise
(`bars._probe_refusals`). Stated per label, because a probe inverted in silence turns the
refusal into a rubber stamp:

``[scope].metric_a_bound`` (stricter HIGH — X is a required REDUCTION per 100 scope-item claims)
    The incumbent's own ``metric_a.unscoped_collisions_per100``. No candidate can reduce a rate
    by more than the incumbent has, so a bigger X is unreachable by construction. Prints the
    structural ceiling the plan quotes (``distinct_fact_groups_per100``, w1 5.88) and the
    denominator beside it. When the window's bars pin ``[scope].metric_a_bound_rule`` (the X
    RULE, owner ruling S72 #2 / PREREG §7.1 `[OPEN-3]`), the record ALSO carries
    ``derived_bound = s x value`` — the number the pin must copy — with ``s`` and the pinned
    numerator ``of`` read from the bars file, never from a constant here.

``[scope].metric_a_family_bound`` (stricter LOW — N is an absolute CEILING on the family)
    The ACHIEVABLE FLOOR of that family's count, which is 0: a model that scopes every
    multi-condition fact of the family emits no unscoped collision in it. This is the direction
    `bars.SCHEMA2_SCOPE_GATED` pins in its contract note — emitting the INCUMBENT's family
    count (99 on w1) would refuse every N below 99 and leave the bar unpinnable, the opposite
    of what the probe is for. The incumbent's own count, the family's n and whether that n is
    below ``[scope].directional_family_n`` are printed as the numbers the reviewer needs.

``[scope].metric_b_bound`` (stricter HIGH — a FLOOR on presence stability)
    The incumbent's own ``metric_b.presence_stability`` point estimate, with the pair n
    (``labels_anchored_ge1_replicate``) `[X7]`: a floor above what the incumbent reaches is a
    bar the baseline itself fails.

ONE SEMANTICS FOR EVERY ``abs-delta`` BAR (Fable round 1, F2): a delta bound's probe value is
the most extreme BENEFIT-SIGNED delta the arms' emissions can REACH — the metric's own ceiling
(or floor) minus the incumbent's reading. Nothing else is computable from the incumbent's logs
alone, because the gated quantity is a PAIRED difference and the candidate has not run. Both
``abs-delta`` bars below are on that one reading.

``[tier2].realcorpus_floor`` (``abs-delta``, stricter HIGH — a floor on the benefit-signed delta)
    ``1.0 - incumbent_recall``: recall's ceiling is 1.0, so no candidate can beat the incumbent
    by more than that, and a floor above it is unreachable by construction. That refusal is
    INERT at any floor a sitting would write (``refusal_is_inert`` says so in the body), and
    saying so is the point — the reading this lane shipped in round 1 was NOT inert but was not
    the delta's noise either (Fable F2): ``q2.5 - recall`` from a CHUNK BOOTSTRAP over the
    incumbent ALONE is the noise of ONE ARM'S LEVEL, while the gated quantity is ``cand - inc``
    over the SAME 160 chunks, whose bootstrap moves both arms together and is typically
    NARROWER. Refusing a floor inside the unpaired band would refuse floors the paired reading
    supports, and the pin would carry a number whose stated meaning was not the delta's noise.
    The bootstrap is therefore RETAINED as report-only keys (``unpaired_level_noise_*``, the SD,
    both quantiles, the seed and B) over ``tier2/realcorpus-matched.jsonl``
    (`realcorpus_leg.MATCHED_FILE`, the per-fact match vector; ``realcorpus.json`` carries
    totals only `[X10]`) — §2.7's realcorpus row asks for "SE by bootstrap over chunks" and it
    is here, labelled for what it is. **CARRIED TO THE SITTING as one decision (F2): (A) this
    reachability reading, or (B) the unpaired noise band as the gated value with its meaning
    corrected to say so. The code ships (A); a ruling for (B) is a one-line change of
    ``value``. PROVENANCE OF THE NUMBER (B) WOULD CARRY (Fable round 2, F1): NO real per-chunk
    match vector exists yet: the frozen w1 incumbent has no ``realcorpus-matched.jsonl`` under
    ``tier2/`` and its ``realcorpus.json`` carries NEITHER ``chunks_with_facts`` NOR
    ``matched_path`` (verified on the frozen tree — the keys are absent, not null); the file
    is a ROUND-1b writer, so the first real vector arrives with the INCUMBENT'S OWN 1b
    realcorpus leg. Any band quoted before then is computed on a SYNTHETIC hit allocation
    fitted to the published totals, and a bootstrap SD is a function of exactly how hits
    cluster across chunks; such a number therefore carries NO information about the real SD and
    must never reach the sitting as (B)'s candidate value. (B) is a SEMANTICS ruling; the
    number under it is computed by this script AFTER the incumbent's 1b leg has run.**

``[tier2].ocr_clean_median_cer`` (``abs-delta``, stricter HIGH, ``languages = ["ru"]``)
    The incumbent's RU median CER on the §2.5/§2.7 tier — ``clean_nonfigure_median_cer``,
    ``quality_tier == "clean" AND NOT layout_class startswith "figure"``. The probe REFUSES any
    other ``metric`` by name, the withdrawn ``clean_tier_median_cer`` included (Fable round 1,
    F1): §2.5 pre-registers the FILTER, §2.7 gates the non-figure tier, and the committed 1b
    bars file still names the INCLUDING tier — on a pack with RU figure pages (CER 1.6–20.9 in
    w1) that is the (b) mover §2.7 calls decisive, sitting inside the gate. Moving the bars file
    to ``clean_nonfigure_median_cer`` is the bars-file owner's act; until it does, this bar's
    probe REFUSES and the scorecard withholds the row, which is the fail-safe direction. Both
    tiers' medians and page counts are printed either way. Computed by
    `ocr_arm`'s own median function (`ocr_arm._median` = ``statistics.median``, the pinned
    statistic `[X1]`). CER's floor is 0.0, so the largest benefit-signed delta a candidate can
    produce is the incumbent's median itself, and a bound above it is unreachable. n, p75 and
    p90 (`ocr_arm._quantile`, ``sorted[int(p·n)]``) are printed, as is the OTHER tier's median
    so the tier definition is visible. REFUSES an ``ocr.json`` whose ``packs_detail[]`` shas do
    not equal ``[meta].ocr_pack_sha256`` when the pin carries them `[Y1]` — pack composition is
    the largest mover of this cell. The recomputed median is RECONCILED at 1e-9 against
    ``by_language[<lang>][<metric>]``, the cell the SCORECARD gates (Fable round 2, F2): a body
    whose ``pages[]`` and whose cell disagree is refused rather than capping a number the gate
    does not read. NOTE for the pin step: a w1-ERA ``ocr.json`` carries no ``clean_nonfigure_*``
    cell at all (that tier is a round-1b addition to `ocr_arm.summarize`), so this bar's ceiling
    is computable only from the INCUMBENT'S OWN 1b OCR leg — verified on the frozen w1 record,
    whose ``by_language.ru`` holds ``clean_tier_*`` and ``s61_clean_*`` only. That refusal
    AGREES with the scorecard, which renders the same absent cell unmeasured and withholds.

``[tier2].ocr_empty_output_pages`` (``abs-max``, stricter LOW — a total-abstention tripwire)
    Not in §2.5's probe→file map, but GATED in the committed 1b file, so it is served rather
    than refused (lane brief). The obvious reading for an abs-max: the achievable FLOOR, 0
    pages — reached by both w1 arms. The incumbent's own count is printed.

``[tier2].throughput_per_stream`` / ``[tier2].throughput_abs_floor``
    ``per_stream_tps_min`` from ``tier2/throughput.json``, with ``streams`` and ``width``. For
    ``throughput_abs_floor`` (``abs-min``) that is the ceiling of any floor worth pinning: a
    floor above the incumbent's own per-stream minimum fails the BASELINE. For
    ``throughput_per_stream`` (``ratio-min``) the bound is a RATIO and nothing in the
    incumbent's logs bounds a candidate's ratio from above. The value is emitted ON THE BOUND'S
    OWN SCALE — ``1.0``, PARITY, the highest ratio floor with a construct behind it (a floor
    above parity asks the candidate to BEAT the incumbent, which the incumbent's own logs
    cannot license) — because the pin carries only ``{script, value, arm, utc}`` and a tps
    number under a ``ratio-min`` bound reads to a bars-file reader as a threshold nothing could
    pass (Fable round 1, F3). The tps reading stays in the body as
    ``incumbent_per_stream_tps_min``, with ``scale`` naming both.

``[tier3].failed_jobs_max`` (``abs-max``, stricter LOW)
    0.0 — the achievable floor of a failure COUNT, demonstrated by the incumbent's own drain.
    The incumbent's ``totals.failed_jobs.total`` (and its by-stage table) is printed. Read from
    ``tier3/census.json``, never ``diff.json`` `[X4]`: the probes run between the incumbent's
    last leg and ``pinned_utc``, when no candidate — and so no diff — exists.

``[tier3].advisory_rate_delta_max`` (``abs-max`` on |delta|, stricter LOW)
    0.0 — the ACHIEVABLE FLOOR of |delta|, which is what the committed 1b bars file's own
    ``[tier3]`` contract note says this probe emits ("the probe therefore emits the achievable
    FLOOR of the quantity … never the incumbent's own reading"): a candidate at the incumbent's
    advisory rate reads 0. Round 1 emitted ``1 / totals.claims`` as a RESOLUTION floor, which is
    wrong twice (Fable round 1, F4) — the real resolution is ``1 / min(claims_inc,
    claims_cand)`` and the candidate's claim volume is not readable from the incumbent's census,
    and the bars file pins the other reading. The incumbent's rate, its claim count,
    ``1/claims`` as ``one_claim_resolution_incumbent`` and the extreme delta a candidate
    emitting no advisory claim would produce are all printed beside it.

WHICH REFUSALS ARE INERT, counted rather than implied (Fable round 1, F10). Every body carries
``refusal_is_inert``: True where the emitted value is a constant, or a reachability bound no
threshold a sitting would write can be BEYOND (``metric_a_family_bound`` 0.0,
``ocr_empty_output_pages`` 0.0, ``failed_jobs_max`` 0.0, ``advisory_rate_delta_max`` 0.0,
``realcorpus_floor`` ``1 - recall``); False where `require_pinned`'s refusal can actually fire
(``metric_a_bound``, ``metric_b_bound``, ``ocr_clean_median_cer``, ``throughput_abs_floor``, and
``throughput_per_stream`` now that its value is parity). The construct-validity refusal defends
FIVE bars; the other five are tripwires whose worth is the RECORD they print, not the refusal.

REFUSALS are exits with a one-line stderr reason and NO stdout, because the scorecard records
every one of them as a WITHHELD reason and never as a pass: a label this script does not serve,
a label that does not GATE in this window's bars file, a missing or unreadable input, a
schema-2 ``scored.json`` with no ``raw_sha256`` or one that is not this ``raw.jsonl``'s (F3), a
match vector whose header is missing, of another kind, carrying a ``trust_label`` other than the
ONE `realcorpus_leg` writes (round 5, F-B) or SELF-DECLARED SYNTHETIC (round 4, F1), a
``totals.failed_jobs`` cell — the table, its ``total`` or its ``by_stage`` — that is absent or
of the wrong type (round 4 F3, round 5 F-A), an OCR pack-sha mismatch, an OCR
body whose ``pages[]`` do not reproduce the ``by_language`` cell the scorecard GATES (F2), and a ``w1-ingestion`` reading — window 1's records are schema 1 (no
``metric_a``/``metric_b``, no ``packs_detail``, no match vector), the probes are schema-2
objects, and `bars.LEGACY_READER_WINDOWS` is where that line is drawn `[Y4]`. NO exception
class escapes that contract, not just this script's own: a `bars.BarsInvalid` out of a malformed
pin and a ValueError/TypeError out of a malformed cell exit 2 with the same one-line reason
rather than a traceback (F4), and AttributeError/KeyError — the classes a cell of the wrong TYPE
raises inside a reader, ``metric_b.n = [1]`` the round-3 example — are a BACKSTOP in the same
tuple, with the class named in the reason, under the named cells' own ``isinstance`` refusals
(round 3, F2). With ``--all`` the whole table is written BEFORE ``--bar`` is answered, so a
refusing single bar still leaves the pin step its nine others (F5) — but only PAST the refusals
that must precede any write at all (round 3, F1): a frozen legacy window (which is the argparse
DEFAULT, so ``--all`` with no ``--window`` used to drop a ten-refusal table into window 1's
FROZEN record), a bars file that is not schema 2, and an arm directory that does not exist
(``--arm ghost`` used to CREATE one). `preflight_run`/`preflight_bars` are those checks and both
entry points run them first.

WHAT THE PIN COPIES (round 3, F3): every body — and the ``--all`` table's header — carries all
four keys the pin records: ``script`` (repo-relative, the form `scorecard._run_ceiling_probe`
resolves against ``repo_root``), ``value``, ``arm`` and ``utc`` (when the number was computed,
checkable against the incumbent's last leg and ``[meta].pinned_utc``, between which §2.5 puts
the probes). The pin step therefore transcribes none of the four by hand.

WHICH VALUE IS A CONVENTION rather than a log reading: every body carries
``value_is_convention``, True only for ``[tier2].throughput_per_stream``'s parity 1.0 — the one
LIVE refusal in the table whose value no log read produces (F6). The inert constants
(``metric_a_family_bound``, ``ocr_empty_output_pages``, ``failed_jobs_max``,
``advisory_rate_delta_max``) are achievable FLOORS of their own metrics, not conventions, and
say so through ``refusal_is_inert``.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a bare script path (the scorecard's contract)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from model_validator import REPO_ROOT
from model_validator import bars as bars_mod
from model_validator.common import (
    DEFAULT_WINDOW,
    WINDOWS,
    RunPaths,
    read_jsonl,
    sha256_file,
    utc_now,
    write_json,
)

__all__ = [
    "ALL_FILE",
    "BOOTSTRAP_B",
    "DEFAULT_SEED",
    "PROBES",
    "PROBE_NAMES",
    "SCRIPT_REL",
    "ProbeRefused",
    "preflight_bars",
    "preflight_run",
    "probe",
    "register",
]

#: Bootstrap resamples for the realcorpus floor. 2000 is the plan's default (§2.5 leaves the
#: number to this script); at n = 160 chunks it is far past the point where the 2.5 % quantile
#: stops moving, and the whole probe still runs in well under a second.
BOOTSTRAP_B = 2000

#: The seed the bootstrap runs under unless ``--seed`` says otherwise. RECORDED in the output
#: (and therefore in the pin) so the value is reproducible byte for byte.
DEFAULT_SEED = 20260905

#: Where ``--all`` writes the whole window's probe table for the pin step.
ALL_FILE = "ceiling-probes.json"

#: THIS file, repo-relative — the exact string a bars file's ``ceiling_probe.script`` must
#: carry and the one `scorecard._run_ceiling_probe` resolves against ``repo_root`` (Fable round
#: 3, F3). Emitted in every body and in the ``--all`` header so the pin step COPIES all four of
#: ``{script, value, arm, utc}`` out of this script's own output instead of typing two of them.
SCRIPT_REL = str(Path(__file__).resolve().relative_to(REPO_ROOT))

#: The ONE OCR clean-tier metric the plan pre-registers for the gated median (§2.5's probe→file
#: map: ``quality_tier == clean AND NOT layout_class startswith "figure"``; §2.7's row: "non-figure
#: clean tier `[W7]`"). A bound naming any OTHER tier is REFUSED — the withdrawn
#: ``clean_tier_median_cer`` above all, because figure pages (CER 1.6–20.9 in w1) sitting inside
#: the gate is the mover §2.7 calls decisive (Fable round 1, F1).
OCR_CLEAN_METRIC = "clean_nonfigure_median_cer"
OCR_CLEAN_WITHDRAWN_METRIC = "clean_tier_median_cer"

#: The probe NAMES of §2.5's map, plus ``ocr-empty`` for the gated bar the map does not list.
PROBE_NAMES = (
    "metric-a",
    "metric-b",
    "realcorpus",
    "ocr-clean",
    "ocr-empty",
    "throughput",
    "tier3",
)


class ProbeRefused(RuntimeError):
    """No value could be computed — a reason, never a pass."""


# --------------------------------------------------------------------------------- small I/O


def _read_json(path: Path, what: str) -> dict:
    if not path.is_file():
        raise ProbeRefused(f"{what} is missing: {path}")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProbeRefused(f"{what} is unreadable ({path}): {exc}") from exc
    if not isinstance(body, dict):
        raise ProbeRefused(f"{what} is not a JSON object: {path}")
    return body


def _dotted(body: dict, path: str, what: str) -> Any:
    """Follow a DOTTED metric path — the bars file's own pin, never a literal here.

    The keys ``[scope]`` pins (``metric_a.unscoped_collisions_per100``) are the SCORER's keys,
    and round 4 of the 1b review found them written as flat schema-1 names no writer emits,
    which made every rating term unmeasured. Reading the pinned path means a scorer rename
    surfaces HERE, as a refusal, instead of as a silent zero.
    """
    node: Any = body
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            raise ProbeRefused(f"{what}: no `{path}` in the scored body (stopped at `{part}`)")
        node = node[part]
    return node


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ProbeRefused(f"{what} is not a number: {value!r}")
    return float(value)


# ------------------------------------------------------------------------------- the probes


def _scope_scored(paths: RunPaths) -> tuple[dict, Path]:
    path = paths.arm_dir / "scope" / "scored.json"
    body = _read_json(path, "the arm's scope/scored.json")
    if int(body.get("schema") or 1) != 2 or "metric_a" not in body:
        raise ProbeRefused(
            f"{path} is [scope] schema {body.get('schema') or 1} — metric A/B are schema-2 "
            "readings and a schema-1 body carries neither"
        )
    return body, path


def _scope_reads(paths: RunPaths, scored: dict, scored_path: Path) -> list[str]:
    """``scored.json``, plus ``raw.jsonl`` when the score records the log it came from.

    §2.5's map names BOTH files for metric A. The raw log is not re-scored here — the numbers
    are the scorer's — but its sha is checked against the one the re-score recorded, so a
    ``scored.json`` from some OTHER run of the same arm is a refusal rather than a reading.
    """
    reads = [str(scored_path)]
    raw = paths.arm_dir / "scope" / "raw.jsonl"
    if not raw.is_file():
        # F6: §2.5's map names BOTH files, and `[meta].baseline_scope_raw_sha256` pins THIS log.
        # A score with no log beside it cannot be tied to the emissions it claims to summarise.
        raise ProbeRefused(
            f"the arm's scope/raw.jsonl is missing: {raw} — §2.5 reads the LOG and the score "
            "together, and [meta].baseline_scope_raw_sha256 pins that log; a score alone is "
            "unverifiable"
        )
    recorded = scored.get("raw_sha256")
    if not recorded:
        # F3 (round 2): BOTH schema-2 writers (`scope_probe` re-score, `scope_probe` score)
        # always write `raw_sha256`, so a schema-2 body without it is hand-made or foreign —
        # and F6's own reasoning applies: with no recorded sha the log beside it can be ANY
        # log, and appending a line to raw.jsonl would change nothing the probe can see.
        raise ProbeRefused(
            f"{scored_path} is [scope] schema 2 but records no raw_sha256 — every schema-2 "
            "writer records one, so this score cannot be tied to the log beside it and its "
            "numbers are unverifiable"
        )
    if sha256_file(raw) != recorded:
        raise ProbeRefused(
            f"{scored_path} records raw_sha256 {recorded} but {raw} hashes to "
            f"{sha256_file(raw)} — the score is not of this log"
        )
    reads.append(str(raw))
    return reads


def _metric_a(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    scored, scored_path = _scope_scored(paths)
    reads = _scope_reads(paths, scored, scored_path)
    metric_a = scored["metric_a"]
    # F2 (round 3): a `metric_a` that is not an object reaches `.get` below as an
    # AttributeError. Today `_dotted` catches the list case first (every pinned metric path
    # starts `metric_a.`), but that is the BARS FILE's choice of key, not this reader's
    # guarantee — the refusal belongs where the assumption is made.
    if not isinstance(metric_a, dict):
        raise ProbeRefused(
            f"{scored_path}: `metric_a` is {type(metric_a).__name__}, not an object — the "
            "schema-2 scorer emits a table and its cells cannot be read out of anything else"
        )
    per100_key = str(bars.scope_value("metric_a_metric"))
    per100 = _number(_dotted(scored, per100_key, "metric A"), per100_key)
    common = {
        "reads": reads,
        "metric_a_metric": per100_key,
        "unscoped_collisions_abs": metric_a.get("unscoped_collisions_abs"),
        "unscoped_collisions_per100": per100,
        "distinct_fact_groups_abs": metric_a.get("distinct_fact_groups_abs"),
        "distinct_fact_groups_per100": metric_a.get("distinct_fact_groups_per100"),
        "per100_denominator": metric_a.get("per100_denominator"),
        "aggregation": metric_a.get("aggregation"),
    }
    if label == bars_mod.METRIC_A_BOUND_LABEL:
        # The X RULE's writer half (owner ruling S72 #2, PREREG §7.1 `[OPEN-3]`): when the
        # window's bars pin `[scope].metric_a_bound_rule`, the probe that READ the value also
        # applies the rule to it, so the operator copies ONE number into the pin instead of
        # doing the multiplication by hand. `s` comes from the bars file every time — a factor
        # typed into this script would be a second pre-registration no pin covers and no freeze
        # can see, which is the whole defect the rule key exists to close. `of` is checked
        # against the metric actually read, so a rule pointing at another cell of the same
        # score refuses here rather than silently deriving a bound off the wrong numerator.
        rule = bars.metric_a_bound_rule()
        derived: dict[str, Any] = {}
        if rule is not None:
            if rule.of != per100_key:
                raise ProbeRefused(
                    f"[scope].metric_a_bound_rule.of is {rule.of!r} but the bar is read on "
                    f"{per100_key!r} ([scope].metric_a_metric) — the rule and the bar must "
                    "name ONE numerator, or the derived bound is a product of two metrics"
                )
            derived = {
                "derived_bound": bars_mod.derived_bound(rule.s, per100),
                "metric_a_bound_rule_s": rule.s,
                "metric_a_bound_rule_of": rule.of,
            }
        return {
            **common,
            **derived,
            "probe": "metric-a",
            "value": per100,
            "n": metric_a.get("scope_item_claims"),
            # `require_pinned` CAN refuse here: an X above the incumbent's own rate is refused.
            "refusal_is_inert": False,
            "meaning": (
                "the largest REDUCTION in unscoped distinct-fact collisions per 100 scope-item "
                "claims any candidate could deliver — the incumbent's own rate; X above it is "
                "unreachable by construction"
            ),
        }

    family = str(bars.scope_value("metric_a_family"))
    leaf = str(bars.scope_value("metric_a_family_leaf"))
    table_key = str(bars.scope_value("metric_a_family_metric"))
    table = _dotted(scored, table_key, "metric A family")
    if not isinstance(table, dict) or family not in table:
        raise ProbeRefused(
            f"metric A family: `{table_key}` carries no `{family}` cell — the family half of "
            "the bar reads a cell the scorer did not emit"
        )
    cell = table[family]
    if leaf not in cell:
        raise ProbeRefused(f"metric A family: `{family}` has no `{leaf}` cell")
    family_n = cell.get("scope_item_claims")
    directional_n = _number(bars.scope_value("directional_family_n"), "directional_family_n")
    return {
        **common,
        "probe": "metric-a",
        # A CEILING bar (stricter is LOWER): its probe is the achievable FLOOR, not the
        # incumbent's count — see the module docstring and `bars.SCHEMA2_SCOPE_GATED`.
        "value": 0.0,
        "n": family_n,
        # F10: a constant floor — no N a sitting could write is BELOW 0, so `require_pinned`'s
        # refusal cannot fire on this bar. The RECORD below (the incumbent's own count and the
        # family's structural ceiling) is what makes an inert N visible to a reader.
        "refusal_is_inert": True,
        "family": family,
        "family_leaf": leaf,
        "incumbent_family_value": cell[leaf],
        "family_distinct_fact_groups_abs": cell.get("distinct_fact_groups_abs"),
        "family_pack_items": cell.get("pack_items"),
        "directional_family_n": directional_n,
        "below_directional_family_n": (
            None if family_n is None else bool(_number(family_n, "family n") < directional_n)
        ),
        "meaning": (
            f"the achievable FLOOR of unscoped collisions in the `{family}` family — 0, "
            "reached by scoping every multi-condition fact of the family; N is a ceiling, so "
            "its probe must be the floor or every N below the incumbent's own count is refused"
        ),
    }


def _metric_b(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    scored, scored_path = _scope_scored(paths)
    # The same provenance check as metric A (F6): §2.5's map names `scored.json` for metric B,
    # but a score whose log is absent or does not hash to the recorded sha is unverifiable
    # whichever metric is read out of it, and `[meta].baseline_scope_raw_sha256` pins ONE log.
    reads = _scope_reads(paths, scored, scored_path)
    key = str(bars.scope_value("metric_b_metric"))
    value = _number(_dotted(scored, key, "metric B"), key)
    metric_b = scored.get("metric_b") or {}
    if not isinstance(metric_b, dict):
        raise ProbeRefused(f"{scored_path}: `metric_b` is {type(metric_b).__name__}, not an object")
    n = metric_b.get("n") or {}
    if not isinstance(n, dict):
        # F2 (round 3): `metric_b.n = [1]` used to reach `.get` as an AttributeError, exit 1
        # with a traceback whose LAST LINE the scorecard then recorded as the withheld reason
        # — the shape F4 was folded to remove. The pattern is `_tier3`'s `totals` guard.
        raise ProbeRefused(
            f"{scored_path}: `metric_b.n` is {type(n).__name__}, not an object — the pair "
            "counts (`labels_anchored_ge1_replicate`) are read out of it [X7]"
        )
    return {
        "probe": "metric-b",
        "value": value,
        "reads": reads,
        "metric_b_metric": key,
        "n": n.get("labels_anchored_ge1_replicate"),
        "refusal_is_inert": False,
        "labels_anchored_all_replicates": n.get("labels_anchored_all_replicates"),
        "labels_anchored_ge1_replicate": n.get("labels_anchored_ge1_replicate"),
        "meaning": (
            "the presence-stability CEILING a floor may be pinned at — the incumbent's own "
            "point estimate over the labels anchored in at least one replicate [X7]"
        ),
    }


def _bound_for(bars: bars_mod.Bars, label: str) -> bars_mod.Bound:
    name = label.split(".", 1)[1]
    bound = bars.tier2.get(name)
    if bound is None:  # unreachable through `probe` (the label came from `gated_bars`)
        raise ProbeRefused(f"{label}: no [tier2] bound of that name in {bars.path}")
    return bound


def _matched_header(all_rows: list[dict], matched_path: Path) -> dict:
    """Row 0 of the match vector — the writer's own header, READ rather than dropped.

    Fable round 4, F1. The docstring above makes "a band computed on a SYNTHETIC hit allocation
    must never reach the sitting as (B)'s candidate value" a RULE, and until this reader existed
    the rule had no mechanism behind it (D-IMPL-191: a prose rule is not one). The controller's
    own E1 dry root stamps its vector ``SYNTHETIC: true`` with a ``synthetic_reason`` saying
    exactly that, and the probe dropped the row unread — ``pin_eligible: true``, the unpaired
    band printed, nothing in the 32-key body naming it.

    `realcorpus_leg.MATCHED_HEADER` is the ONE header a real leg writes, so anything else — no
    header, another ``kind``, another ``trust_label`` (round 5, F-B), or ANY extra truthy key
    (which is how a fixture writer marks a vector as not-a-measurement) — is a refusal naming
    what it found.
    """
    from model_validator import realcorpus_leg

    expected = realcorpus_leg.MATCHED_HEADER
    header = all_rows[0] if all_rows and all_rows[0].get("_header") else None
    if header is None:
        raise ProbeRefused(
            f"{matched_path} carries no `_header` row — every real vector is written by "
            f"realcorpus_leg with its `{expected['kind']}` header, and a vector with none "
            "cannot be tied to a leg that ran [F1]"
        )
    if header.get("kind") != expected["kind"]:
        raise ProbeRefused(
            f"{matched_path}: header kind is {header.get('kind')!r}, not "
            f"`{expected['kind']}` — this is not a realcorpus match vector [F1]"
        )
    if header.get("trust_label") != expected["trust_label"]:
        # F-B (round 5): the `extra` check below only fires on keys OUTSIDE `MATCHED_HEADER`,
        # so a header of the RIGHT kind whose trust_label was HAND-EDITED was served with
        # `pin_eligible: true` and the band printed under a label no writer ever wrote.
        # `realcorpus_leg` writes exactly ONE header and therefore exactly ONE label
        # (`TRUST_REAL`), so comparing it is the same cheap, non-model refusal as `kind`
        # (D-IMPL-191) and it closes the last in-key-set hand-edit path. REFUSAL rather than
        # `pin_eligible: false`, deliberately: the value would still be printed and read (the
        # scorecard re-runs this script and re-compares the VALUE — a body it can reproduce is
        # a body it accepts), and `pin_eligible` is the seed flag's meaning, not a trust one.
        raise ProbeRefused(
            f"{matched_path}: header trust_label is {header.get('trust_label')!r}, not "
            f"`{expected['trust_label']}` — realcorpus_leg writes exactly ONE header and one "
            "label, so a vector carrying another was hand-edited and is not a leg that ran "
            "[F-B]"
        )
    extra = sorted(k for k, v in header.items() if k not in expected and v)
    if extra:
        reason = header.get("synthetic_reason") or header.get("note") or ""
        raise ProbeRefused(
            f"{matched_path}: the header carries {extra} beyond realcorpus_leg's own keys — a "
            "vector that DECLARES itself something other than a measurement (SYNTHETIC, a "
            "dry-run fixture) is refused, because the value and the report-only "
            f"unpaired_level_noise_* band would be properties of that allocation: {reason}"
        )
    return header


def _realcorpus(
    paths: RunPaths, bars: bars_mod.Bars, label: str, *, seed: int = DEFAULT_SEED, **_: Any
) -> dict:
    from model_validator import realcorpus_leg

    bound = _bound_for(bars, label)
    totals_path = paths.arm_dir / bound.file
    totals = _read_json(totals_path, "the realcorpus leg's totals")
    matched_path = paths.arm_dir / "tier2" / realcorpus_leg.MATCHED_FILE
    if not matched_path.is_file():
        raise ProbeRefused(
            f"the per-fact match vector is missing: {matched_path} — realcorpus.json carries "
            "TOTALS only, and the floor's SE must be bootstrapped over CHUNKS [X10]"
        )
    all_rows = list(read_jsonl(matched_path))
    header = _matched_header(all_rows, matched_path)
    rows = [r for r in all_rows if not r.get("_header")]
    if not rows:
        raise ProbeRefused(f"{matched_path} carries no fact rows")

    by_chunk: dict[str, list[bool]] = {}
    for row in rows:
        chunk_id = row.get("chunk_id")
        if chunk_id in (None, ""):
            # F5: without this the row lands under the string "None" and several chunks fuse
            # into one bootstrap unit — a SILENT change of the resampling unit.
            raise ProbeRefused(
                f"{matched_path} carries a fact row with no `chunk_id` "
                f"({row.get('fact_id')!r}) — the bootstrap unit is the CHUNK, and a row "
                "without one cannot be assigned to a unit"
            )
        by_chunk.setdefault(str(chunk_id), []).append(bool(row.get("matched")))
    units = [(len(v), sum(v)) for v in by_chunk.values()]
    n_facts = sum(n for n, _ in units)
    hits = sum(h for _, h in units)
    recall = hits / n_facts

    recorded_chunks = totals.get("chunks_with_facts")
    if recorded_chunks is not None and int(
        # F4 (round 2): `_number` REFUSES a non-numeric cell with a one-line reason; a bare
        # int()/float() raised a ValueError whose traceback became the recorded reason.
        _number(recorded_chunks, f"{totals_path}:chunks_with_facts")
    ) != len(by_chunk):
        # F7: the writer RECORDS the unit count "so the probe reads it rather than recounting"
        # (realcorpus_leg.py:532). Reconciled the way `recall` is against the recorded floor —
        # a disagreement means the vector is of another reading.
        raise ProbeRefused(
            f"{totals_path} records chunks_with_facts {recorded_chunks} but {matched_path} "
            f"carries {len(by_chunk)} distinct chunk_id(s) — the bootstrap's unit count is not "
            "the writer's, so the vector is of another reading"
        )
    recorded = totals.get(bound.metric)
    if recorded is None or not math.isclose(
        _number(recorded, f"{totals_path}:{bound.metric}"), recall, rel_tol=0, abs_tol=1e-6
    ):
        raise ProbeRefused(
            f"{totals_path} records {bound.metric} {recorded} but the match vector's "
            f"{hits}/{n_facts} is {recall:.6f} — the vector is not a projection of the totals, "
            "so its SE is of another reading"
        )

    rng = random.Random(seed)
    k = len(units)
    draws: list[float] = []
    for _ in range(BOOTSTRAP_B):
        n_tot = 0
        h_tot = 0
        for _ in range(k):
            n, h = units[rng.randrange(k)]
            n_tot += n
            h_tot += h
        draws.append(h_tot / n_tot if n_tot else 0.0)
    draws.sort()
    q025 = draws[int(0.025 * BOOTSTRAP_B)]
    q975 = draws[min(BOOTSTRAP_B - 1, int(0.975 * BOOTSTRAP_B))]
    sd = statistics.pstdev(draws)
    return {
        "probe": "realcorpus",
        # F2 — ONE semantics for every `abs-delta` bar: the most extreme BENEFIT-SIGNED delta
        # the arms can REACH. Recall's ceiling is 1.0, so that is `1 - recall`. The chunk
        # bootstrap below is the UNPAIRED level noise of ONE arm and is report-only: the gated
        # quantity is `cand - inc` over the SAME chunks, whose paired bootstrap is typically
        # narrower and is not computable before the candidate runs.
        "value": 1.0 - recall,
        "recall_ceiling": 1.0,
        "refusal_is_inert": True,
        "reads": [str(totals_path), str(matched_path)],
        "chunks_with_facts_recorded": recorded_chunks,
        "bootstrap_units": "chunks",
        # F1 (round 4): the vector's OWN self-description travels with the band computed over
        # it. The refusal above is the mechanism; this is the disclosure, so a body can never
        # print `unpaired_level_noise_*` — the value under the CARRIED (B) ruling — without
        # saying which vector produced them.
        "vector_kind": header.get("kind"),
        "vector_trust_label": header.get("trust_label"),
        "vector_header_keys": sorted(header),
        "n": k,
        "n_facts": n_facts,
        "matched": hits,
        "incumbent_recall": recall,
        "recorded_recall": _number(recorded, f"{totals_path}:{bound.metric}"),
        "metric": bound.metric,
        "bootstrap_B": BOOTSTRAP_B,
        "seed": seed,
        "unpaired_level_noise_sd": sd,
        "unpaired_level_noise_q025": q025,
        "unpaired_level_noise_q975": q975,
        "unpaired_level_noise_delta_low": q025 - recall,
        "unpaired_level_noise_delta_high": q975 - recall,
        "unpaired_level_noise_note": (
            "REPORT-ONLY (F2). §2.7's realcorpus row asks for an SE by bootstrap over chunks "
            f"and this is it: resampling the {k} chunks of the INCUMBENT alone moves its recall "
            f"between {q025:.4f} and {q975:.4f} around {recall:.4f}. It is NOT the noise of the "
            "GATED quantity, which is `candidate - incumbent` on the SAME chunks: a paired "
            "bootstrap moves both arms together and is typically narrower, so refusing a floor "
            "for sitting inside THIS band would refuse floors the paired reading supports"
        ),
        "meaning": (
            f"the largest benefit-signed recall delta any candidate could reach — {1.0 - recall:.4f} "
            f"= the 1.0 ceiling minus the incumbent's {recall:.4f}; a floor above it is "
            "unreachable by construction. INERT at any floor a sitting would write, and the "
            "unpaired_level_noise_* keys beside it are report-only, not the delta's noise (F2)"
        ),
    }


def _ocr_body(
    paths: RunPaths, bars: bars_mod.Bars, bound: bars_mod.Bound
) -> tuple[dict, Path, str]:
    path = paths.arm_dir / bound.file
    body = _read_json(path, "the OCR leg's scored body")
    from model_validator import scorecard as scorecard_mod

    pinned = tuple(bars.meta.ocr_pack_sha256)
    if not pinned:
        return body, path, "not pinned"
    # F8: ONE reader for both sides of the seam. `scorecard._ocr_pack_shas` reads the writer's
    # `packs_detail` first and three defensive shapes after it, treats a blank sha as "recorded
    # none", and NEVER sorts (its order IS pack order). A record the scorecard renders must
    # never be one this probe refuses for a shape reason.
    recorded = scorecard_mod._ocr_pack_shas(body)
    if recorded != pinned:
        raise ProbeRefused(
            f"{path} records pack shas {list(recorded) if recorded else None} but "
            f"[meta].ocr_pack_sha256 pins {list(pinned)} — pack composition is the largest "
            "mover of this cell [Y1]"
            + (
                ""
                if recorded
                else " (this record carries NO pack sha in any shape the "
                "scorecard reads — `packs_detail`, `pack_sha256`, `packs[]`)"
            )
        )
    return body, path, "matches [meta].ocr_pack_sha256"


def _ocr_clean(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    from model_validator import ocr_arm

    tiers: dict[str, Callable[[dict], bool]] = {
        OCR_CLEAN_WITHDRAWN_METRIC: lambda r: r.get("quality_tier") == "clean",
        OCR_CLEAN_METRIC: ocr_arm._is_clean_nonfigure,
    }
    bound = _bound_for(bars, label)
    if bound.metric != OCR_CLEAN_METRIC:
        # F1. The FILTER is pre-registered in §2.5 ("quality_tier == clean AND NOT layout_class
        # startswith figure") and §2.7 gates the "non-figure clean tier [W7]"; the probe is
        # where that pre-registration lives in code. Following the bars file's key instead would
        # put figure pages (CER 1.6-20.9 in w1) inside the gate AND inside its ceiling.
        withdrawn = bound.metric == OCR_CLEAN_WITHDRAWN_METRIC
        raise ProbeRefused(
            f"{label} reads `{bound.metric}`, but §2.5/§2.7 pre-register `{OCR_CLEAN_METRIC}` "
            f"(quality_tier == 'clean' AND layout_class not figure_*) as the GATED tier"
            + (
                f" — `{OCR_CLEAN_WITHDRAWN_METRIC}` is the WITHDRAWN w1 tier with figure pages "
                "inside it (the bars file's own comment says they are now excluded); the bars "
                "file must move to the pre-registered key before the pin [W7]"
                if withdrawn
                else f" (this probe knows only {sorted(tiers)})"
            )
        )
    languages = tuple(bound.languages)
    if len(languages) != 1:
        raise ProbeRefused(
            f"{label} gates languages {list(languages) or 'ALL'} — a per-language median has no "
            "single scale unless the bound selects exactly one language [X3]"
        )
    language = languages[0]
    body, path, pack_check = _ocr_body(paths, bars, bound)
    pages = [p for p in (body.get("pages") or []) if p.get("cer") is not None]
    lang_pages = [p for p in pages if str(p.get("language")) == language]
    if not lang_pages:
        raise ProbeRefused(f"{path} carries no scored `{language}` page")
    gated = [float(p["cer"]) for p in lang_pages if tiers[bound.metric](p)]
    other = OCR_CLEAN_WITHDRAWN_METRIC
    other_rows = [float(p["cer"]) for p in lang_pages if tiers[other](p)]
    if not gated:
        raise ProbeRefused(f"{path} carries no `{language}` page in the `{bound.metric}` tier")
    median = ocr_arm._median(gated)
    # F2 (round 2): the scorecard gates `by_language[<lang>][<metric>]` (scorecard.py's OCR
    # block), not a median recomputed from `pages[]`. Same writer today, nothing tying them:
    # a body whose cell says one thing and whose pages say another would be probed for a
    # ceiling of a DIFFERENT number than the one gated. Reconciled the way the realcorpus
    # probe reconciles recall against the recorded floor.
    cell = (body.get("by_language") or {}).get(language)
    if not isinstance(cell, dict) or bound.metric not in cell:
        raise ProbeRefused(
            f"{path} carries no by_language[{language}][{bound.metric}] cell — that cell is "
            "what the scorecard GATES, and a ceiling for a cell nothing records is a "
            "fabrication"
        )
    recorded_median = cell[bound.metric]
    # (`ocr_arm._median` returns a float for the non-empty `gated` list refused above — the
    # only None to guard is the RECORDED cell's.)
    if recorded_median is None or not math.isclose(
        _number(recorded_median, f"{path}:by_language.{language}.{bound.metric}"),
        float(median),
        rel_tol=0,
        abs_tol=1e-9,
    ):
        raise ProbeRefused(
            f"{path} records by_language[{language}][{bound.metric}] {recorded_median} but "
            f"its `pages[]` rows on that tier have median {median} — the pages are not the "
            "cell's, so the probe would cap a different number than the scorecard gates"
        )
    return {
        "probe": "ocr-clean",
        # CER's floor is 0.0, so the biggest benefit-signed delta a candidate can produce is
        # the incumbent's own median. A bound above it asks for a better-than-perfect page.
        "value": float(median if median is not None else 0.0),
        "reads": [str(path)],
        "language": language,
        "metric": bound.metric,
        "tier_rule": "quality_tier == 'clean' AND layout_class not figure_* (§2.5/§2.7 [W7])",
        "n": len(gated),
        "median_statistic": "statistics.median (ocr_arm._median) [X1]",
        "p75": ocr_arm._quantile(gated, 0.75),
        "p90": ocr_arm._quantile(gated, 0.90),
        "quantile_convention": "sorted[int(p*n)] (ocr_arm._quantile) [X1]",
        # BOTH tiers are printed, so the reader sees what the withdrawn one would have read.
        OCR_CLEAN_WITHDRAWN_METRIC: ocr_arm._median(other_rows),
        "clean_tier_pages": len(other_rows),
        OCR_CLEAN_METRIC: ocr_arm._median(gated),
        "clean_nonfigure_pages": len(gated),
        "recorded_by_language_median": recorded_median,
        "pack_check": pack_check,
        "packs": body.get("packs"),
        "refusal_is_inert": False,
        "meaning": (
            f"the incumbent's {language.upper()} median CER on the `{bound.metric}` tier — the "
            "largest benefit-signed CER delta any candidate can produce, since a perfect "
            "transcript scores 0.0"
        ),
    }


def _ocr_empty(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    bound = _bound_for(bars, label)
    body, path, pack_check = _ocr_body(paths, bars, bound)
    by_lang = body.get("by_language") or {}
    per_lang = {
        lang: cell.get(bound.metric) for lang, cell in by_lang.items() if isinstance(cell, dict)
    }
    total = sum(int(v or 0) for v in per_lang.values())
    return {
        "probe": "ocr-empty",
        # An abs-max: its probe is the achievable FLOOR, and total abstention on zero pages is
        # both reachable and what both w1 arms recorded.
        "value": 0.0,
        "reads": [str(path)],
        "metric": bound.metric,
        "n": body.get("pages_scored"),
        "refusal_is_inert": True,
        "incumbent_empty_output_pages": total,
        "incumbent_empty_output_pages_by_language": per_lang,
        "pack_check": pack_check,
        "meaning": (
            "the achievable FLOOR of totally-empty OCR pages — 0, enforced by an alnum count "
            "(a non-model mechanism) and reached by both window-1 arms"
        ),
    }


def _throughput(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    bound = _bound_for(bars, label)
    path = paths.arm_dir / bound.file
    body = _read_json(path, "the throughput leg's scored body")
    tps = _number(body.get(bound.metric), f"{path}:{bound.metric}")
    ratio = bound.kind == "ratio-min"
    return {
        "probe": "throughput",
        # F3: a `ratio-min` bound's value must be on the RATIO scale — the pin carries only
        # {script, value, arm, utc}, so a tps number under a ratio bound reads as a threshold
        # nothing could pass. PARITY (1.0) is the highest ratio floor with a construct behind
        # it: a floor above parity asks the candidate to BEAT the incumbent, which nothing in
        # the incumbent's own logs licenses.
        "value": 1.0 if ratio else tps,
        "refusal_is_inert": False,
        # F6 (round 2): §2.5 says every probe value is COMPUTED from the incumbent's 1b logs.
        # This one is not, for the ratio bar: nothing in the incumbent's emissions moves
        # parity, and no log read answers construct-validity (a)-(c) for it. The refusal is
        # LIVE (a ratio floor above 1.0 is refused), so the sitting must see that this live
        # refusal rests on a policy constant — the ratification the lane asks for in PREREG.
        "value_is_convention": bool(ratio),
        "value_provenance": (
            "POLICY CONSTANT — parity, not a log-derived number. Nothing in the incumbent's "
            "logs bounds a candidate's ratio from above; the reported "
            "`incumbent_per_stream_tps_min` IS log-derived. Ratify in PREREG-e6-1b [F6]"
            if ratio
            else f"computed from {path.name}:{bound.metric} (the incumbent's own reading)"
        ),
        "incumbent_per_stream_tps_min": tps,
        "reads": [str(path)],
        "metric": bound.metric,
        "kind": bound.kind,
        "scale": (
            "candidate/incumbent RATIO (the bound's own scale). The value is PARITY, 1.0; the "
            f"incumbent's own per-stream minimum is {tps:g} tok/s and is reported as "
            "`incumbent_per_stream_tps_min`, never as this bound's value [F3]"
            if ratio
            else "tokens/s (the bound's own scale)"
        ),
        "n": body.get("streams"),
        "streams": body.get("streams"),
        "width": body.get("width"),
        "per_stream_tps_median": body.get("per_stream_tps_median"),
        "aggregate_tps": body.get("aggregate_tps"),
        "min_decode_tps": body.get("min_decode_tps"),
        "meaning": (
            "PARITY with the incumbent — the highest ratio floor the incumbent's own logs "
            f"license; its worst per-stream decode rate at this width is {tps:g} tok/s"
            if ratio
            else "the incumbent's own worst per-stream decode rate at this width — the highest "
            "absolute floor worth pinning, since a floor above it fails the BASELINE"
        ),
    }


def _tier3(paths: RunPaths, bars: bars_mod.Bars, label: str, **_: Any) -> dict:
    path = paths.arm_dir / "tier3" / "census.json"
    body = _read_json(path, "the tier-3 census")
    totals = body.get("totals")
    if not isinstance(totals, dict):
        raise ProbeRefused(f"{path} carries no `totals` table")
    if label == "[tier3].failed_jobs_max":
        # F3 (round 4): the value below is the inert constant, so a wrong-typed cell caps
        # nothing wrongly — but an inert probe's whole worth is the RECORD it prints, and
        # `incumbent_failed_jobs: "x"` is not a record. Same guard as `totals` above.
        # F-A (round 5): the guard used to sit AFTER `or {}`, which swallowed every FALSY
        # wrong type — `0`, `[]`, `None` and an ABSENT cell all became `{}` and printed
        # `incumbent_failed_jobs: null`, so a census reading zero failures and a census with
        # no failure table at all produced the same record. A census with no `failed_jobs`
        # table is not a census, so absence is a refusal too, and `total`/`by_stage` are typed
        # where they are READ rather than trusted for being inside a dict.
        failed = totals.get("failed_jobs")
        if not isinstance(failed, dict):
            raise ProbeRefused(
                f"{path}: `totals.failed_jobs` is {type(failed).__name__}, not an object — the "
                "count and its by-stage table are read out of it, and they ARE this inert "
                "probe's record"
            )
        total = failed.get("total")
        _number(total, f"{path}: `totals.failed_jobs.total`")
        by_stage = failed.get("by_stage")
        if not isinstance(by_stage, dict):
            raise ProbeRefused(
                f"{path}: `totals.failed_jobs.by_stage` is {type(by_stage).__name__}, not an "
                "object — the by-stage table is half of this inert probe's record"
            )
        return {
            "probe": "tier3",
            "value": 0.0,
            "reads": [str(path)],
            "n": totals.get("jobs"),
            "refusal_is_inert": True,
            # the cells as the census WROTE them (a count stays an int), past their own type
            # checks above.
            "incumbent_failed_jobs": total,
            "incumbent_failed_jobs_by_stage": by_stage,
            "meaning": (
                "the achievable FLOOR of failed jobs in a drain — 0, demonstrated by the "
                "incumbent's own census; read from tier3/census.json, never diff.json [X4]"
            ),
        }
    claims = _number(totals.get("claims"), f"{path}:totals.claims")
    if claims <= 0:
        raise ProbeRefused(f"{path} records {claims:g} claims — no advisory rate is defined")
    rate = _number(totals.get("advisory_rate"), f"{path}:totals.advisory_rate")
    return {
        "probe": "tier3",
        # F4: the ACHIEVABLE FLOOR of |delta| — 0, a candidate at the incumbent's own advisory
        # rate — which is what the 1b bars file's [tier3] contract note says this probe emits.
        # Round 1 emitted `1/claims` as a resolution floor; the real resolution is
        # `1/min(claims_inc, claims_cand)` and the candidate's volume is not in this census.
        "value": 0.0,
        "refusal_is_inert": True,
        "reads": [str(path)],
        "n": int(claims),
        "incumbent_advisory_rate": rate,
        "incumbent_advisory_claims": totals.get("advisory_claims"),
        "claims": int(claims),
        "one_claim_resolution_incumbent": 1.0 / claims,
        "one_claim_resolution_note": (
            f"one incumbent claim changing its advisory status moves the rate by "
            f"{1.0 / claims:.2e}; the DELTA's resolution is 1/min(claims_inc, claims_cand) and "
            "the candidate's claim volume is not readable from this census, so it is reported, "
            "never emitted as the bound's floor [F4]"
        ),
        "extreme_delta_if_candidate_emits_none": -rate,
        "meaning": (
            "the achievable FLOOR of the |advisory-rate delta| — 0, reached by a candidate at "
            "the incumbent's own advisory rate; a ceiling is probed by its floor or every "
            "ceiling below the incumbent's own reading would be refused (bars [tier3] note)"
        ),
    }


#: bar label -> the function that answers it. Derived-from nothing: the LABELS come from
#: `bars.gated_bars`, and `probe` refuses a gated label absent from this table by name, so a
#: bar added to the 1b file with no probe fails loudly (the parametrised test over
#: `gated_bars(load(bars_rel("w1b-ingestion")))` is where it fails first).
PROBES: dict[str, Callable[..., dict]] = {
    "[scope].metric_a_bound": _metric_a,
    "[scope].metric_a_family_bound": _metric_a,
    "[scope].metric_b_bound": _metric_b,
    "[tier2].realcorpus_floor": _realcorpus,
    "[tier2].ocr_clean_median_cer": _ocr_clean,
    "[tier2].ocr_empty_output_pages": _ocr_empty,
    "[tier2].throughput_per_stream": _throughput,
    "[tier2].throughput_abs_floor": _throughput,
    "[tier3].failed_jobs_max": _tier3,
    "[tier3].advisory_rate_delta_max": _tier3,
}


# ------------------------------------------------------------------------------ the driver


def load_bars(window: str) -> bars_mod.Bars:
    """The window's CANONICAL bars file — the pin, not a copy handed in on the command line."""
    path = bars_mod.canonical_bars(window)
    try:
        return bars_mod.load(path)
    except (OSError, bars_mod.BarsInvalid) as exc:
        raise ProbeRefused(f"the window's bars file could not be read ({path}): {exc}") from exc


def preflight_run(paths: RunPaths) -> None:
    """The refusals that MUST precede any write, checked on ``paths`` alone.

    Fable round 3, F1: `_cmd`\'s ``--all`` branch writes ``ceiling-probes.json`` into
    ``paths.arm_dir`` BEFORE ``--bar`` is answered (F5), and `write_json` creates the parents.
    With these two checks living only inside `probe`, ``--all`` under the argparse DEFAULT
    window (``w1-ingestion``) wrote a table of ten refusals into the FROZEN window-1 record on
    its way to exiting 2, and ``--arm ghost`` CREATED an arm directory for an arm that never
    ran. A refusal with a side effect on the run root is not a refusal, so both entry points
    call this FIRST and the write happens only past it.
    """
    if paths.window in bars_mod.LEGACY_READER_WINDOWS:
        raise ProbeRefused(
            f"{paths.window} is a frozen legacy window: its records are [scope] schema 1 and "
            "carry none of the schema-2 inputs the probes read (metric_a/metric_b, "
            "packs_detail, the per-fact match vector) — a probe of it would be a fabrication"
        )
    if not paths.arm_dir.is_dir():
        raise ProbeRefused(
            f"the arm directory does not exist: {paths.arm_dir} — a probe reads an arm's "
            "FROZEN logs, and there are none here (nothing is created for a missing arm)"
        )


def preflight_bars(bars: bars_mod.Bars) -> None:
    """The schema half of `preflight_run`, checked once the window's bars file is loaded."""
    if bars.scope_schema != 2:
        raise ProbeRefused(
            f"{bars.path} is [scope] schema {bars.scope_schema}; the ceiling probes are a "
            "schema-2 refusal (plan §2.5 [Y4])"
        )


def probe(
    paths: RunPaths,
    label: str,
    *,
    bars: bars_mod.Bars | None = None,
    seed: int = DEFAULT_SEED,
) -> dict:
    """The ONE JSON body for ``label``, or `ProbeRefused` with the reason."""
    preflight_run(paths)
    bars = bars or load_bars(paths.window)
    preflight_bars(bars)
    gated = {g.label for g in bars_mod.gated_bars(bars)}
    if label not in gated:
        raise ProbeRefused(
            f"{label} is not a GATED bar of {bars.path} (gated: {sorted(gated)}) — a probe of "
            "an ungated bar is a number nothing refuses"
        )
    fn = PROBES.get(label)
    if fn is None:
        raise ProbeRefused(
            f"{label} gates in {bars.path} but this script does not serve it — plan §2.5's "
            "probe→file map has no row for it, and a made-up ceiling is worse than none"
        )
    body = fn(paths, bars, label, seed=seed)
    body["bar"] = label
    body["value"] = float(body["value"])
    # F9: the pin carries {script, value, arm, utc} — plus, on `[scope].metric_a_bound` under a
    # pinned X rule, `derived_bound` (owner ruling S72 #2) — and NOTHING else, and
    # `scorecard._verify_ceiling_probes` re-runs this script with NO --seed and re-compares at
    # 1e-9. A value produced under any other seed can therefore never be re-verified.
    # F6: every body carries the flag, so a reader of the `--all` table can see at a glance
    # which values are log-derived and which are conventions. Only `throughput_per_stream`
    # sets it True today, and it is the one live-refusal bar that does.
    body.setdefault("value_is_convention", False)
    body["seed_is_default"] = seed == DEFAULT_SEED
    body["pin_eligible"] = seed == DEFAULT_SEED
    body["arm"] = paths.arm
    # F3 (round 3): the pin is `ceiling_probe = {script, value, arm, utc}` and this body now
    # carries all four, so the pin step copies them rather than typing the timestamp and the
    # path. `utc` is WHEN the number was computed — checkable against the incumbent's last
    # leg and `[meta].pinned_utc` (§2.5 puts the probes between the two) — and `script` is the
    # repo-relative form `scorecard._run_ceiling_probe` resolves against `repo_root`.
    body["utc"] = utc_now()
    body["script"] = SCRIPT_REL
    body["window"] = paths.window
    body["bars"] = str(bars.path)
    body["bars_sha256"] = bars.sha256
    return body


#: Every exception class that is a REFUSAL rather than a bug: `ProbeRefused` is this script's
#: own, `BarsInvalid` comes out of `bars.scope_value`/`bars.load` on a malformed pin, and
#: ValueError/TypeError out of a cell whose type no reader coerced (Fable round 2, F4).
#: AttributeError/KeyError join them as the BACKSTOP (Fable round 3, F2): the named cells are
#: now guarded by `isinstance` refusals, but the contract the scorecard records against is
#: "a one-line reason, never a traceback" for EVERY malformed input, and a guard added per
#: cell can only ever cover the cells someone thought of. `_reason` names the class, so a real
#: bug is still legible in the reason line rather than disguised as a clean refusal.
_REFUSALS = (
    ProbeRefused,
    bars_mod.BarsInvalid,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
)


def _reason(exc: BaseException) -> str:
    """ONE line, and the class named when it is not this script's own refusal."""
    text = " ".join(str(exc).split()) or exc.__class__.__name__
    return text if isinstance(exc, ProbeRefused) else f"{exc.__class__.__name__}: {text}"


def _cmd(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    if args.seed != DEFAULT_SEED:
        # Not a refusal — a non-default seed is a legitimate sensitivity run — but a value it
        # produces must never reach a bars file (F9).
        print(
            f"ceiling_probe: --seed {args.seed} is NOT the default {DEFAULT_SEED}; this value "
            "is NOT PIN-ELIGIBLE (the scorecard re-runs the probe with no --seed and compares "
            "at 1e-9, and the pin's four keys cannot record a seed)",
            file=sys.stderr,
        )
    try:
        if args.all:
            # F5 (round 2): the TABLE is written BEFORE `--bar` is answered. The pin step
            # needs the whole table, refusals included, and `--bar` naming a bar that refuses
            # (which the COMMITTED 1b file's `ocr_clean_median_cer` does today) must not take
            # the other nine down with it. `--bar`'s own contract is untouched: a refusing
            # single bar is still exit 2 with no stdout, after the table is on disk.
            # F1 (round 3): the two refusals that must precede the WRITE — a frozen legacy
            # window (the argparse DEFAULT) and an arm directory that does not exist — plus
            # the schema check, all BEFORE `write_json` creates anything under the run root.
            preflight_run(paths)
            bars = load_bars(paths.window)
            preflight_bars(bars)
            table: dict[str, dict] = {}
            for g in bars_mod.gated_bars(bars):
                try:
                    table[g.label] = probe(paths, g.label, bars=bars, seed=args.seed)
                except _REFUSALS as exc:
                    table[g.label] = {"bar": g.label, "refused": _reason(exc)}
            write_json(
                paths.arm_dir / ALL_FILE,
                {
                    "window": paths.window,
                    "arm": paths.arm,
                    "bars": str(bars.path),
                    "bars_sha256": bars.sha256,
                    "script": SCRIPT_REL,
                    "utc": utc_now(),
                    "seed": args.seed,
                    "pin_eligible": args.seed == DEFAULT_SEED,
                    "probes": table,
                },
            )
        body = probe(paths, args.bar, seed=args.seed)
    except _REFUSALS as exc:
        # F4 (round 2): the docstring's contract is "a one-line stderr reason and NO stdout",
        # and the scorecard RECORDS that line as the withheld reason. A `BarsInvalid` out of
        # `bars.scope_value`, or a ValueError/TypeError out of a malformed cell, used to exit
        # 1 with a traceback whose last line became the record. Same fail-safe, honest reason.
        print(f"ceiling_probe: {_reason(exc)}", file=sys.stderr)
        return 2
    # ONE object on stdout, whatever else the run wrote: the scorecard parses this whole stream.
    print(json.dumps(body, ensure_ascii=False, sort_keys=True))
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "ceiling-probe",
        help="one gated bar's ceiling/floor from the incumbent's frozen logs (plan §2.5)",
    )
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    # `default` + `choices` exactly as every other carrier declares it (`[V13][W14]`,
    # tests/…/test_windows.py): the default is `w1-ingestion`, which this command then
    # REFUSES — a legacy window carries none of the schema-2 inputs the probes read.
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument("--bar", required=True, help="the BAR's label, e.g. `[tier2].realcorpus_floor`")
    p.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help="the realcorpus chunk bootstrap's seed. A PIN MUST USE THE DEFAULT: the scorecard "
        "re-runs this script with no --seed and re-compares at 1e-9, and the pin's four keys "
        "({script, value, arm, utc}) cannot record a seed. Any other value is a sensitivity "
        "run and the body says `pin_eligible: false`",
    )
    p.add_argument(
        "--all",
        action="store_true",
        help=f"ALSO write every gated bar's probe to <arm-dir>/{ALL_FILE} for the pin step; "
        "stdout stays the ONE object --bar asked for",
    )
    p.set_defaults(func=_cmd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="ceiling_probe")
    sub = parser.add_subparsers(dest="cmd")
    register(sub)
    # The scorecard invokes this file with the FLAGS ONLY (no subcommand word), so the
    # script-form parser is the subcommand's own parser, reused.
    args = sub.choices["ceiling-probe"].parse_args()
    sys.exit(_cmd(args))
