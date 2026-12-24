"""OI-125 — cross-request embedding-duplicate scan (the detector OI-116 cannot be).

WHY THIS EXISTS. The embedding-serving fault (owner-side; LiteLLM embed-cache positional
merge is the prime suspect, see docs/progress/session-19/oi118-bge-m3-embedding-investigation.md)
returns a well-formed, unit-norm vector *for the wrong input* in roughly 0.3% of batch
requests. OI-116's in-request check (`llm.common.llm._check_embed_response`) is all-pairs but
**INTRA-BATCH ONLY** — it compares the slots of ONE response against each other. The dominant
observed shape is ONE corrupted slot per request converging on a small set of constant
"attractor" vectors, so the duplicates land in DIFFERENT requests, on different days, and the
in-request check is structurally blind to them. Measured on `km` 2026-07-27: 414 byte-identical
`description_embedding` groups with distinct descriptions covering 1,283 of 27,859 entities
(largest group 224), plus 47 collapsed chunk groups / 277 chunks.

THE MECHANISM. `md5(<vector>::text)` groups over the stored vectors, `HAVING count(*) > 1`.
Pure SQL, read-only, **no model call** — measured 2026-11-14 (D-51 / F1 query shape, lane read
of `km`): ~11 s over `km.chunks` (275,688 rows) and ~5–7 s over `km.entities` (140,299 rows).

THE LOAD-BEARING SUBTLETY — the distinct-input filter. Byte-identical vectors are only an
anomaly when the rows carrying them had DIFFERENT source text. Identical inputs *should*
produce identical vectors (the C3 near-twin lesson, D-IMPL-120: the OI-116 duplicate check
only fires on DISTINCT inputs for exactly this reason, and a naive raw-duplicate count would
flag every boilerplate chunk in the corpus). So every scan reports BOTH numbers, and only the
distinct-input number is compared against the warn threshold:

  * raw           — every group of >1 rows sharing a vector hash
  * distinct-input — groups whose members hold >1 distinct source-input hash

The source-input key per target is the closest available PROXY for the model input. Two of
the three are exact; the entity key is not, and the gap is stated here rather than glossed:

  * `chunks.embedding` — key is `chunks.text`. EXACT while `[search_header].embedding` is off. With it
    ON (OI-1156) the stage sends the document's title and section heading in front of the text, so
    one text in two documents is two inputs but one key: a collapse between those two is not
    counted, and nothing is reported falsely.
  * `chunks.embedding_v` — key is `image_path` PLUS a content-hash demotion pass (below).
    The visual arm embeds the IMAGE, so path alone over-reports.
  * `km.entities.description_embedding` — key is `canonical_name ‖ description`. AN
    APPROXIMATION, not the input. `relate`/`resolve` embed `f"{surface} — {context}"`
    UNTRUNCATED, then store the surface as the name and `description = context[:2000]` (a store
    from before OI-1395 holds a Cyrillic name in its GOST 7.79-B romanization); the
    concept-seed path in `relate` embeds `description or name` instead. So:
      - FALSE NEGATIVE window 1 (such an old store only): a Cyrillic surface that romanizes onto the SAME Latin
        string as a Latin-script twin, with identical context, reads as one input — a real
        collapse between them would be filtered out as legitimate.
      - FALSE NEGATIVE window 2: two rows whose contexts differ only PAST character 2000
        embed differently but store the same 2000-char description — again filtered out.
      - FALSE POSITIVE window: concept seeds embed `description or name`, so two seeds with
        equal descriptions but different names key as distinct while their inputs were
        identical — reported as an anomaly when it is not.
    All three windows are narrow, and the alternative (re-deriving the exact input) needs
    data `km.entities` does not keep. Treat entity numbers as a strong signal, not a proof.

DEMOTION PASSES sit behind the distinct-input filter, by kind of input: the FILE-backed arm
runs two, the TEXT-keyed arms one (see `scan`). All only ever REMOVE false positives, never
hide a real collapse, and all report their counts so a quiet line is quiet for a stated reason:

  * FILE-backed input (the visual arm) — `demote_identical_content`: distinct `image_path`s
    whose FILE BYTES are identical (a recurring page figure rendered per page), judged over
    EVERY distinct input path (`CONTENT_INPUT_MEMBERS`, OI-947), never the 8-member sample. Then
    `demote_decoded_content` (F2, owner ruling R-142-104 (2)): groups whose EVERY
    distinct input decodes to ONE uniform colour (blank crops/pages at any size) or to the
    same pixels at the same size (one image, different encodings). Judged over one path per
    distinct input (`DECODE_INPUT_MEMBERS`), never over the 8-member sample; a crop/resize
    variant of a real image keeps counting (no thumbnail rule), as does any different image.
  * TEXT-keyed input (entities, chunks) — `demote_near_twin_text` (OI-184): members whose
    source texts are IDENTICAL AFTER NORMALIZATION, i.e. the same document ingested as
    `.html` AND `.pdf`. Without it the detector stood permanently red on a benign corpus,
    and a red indicator that is always red is not an indicator. Merely HIGH similarity is
    reported but never exempted — a pair differing only in a number is the anomaly, not a
    twin. The verdict is taken over ONE ident per DISTINCT input (D-51 / F1,
    `INPUT_SAMPLE_MEMBERS`), not over the first members: at a ~270k-chunk corpus every
    boilerplate group outgrew the 5-member sample and was never judged (31 groups, all
    whitespace variants, 2026-11-14). A group with more distinct inputs than the cap is
    never judged and keeps counting.

Persistence reuses `km.embed_probe` (kind = `dup_scan`) rather than a new table: it is
already the durable embedding-health event log, `kind` carries no CHECK constraint, and
sharing it keeps every embedding-health trend in one place. No migration needed.

BRING-UP CONFIRMATION (OI-125's remaining leg) — ONE COMMAND, no wrapper needed
-------------------------------------------------------------------------------
OI-125's DB damage dissolves at every reset; what stays owed is a CONFIRMATION that the
retrieval-phase embedding plane, once it is actually serving, is not reproducing the
OI-118 fault. That confirmation is a single existing invocation — the sprint deliberately
adds no wrapper, because a wrapper around a command that already exits non-zero on breach
is one more thing to keep in sync:

    km embed-dup-scan --warn-groups 0

Why `--warn-groups 0` and not the configured `[embeddings] dup_scan_warn_groups` (5):

  * the standing threshold is a STEADY-STATE alerting posture — it exists so the odd
    genuine hash collision does not page anyone in the middle of a campaign;
  * bring-up is not steady state. It runs against a corpus whose vectors were minted by a
    KNOWN-GOOD path, so the correct expectation is EXACTLY ZERO distinct-input groups
    after every demotion pass. `--warn-groups 0` makes `flagged()` true for any distinct-
    input group at all, which is the question being asked.
  * per the CLI contract an ad-hoc `--warn-groups` moves only THIS run's exit code and the
    `checks` it records — `km status` always re-scores the persisted summary against
    `km.toml`, so the strict bring-up run cannot leave a stricter posture behind.

EXIT CRITERIA (all four, in order):

  1. exit code 0. Any non-zero = at least one distinct-input duplicate group survived every
     demotion pass → STOP; do not accept the retrieval plane. Re-embed a sample through
     the live alias and compare, exactly as `docs/progress/session-19/
     oi118-bge-m3-embedding-investigation.md` did; the prime suspect is gateway response
     caching re-enabled on an embed alias.
  2. full coverage — run it with NO `--target`, so all three targets are scanned and the
     summary is recorded (a partial run refuses to record, by design).
  3. `recorded: km.embed_probe kind=dup_scan` printed. Without the row, `km status`
     reports the line as "never run" and the confirmation leaves no durable evidence.
  4. any group printed as `near-twin` (exempt) or `near-twin-labelled-STILL-COUNTED` is
     read, not skimmed: exemption requires similarity EXACTLY 1.0 (identical after
     normalization). A labelled-but-counted group is the detector working as designed —
     it means two vectors collided over inputs that genuinely differ.

Ordering: run it AFTER the phase switch to `retrieval` and after enough query-side traffic
to have minted retrieval-alias vectors — a scan over ingestion-minted vectors only re-tests
the plane that was already confirmed at the last run. Cadence after bring-up remains the
deploy-checklist decision recorded in the CLI docstring (fold into `km-embed-probe.timer`
or give it a slower timer of its own).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from km.common.format_fold import fold_format_separators

logger = logging.getLogger(__name__)

#: `km.embed_probe.kind` for this scan's summary event.
EVENT_KIND = "dup_scan"

#: `km status` WARN threshold when `[embeddings] dup_scan_warn_groups` is absent.
#: Deliberately LOW: on a healthy, freshly-reset DB the distinct-input duplicate count is
#: 0, and the historical live reading was 414 — there is no legitimate middle ground, so a
#: small non-zero value only absorbs the odd genuine collision without hiding an incident.
DEFAULT_WARN_GROUPS = 5

#: How many groups the CLI prints / the summary event stores per target.
DEFAULT_TOP = 5

#: Member identifiers/labels sampled per group (bounded so the jsonb detail stays small).
#: This is the PRINTED/PERSISTED sample only; the near-twin verdict reads `input_idents`
#: (`INPUT_SAMPLE_MEMBERS`) instead — see `demote_near_twin_text`.
SAMPLE_MEMBERS = 5

#: D-51 / F1 — one member ident per DISTINCT source input (per distinct input hash), at most
#: this many per group, sampled for the OI-184 near-twin verdict. The exemption predicate
#: ("every distinct input normalizes to one string") depends only on the SET of distinct
#: inputs, so a sample that covers that set is exactly as strong as one that covers every
#: member — and a 63-chunk boilerplate group carrying two whitespace variants is covered by
#: 2 idents where the member sample needed 63. A group with MORE distinct inputs than this is
#: never judged and keeps counting (the 224-member attractor case). Bounded because it sizes
#: the one IN-list `_fetch_inputs` sends; never persisted. Measured read-only on `km`
#: 2026-11-14: the largest distinct-input count among the duplicate chunk groups was 4.
INPUT_SAMPLE_MEMBERS = 8

#: Member paths a visual group carries for REPORTING (`sample_paths`, first by ident). Since OI-947
#: no verdict reads them: both file passes judge `input_paths`, one path per distinct input.
CONTENT_SAMPLE_MEMBERS = 8

#: OI-947 (owner R-142-294) — the B-1 sha256 pass judges a visual group over ONE path per
#: DISTINCT input (`input_paths`, F2's coverage rule), never over the 8-member sample: a group
#: whose first 8 members by chunk_id were byte-identical used to be demoted whatever members 9+
#: held. A group with MORE distinct inputs than this is never judged and keeps counting
#: (fail-safe, visible). Also the slice `_group_sql` takes for `input_paths`, so it must be >=
#: `DECODE_INPUT_MEMBERS` (the F2 pass applies its own, smaller cap to the same sample). Larger
#: than F2's because a sha256 reads bytes and decodes nothing: measured read-only on `km`
#: 2026-11-16 (post-ing1 DUPSCAN-F2 report, L1), 3 B-1-demoted groups were over F2's 512 and the
#: largest had 3,174 distinct inputs; this leaves ~2.6x headroom. Bounds one array per group in
#: the scan's result (paths only) and the files one group's pass may read.
CONTENT_INPUT_MEMBERS = 8192

#: F2 (owner ruling R-142-104 (2)) — the decoded-content pass judges a visual group over
#: ONE path per DISTINCT input (`input_paths`), never over the 8-member sample above: a verdict
#: of "all blank" taken from 8 of 171 members would hide members 9-171, which is exactly the
#: collapse this detector exists for. A group with MORE distinct inputs than this is never
#: judged and keeps counting. Bounded because every path is DECODED (the costliest step of the
#: scan). Measured read-only on `km` 2026-11-14: the largest visual group has 171 members over
#: 171 distinct paths, so this leaves 3x headroom; the all-white-page group grows with the
#: corpus, and if it ever outgrows the cap it simply counts again (fail-safe, visible).
DECODE_INPUT_MEMBERS = 512

#: F2 — the largest image (width x height) the decoded-content pass will judge. A larger image
#: is not judged (None -> its group keeps counting), so a huge render can neither be demoted
#: blind nor abort the scan with a MemoryError. For a PNG the bound is read from the IHDR
#: header BEFORE decoding; any other format is checked after the decode. Peak memory per
#: decode is about 3 bytes/pixel for the pixmap plus one RGB copy (gray expansion / alpha
#: drop), so this bound caps one decode near 0.6-1.2 GB. Measured 2026-11-14 on
#: /srv/km/derived: the largest derived PNG is 7892x10578 = 83.5 M pixels (3.2 s, ~1.0 GB).
DECODE_MAX_PIXELS = 100_000_000

#: OI-184 — minimum pairwise character-trigram Jaccard at which a group's members are LABELLED
#: near twins. See `demote_near_twin_text`, and note that labelling is NOT exemption:
#: `EXEMPT_NEAR_TWIN_SIMILARITY` decides what actually stops scoring.
#:
#: WHY 1.0, i.e. normalization-identical only. MEASURED read-only on the scored `km` run corpus
#: 2026-08-03: all 34 flagged groups (23 `entities` + 11 `chunks`, every one of them the same
#: document ingested in two formats) score MIN PAIRWISE similarity of EXACTLY 1.0 — their md5
#: input keys differ, but only by whitespace, case or Unicode form, so normalization alone
#: settles every observed false positive. The 0.90–<1.0 band therefore buys nothing that has
#: ever been observed, while opening precisely the masking window this detector exists to
#: watch: a realistic 167-char RU chunk pair differing ONLY in `5 минут` vs `8 минут` scores
#: 0.962, and two identical vectors over inputs that disagree on a critical NUMBER is the
#: anomaly signature, not a benign twin. An earlier revision of this constant was 0.95 and
#: would have demoted exactly that pair. Raising the >5-GROUPS warn threshold instead was
#: explicitly rejected (OI-184) — that blinds the detector instead of explaining it.
DEFAULT_NEAR_TWIN_SIMILARITY = 1.0

#: The similarity at which a labelled group is EXEMPT — removed from the distinct-input count
#: and therefore from the warn threshold. Fixed at 1.0 and deliberately NOT configurable: an
#: operator may widen the LABEL (see `near_twin_threshold`) to triage a corpus, but a group
#: below 1.0 keeps scoring, so widening can never silently buy blindness. Anything demoted
#: here differs from its twin only in whitespace/case/Unicode form.
EXEMPT_NEAR_TWIN_SIMILARITY = 1.0

#: A configured near-twin LABEL threshold is clamped into [MIN, 1.0]. Below this a merely
#: same-topic pair would be labelled, which is noise; it could never be exempt in any case.
MIN_NEAR_TWIN_SIMILARITY = 0.9

#: A recorded scan older than this reads as stale on `km status` (the cadence is a deploy
#: decision, so "nobody is running it" must be visible rather than silently green — OI-29).
STALE_HOURS = 48


@dataclass(frozen=True)
class ScanTarget:
    """One (table, vector column) pair and how to key its source input."""

    name: str  # reported/persisted target name, e.g. "km.entities.description_embedding"
    table: str
    vector_col: str
    ident_expr: str  # per-row identifier (uuid::text)
    label_expr: str  # human-readable member label for the printed sample
    input_expr: str  # SQL expression whose md5 is the source-input key
    #: SQL expression yielding a path RELATIVE to the derived dir, when the real model input
    #: is a FILE rather than a column. Set only for the visual arm; drives the content-hash
    #: demotion pass, which is skipped entirely when this is None.
    content_expr: str | None = None


#: `chr(31)` (unit separator) joins composite input keys — it cannot occur in canonical text.
TARGETS: dict[str, ScanTarget] = {
    "entities": ScanTarget(
        name="km.entities.description_embedding",
        table="km.entities",
        vector_col="description_embedding",
        ident_expr="entity_id::text",
        label_expr="canonical_name",
        input_expr="coalesce(canonical_name, '') || chr(31) || coalesce(description, '')",
    ),
    "chunks": ScanTarget(
        name="km.chunks.embedding",
        table="km.chunks",
        vector_col="embedding",
        ident_expr="chunk_id::text",
        label_expr="doc_id::text",
        # QUOTED: `text` is both this column's name and a type name. Unquoted it parses
        # correctly here, but only by accident of context — do not un-quote it.
        input_expr='"text"',
    ),
    "chunks_visual": ScanTarget(
        name="km.chunks.embedding_v",
        table="km.chunks",
        vector_col="embedding_v",
        # The visual arm embeds the IMAGE. Keying on the caption would flag every pair of
        # chunks that share an image but got different captions — a legitimate duplicate.
        # But the PATH is not the input either: a recurring page figure is rendered to a
        # distinct path per page while the file BYTES are identical, so path-keying alone
        # false-positives (B-1, verified live). `content_expr` adds the demotion pass.
        ident_expr="chunk_id::text",
        label_expr="doc_id::text",
        input_expr='coalesce(image_path, "text")',
        content_expr="image_path",
    ),
}


@dataclass(frozen=True)
class DupGroup:
    """One md5(vector) group with >1 member."""

    vhash: str
    n_members: int
    n_distinct_inputs: int
    sample_idents: tuple[str, ...]
    sample_labels: tuple[str, ...]
    #: Sampled member paths relative to the derived dir (visual target only).
    sample_paths: tuple[str, ...] = ()
    #: D-51 / F1: one member ident per DISTINCT input hash, at most `INPUT_SAMPLE_MEMBERS`
    #: (text-keyed targets only; empty for the visual arm and for a hand-built legacy row).
    #: Drives the near-twin verdict; deliberately NOT in `as_dict`, so the persisted
    #: summary shape is unchanged.
    input_idents: tuple[str, ...] = ()
    #: F2 (R-142-104 (2)) / OI-947: one path per DISTINCT input of a visual group, at most
    #: `CONTENT_INPUT_MEMBERS` ("" marks a NULL path, kept so the passes fail safe). Visual arm only;
    #: never persisted. Both file passes judge it under `_covering_paths` with their own cap.
    input_paths: tuple[str, ...] = ()
    #: Set by `demote_identical_content`: the input KEYS differ but EVERY distinct input FILE
    #: is byte-identical, so this group is a legitimate duplicate after all (B-1; OI-947).
    demoted: bool = False
    #: LABEL set by `demote_near_twin_text` (OI-184): the members' source texts are at least
    #: the configured similarity apart. Reporting only — it does NOT stop the group scoring.
    near_twin: bool = False
    #: EXEMPTION set by `demote_near_twin_text`: the texts are identical after normalization
    #: (similarity 1.0), so a shared vector is expected and the group leaves the FAIL-scoring
    #: bucket. Kept as a SEPARATE flag from both `demoted` and `near_twin`: `demoted` is proof
    #: of byte-identical FILES, this is proof of whitespace/case-only text difference, and
    #: `near_twin` alone is a calibrated judgement that must never buy silence.
    near_twin_exempt: bool = False
    #: EXEMPTION set by `demote_decoded_content` (F2, owner ruling R-142-104 (2)):
    #: "uniform" — every distinct input decodes to ONE single colour (a blank crop or page, at
    #: any size); "pixel_identical" — every distinct input decodes to the same pixels at the
    #: same size (one image, different encodings). "" = not demoted. Separate from `demoted`,
    #: which stays proof of byte-identical FILES.
    decoded_demotion: str = ""

    @property
    def distinct_input(self) -> bool:
        """True when the group's members did NOT all share one source input.

        Neither a content-demoted, a decoded-content-demoted nor a near-twin-EXEMPT group is
        distinct-input: content hashing proved the keys lied (B-1), decoding proved every
        distinct input is one colour or one image (F2), or the texts are identical after
        normalization (OI-184). A merely near-twin-LABELLED group still counts — see
        `EXEMPT_NEAR_TWIN_SIMILARITY`.
        """
        return (
            self.n_distinct_inputs > 1
            and not self.demoted
            and not self.near_twin_exempt
            and not self.decoded_demotion
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "vhash": self.vhash,
            "n_members": self.n_members,
            "n_distinct_inputs": self.n_distinct_inputs,
            "demoted": self.demoted,
            "near_twin": self.near_twin,
            "near_twin_exempt": self.near_twin_exempt,
            "decoded_demotion": self.decoded_demotion,
            "idents": list(self.sample_idents),
            "labels": list(self.sample_labels),
        }


@dataclass(frozen=True)
class DupScanResult:
    """Aggregate of one target's scan. Raw and distinct-input numbers, always both."""

    target: str
    n_rows: int  # non-NULL vectors scanned
    groups: tuple[DupGroup, ...]  # every duplicate group, largest first

    # --- raw ---
    @property
    def n_groups(self) -> int:
        return len(self.groups)

    @property
    def n_members(self) -> int:
        return sum(g.n_members for g in self.groups)

    @property
    def largest_group(self) -> int:
        return max((g.n_members for g in self.groups), default=0)

    # --- distinct-input filtered (the actionable numbers) ---
    @property
    def distinct_groups(self) -> tuple[DupGroup, ...]:
        return tuple(g for g in self.groups if g.distinct_input)

    @property
    def n_groups_distinct(self) -> int:
        return len(self.distinct_groups)

    @property
    def n_members_distinct(self) -> int:
        return sum(g.n_members for g in self.distinct_groups)

    @property
    def largest_group_distinct(self) -> int:
        return max((g.n_members for g in self.distinct_groups), default=0)

    @property
    def n_groups_demoted(self) -> int:
        """Groups the content-hash pass moved OUT of the distinct-input bucket (B-1)."""
        return sum(1 for g in self.groups if g.demoted)

    @property
    def n_groups_uniform(self) -> int:
        """Visual groups the decoded-content pass demoted as ONE uniform colour (F2)."""
        return sum(1 for g in self.groups if g.decoded_demotion == "uniform")

    @property
    def n_groups_pixel_identical(self) -> int:
        """Visual groups the decoded-content pass demoted as pixel-identical (F2)."""
        return sum(1 for g in self.groups if g.decoded_demotion == "pixel_identical")

    @property
    def n_groups_near_twin(self) -> int:
        """Groups the near-twin pass LABELLED (OI-184). Not all of them stopped scoring."""
        return sum(1 for g in self.groups if g.near_twin)

    @property
    def n_groups_near_twin_exempt(self) -> int:
        """Groups the near-twin pass moved OUT of the distinct-input bucket (identical after
        normalization). `n_groups_near_twin - this` is labelled-but-still-scoring, which only
        a widened `dup_scan_near_twin_similarity` can produce and which must stay visible."""
        return sum(1 for g in self.groups if g.near_twin_exempt)

    def flagged(self, threshold: int) -> bool:
        """Only the DISTINCT-INPUT count is ever compared to the threshold."""
        return self.n_groups_distinct > threshold

    def summary(self, top: int = DEFAULT_TOP) -> dict[str, Any]:
        """The persisted/printed shape. `top` lists distinct-input groups FIRST so an
        anomaly is never pushed off the list by a large legitimate-duplicate group."""
        ordered = sorted(self.groups, key=lambda g: (not g.distinct_input, -g.n_members, g.vhash))
        return {
            "target": self.target,
            "n_rows": self.n_rows,
            "n_groups": self.n_groups,
            "n_members": self.n_members,
            "largest_group": self.largest_group,
            "n_groups_distinct": self.n_groups_distinct,
            "n_members_distinct": self.n_members_distinct,
            "largest_group_distinct": self.largest_group_distinct,
            "n_groups_demoted": self.n_groups_demoted,
            "n_groups_uniform": self.n_groups_uniform,
            "n_groups_pixel_identical": self.n_groups_pixel_identical,
            "n_groups_near_twin": self.n_groups_near_twin,
            "n_groups_near_twin_exempt": self.n_groups_near_twin_exempt,
            "top": [g.as_dict() for g in ordered[: max(0, int(top))]],
        }


