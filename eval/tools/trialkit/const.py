"""Every number, name and pin of CARD-TRIAL the kit reads, in ONE place (a card revision is a change here only).

The card is /home/user/km-runs/s147/trial/CARD-TRIAL-r1.txt (outside every checkout; r0's Fable FULL review failed on
three MAJORs, folded at r1; r1's scoped re-review PASSED, D-1954, its lesser findings folded; the kit's code review
folds are D-1966 and D-1970). A section reference follows each constant. Where the card leaves a choice to the builder
the choice is a NAMED constant below (``CHOICE_*``), printed on DRAW-T.out, and listed for the controller.
"""

from __future__ import annotations

from pathlib import Path

# ------------------------------------------------------------------------------------------------ the card itself
CARD_PATH = Path("/home/user/km-runs/s147/trial/CARD-TRIAL-r1.txt")
CARD_SHA256 = "6c4dc4f9dfbbe9c61a2331ac3ff6d9135729ce4cc726d6976370d7df821f2f3d"
CARD_REV = "r1"
#: the fold ledger of r1 (its section E, K-1 .. K-12, is what this kit implements beyond the review's B.1-B.3)
FOLD_LEDGER_PATH = Path("/home/user/km-runs/s147/trial/FOLD-LEDGER-TRIAL-r1.txt")
FOLD_LEDGER_SHA256 = "dff45185c59bdfac2c353ac28ed85bfee56850a1a1cd0e639e23b6b4c648e2e4"
#: the card's FULL review (FAIL on 3 MAJOR, folded into this kit: B.1 the meter port, B.2 the sweep's stem rule, B.3
#: the checklist-way plant pairs; C.1-C.7 as listed where they apply)
REVIEW_PATH = Path("/home/user/km-runs/s147/trial/REVIEW-CARD-TRIAL-r0.txt")
REVIEW_SHA256 = "2013fad718a920b8cef2ee9e7e5869ccad1b7ba479b6e8243657d7e23821c998"

# ------------------------------------------------------------------------------------------------ the run root (2.6)
#: text-bearing outputs only under RUN_ROOT/local-only/ (LANE.09); counts files beside them
RUN_ROOT = Path("/home/user/km-runs/s147/trial")

# ------------------------------------------------------------------------------------------------ the store (2.3)
K0_DB = "km_clone_s147_k0"
#: the capture copy B1 restores from the K0 dump (3.2: ITEM-AUDIT.out is printed there too)
CAPTURE_COPY_DB = "km_clone_s147_b1cap"
STORES = (K0_DB, CAPTURE_COPY_DB)
K0_IDENTITY = Path("/home/user/km-runs/s147/k0/K0-CLONE-IDENTITY-km_clone_s147_k0.txt")
K0_IDENTITY_SHA256 = "ed6671268f30650a"  # first 16 hex (card 2.3: "sha256 ed667126...")
STATEMENT_TIMEOUT = "60s"

# ------------------------------------------------------------------------------------------------ the kept trees (2.3)
KEEP = Path("/home/user/km-runs/s147/keep")
DERIVED_ROOT = KEEP / "derived-2026-12-10" / "local-only"
DERIVED_MANIFEST = KEEP / "derived-2026-12-10" / "DERIVED-MANIFEST.sha256"
DERIVED_MANIFEST_SHA256 = "8e2b7d60034825134d38ef95a96c889e445534d56899aa52238dc4d79755adf1"
DERIVED_MANIFEST_FILES = 9591
RAW_MANIFEST = KEEP / "raw-2026-12-10" / "RAW-MANIFEST.sha256"
RAW_MANIFEST_SHA256 = "ed94bebc484f0ac835b69995f1329bb5bc557171fd7e7620236104f3de6d5ab8"
RAW_MANIFEST_FILES = 1072

