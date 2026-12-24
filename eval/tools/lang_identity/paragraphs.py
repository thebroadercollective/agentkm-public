"""E8 §A2 demonstration — the two-language identity proof for langdetect (leg `paragraphs`).

Runs the PRE-E8 paragraph rule and the Rev-3 rule (+ smoothing) side by side over every canonical
text on disk and reports where they disagree. Entirely local and read-only: filesystem +
models/lid.176.bin — no database, no endpoint, no worker.

Pass criteria (spec §A2.5), and note that only C1 and C2 are hard stops:

  C1  confident flips     == 0     — no paragraph labelled `en`/`ru` by the pre-E8 rule AND whose
                                     own script is PRESENT carries a different final label. THIS
                                     is the RU/EN identity claim.
  C1a script-incredible legacy     — itemised, NOT counted as flips: pre-E8 `en`/`ru` labels whose
                                     own script has ZERO share. These are R4 CORRECTIONS and they
                                     are NOT zero (investigation A: 19 ru-on-Latin + 15
                                     en-on-Greek). Folding them into C1 would STOP the run on the
                                     very corpus both lanes measured "0 flips" on — A excluded
                                     them by construction, B counted flips only among labels that
                                     stayed confident (Fable review M3).
  C2  document labels     == 0 changes against the stored distribution (all 166 rows).
  C3  `foreign` -> code            — every pre-E8 `foreign` paragraph itemised, split MINTED
                                     (the R1-R6 rule's own output) from INHERITED (the smoothing
                                     pass filled a paragraph R2/R4 had demoted). The criterion is
                                     on the MINTED half: >= 1,700 `de`, and no `en`/`ru`. C3a
                                     reports the inherited half — an inherited `en` on a demoted
                                     Japanese heading is the pass working, not the rule laundering
                                     (first run: all 48 `foreign -> en/ru` were inherited).
  C4  credibility demotions        — EVERY paragraph R4 demotes to WEAK is itemised with the
                                     zero-own-script property asserted per row, whatever its FINAL
                                     label is. Itemising only the ones that END as `und` misses
                                     the common case `ja -> und -> en` (the 20x BITWIG heading).
  C4a smoothing-only changes       — counted separately: WEAK on both sides, final labels differ
                                     only because the new pass inherited. Lets the reviewer tell a
                                     RULE change from a SMOOTHING change without reading 12k rows.
  C5  laundering                   — itemised; each carries >= foreign_script_share word units of
                                     a uniquely-owned script. The BL-1 stop is CHARACTER-level and
                                     has THREE parts, one per door the demonstration found: no
                                     `-> zh` relabel may carry a `ja`/`ko` raw label, OTHER letters
                                     above HAN_OTHER_VETO_RATIO x its HAN share (R5a), or fewer
                                     than LAUNDER_MIN_SCRIPT_CHARS Han LETTERS (R5b). The raw-label
                                     form alone passed all 23 rows of run 1 (raw `en`); the ratio
                                     alone passed the 10 kanji-only rows of run 2.
  C6  `und` residual               — reported, with the transition histogram.

C1a and C3-C6 are ITEMISATIONS, not thresholds: a run that produced zero changes there would mean
the fix did not take (the Rev-2 lesson). Print every changed paragraph with its file, span, raw
label, confidence and script shares, so the reviewer checks the PROPERTY and not the count.
"""

from __future__ import annotations

import argparse  # noqa: F401  (typing only — the dispatcher owns the parser)
import hashlib
import json
from collections import Counter
from pathlib import Path

DEFAULT_CANON = Path("/srv/km/derived/canon")