def summarize(target: str, n_rows: int, rows: Iterable[Mapping[Any, Any]]) -> DupScanResult:
    """Build a result from raw group rows. PURE — no DB, no config, never raises on order."""
    groups = tuple(
        DupGroup(
            vhash=str(r["vhash"]),
            n_members=int(r["n_members"]),
            n_distinct_inputs=int(r["n_distinct_inputs"]),
            sample_idents=tuple(str(x) for x in (r.get("sample_idents") or [])),
            sample_labels=tuple(
                "" if x is None else str(x) for x in (r.get("sample_labels") or [])
            ),
            # "" marks a member whose path was NULL — kept positionally so the demotion
            # pass can see "one sampled member has no file" and fail safe.
            sample_paths=tuple("" if x is None else str(x) for x in (r.get("sample_paths") or [])),
            input_idents=tuple(str(x) for x in (r.get("input_idents") or []) if x is not None),
            # "" keeps a NULL path positionally, as in `sample_paths`: the F2 pass fails safe.
            input_paths=tuple("" if x is None else str(x) for x in (r.get("input_paths") or [])),
        )
        for r in rows
    )
    return DupScanResult(
        target=target,
        n_rows=int(n_rows),
        groups=tuple(sorted(groups, key=lambda g: (-g.n_members, g.vhash))),
    )