# ------------------------------------------------------------------------------------------------ the frame (2.2, 2.3)
#: the first-class set as deployed (km.toml first_class at the pin 27a8fa8d1, line 644; R-142-249; R-147-69); the
#: cell order is the draw's processing order
CELLS = ("en", "ru", "zh", "fa")
CLASSES = ("entity", "broad")
PER_CLASS = 15
#: the live manifest (a frame document has a manifest row: not quarantined, not a deploy marker, not an e-mail child)
CORPUS_MANIFEST_REL = "eval/real/corpus/manifest.json"
#: review C.1 (a): the planted bucket-D world (150 rows) and the synthetic-t4 rows (23) are LEFT OUT of the SEED frame
#: (the sweep still reads every canon file; the audit prints the gold entries in such documents)
SYNTHETIC_BUCKETS = frozenset({"D", "T4"})
#: code review n-1, CONTROLLER DECISION D-1970: the manifest rows flagged ``"synthetic": true`` (bucket S142S: 36
#: synthetic e-mails, 17 project-written ru files) are LEFT OUT of the seed frame too (the pack reads answer
#: completeness on real documents); the sweep still reads them, and the audit counts them with the planted rows
SYNTHETIC_FLAG = "synthetic"
#: the draw's file inputs whose sha256 the draw manifest records (n-3): a later edit names itself at redraw-check
#: and item-audit (Q3 NO READING naming the input) instead of an unexplained keys difference
DRAW_INPUT_FILES = {
    "corpus_manifest": CORPUS_MANIFEST_REL,
    "family_map": "eval/packs/retrieval-silver/family-map-v1.1.json",
}

# ------------------------------------------------------------------------------------------------ the draw (2.3)
ORDER_SALT = "trial-t-v1"
#: positions (1-based) of every cell's order drawn from the B' sub-frame (OD-3, the author's proposal)
BPRIME_SLOTS = frozenset({1, 4, 7, 10})
BPRIME_LIST = Path("/home/user/km-runs/s147/draw/local-only/BPRIME-SHAPED.sha256list")
BPRIME_SHA256 = "9c4756cee8777d60b51af9a9b50a7077a94f78b19b99c3dba3956e5c1ade8d35"
#: staged seeds a cell: 2k for the entity class (acceptance ASSUMED 0.6), k + 2 for the broad class (0.847 on record)
OVERDRAW = {"entity": ("mul", 2), "broad": ("add", 2)}
#: an entity seed's document is eligible when at least this many of its chunks survive the seed-quality classes
ENTITY_MIN_CHUNKS = 6
#: the entity seed's byte cap (7.3: "entity 24 KB ... a seed"), UTF-8 bytes of its passages' text
ENTITY_SEED_BYTES = 24_000
#: the broad seeds' neighbour rule (seedq / claimvalue.draw stratum R, unchanged numbers)
NEIGHBOURS = 30
NEIGHBOUR_COS = 0.7

#: THE EXCLUDED PACK (2.3): the S1 document-seeded pack and its draw (run-r4 in the main checkout, git-ignored texts)
S1_RUN = "eval/reports/session-145/lanes/s145-oi791/run-r4"
S1_PACK_SHA256 = "86c7f8de23bc87509e68479eaf43801855c842f6c405970f0c922dbb59cccb49"
S1_DRAW_KEYS_SHA256 = "446eade3da45829ebe168209e45f92be71ce3d62e530585f2cb9f4c4aaceac51"

#: tables the draw may read (Q11); every other km table named in an executed statement refuses
DRAW_TABLES = frozenset({"documents", "chunks"})
#: tables the card forbids by name (Q11 prints them as "none")
ENTITY_STORE_TABLES = frozenset(
    {
        "entities", "entity_mentions", "claims", "pages", "tensions", "relations", "retrieval_traces",
        "answers", "conversations", "conversation_sources", "attributes", "claim_rows",
    }
)  # fmt: skip

#: review C.2 (iii): an in-draw slot whose B' sub-frame cell is exhausted takes the next seed of the whole-frame order
#: (counted on DRAW-T.out)
BPRIME_FALLBACK = True

