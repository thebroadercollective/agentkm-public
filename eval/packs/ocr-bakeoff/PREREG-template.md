# OCR / hybrid routing PRE-REGISTRATION — STANDING TEMPLATE

> **This is a template, not a pre-registration.** `PREREG-oi11.md` is PINNED (tag `oi11-pin-bakeoff`
> on `3ba591d0`) — never edit that file. The next authoring FORKS this file into a new
> `PREREG-<item>.md`, fills every `[FILL: …]` slot, and pins its own tag. Filed against **OI-436**
> (`docs/plans/open-items.md`), whose trigger this file discharges: a fallback-fraction clause that
> exists BEFORE the pin, not read off the readout afterward. Background: W8-4 step 3's hybrid
> fallback (owner decision (a), D-IMPL-305 decision 8) pools fallen-back pages into the hybrid arm's
> scored median, so parity bars converge on parity as the dots serve worsens — the round-1 review
> (`eval/reports/session-99/w8-4/step3/reviews/lane-C-round1.md`, MAJOR 1) caught this as a
> criterion that cannot fail, and the owner ruled the session-99 readout REPORT-ONLY with no
> post-hoc VOID figure. That is the precedent this template exists to prevent repeating.

## Numbering and voice — carried from `PREREG-oi11.md`

Fork keeps the same section shape: `1` the questions, `2`/`2a` standing rules + the routing rule
stated before any bar, `3` packs, `4` arms + serve identity, `5` bars (each with its (a)–(d)
construct argument, per CLAUDE.md's construct-validity review), `5.7`/`5.7b` the verdict rule and
the gated set as it stands, `6` any second arm, `7` what is written to the DB, `8` run choreography,
`9` OPEN items, `10` what the run does NOT decide. **§5.X below (the fallback-fraction clause) is
new** — insert it as its own numbered bar section, immediately after whichever bar(s) the fallback
can pool into (§5.1-shaped CER/parity bars in the OI-11 pin); do not fold it into another bar's
prose, the review's MAJOR was exactly that folding.

## §5.X — Fallback fraction: how it is read (MANDATORY — fill before the pin)

**Why this section exists.** Any dots/hybrid routing pools a `dots_fallback`-routed page (the dots
layout was unusable, so the incumbent transcribed the page instead — closed vocabulary
`HYBRID_FALLBACK_REASONS` = `dots_layout_failed` / `dots_layout_not_array` / `dots_layout_unreadable`,
`src/km/ingest/ocr.py:581-585`) into the SAME scored population as every genuinely-hybrid page,
with no route filter (`derive.py`'s `dots_fallback_reading`, `eval/tools/ocr_bakeoff/derive.py:399`
docstring: "the pooling is PUBLISHED, never gated... whether a fallback fraction voids the dots
reading is an owner decision taken elsewhere, and this instrument may not pre-empt it"). A pooled
parity bar (`m_cand` vs `m_inc`) therefore moves TOWARD parity as the dots serve degrades — a fully
broken dots arm reads exactly `m_inc` and passes. **A pre-registration that is silent on this reads
a criterion that cannot fail.**

**Pick exactly ONE of the three forms below and fill it in. Do not leave this section as prose
describing the choice — state the chosen form as the bar text, the way every other §5 bar does.**

1. **A stated bound, with its own (a)–(d) construct-validity review** (CLAUDE.md
   "construct-validity review"): pre-register a fallback-fraction FIGURE (e.g. "fraction ≤ X on the
   gated population") as a bound in its own right, and answer, BEFORE the pin: (a) what property of
   dots' transcription moves the fraction (layout-JSON parseability, not transcription quality
   itself — say so if true); (b) what else moves it (pack composition, prompt, serve corruption
   class, `max_tokens`/escalate-once budget); (c) its ceiling under the arms' REAL emissions,
   computed from a frozen log by a committed script (never assumed — the C4 leg's 6/43 = 13.9%,
   `eval/reports/session-99/w8-4/step3/lane-fallback/`, is the only real emission on record at this
   writing and is not a substitute for a fresh (c) on a NEW pack); (d) evidence the bound separates a
   known-better serve from a known-worse one (a synthetically corrupted dots serve, or the FP8
   KV-cache corruption session 97 caught, is a candidate known-worse case).
2. **A VOID rule**: a run whose `dots_fallback_fraction` (over the SCORED population, per set —
   `derive.py:442-443`) exceeds a pre-stated figure is a VOID for the dots/parity reading on that
   set, not a pass and not a fail — the same disposition CLAUDE.md's "partial legs VOID" rule and
   `PREREG-oi11.md` §2 already give an under-scored leg. State the figure and which bar(s) it voids.
3. **An explicit report-only**, naming why the owner has decided (as at D-IMPL-305 decision 8) that
   no bound or VOID rule is warranted THIS TIME — e.g. the fallback population is expected to be
   empty or near-empty on the frozen packs, or the owner wants to read the fraction in context
   rather than pin a number ahead of any real emission. A report-only choice still requires the
   companion readings below to be published; it removes only the bound/VOID mechanism, not the
   visibility.

`[FILL: chosen form, 1 / 2 / 3, stated as the bar text]`

**Companion readings — published beside EVERY affected bar regardless of which form is chosen**
(this is not optional under any of the three forms):

- **`dots_fallback_fraction`** per scored set — the count over the scored population
  (`dots_fallback_n` / `dots_fallback_scored_pages`, `derive.py:442-447`).
- **The dots-only companion median** — `m_cand_dots_only` (+ `m_cand_dots_only_pages`),
  `derive.py:448-449`: the same statistic computed WITHOUT the fallback rows, so a reader can see
  the pooled and unpooled readings side by side rather than the pooled one alone.
- **Fallback reasons by class**, as `HYBRID_FALLBACK_REASONS` enumerates them
  (`src/km/ingest/ocr.py:581-585`) — a class distribution, not just a total, so a wave of one
  reason (e.g. every fallback is `dots_layout_failed`, a scheduler-abort signature) reads
  differently from a mix.
- **`status` / `status_reason`** (`derive.py:450-457`) — carry the instrument's own disclaimer
  text forward into the packet; do not summarize it away.
- An **UNMARKED population** (rows written before the `hybrid_route` mark existed) reads
  `dots_fallback_n = "unknown (rows predate the hybrid_route mark)"` and a `None` companion — this
  is not a zero and must not be rendered as one (`derive.py:415-421,424-426`).

## A key's name is not its predicate — carried forward from session 99

Session 99's trap (records rule, "compute a class name by the predicate it names, never by a proxy
that correlates with it"): `dots_fallback_fraction` is a fraction of the SCORED population, not of
the pack, not of pages attempted, not of pages that reached the plane — state which denominator a
figure uses every time it is quoted, and never let a reader infer "fraction of the run" from the
key's short name. The same discipline applies to every companion reading above: quote it BY KEY from
the artefact (`derive.py`'s output dict / `scorecard.py`'s packet fields,
`eval/tools/ocr_bakeoff/scorecard.py:212-214`), never paraphrase a number from memory.

## Skeleton — the sections a fork carries (fill or delete, state which)

1. `1.` The questions this run answers, deliberately separate if more than one (per `PREREG-oi11.md`
   §1's A/B split). `[FILL]`
2. `2.` Standing rules carried verbatim from `PREREG-e6.md` §0 / `PREREG-oi11.md` §2 (LiteLLM names
   only, probe by family, cache-bust, dispatcher admission, production path only, trust labels,
   empty denominators are `None`, byte parity invalid, checkpointing, partial legs VOID). `[FILL:
   confirm unchanged or cite the amendment]`
3. `2a.` The page-level routing rule, read out of the PRODUCTION path at the pin (never a
   reimplementation), with its consequences enumerated before any bar. `[FILL]`
4. `3.` The packs — frozen before the run, with sha verification. `[FILL]`
5. `4.` The arms and the serve identity attestation. `[FILL]`
6. `5.` Bars, each with its own (a)–(d) construct argument. **`5.X` (this file's fallback-fraction
   clause) goes here**, immediately after the bar(s) it can pool into. `[FILL]`
7. `5.7` / `5.7b` Verdict rule (form, last) and the gated set as it stands at the pin. `[FILL]`
8. `6.` Any second arm, scored separately, never pre-empting the first (per §1's rule against one
   half discharging the other's measurement). `[FILL or delete]`
9. `7.` What is written to the database — state explicitly, even if "nothing." `[FILL]`
10. `8.` Run choreography. `[FILL]`
11. `9.` OPEN items owed before the pin, by whom. `[FILL]`
12. `10.` What this run does NOT decide. `[FILL]`

## Before the pin

- This section's chosen form (bound / VOID / report-only) is filled — not left as this file's
  numbered options.
- `python scripts/w8-3/cite_lint.py <the forked PREREG>` = 0 problems.
- A diagnostic is not a gate (CLAUDE.md, D-IMPL-278 decision 1): if the chosen form is report-only,
  confirm no `km.strata_gates` row or verdict machinery is attached to the fraction anywhere in the
  run's scoring or packet code.