def _group_sql(t: ScanTarget) -> Any:
    # `k`/`kc` are module constants, never caller input — the only interpolation here, and
    # an array slice cannot take a bind parameter.
    k = int(SAMPLE_MEMBERS)
    kc = int(CONTENT_SAMPLE_MEMBERS)
    ki = int(INPUT_SAMPLE_MEMBERS)
    # Emitted unconditionally so every target's row shape is identical; NULL when the
    # target has no file-backed input.
    paths = f"(array_agg(cpath ORDER BY ident))[1:{kc}]" if t.content_expr else "NULL::text[]"
    content_select = f"                   {t.content_expr} AS cpath,\n" if t.content_expr else ""
    # OI-947: the input-path sample serves BOTH file passes, so it is sliced at the larger cap.
    kd = int(max(CONTENT_INPUT_MEMBERS, DECODE_INPUT_MEMBERS))
    if t.content_expr:
        # The visual arm never runs the near-twin pass (see `scan`): no input-ident sample.
        # F2 (R-142-104 (2)) / OI-947: `input_paths` = one path per DISTINCT input hash (`DISTINCT ON (vhash,
        # thash)`), first `kd` by path, computed over the duplicate groups only. FAIL-SAFE on a
        # NULL path exactly as F1 is on a NULL input: a group with ANY NULL path gets no
        # input-path sample and is never judged by the decoded-content pass.
        return text(
            f"""
        WITH src AS (
            SELECT {t.ident_expr} AS ident,
                   {t.label_expr} AS label,
{content_select}                   md5({t.vector_col}::text) AS vhash,
                   md5({t.input_expr}) AS thash
              FROM {t.table}
             WHERE {t.vector_col} IS NOT NULL
        ),
        grp AS (
            SELECT vhash,
                   count(*)::int                    AS n_members,
                   count(DISTINCT thash)::int       AS n_distinct_inputs,
                   (array_agg(ident ORDER BY ident))[1:{k}] AS sample_idents,
                   (array_agg(label ORDER BY ident))[1:{k}] AS sample_labels,
                   {paths} AS sample_paths,
                   bool_or(cpath IS NULL OR thash IS NULL) AS has_null_input
              FROM src
             GROUP BY vhash
            HAVING count(*) > 1
        ),
        rep AS (
            SELECT DISTINCT ON (s.vhash, s.thash) s.vhash, s.cpath
              FROM src s
              JOIN grp g ON g.vhash = s.vhash
             ORDER BY s.vhash, s.thash, s.ident
        ),
        inp AS (
            SELECT vhash, (array_agg(cpath ORDER BY cpath))[1:{kd}] AS input_paths
              FROM rep
             GROUP BY vhash
        )
        SELECT g.vhash,
               g.n_members,
               g.n_distinct_inputs,
               g.sample_idents,
               g.sample_labels,
               g.sample_paths,
               NULL::text[]                     AS input_idents,
               CASE WHEN g.has_null_input THEN NULL ELSE i.input_paths END AS input_paths
          FROM grp g
          LEFT JOIN inp i ON i.vhash = g.vhash
         ORDER BY g.n_members DESC, g.vhash
        """
        )
    # Text-keyed targets (D-51 / F1): `input_idents` = the lowest ident of each DISTINCT
    # input hash in the group (`DISTINCT ON (vhash, thash)`), first `ki` by ident. Computed
    # only over the duplicate groups (`grp`), never over the whole table. FAIL-SAFE on a NULL
    # input: `count(DISTINCT thash)` skips NULL while DISTINCT ON keeps it as a key, so the
    # cap could slice a NULL-input member out of a sample that still "covers" the count; a
    # group with ANY NULL input therefore gets no input sample and is never judged by it.
    # (Unreachable today — `chunks.text` is NOT NULL and the entity key is coalesced — but
    # the guard keeps the rule independent of that.)
    return text(
        f"""
        WITH src AS (
            SELECT {t.ident_expr} AS ident,
                   {t.label_expr} AS label,
                   md5({t.vector_col}::text) AS vhash,
                   md5({t.input_expr}) AS thash
              FROM {t.table}
             WHERE {t.vector_col} IS NOT NULL
        ),
        grp AS (
            SELECT vhash,
                   count(*)::int                    AS n_members,
                   count(DISTINCT thash)::int       AS n_distinct_inputs,
                   (array_agg(ident ORDER BY ident))[1:{k}] AS sample_idents,
                   (array_agg(label ORDER BY ident))[1:{k}] AS sample_labels,
                   bool_or(thash IS NULL)           AS has_null_input
              FROM src
             GROUP BY vhash
            HAVING count(*) > 1
        ),
        rep AS (
            SELECT DISTINCT ON (s.vhash, s.thash) s.vhash, s.ident
              FROM src s
              JOIN grp g ON g.vhash = s.vhash
             ORDER BY s.vhash, s.thash, s.ident
        ),
        inp AS (
            SELECT vhash, (array_agg(ident ORDER BY ident))[1:{ki}] AS input_idents
              FROM rep
             GROUP BY vhash
        )
        SELECT g.vhash,
               g.n_members,
               g.n_distinct_inputs,
               g.sample_idents,
               g.sample_labels,
               {paths} AS sample_paths,
               CASE WHEN g.has_null_input THEN NULL ELSE i.input_idents END AS input_idents,
               NULL::text[]                     AS input_paths
          FROM grp g
          LEFT JOIN inp i ON i.vhash = g.vhash
         ORDER BY g.n_members DESC, g.vhash
        """
    )