# THE BUILDER'S CHOICES (the card leaves them open; each printed on DRAW-T.out; listed for the controller)
#: a broad seed's neighbour passages are read from frame documents only (2.2: evidence in en/ru/zh/fa documents)
CHOICE_NEIGHBOURS_IN_FRAME = True
#: the 30-neighbour read is EXACT (index scans off inside the read-only transaction) with a chunk-id tie-break, so a
#: re-run on a restored copy (whose HNSW graph is rebuilt) reads the same neighbours (Q3)
CHOICE_EXACT_NEIGHBOURS = True
#: one document may seed both an entity and a broad question (the classes draw independently)
CHOICE_DOC_IN_BOTH_CLASSES = True
#: a B' document is also in its cell's whole-frame stream (2.3 "the other positions from the whole frame")
CHOICE_BPRIME_IN_WHOLE_STREAM = True
#: DUP-DRAW (a passage an earlier accepted seed holds) is read PER CELL, so every cell's order is prefix-stable (its
#: reserves stay M's first seeds whatever another cell's size); a passage may recur across cells (counted)
CHOICE_DUP_DRAW_PER_CELL = True
#: an S1-pack document is excluded as a SEED (its seed chunk's document); it may still be a neighbour passage
CHOICE_EXCLUDE_AS_SEED_ONLY = True
#: entity seeds apply DUP-SEED inside the document AND DUP-DRAW per cell: two copies of one document must not seed two
#: entity questions in one cell (review r1 L-12; the kit's r0 choice False was STRUCK by the controller, D-1954)
CHOICE_ENTITY_DUP_DRAW = True

# ------------------------------------------------------------------------------------------------ the seats (2.4, 2.8)
SHARD_BUDGET = 160_000  # 2.8: bytes a shard (render + prompt + rubric files)
UNIT_CAP = 80_000  # a unit over half the budget is isolated in its own shard (gradekit.shard_budget's rule)
AUTHOR_FACTS = (4, 10)  # 2.4: a checklist of 4 to 10 facts
SPELLINGS_MAX = 6  # 2.5: 1 to 6 terms
TERM_MIN_CHARS = 3  # 2.5: at least 3 normalised characters, 2 for Han
TERM_MIN_CHARS_HAN = 2
REFUSAL_CLASSES = (
    "no_named_thing", "one_passage_answers", "not_one_subject", "insufficient_facts", "copies_only",
    "no_broad_question", "boilerplate",
)  # fmt: skip
SHAPES = {
    "entity": ("properties", "everything", "list", "relations", "history"),
    "broad": ("comparison", "synthesis", "differences", "range", "change"),
}
SECOND_DISPOSITIONS = ("used", "not_the_thing", "no_new_fact")
FACT_DECISIONS = ("keep", "merge", "drop")
FACT_DROP_REASONS = (
    "not_the_thing",
    "not_a_fact_of_the_answer",
    "duplicate",
    "quote_does_not_carry_it",
)
QUESTION_DROP_REASONS = ("needs_rewrite", "not_one_subject", "one_passage_answers", "under_floor")
#: the canary wave W-1: the first seed of each cell, one shard a class
CANARY_PER_CELL = 1
#: W-3: in each cell the first k + 1 accepted seeds go to SECOND
SECOND_RESERVE = 1
#: the reconciler sees each evidence entry's quote with this much canon context each side (characters)
RECONCILE_CONTEXT = 300

# ------------------------------------------------------------------------------------------------ the sweep (2.5)
#: review B.2: Cyrillic and Arabic script reach the inflected forms of every listed spelling (the reference stem rule):
#: a token of STEM_MIN_TOKEN or more letters matches a text word that BEGINS with its stem and is at most STEM_EXTRA
#: letters longer than the token; the stem is the token less a final ending of STEM_ENDINGS_2 (the stem keeps
#: STEM_KEEP letters or more), else less a final letter of STEM_ENDINGS_1, else the token. Latin: the word, or the word
#: plus s, es or 's. Han: a substring.
STEM_MIN_TOKEN = 4
STEM_EXTRA = 3
STEM_KEEP = 3
STEM_ENDINGS_2 = ("ий", "ый", "ой", "ая", "яя", "ое", "ее", "ые", "ие", "ов", "ев", "ин")
STEM_ENDINGS_1 = ("а", "е", "и", "о", "у", "ы", "э", "ю", "я", "й", "ь")
LATIN_SUFFIXES = ("s", "es", "'s", "\u2019s")
SWEEP_SALT = "trial-t-sweep"
SWEEP_POOL_BYTES = 30_000
SWEEP_NONSELECTIVE_SHARE = 0.15
#: a window is the paragraph of a hit, clipped to this many characters around the hit when the paragraph is longer
SWEEP_WINDOW_CHARS = 2_400