def register(subparsers) -> None:
    p = subparsers.add_parser("paragraphs", help="E8 §A2 paragraph-label identity + itemisation")
    p.add_argument("--canon-dir", type=Path, default=DEFAULT_CANON)
    p.add_argument(
        "--doc-langs",
        type=Path,
        default=None,
        help="JSON {sha256: stored documents.language} for C2; skipped when absent",
    )
    p.add_argument("--json-out", type=Path, default=None)
    p.add_argument("--limit", type=int, default=0, help="0 = every file")
    p.add_argument(
        "--verbatim",
        action="store_true",
        help="print/write the first 200 chars of each itemised paragraph. LOCAL USE ONLY — a "
        "verbatim run's output is corpus content and is NEVER committed (NFR-1 / OI-15). The "
        "default emits sha256[:12] + length instead, which is what the persisted artefacts "
        "under eval/reports/ carry.",
    )
    # --- E9 B1 (T-5): the ON-SWITCH mode. Giving BOTH --old-active and --new-active runs the
    # LIVE R1-R6 rule twice per paragraph (once per active set) instead of the E8 legacy-vs-Rev-3
    # comparison above; without them this leg's behaviour is byte-identical to E8's recorded
    # demonstration.
    p.add_argument(
        "--old-active",
        default=None,
        help="E9 B1 on-switch mode: the PRE-activation [languages].active set, comma separated "
        "(e.g. 'en,ru'). Requires --new-active.",
    )
    p.add_argument(
        "--new-active",
        default=None,
        help="E9 B1 on-switch mode: the POST-activation active set (e.g. 'en,ru,zh').",
    )
    p.add_argument(
        "--extra-dir",
        type=Path,
        default=None,
        help="on-switch mode: an additional directory of *.txt files added to the substrate "
        "(the committed synthetic ja/ko/zh fixtures — the corpus alone has no zh prose).",
    )
    p.add_argument(
        "--itemise-changed",
        action="store_true",
        help="on-switch mode: print one line per changed paragraph (redacted unless --verbatim).",
    )
    p.set_defaults(func=run)


def text_field(body: str, *, verbatim: bool = False) -> dict:
    """The itemised paragraph's identity — REDACTED unless `--verbatim` (review M5).

    `a2-paragraphs.{json,txt}` are committed artefacts, and 269 of their rows carried 200
    verbatim characters of GOST / Wikipedia paragraphs. The same branch's `.gitignore` forbids
    exactly that for the spot-check JSONL ("embed VERBATIM corpus spans … NFR-1 / OI-15"), and
    the pilot report §7 applies the rule to its own files. `file` + `span` re-derive the text on
    this host, so a reviewer standing here loses nothing; a hash still answers "is this the same
    paragraph as that one?".
    """
    if verbatim:
        return {"text": body[:200]}
    return {
        "text_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()[:12],
        "text_len": len(body),
    }


def parse_active(spec: str) -> frozenset[str]:
    """`"en,ru,zh"` -> `frozenset({"en","ru","zh"})`, refusing a code the registry does not know
    (`active()` raises the same way — a typo must not silently mean "a smaller active set")."""
    from km.common.lang import KNOWN

    codes = [part.strip() for part in spec.split(",") if part.strip()]
    unknown = sorted(set(codes) - set(KNOWN))
    if unknown:
        raise ValueError(f"unknown language code(s): {unknown}")
    return frozenset(codes)