def _count_sql(t: ScanTarget) -> Any:
    return text(f"SELECT count(*)::int FROM {t.table} WHERE {t.vector_col} IS NOT NULL")


def _file_sha256(path: Path) -> str | None:
    """sha256 of a file's bytes, or None when it cannot be read (missing, permissions)."""
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError as exc:
        logger.debug("embed_dupscan: cannot hash %s (%s)", path, exc)
        return None


def demote_identical_content(
    result: DupScanResult,
    derived_dir: str | Path | None,
) -> DupScanResult:
    """B-1: demote visual groups whose distinct PATHS hold byte-identical FILES.

    A recurring page figure (a header logo, a repeated schematic) is rendered to a distinct
    `image_path` per page while the bytes are identical — verified live on the two largest
    groups. Those vectors are *supposed* to match, so the path key over-reports. This pass
    sha256s ONE file per DISTINCT input (`input_paths`, OI-947) and marks the group `demoted`
    when they all agree; `distinct_input` then reads False and the group falls back into the
    raw-only bucket.

    FAIL-SAFE IN EVERY UNCERTAIN DIRECTION — a group is only demoted on positive evidence:
      * no `derived_dir` configured  -> nothing demoted
      * `input_paths` does not cover EVERY distinct input (`_covering_paths`: no sample, a NULL
        path, more distinct inputs than `CONTENT_INPUT_MEMBERS`) -> kept, never judged on a part
        (before OI-947 the first 8 members by chunk_id were judged and members 9+ never read)
      * any path missing/unreadable -> kept (we cannot prove legitimacy)
      * fewer than 2 distinct paths -> kept (nothing to explain away)
    So the pass can only ever REMOVE false positives, never hide a real collapse whose files
    genuinely differ.
    """
    if derived_dir is None or not result.groups:
        return result
    root = Path(derived_dir)
    out: list[DupGroup] = []
    for g in result.groups:
        # Only groups the key already calls distinct-input can be demoted — the rest need
        # no filesystem work at all.
        if not g.distinct_input:
            out.append(g)
        else:
            out.append(replace(g, demoted=_is_identical_content(g, root)))
    return replace(result, groups=tuple(out))