# ------------------------------------------------------------------------------------------------ the verdict (2.7)
QUOTE_CHARS = (20, 600)  # Q6: normalised characters
#: review C.3: Q2's script check: at least this share of the question's letters is Latin
QUESTION_LATIN_SHARE = 0.9
CORE_FACTS = (4, 12)  # Q8
MAX_FACTS = 16  # Q8
ENTITY_MIN_PASSAGES = 2  # Q7
BROAD_MIN_FAMILIES = 3  # Q7
PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"

# ------------------------------------------------------------------------------------------------ the hand-off (3.1)
LIST_SALT = "trial-t-list"
ITEM_SALT = "trial-t-item"
#: lane A's capture-list contract, read with git show at s147-capture cdffd0151 (eval/tools/convask/capture.py :65-66)
LANE_A_COMMIT = "cdffd0151"
LANE_A_LABEL_RE = r"[a-z0-9][a-z0-9_:>.-]{0,39}"
LANE_A_UNIT_SEP = "|"
LANE_A_LIST_KEYS = ("item_id", "question", "class", "language_pair")
#: m-2: lane A's `run --items` splits its argument on "," (capture.py `set(a.items.split(","))`): canary-items.txt
#: is written comma-joined with no newline, so its text passes to --items as it stands
LANE_A_ITEMS_SPLIT = 'a.items.split(",")'
LANE_A_ITEMS_SEP = ","

# ------------------------------------------------------------------------------------------------ cost (7; review B.1)
APPROVED_TOTAL = 71_000_000  # R-147-39's top: the G-2 STOP compares against it (passed as an argument with its ruling)
APPROVED_RULING = "R-147-39"
MULTIPLES_ON_RECORD = (6.10, 13.55, 16.12)  # 7.1: readers at 160 KB / 580 KB / the whole S1 read
GRADING_READS = 1.24  # 5.1: one read + a 15 % agreement sample + 9 % canaries
#: the plants (5.4): the bar's planted gain and loss in points, the planted unsupported sentences
#: review B.1: the meter's roles, the void allowance inside every projection, the highest multiple on record a role
#: kind takes while nothing of it is read (ADMISSION only), the authoring share (7.3: 1.462 M text tokens x 12.75 x 1.15)
METER_ROLES = {
    "author": "author",
    "second": "author",
    "reconcile": "author",
    "grader-cited": "grader",
    "grader-paired": "grader",
}
VOID_ALLOWANCE = 1.15
UNREAD_MULTIPLE = {"author": 12.75, "grader": 16.12}
#: 7.3's planned authoring text in bytes by role (author 1,088 KB, second 1,900 KB, reconcile 760 KB; the 240 KB of
#: prompts and rubrics shared as 8 KB a dispatch: 9 author, 15 second, 6 reconcile dispatches)
AUTHORING_PLAN_BYTES = {
    "author": 1_088_000 + 72_000,
    "second": 1_900_000 + 120_000,
    "reconcile": 760_000 + 48_000,
}
AUTHORING_SHARE = round(3_988_000 / 3 * 1.10 * 12.75 * 1.15)
#: review r1 L-2: with no authoring seat read every seat takes 12.75, so the projection equals the share BY
#: CONSTRUCTION (both from AUTHORING_PLAN_BYTES; float sums may differ in the last place). The AUTHORING STOP reads
#: STOP only when the projection exceeds the share by MORE than this many tokens; a tie within it reads GO.
AUTHORING_TIE_TOKENS = 1
#: review B.3: the checklist way pairs each plant with OFF-2 (never with the OFF-1 answer it was made from)
PLANT_PARTNER = ("off", 2)
PLANT_POINTS = 5.0
PLANT_UNSUPPORTED = 10
PLANT_SEED = 147