def classify_transition(
    old: str,
    new: str,
    raw: str,
    conf: float,
    length: int,
    *,
    inherited: bool = False,
    han_letters: int = 0,
    han_share: float = 0.0,
    other_share: float = 0.0,
    min_conf: float = 0.5,
    r3_max_chars: int = 30,
) -> str:
    """Classify ONE paragraph's old-active -> new-active label change (T-5).

    Returns `"unchanged"`, `"expected_r3"` (class (i)), `"expected_smoothing"` (class (ii)),
    `"halt_ja_ko"` (the BL-1 hazard, exit 3) or `"unexpected"` (exit 1).

    WHY these are the only expected classes: `active` reaches the rule at exactly ONE point —
    R3's junk bar (`langdetect._predict_label_full`, `raw not in active and not long_enough`).
    So activation can only promote a CONFIDENT paragraph whose raw label is the newly active
    code and whose normalized length is under `foreign_min_chars`, plus whatever the smoothing
    pass then inherits from those. Anything else means the on-switch moved a rule the plan did
    not predict, and the leg fails rather than explaining it afterwards.

    HALT (review-fold M-2), stated exactly as implemented:

    * door 1 — a paragraph whose RAW label is `ja`/`ko` ending as `zh`. UNCONDITIONAL: raw
      ja/ko is the hazard the rule exists for, minted or inherited.
    * doors 2 and 3 — R5a's kana/OTHER-to-Han ratio and R5b's absolute Han-letter floor. These
      are LAUNDERING tests and apply to the set E8's own leg applies them to (`paragraphs.py`
      C5/BL-1): a MINTED relabel, i.e. `not inherited and raw != new`. Applying the 40-letter
      floor to a paragraph lid.176 itself called `zh` would halt on every member of class (i) —
      the short-line class the T-5 substrate exists to exercise — and applying it to inherited
      labels would halt on every letterless line that smooths to `zh`, i.e. on class (ii).
      DEVIATION from M-2's literal "AND (…)" wording, recorded for the reviewer.
    """
    from km.common.lang import HAN_OTHER_VETO_RATIO, LAUNDER_MIN_SCRIPT_CHARS

    if new == old:
        return "unchanged"
    if new == "zh":
        if raw in ("ja", "ko"):
            return "halt_ja_ko"
        if not inherited and raw != new:
            if other_share > HAN_OTHER_VETO_RATIO * han_share:
                return "halt_ja_ko"
            if han_letters < LAUNDER_MIN_SCRIPT_CHARS:
                return "halt_ja_ko"
    if inherited and new == "zh":
        return "expected_smoothing"  # class (ii), M-3: the OLD label is the neighbour's
    if (
        not inherited
        and new == "zh"
        and old == "und"
        and raw == "zh"
        and conf >= min_conf
        and length < r3_max_chars
    ):
        return "expected_r3"  # class (i): R3's bar, and nothing else, moved
    return "unexpected"


def corpus_class(klass: str, *, is_corpus: bool) -> str:
    """Apply binding amendment M-2's SUBSTRATE rule to a transition class (review M-1).

    The two expected classes — (i) `expected_r3`, the short confident zh paragraph R3's bar used
    to demote, and (ii) `expected_smoothing`, the neighbour-inherited zh — are the promotion
    working, and they are what the committed `--extra-dir` fixtures exist to exercise. On the
    CORPUS substrate the pre-registered expectation is `und -> zh == 0`: the corpus holds no
    Chinese prose, so a promotion there is a FINDING for the orchestrator to read row by row,
    not an auto-PASS. `halt_ja_ko` and `unexpected` already fail (3 / 1) on either substrate.
    """
    if is_corpus and klass in ("expected_r3", "expected_smoothing"):
        return "corpus_unexpected"
    return klass


def _legacy_label(model, text, min_conf=0.5, foreign_min_chars=30):
    """FROZEN copy of the pre-E8 rule (src/km/ingest/langdetect.py:164-183 at b25e4bd6)."""
    normalized = " ".join(text.split())
    labels, probs = model.predict(normalized, k=1)
    if not labels:
        return "und", 0.0
    raw = labels[0].removeprefix("__label__")
    conf = float(probs[0])
    if conf < min_conf:
        return "und", conf
    if raw in ("en", "ru"):
        return raw, conf
    if len(normalized) >= foreign_min_chars:
        return "foreign", conf
    return "und", conf