def _is_identical_content(g: DupGroup, root: Path) -> bool:
    """True only when EVERY distinct input path of `g` holds the same bytes. Stops at the first
    path that differs from the first one or cannot be read."""
    paths = _covering_paths(g, CONTENT_INPUT_MEMBERS)
    if paths is None or len(paths) < 2:
        return False  # not every distinct input is in hand, or there is no path variation
    first = _file_sha256(root / paths[0])
    if first is None:
        return False  # a file we could not read
    return all(_file_sha256(root / p) == first for p in paths[1:])


# --- F2 (owner ruling R-142-104 (2)): decoded-content demotion, visual arm ----------


@dataclass(frozen=True)
class _Decoded:
    """What the F2 verdict needs from one decoded image: its colour-space family
    (`_colour_family`), its single colour (None unless every pixel is the same RGB value) and
    a digest of its family + exact size + RGB pixels."""

    family: str
    colour: tuple[int, int, int] | None
    digest: str


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_header_pixels(path: Path) -> int | None:
    """width x height from a PNG's IHDR (bytes 16-24), or None when `path` is not a PNG."""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if len(head) < 24 or head[:8] != _PNG_SIGNATURE or head[12:16] != b"IHDR":
        return None
    return int.from_bytes(head[16:20], "big") * int.from_bytes(head[20:24], "big")


def _colour_family(cs_name: str) -> str:
    """The colour-space family a decoded sample is compared in. Gray and RGB (device or
    ICC-based, e.g. `ICCBased(RGB,sRGB IEC61966-2.1)` — every live derived PNG) are ONE
    family, because gray is expanded to RGB exactly. Anything else (Lab, an unknown
    ICC space) is its own family, so raw-equal samples in different spaces never match."""
    if cs_name in ("DeviceRGB", "DeviceGray") or cs_name.startswith(
        ("ICCBased(RGB,", "ICCBased(Gray,")
    ):
        return "rgb"
    return cs_name


def _decode_image(path: Path) -> _Decoded | None:
    """Decode one image FILE with the ingest's own decoder (PyMuPDF, as `km.ingest.figures`
    reads crops), or None when it cannot be judged. Normalisation is EXACT and nothing else:
    a gray plane is repeated to RGB and a fully OPAQUE alpha plane is dropped. Everything
    uncertain fails safe (None -> the group keeps counting):
      * an unreadable/undecodable file;
      * a decode during which MuPDF raised ANY warning. MuPDF "repairs" a corrupt image with
        warnings only — a PNG truncated after its IHDR decodes to a WHITE pixmap of the
        declared size (review-f2 MAJOR-1), indistinguishable from a genuine blank page;
      * an image over `DECODE_MAX_PIXELS`;
      * no or an unusual colour space (not 1 or 3 components, e.g. CMYK);
      * ANY non-opaque pixel — how the embedder flattens transparency is not ours to assume.
    Every None is logged at WARNING: a group kept for it must not look like a real collapse."""
    import fitz  # lazy: `km status` imports this module and never decodes
    import numpy as np

    def _skip(reason: object) -> None:
        logger.warning(
            "embed_dupscan: cannot judge %s (%s); its group keeps counting", path, reason
        )

    try:
        header_px = _png_header_pixels(path)
        if header_px is not None and header_px > DECODE_MAX_PIXELS:
            return _skip(f"{header_px} pixels > DECODE_MAX_PIXELS")
        fitz.TOOLS.mupdf_warnings(reset=True)  # the store is process-global: start clean
        pix = fitz.Pixmap(str(path))
        warnings = fitz.TOOLS.mupdf_warnings(reset=True)
        if warnings:
            return _skip(f"MuPDF warning: {str(warnings).splitlines()[0]}")
        w, h, n = pix.width, pix.height, pix.n
        if w * h > DECODE_MAX_PIXELS:
            return _skip(f"{w * h} pixels > DECODE_MAX_PIXELS")
        cs = pix.colorspace
        if cs is None or cs.n not in (1, 3):
            return _skip(f"colour space {cs.name if cs is not None else None}")
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, pix.stride)
        arr = arr[:, : w * n].reshape(h, w, n)
        if pix.alpha:
            if int(arr[..., -1].min()) != 255:
                return _skip("non-opaque pixel")
            arr = arr[..., :-1]
        if cs.n == 1:
            arr = np.repeat(arr, 3, axis=2)
        arr = np.ascontiguousarray(arr)
        flat = arr.reshape(-1, 3)
        lo, hi = flat.min(axis=0), flat.max(axis=0)
        colour = (
            (int(lo[0]), int(lo[1]), int(lo[2])) if bool((lo == hi).all()) and flat.size else None
        )
        family = _colour_family(cs.name)
        digest = hashlib.sha256(f"{family}:{w}x{h}:".encode())
        digest.update(memoryview(arr).cast("B"))  # no tobytes() copy
        return _Decoded(family=family, colour=colour, digest=digest.hexdigest())
    except (ValueError, RuntimeError, OSError, MemoryError, fitz.mupdf.FzErrorBase) as exc:
        return _skip(exc)


def _covering_paths(g: DupGroup, cap: int) -> tuple[str, ...] | None:
    """One path per distinct input when `input_paths` covers EVERY distinct input of `g`, else
    None (do not judge): no sample, a NULL path, a repeated path, more distinct inputs than the
    pass's `cap` (F2: `DECODE_INPUT_MEMBERS`; B-1: `CONTENT_INPUT_MEMBERS`, OI-947), or fewer
    paths than distinct inputs (the slice cut it short, or a hand-built row)."""
    paths = g.input_paths
    if not paths or any(not p for p in paths) or len(set(paths)) != len(paths):
        return None
    if g.n_distinct_inputs > cap or len(paths) < g.n_distinct_inputs:
        return None
    return paths


def _decoded_verdict(paths: Sequence[str], root: Path) -> str:
    """The verdict "uniform", "pixel_identical" or "" over EVERY path. Stops at the first member that
    rules out both, and at the first one that cannot be decoded."""
    first: _Decoded | None = None
    uniform = pixels = True
    for p in paths:
        d = _decode_image(root / p)
        if d is None:
            return ""
        if first is None:
            first = d
            uniform = d.colour is not None
            continue
        uniform = uniform and (d.family, d.colour) == (first.family, first.colour)
        pixels = pixels and d.digest == first.digest
        if not uniform and not pixels:
            return ""
    if uniform:
        return "uniform"
    return "pixel_identical" if pixels else ""


def demote_decoded_content(result: DupScanResult, derived_dir: str | Path | None) -> DupScanResult:
    """F2 (owner ruling R-142-104 (2)): demote visual groups whose distinct inputs are
    ONE uniform colour or PIXEL-IDENTICAL after decode.

    Runs after `demote_identical_content` and only on groups still counted. The B-1 sha256
    pass cannot see these: a blank page rendered at 1700x2200 and at 1748x2248, or one figure
    re-encoded per page, has distinct BYTES but one input as far as the image goes, and the
    vectors are *supposed* to match (measured 2026-11-14: 29 of the 36 counted visual groups
    on `km` were uniform single-colour images, 4 pixel-identical after decode).

    STRICT AND FAIL-SAFE, so it can only remove false positives, never a real collapse:
      * EVERY distinct input path is decoded (`input_paths`, at most `DECODE_INPUT_MEMBERS`),
        never the 8-member sample — a group the sample does not cover is not judged;
      * "uniform" needs every pixel of every member to be the SAME colour (sizes may differ);
        two blanks of different colours are different images and keep counting;
      * "pixel_identical" needs the same size and the same RGB pixels, exactly. There is NO
        thumbnail or resize rule: a ±1 px crop of a real image keeps counting (the ruling
        covers uniform and pixel-identical only);
      * no `derived_dir`, a NULL/missing/undecodable path, a decode that raised a MuPDF
        warning (a truncated PNG decodes to white), an image over `DECODE_MAX_PIXELS`, a
        non-opaque pixel or an unusual colour space -> kept (and logged at WARNING).
    Genuinely different images sharing one vector — the OI-118 signature — still count.
    """
    if derived_dir is None or not result.groups:
        return result
    root = Path(derived_dir)
    out: list[DupGroup] = []
    for g in result.groups:
        paths = _covering_paths(g, DECODE_INPUT_MEMBERS) if g.distinct_input else None
        verdict = _decoded_verdict(paths, root) if paths else ""
        out.append(replace(g, decoded_demotion=verdict) if verdict else g)
    return replace(result, groups=tuple(out))


# --- OI-184: near-twin demotion for the TEXT-keyed arms -------------------------------


def _normalize_for_twin(s: str) -> str:
    """NFKC + format-separator fold + casefold + whitespace-collapse. Cheap and deterministic.

    OI-1087 (session 143): the FORMAT SEPARATORS (:func:`km.common.format_fold.fold_format_separators`:
    a bidi mark LRM / RLM / ALM anywhere, a ZWNJ in Arabic-script text) read as the space they
    stand for, exactly as the resolver's mint-collision key reads them. Without it 20 entity pairs
    that are one Persian name written with a half-space and with a space (byte-equal vectors: the
    embedding reads them as one input) counted as distinct inputs and the nightly scan read RED.
    ZWJ, ZWSP and a ZWNJ in non-Arabic text are NOT folded (see ``fold_format_separators``).

    This is the ONLY normalization applied: the same article ingested as `.html` and as
    `.pdf` differs mostly in whitespace and a stray character or two, and collapsing that is
    what turns "two inputs" into "one document seen twice". It deliberately does NOT strip
    punctuation or digits — a `1941`/`1942` difference must stay visible to the similarity
    score rather than being normalized away.
    """
    return " ".join(fold_format_separators(unicodedata.normalize("NFKC", s)).casefold().split())


#: The largest float below 1.0: the ceiling of a pair that differs after normalization.
_BELOW_ONE = math.nextafter(1.0, 0.0)


def _trigrams(s: str) -> set[str]:
    return {s[i : i + 3] for i in range(len(s) - 2)} if len(s) >= 3 else set()