def run_on_switch(args) -> int:
    """T-5 (E9 B1 leg 1): the paragraph rule under the OLD active set vs the NEW one.

    Filesystem only — canon + the committed synthetic fixtures + `models/lid.176.bin`. Both
    passes run the DEPLOYED R1-R6 rule and the DEPLOYED smoothing pass; the ONLY difference is
    the `active` frozenset, which is the whole point: this leg isolates the LABEL change of the
    on-switch, as T-2b isolates the TRIGGER change.

    Exit 3 = HALT (a ja/ko-bearing paragraph relabelled `zh`), 1 = an unexpected transition, a
    `und -> zh` promotion on a CORPUS file (amendment M-2: the corpus expectation is 0), or an
    unexplained document-label change; 0 = the two pre-registered classes on `--extra-dir`
    fixtures only.
    """
    from km.common.lang import (
        HAN_OTHER_VETO_RATIO,
        LAUNDER_MIN_SCRIPT_CHARS,
        Script,
        script_of,
        script_shares,
    )
    from km.ingest.langdetect import label_text, stage_params
    from lang_identity import load_km_toml

    old_active = parse_active(args.old_active)
    new_active = parse_active(args.new_active)
    # Both legs run the DEPLOYED pass (`label_text`) under the DEPLOYED km.toml; only `active` differs.
    cfg = load_km_toml()

    canon_files = sorted(Path(args.canon_dir).glob("*.txt"))
    if args.limit:
        canon_files = canon_files[: args.limit]
    extra_dir = getattr(args, "extra_dir", None)
    extra_files = sorted(Path(extra_dir).glob("*.txt")) if extra_dir else []
    corpus_paths = {p.resolve() for p in canon_files}
    files = canon_files + extra_files

    def label(text: str, active: frozenset[str]):
        return label_text(text, cfg, params=stage_params(cfg)._replace(active=active))

    total = 0
    changed: list[dict] = []
    halts: list[dict] = []
    unexpected: list[dict] = []
    by_class: Counter[str] = Counter()
    corpus_findings: list[dict] = []
    transitions: Counter[str] = Counter()
    doc_changes: list[dict] = []

    for path in files:
        is_corpus = path.resolve() in corpus_paths
        text = path.read_text(encoding="utf-8")
        old_result, new_result = label(text, old_active), label(text, new_active)
        old_paras, new_paras = old_result.labels, new_result.labels
        assert len(old_paras) == len(new_paras), path.name  # same splitter, same paragraphs
        file_expected = 0
        file_other = 0
        for old_p, new_p in zip(old_paras, new_paras, strict=True):
            total += 1
            if old_p.label == new_p.label:
                continue
            body = text[new_p.span[0] : new_p.span[1]]
            normalized = " ".join(body.split())
            shares = script_shares(normalized)
            han_letters = sum(
                1 for ch in normalized if ch.isalpha() and script_of(ch) is Script.HAN
            )
            klass = corpus_class(
                classify_transition(
                    old_p.label,
                    new_p.label,
                    new_p.raw,
                    new_p.conf,
                    len(normalized),
                    inherited=new_p.inherited,
                    han_letters=han_letters,
                    han_share=shares.get(Script.HAN, 0.0),
                    other_share=shares.get(Script.OTHER, 0.0),
                ),
                is_corpus=is_corpus,
            )
            row = {
                "file": path.name,
                "is_corpus": is_corpus,
                "span": list(new_p.span),
                "old": old_p.label,
                "new": new_p.label,
                "raw": new_p.raw,
                "conf": new_p.conf,
                "inherited": new_p.inherited,
                "norm_len": len(normalized),
                "han_letters": han_letters,
                "char_shares": {k.value: round(v, 3) for k, v in shares.items()},
                "class": klass,
                **text_field(body, verbatim=args.verbatim),
            }
            changed.append(row)
            by_class[klass] += 1
            transitions[
                f"{old_p.label}->{new_p.label}" + (" (inherited)" if new_p.inherited else "")
            ] += 1
            if klass == "halt_ja_ko":
                halts.append(row)
                file_other += 1
            elif klass == "corpus_unexpected":
                corpus_findings.append(row)
                unexpected.append(row)
                file_other += 1
            elif klass == "unexpected":
                unexpected.append(row)
                file_other += 1
            else:
                file_expected += 1
        # M-3: the document label takes NO `active` — it votes over every confident code — so the
        # document label cannot move BECAUSE of the flip; it can only move because a paragraph
        # label under it did.
        #
        # The pre-registered expectation is 0 on the CORPUS substrate (it holds no Chinese
        # prose, so no paragraph under a canon file changes and no document label can). It is
        # NOT 0 on `--extra-dir`: a fixture whose paragraphs are ALL short Chinese lines has
        # every one of them promoted by class (i), so its document label moves `und -> zh` by
        # construction — that is the promotion working, and gating on it would fail the leg on
        # the very substrate the halt rule needs. So a doc change is EXPLAINED (reported, not
        # gated) only when the file's own paragraph changes were all expected AND the new
        # document label is the newly activated one; anything else is a real change and FAILS.
        was, now = old_result.language, new_result.language
        if was != now:
            # M-1: only an `--extra-dir` fixture may explain its own document-label change;
            # a CORPUS document whose label moves to the newly activated code is a finding.
            explained = (
                not is_corpus
                and file_expected > 0
                and file_other == 0
                and now in (new_active - old_active)
            )
            doc_changes.append({"file": path.name, "was": was, "now": now, "explained": explained})

    ja_ko_to_zh = len(halts)
    print(f"T5  active sets           : old={sorted(old_active)} new={sorted(new_active)}")
    print(f"T5  files                 : {len(canon_files)} canon + {len(extra_files)} extra")
    print(f"T5  paragraphs            : {total}")
    print(f"T5  label_changes         : {len(changed)}   {dict(by_class.most_common())}")
    print(f"T5  ja_ko_to_zh           : {ja_ko_to_zh}   (HALT if != 0)")
    print(f"T5  corpus_und_to_zh      : {len(corpus_findings)}   (FAIL if != 0)")
    unexplained_docs = [d for d in doc_changes if not d["explained"]]
    print(
        f"T5  doc_label_changes     : {len(doc_changes)} "
        f"({len(unexplained_docs)} unexplained — the gated count)"
    )
    print(f"T5  changes_by_transition : {dict(transitions.most_common(20))}")
    print(
        f"T5  halt constants        : HAN_OTHER_VETO_RATIO={HAN_OTHER_VETO_RATIO} "
        f"LAUNDER_MIN_SCRIPT_CHARS={LAUNDER_MIN_SCRIPT_CHARS}"
    )
    if args.itemise_changed:
        for row in changed:
            print("  CHANGED", json.dumps(row, ensure_ascii=False))
    for row in halts:
        print("  HALT", json.dumps(row, ensure_ascii=False))
    for row in unexpected:
        print("  UNEXPECTED", json.dumps(row, ensure_ascii=False))
    for row in corpus_findings:
        print("  CORPUS-UND-TO-ZH", json.dumps(row, ensure_ascii=False))
    for row in doc_changes:
        print("  DOC", json.dumps(row, ensure_ascii=False))
    # M-3, re-ingest-time effect, named so a reader does not have to find it: `page_language` /
    # `ocr_page_langs` / `gate_a_lang` DO key on `active`, so a zh OCR page now VOTES and can
    # raise OCR_LANG_MISMATCH. That is correct for a zh document and moves ZERO live rows
    # without a re-ingest — no stored page label is recomputed by activating a language.
    print(
        "T5  note                  : page_language/ocr_page_langs/gate_a_lang key on `active`; "
        "a zh OCR page now votes and can raise OCR_LANG_MISMATCH at RE-INGEST time (0 live rows)"
    )
    if args.json_out:
        args.json_out.write_text(
            json.dumps(
                {
                    "mode": "on-switch",
                    "old_active": sorted(old_active),
                    "new_active": sorted(new_active),
                    "canon_files": len(canon_files),
                    "extra_files": len(extra_files),
                    "paragraphs": total,
                    "label_changes": changed,
                    "by_class": dict(by_class),
                    "transitions": dict(transitions),
                    "ja_ko_to_zh": ja_ko_to_zh,
                    "corpus_und_to_zh": len(corpus_findings),
                    "doc_changes": doc_changes,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    if halts:
        print(f"VERDICT: HALT — {len(halts)} ja/ko-bearing paragraph(s) relabelled zh (BL-1)")
        return 3
    if unexpected or unexplained_docs:
        print(
            f"VERDICT: FAIL — {len(unexpected)} unexpected transition(s) "
            f"({len(corpus_findings)} of them `und -> zh` on a CORPUS file, where the "
            f"pre-registered expectation is 0), "
            f"{len(unexplained_docs)} unexplained document-label change(s)"
        )
        return 1
    print("VERDICT: PASS")
    return 0


def run(args) -> int:
    if getattr(args, "old_active", None) or getattr(args, "new_active", None):
        if not (getattr(args, "old_active", None) and getattr(args, "new_active", None)):
            print("FAIL: --old-active and --new-active must be given together")
            return 2
        return run_on_switch(args)
    return run_e8_identity(args)


def run_e8_identity(args) -> int:
    from km.common.lang import (
        FASTTEXT_SCRIPTS,
        HAN_OTHER_VETO_RATIO,
        LAUNDER_MIN_SCRIPT_CHARS,
        Script,
        script_of,
        script_shares,
        script_unit_shares,
    )
    from km.common.lang import smoothing_min_letters as cfg_smoothing_min_letters
    from km.ingest.langdetect import _get_model, label_text
    from lang_identity import load_km_toml

    # The leg runs the DEPLOYED pass (`label_text`) under the DEPLOYED km.toml, not the module defaults:
    # a demonstration must not be a reading about a configuration nothing runs (review m3).
    cfg = load_km_toml()
    min_letters = cfg_smoothing_min_letters(cfg)

    def snippet(body: str) -> dict:
        return text_field(body, verbatim=args.verbatim)

    model = _get_model()
    files = sorted(args.canon_dir.glob("*.txt"))
    if args.limit:
        files = files[: args.limit]
    stored = json.loads(args.doc_langs.read_text()) if args.doc_langs else {}

    confident_flips: list[dict] = []
    incredible_legacy: list[dict] = []  # C1a
    foreign_to: Counter[str] = Counter()
    foreign_minted: Counter[str] = Counter()  # C3, the criterion half
    foreign_inherited: Counter[str] = Counter()  # C3, reported separately
    demoted: list[dict] = []
    smoothing_only = 0  # C4a
    laundered: list[dict] = []
    transitions: Counter[str] = Counter()
    doc_changes: list[dict] = []
    residual_und = 0
    total = 0
    # C7 (review M4): LETTERLESS paragraphs — fewer than `smoothing_min_letters` letters, so
    # `smooth_paragraph_labels`'s script-compatibility guard accepts ANY neighbour's label —
    # that came out of the pass with an inherited one. These are the table rows, bracket
    # numbers and headings whose chunks vote a first-class code after the re-ingest and whose
    # claims therefore leave the `und` abstention cell for a gold-gated one: advisory where the
    # cell fails, CANONICAL where it is lit. That is the ruling's intent (a weak paragraph takes
    # its neighbours' language) and no behaviour changes here — but the delta enters an
    # UNREPEATABLE measurement (D-IMPL-191), so it is MEASURED on every run rather than argued
    # about afterwards. Reviewer's pre-reset live reading: 1,185 advisory claims on 153
    # letterless `und` chunks in claim-eligible types, 46 of them in the LIT (techdoc, en) cell.
    inherited_letterless: Counter[str] = Counter()
    letterless_total = 0

    def _own_script_present(raw: str, body: str) -> bool:
        """R4's test, re-implemented here so the leg checks the PROPERTY independently of the
        implementation it is auditing."""
        shares = script_shares(body)
        return any(shares.get(s, 0.0) > 0.0 for s in FASTTEXT_SCRIPTS.get(raw, frozenset()))

    for path in files:
        text = path.read_text(encoding="utf-8")
        result = label_text(text, cfg)
        new = result.labels
        for p in new:
            total += 1
            body = text[p.span[0] : p.span[1]]
            old = "und" if p.structural else _legacy_label(model, body)[0]
            transitions[f"{old}->{p.label}"] += 1
            if p.label == "und":
                residual_und += 1
            if not p.structural and sum(1 for ch in body if ch.isalpha()) < min_letters:
                letterless_total += 1
                if p.inherited:
                    inherited_letterless[p.label] += 1
            if old in ("en", "ru") and p.label != old:
                # C1 vs C1a: a legacy en/ru label whose OWN SCRIPT IS ABSENT is not a flip, it is
                # an R4 correction — the label was never credible. Investigation A measured 19
                # ru-on-Latin and 15 en-on-Greek of these; counting them as flips would STOP the
                # predicted run (Fable review M3). The zero-own-script property is asserted on
                # every C1a row, so the exemption is checked, never assumed.
                row = {
                    "file": path.name,
                    "span": list(p.span),
                    "old": old,
                    "new": p.label,
                    "raw": p.raw,
                    "conf": p.conf,
                    "script_shares": {k.value: round(v, 3) for k, v in script_shares(body).items()},
                    **snippet(body),
                }
                if _own_script_present(old, body):
                    confident_flips.append(row)
                else:
                    incredible_legacy.append(row)
            if old == "foreign":
                # C3 counts two DIFFERENT things and the criterion is only about the first
                # (orchestrator ruling, session 64). MINTED = the R1-R6 rule's own output on a
                # paragraph the pre-E8 rule called `foreign`; INHERITED = the paragraph was
                # demoted to WEAK (R2/R4) and the SMOOTHING pass filled it from a neighbour.
                # The first run reported `foreign -> en 47 / ru 1` as if the rule had minted a
                # first-class label from a foreign paragraph; all 48 were inherited (33 with a
                # `ja` raw label — the R4 credibility demotions the plan predicted).
                foreign_to[p.label] += 1
                (foreign_inherited if p.inherited else foreign_minted)[p.label] += 1
            # C4: EVERY R4 demotion, not only the ones whose FINAL label is `und`. A paragraph
            # lid.176 called `ja` on Latin text is demoted to WEAK and then smoothed to `en`
            # (the 20x BITWIG heading) — the Rev-3 draft's `p.label == "und"` condition missed
            # exactly that, the commonest case (Fable review M3).
            # "R4 fired" stated exactly: the paragraph reached R4 (passed R1-R3) and failed it.
            normalized = " ".join(body.split())
            if (
                not p.structural
                and p.conf >= 0.5  # R1 passed
                and p.raw in FASTTEXT_SCRIPTS  # R2 passed
                and (p.raw in ("en", "ru") or len(normalized) >= 30)  # R3 passed
                and not _own_script_present(p.raw, body)  # R4 FAILED
            ):
                demoted.append(
                    {
                        "file": path.name,
                        "span": list(p.span),
                        "raw": p.raw,
                        "conf": p.conf,
                        "final": p.label,
                        "inherited": p.inherited,
                        "own_scripts": sorted(s.value for s in FASTTEXT_SCRIPTS.get(p.raw, ())),
                        "script_shares": {
                            k.value: round(v, 3) for k, v in script_shares(body).items()
                        },
                        **snippet(body),
                    }
                )
            # C4a: WEAK under BOTH rules; any difference is the smoothing pass, not the rule.
            if old == "und" and p.label != "und" and p.inherited:
                smoothing_only += 1
            if p.raw and p.label != p.raw and not p.inherited and p.label != "und":
                laundered.append(
                    {
                        "file": path.name,
                        "span": list(p.span),
                        "raw": p.raw,
                        "new": p.label,
                        "unit_shares": {
                            k.value: round(v, 3) for k, v in script_unit_shares(body).items()
                        },
                        # CHARACTER shares too: `script_unit_shares` drops Script.OTHER by
                        # construction, so kana/hangul are invisible in the unit view and the
                        # BL-1 guard below cannot be built on it.
                        "char_shares": {
                            k.value: round(v, 3) for k, v in script_shares(body).items()
                        },
                        # R5b's input, recorded so the guard below tests the FLOOR as an output
                        # property rather than trusting the rule that produced the row.
                        "script_letters": {
                            sc.value: sum(
                                1
                                for ch in " ".join(body.split())
                                if ch.isalpha() and script_of(ch) is sc
                            )
                            for sc in (Script.HAN, Script.ARABIC)
                        },
                        **snippet(body),
                    }
                )
        if stored:
            sha = path.stem
            was = stored.get(sha)
            now = result.language
            # `foreign` was the pre-E8 spelling of "some other language" — for the 7 German
            # documents `foreign` and `de` are the SAME answer and must not count as a change.
            if (
                was is not None
                and was != now
                and not (was == "foreign" and now not in ("en", "ru", "mixed", "und"))
            ):
                doc_changes.append({"file": path.name, "was": was, "now": now})

    print(f"files                     : {len(files)}")
    print(f"paragraphs                : {total}")
    print(f"C1  confident_flips       : {len(confident_flips)}   (HARD STOP if != 0)")
    print(f"C1a legacy_incredible     : {len(incredible_legacy)}   (R4 corrections, expected ~34)")
    print(
        f"C2  doc_label_changes     : {len(doc_changes)}"
        if stored
        else "C2  doc_label_changes     : SKIPPED (--doc-langs not given)"
    )
    print(f"C3  foreign_minted_to     : {dict(foreign_minted.most_common())}   (the criterion)")
    print(f"C3a foreign_inherited_to  : {dict(foreign_inherited.most_common())}   (smoothing fill)")
    print(f"    foreign_resolved_to   : {dict(foreign_to.most_common())}   (both, as before)")
    print(f"C4  credibility_demotions : {len(demoted)}")
    print(f"C4a smoothing_only        : {smoothing_only}")
    print(f"C5  laundering_relabels   : {len(laundered)}")
    print(f"C6  residual_und          : {residual_und}")
    print(
        f"C7  inherited_letterless  : {sum(inherited_letterless.values())}"
        f" of {letterless_total} letterless (< {min_letters} letters)"
        f"   {dict(inherited_letterless.most_common())}"
    )
    print(f"    transitions           : {dict(transitions.most_common(20))}")
    for row in confident_flips:
        print("  FLIP", json.dumps(row, ensure_ascii=False))
    for row in incredible_legacy:
        # The exemption is CHECKED, not asserted in prose: every C1a row must have zero share of
        # its old label's own script, or it is a real flip hiding in the exempt bucket. Checked
        # against the RECORDED shares (the row carries only a hash of its text by default —
        # do not re-derive the property from a snippet).
        assert not any(
            row["script_shares"].get(s.value, 0.0) > 0.0
            for s in FASTTEXT_SCRIPTS.get(row["old"], frozenset())
        ), row
        print("  C1a-CORRECTION", json.dumps(row, ensure_ascii=False))
    for row in demoted:
        print("  DEMOTED", json.dumps(row, ensure_ascii=False))
    for row in laundered:
        print("  RELABEL", json.dumps(row, ensure_ascii=False))
    for row in doc_changes:
        print("  DOC", json.dumps(row, ensure_ascii=False))

    # The BL-1 hazard detector, extended to the door the first run found (orchestrator ruling).
    # Keying on a `ja`/`ko` RAW label misses the whole stopped class, whose raw label is `en`;
    # the CHARACTER-level kana test is what actually says "this Han is Japanese or Korean". Same
    # test and same constant as the rule's R5a veto, re-implemented here so the leg audits the
    # property rather than trusting the implementation.
    ja_launders = [
        r
        for r in laundered
        if r["new"] == "zh"
        and (
            r["raw"] in ("ja", "ko")
            or r["char_shares"].get(Script.OTHER.value, 0.0)
            > HAN_OTHER_VETO_RATIO * r["char_shares"].get(Script.HAN.value, 0.0)
            # R5b: a Han run under the floor is a title or a citation fragment. The 10 rows the
            # second run stopped on were kanji-only (invisible to the kana test) at 11-15 Han
            # letters, so the guard needs the floor as well as the ratio.
            or r["script_letters"].get(Script.HAN.value, 0) < LAUNDER_MIN_SCRIPT_CHARS
        )
    ]
    ok = (
        not confident_flips
        and not doc_changes
        and not ja_launders
        and foreign_minted.get("de", 0) >= 1700
        # C3's criterion is "the RULE minted no first-class label from a `foreign` paragraph".
        # An INHERITED en/ru is the smoothing pass doing its job on a paragraph R2/R4 demoted,
        # and is reported (C3a) rather than gated.
        and not (foreign_minted.get("en", 0) or foreign_minted.get("ru", 0))
    )
    if ja_launders:
        print(f"FAIL: {len(ja_launders)} Han relabel(s) on kana/hangul-bearing text — BL-1 hazard")
        for row in ja_launders:
            print("  BL1", json.dumps(row, ensure_ascii=False))
    if args.json_out:
        args.json_out.write_text(
            json.dumps(
                {
                    "files": len(files),
                    "paragraphs": total,
                    "confident_flips": confident_flips,
                    "legacy_incredible": incredible_legacy,
                    "doc_changes": doc_changes,
                    "foreign_resolved_to": dict(foreign_to),
                    "foreign_minted_to": dict(foreign_minted),
                    "foreign_inherited_to": dict(foreign_inherited),
                    "demoted": demoted,
                    "smoothing_only": smoothing_only,
                    "laundered": laundered,
                    "residual_und": residual_und,
                    "smoothing_min_letters": min_letters,
                    "letterless_paragraphs": letterless_total,
                    "inherited_letterless_to": dict(inherited_letterless),
                    "transitions": dict(transitions),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    print("VERDICT: PASS" if ok else "VERDICT: FAIL")
    return 0 if ok else 1