def trigram_similarity(a: str, b: str) -> float:
    """Character-trigram Jaccard over normalized text, in [0, 1]. PURE.

    Chosen over an edit-distance ratio because it is O(n) per text (build each trigram set
    once) and O(min(n,m)) per comparison, so a 6 kB chunk pair costs microseconds — an edit
    ratio over the same pair is O(n·m). It is also the same similarity notion `pg_trgm`
    (already installed) uses, so a threshold here means the same thing as in SQL.

    An EMPTY normalized text scores 0.0 against everything including itself: a group of
    empty inputs is not evidence of legitimacy, and empty-vs-empty must not silently demote.
    """
    na, nb = _normalize_for_twin(a), _normalize_for_twin(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = _trigrams(na), _trigrams(nb)
    if not ta or not tb:
        return 0.0  # texts shorter than one trigram: no evidence either way
    union = len(ta | tb)
    return len(ta & tb) / union if union else 0.0


def near_twin_score(texts: Sequence[str | None]) -> float:
    """MIN pairwise similarity across `texts`, or 0.0 when no verdict is possible. PURE.

    Fail-safe in every uncertain direction — a score only ever REMOVES a false positive, so
    it is earned on positive evidence only, and every uncertain case scores 0.0:
      * fewer than 2 texts        -> 0.0 (no pair, therefore no evidence; a `min` over an
                                    empty pair list would otherwise read as agreement)
      * any missing/None text     -> 0.0 (we cannot prove legitimacy)
      * any EMPTY normalized text -> 0.0 (a group of empty inputs is not evidence)
    The MINIMUM over ALL pairs, not a star around the first member: similarity is not
    transitive at a high threshold, and the caller passes at most `INPUT_SAMPLE_MEMBERS` texts
    (one per distinct input; legacy rows without `input_idents`: at most `SAMPLE_MEMBERS`).

    NOTE THE ABSENT GUARD, because its absence is deliberate and the opposite of B-1's rule.
    B-1 refuses to demote when the sampled PATHS carry no variation, since a sample can be a
    strict subset of the group. Here the caller has already required the sample to cover
    EVERY DISTINCT INPUT of the group (`_covering_idents`, D-51 / F1), so texts that all
    NORMALIZE to one string is not "no evidence" — it is the
    strongest possible evidence: the inputs md5-keyed as distinct yet differ only in
    whitespace, case or Unicode form. That is precisely the observed corpus (all 34 flagged
    groups score exactly 1.0), and an earlier revision of this function scored none of them
    by inheriting B-1's guard.
    """
    if len(texts) < 2 or any(t is None for t in texts):
        return 0.0
    normed = [_normalize_for_twin(str(t)) for t in texts]
    if any(not n for n in normed):
        return 0.0
    ordered = sorted(set(normed))
    if len(ordered) == 1:
        return 1.0  # identical after normalization: whitespace/case-only difference
    # OI-1087 (a): texts that DIFFER after normalization never score 1.0. Two strings can share
    # one trigram SET and still differ (a repeated run, a reordering), and a 1.0 here is the
    # EXEMPTION (``EXEMPT_NEAR_TWIN_SIMILARITY``), which this function's contract reserves for
    # normalization-identical inputs; before this cap 5 such groups were exempt on km.
    return min(
        _BELOW_ONE,
        min(
            trigram_similarity(ordered[i], ordered[j])
            for i in range(len(ordered))
            for j in range(i + 1, len(ordered))
        ),
    )


def is_near_twin_set(texts: Sequence[str | None], threshold: float) -> bool:
    """True when EVERY pair among `texts` is at least `threshold` similar. PURE.

    The LABEL predicate. Exemption from scoring is a strictly stronger test — see
    `EXEMPT_NEAR_TWIN_SIMILARITY` — so a True here does not by itself silence anything.
    """
    return near_twin_score(texts) >= threshold


def near_twin_threshold(toml: Mapping[str, Any] | None) -> float:
    """`[embeddings] dup_scan_near_twin_similarity`, clamped into [MIN, 1.0].

    This is the LABEL threshold only. Widening it below 1.0 makes the scan REPORT more groups
    as near twins for triage; it cannot exempt them from the warn threshold, because
    exemption is fixed at `EXEMPT_NEAR_TWIN_SIMILARITY` = 1.0. So a config edit can buy
    visibility and never silence — the property this knob exists to guarantee.

    Toml-only like `dup_scan_warn_groups` (no `km.config` overlay). Any missing/garbage value
    degrades to the default.
    """
    try:
        section = (toml or {}).get("embeddings") or {}
        value = float(section.get("dup_scan_near_twin_similarity", DEFAULT_NEAR_TWIN_SIMILARITY))
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_NEAR_TWIN_SIMILARITY
    return min(1.0, max(MIN_NEAR_TWIN_SIMILARITY, value))


def demote_near_twin_text(
    conn: Connection | None,
    target: ScanTarget,
    result: DupScanResult,
    *,
    threshold: float = DEFAULT_NEAR_TWIN_SIMILARITY,
) -> DupScanResult:
    """OI-184: label text-keyed groups whose members' source texts are near-identical, and
    EXEMPT from scoring only those that are identical after normalization.

    The distinct-input key is `md5(<input>)`, so a document ingested twice in two formats —
    the same Wikipedia article as `.html` and as `.pdf` — keys as two inputs and reads as an
    anomaly. It is not one: text that differs only in whitespace/case SHOULD embed to the same
    vector. This is the text-side analogue of `demote_identical_content`'s file hashing.

    TWO GRADES, and the gap between them is the whole safety argument:
      * `near_twin`        — min pairwise similarity ≥ `threshold`. A REPORT. Still scores.
      * `near_twin_exempt` — similarity ≥ `EXEMPT_NEAR_TWIN_SIMILARITY` (1.0), i.e. identical
        after normalization. Leaves the distinct-input count.
    At the default threshold the two coincide. They diverge only when an operator widens the
    label, and then the widened groups keep counting toward the warn threshold — so a config
    edit can never silently buy blindness. This matters because a merely HIGH similarity is
    the anomaly signature, not an exoneration: a 167-char pair differing only in `5 минут` vs
    `8 минут` scores 0.962, and two identical vectors over inputs that disagree on a number
    is exactly what OI-118's positional merge looks like.

    ONE query for every candidate group's sampled inputs, then a pure verdict per group.
    Fail-safe: a group is judged only on a sample that covers EVERY DISTINCT INPUT of the
    group (`_covering_idents`) — D-51 / F1. The exemption predicate depends only on the set
    of distinct inputs, so covering that set is exactly as strong as covering every member:
    a 63-member boilerplate group with two whitespace variants is judged on its 2 inputs,
    while a 224-member attractor group over 224 distinct inputs (more than
    `INPUT_SAMPLE_MEMBERS`) is never judged and keeps counting. Anything unavailable keeps
    the group.

    KNOWN WIDENING, stated rather than glossed: on `km.entities` the input key is
    `canonical_name ‖ description`, so two DIFFERENT entities whose keys normalize to one
    string stop scoring. That pair was already inside this scan's acknowledged false-negative
    window (see the module docstring's entity-key caveat), and the collapse class the detector
    exists for pairs semantically unrelated texts, which score near zero.
    """
    if conn is None or not result.groups:
        return result
    # Only distinct-input groups can be judged, and only on a sample covering every input.
    candidates: dict[str, tuple[str, ...]] = {}
    for g in result.groups:
        if g.distinct_input:
            covering = _covering_idents(g)
            if covering:
                candidates[g.vhash] = covering
    if not candidates:
        return result
    idents = sorted({i for c in candidates.values() for i in c})
    texts = _fetch_inputs(conn, target, idents)
    out = []
    for g in result.groups:
        covering = candidates.get(g.vhash)
        if covering is None:
            out.append(g)
            continue
        score = near_twin_score([texts.get(i) for i in covering])
        out.append(
            replace(
                g,
                near_twin=score >= threshold,
                near_twin_exempt=score >= EXEMPT_NEAR_TWIN_SIMILARITY,
            )
        )
    return replace(result, groups=tuple(out))


def _covering_idents(g: DupGroup) -> tuple[str, ...] | None:
    """The idents whose inputs cover EVERY distinct input of `g`, or None (do not judge).

    D-51 / F1 — the distinct-input sample (`input_idents`, one ident per distinct input hash)
    covers the set when it is at least `n_distinct_inputs` long. The member sample
    (`sample_idents`) is kept as the second, pre-F1 route for a row that carries no input
    sample (a hand-built legacy row): it covers the set only when it covers every MEMBER.
    Both routes are fail-safe; neither can judge a group on a strict subset of its inputs.
    """
    if g.input_idents and g.n_distinct_inputs <= len(g.input_idents):
        return g.input_idents
    if not g.input_idents and g.sample_idents and g.n_members <= len(g.sample_idents):
        return g.sample_idents
    return None


def _fetch_inputs(
    conn: Connection, target: ScanTarget, idents: Sequence[str]
) -> dict[str, str | None]:
    """`{ident: source input}` for the sampled members, in ONE query. Read-only."""
    if not idents:
        return {}
    stmt = text(
        f"SELECT {target.ident_expr} AS ident, {target.input_expr} AS src "
        f"FROM {target.table} WHERE {target.ident_expr} IN :idents"
    ).bindparams(bindparam("idents", expanding=True))
    return {
        str(r["ident"]): (None if r["src"] is None else str(r["src"]))
        for r in conn.execute(stmt, {"idents": list(idents)}).mappings()
    }


def scan(
    conn: Connection,
    target: ScanTarget,
    derived_dir: str | Path | None = None,
    *,
    near_twin_similarity: float = DEFAULT_NEAR_TWIN_SIMILARITY,
) -> DupScanResult:
    """Run one target's duplicate scan. READ-ONLY: SELECTs only, no writes anywhere.

    The demotion passes are chosen by how the target's model input is stored — the two kinds
    are alternatives, never both:
      * FILE-backed input (`content_expr` set, i.e. the visual arm) -> B-1 content hashing,
        then the F2 decoded-content pass (uniform colour / pixel-identical, R-142-104 (2)).
        `derived_dir` enables both; omitting it skips demotion, which over-reports rather than
        under-reports. Near-twin similarity would be WRONG here: the input key is a PATH, and
        two paths one character apart address two genuinely different images.
      * TEXT-keyed input (entities, chunks) -> OI-184 near-twin similarity.
    """
    n_rows = conn.execute(_count_sql(target)).scalar_one()
    rows = list(conn.execute(_group_sql(target)).mappings())
    result = summarize(target.name, n_rows, rows)
    if target.content_expr:
        result = demote_identical_content(result, derived_dir)
        result = demote_decoded_content(result, derived_dir)
    else:
        result = demote_near_twin_text(conn, target, result, threshold=near_twin_similarity)
    return result


def scan_all(
    conn: Connection,
    keys: Sequence[str] | None = None,
    derived_dir: str | Path | None = None,
    *,
    near_twin_similarity: float = DEFAULT_NEAR_TWIN_SIMILARITY,
) -> list[DupScanResult]:
    """Scan every target (or the named subset), in TARGETS order."""
    wanted = list(TARGETS) if keys is None else [k for k in TARGETS if k in set(keys)]
    return [
        scan(conn, TARGETS[k], derived_dir, near_twin_similarity=near_twin_similarity)
        for k in wanted
    ]


def warn_threshold(toml: Mapping[str, Any] | None) -> int:
    """`[embeddings] dup_scan_warn_groups`, read straight from km.toml.

    NOT admin-editable (the whole `[embeddings]` section is toml-only), so there is no
    `km.config` overlay to consult. Total: any missing/garbage value degrades to the
    default rather than breaking `km status`.
    """
    try:
        section = (toml or {}).get("embeddings") or {}
        return int(section.get("dup_scan_warn_groups", DEFAULT_WARN_GROUPS))
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_WARN_GROUPS


def record_scan(
    results: Sequence[DupScanResult],
    *,
    model: str,
    threshold: int,
    top: int = DEFAULT_TOP,
) -> None:
    """Persist ONE summary event per invocation to km.embed_probe (kind='dup_scan').

    Delegates to `embed_health.record_event`, which writes on its own auto-committing
    connection and swallows every exception — telemetry must never break the caller.
    `passed` is False iff any target breached the threshold; `checks` carries one entry per
    breaching target so the existing `NOT passed` index/queries stay meaningful.
    """
    from km.common import embed_health

    summaries = [r.summary(top=top) for r in results]
    checks = [
        {
            "check": "cross_request_duplicate",
            "target": r.target,
            "n_groups_distinct": r.n_groups_distinct,
            "n_members_distinct": r.n_members_distinct,
            "largest_group_distinct": r.largest_group_distinct,
            "threshold": threshold,
        }
        for r in results
        if r.flagged(threshold)
    ]
    embed_health.record_event(
        model=model,
        kind=EVENT_KIND,
        passed=not checks,
        n_inputs=sum(r.n_rows for r in results),
        checks=checks,
        detail={
            "threshold": threshold,
            "targets": summaries,
            "note": "OI-125 cross-request md5(embedding) duplicate scan; no model call",
        },
    )


#: `probe_id DESC` breaks the tie: `ts` defaults to now() and two scans recorded inside one
#: transaction (or one clock tick) share it exactly, which would make "latest" a coin flip.
_LATEST_SQL = text(
    "SELECT ts, detail FROM km.embed_probe WHERE kind = :k ORDER BY ts DESC, probe_id DESC LIMIT 1"
)


def latest_scan(conn: Connection) -> dict[str, Any] | None:
    """The most recent persisted scan as `{"ts": …, "targets": [...], "threshold": …}`.

    `km status` reads THIS rather than re-running the scan: the status report must stay
    cheap, and reading persisted state (not a live metric) is the OI-29 posture. Returns
    None when no scan has ever been recorded — the caller decides how loud that is.
    """
    row = conn.execute(_LATEST_SQL, {"k": EVENT_KIND}).mappings().first()
    if row is None:
        return None
    detail = row["detail"]
    if isinstance(detail, str):  # defensive: a driver that hands back raw json
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = {}
    detail = detail if isinstance(detail, dict) else {}
    targets = detail.get("targets")
    return {
        "ts": row["ts"],
        "targets": list(targets) if isinstance(targets, list) else [],
        "threshold": detail.get("threshold"),
    }
