"""E9 B1 T-2 — the tsvector replay (leg `tsv-replay`).

What it answers: after migration 0040, WHICH live chunks index differently, and is that set
exactly the set the plan pre-registered?

Two runs, and the difference between them is the whole design:

* **T-2a** replays the live chunks under their LIVE (`en`/`ru`/`und`/…) labels. The only rows
  that may differ are the ones the ELSE-branch Han leg (O-5) newly indexes: a `und`/`mixed`/
  unmapped chunk whose text CARRIES Han. Review-fold M-1: "0 differing rows" rested on a stale
  count ("0/18 `und` chunks carry Han" — live `und` is ~1,594 and was never re-counted for
  Han), so the rule is `differing == expected`, with `expected` MEASURED and written to
  `--expected-out` BEFORE the trigger runs.
* **T-2b** recomputes each chunk's label under `active = en,ru,zh` and replays under THOSE
  labels. Both sides of T-2b use the recomputed label, so T-2b isolates the TRIGGER change
  exactly as T-5 isolates the LABEL change (m-6).

* **T-F5** (Farsi plan FA-1c.1, plan r2 A4) replays under the LIVE labels against migration
  0065 with the FROZEN 0040 expression as the baseline (:data:`TSV_0040_SQL`). The expected
  differing set is every `fa`-labelled chunk and every NULL-branch (`und`/`mixed`/unmapped)
  chunk carrying an Arabic-block code point (:func:`expected_tf5_set`, MUST differ), plus every
  bidi-mark-bearing chunk (:func:`tf5_mark_rows`) whose mark is GLUED into a token — measured on
  the target as `0040(text) <> 0040(km.strip_bidi(text))` — all written before the trigger runs.
  A mark row that is not glued must stay byte-identical and is counted as "mark present, not
  glued", never a FAIL (review r1: a whitespace-isolated or URL-embedded mark yields no lexeme). It runs on a lane DB with 0065
  applied THERE (refused otherwise), never on bare `km_test`. Rows come from the live read or,
  offline, from ``--rows-json``.

Safety, stated as mechanism rather than intention:

* the leg WRITES (a TEMP table carrying the real trigger), so it refuses any target DSN whose
  database is not `km_test` or a `km_test_<name>` lane DB — :func:`require_km_test`,
  unit-tested (widened from exactly `km_test` by Farsi plan r2 A4; `km` is still refused);
* the live `km` read is ONE bounded, index-backed statement with `SET LOCAL statement_timeout`
  and a `LIMIT` (OI-201), selecting no vector column;
* chunk TEXT is read from the canonical files on disk, not from the live database.

The live read excludes `kind = 'visual'` chunks (m-2): a visual chunk's indexed `text` is the
VLM CAPTION and its `char_start/char_end` is a placeholder span, so replaying the canon slice
under it would measure a string the index does not hold. Visual captions are outside the
expected-set derivation and are recorded as out of scope for T-2 rather than replayed wrongly.

KNOWN and NOT fixed here (m-6): a Han-bearing chunk labelled with a MAPPED non-first-class code
(`de`) takes 0039's ELSE branch and gets NO bigram leg — its Han indexes as one lexeme. It is
therefore NOT in the expected set, and the leg's job is to keep saying so rather than to hide it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CANON = Path("/srv/km/derived/canon")

#: The 0039 tsvector expression, FROZEN as SQL. It is restated here (rather than derived from
#: the deployed function) for the same reason Task 2's `_PRE_B1_SQL` is frozen: a comparison
#: against the thing under test is a tautology. Mirrors
#: `tests/integration/test_zh_fts_trigger.py::test_han_free_rows_are_byte_identical_to_0039`.
_OLD_TSV_SQL = (
    "SELECT (CASE WHEN km.lang_regconfig(:l) IS NULL "
    "  THEN to_tsvector('russian', :t) || to_tsvector('english', :t) "
    "  WHEN :l IN ('en','ru') THEN to_tsvector(km.lang_regconfig(:l), :t) "
    "  ELSE to_tsvector(km.lang_regconfig(:l), :t) || to_tsvector('english', :t) END)::text"
)

#: The 0040 tsvector expression, FROZEN as SQL: T-F5's baseline (Farsi plan r2 A4). `fa` is held
#: on the NULL branch it took under 0040 — 0065 maps fa -> simple, so calling km.lang_regconfig
#: for it would move the baseline with the change under test. Mirrors
#: migrations/0040_zh_fts.sql's km.chunks_tsv_update; do not "simplify" it.
_HAN_CLASS = (
    "[\\U00003400-\\U00004DBF\\U00004E00-\\U00009FFF\\U0000F900-\\U0000FAFF\\U00020000-\\U0002FA1F]"
)
TSV_0040_SQL = (
    "SELECT (CASE WHEN :l = 'zh' "
    "  THEN to_tsvector('simple', km.han_bigrams(:t)) || to_tsvector('english', :t) "
    "  WHEN (CASE WHEN :l = 'fa' THEN NULL ELSE km.lang_regconfig(:l) END) IS NULL "
    "  THEN to_tsvector('russian', :t) || to_tsvector('english', :t) "
    f"     || CASE WHEN :t ~ '{_HAN_CLASS}' "
    "        THEN to_tsvector('simple', km.han_bigrams(:t)) ELSE ''::tsvector END "
    "  WHEN :l IN ('en','ru') THEN to_tsvector(km.lang_regconfig(:l), :t) "
    "  ELSE to_tsvector(km.lang_regconfig(:l), :t) || to_tsvector('english', :t) END)::text"
)

#: The migration T-F5 measures; the replay refuses a target where it is not applied.
TF5_MIGRATION = "0065_fa_fts.sql"

#: The ONE live-`km` read (OI-201): index-backed on the documents PK / chunks FK, bounded by
#: LIMIT, no vector column, ordered so a partial run is reproducible.
_LIVE_ROWS_SQL = (
    "SELECT d.sha256, c.chunk_id::text AS chunk_id, c.char_start, c.char_end, c.language "
    "  FROM km.chunks c JOIN km.documents d USING (doc_id) "
    " WHERE d.status IN ('active', 'degraded') AND c.kind <> 'visual' "
    " ORDER BY d.sha256, c.char_start "
    " LIMIT :limit"
)


class DsnRefused(RuntimeError):
    """The target DSN does not name `km_test`. This leg writes; production is not a target."""


def _redact(dsn: str) -> str:
    parts = urlsplit(dsn)
    host = parts.hostname or ""
    return f"{parts.scheme}://…@{host}{parts.path}" if parts.scheme else "<unparseable dsn>"


#: `km_test` itself or a lane DB `km_test_<lowercase name>` (Farsi plan r2 A4). Never `km`.
_KM_TEST_NAME = re.compile(r"km_test(?:_[a-z0-9][a-z0-9_]*)?")


def require_km_test(dsn: str) -> str:
    """Return `dsn` if its database is `km_test` or `km_test_<name>`, else raise :class:`DsnRefused`.

    Substring tests ("/km_test" in dsn) accept `…/km_test_2` and a dsn whose PASSWORD contains
    the string; this parses the URL and compares the path. The message never carries credentials.
    """
    try:
        path = urlsplit(dsn).path
    except ValueError as exc:  # pragma: no cover - urlsplit is total on str in practice
        raise DsnRefused(f"unparseable DSN: {exc}") from exc
    database = path.lstrip("/")
    if not _KM_TEST_NAME.fullmatch(database):
        raise DsnRefused(
            f"refusing to run against database {database!r} ({_redact(dsn)}): "
            "tsv-replay CREATEs a temp table carrying the live trigger and runs on km_test or a "
            "km_test_<name> lane DB ONLY"
        )
    return dsn


def _carries_han(text: str) -> bool:
    from km.common.lang import Script, script_shares

    return script_shares(text).get(Script.HAN, 0.0) > 0.0


def _null_branch(label: str) -> bool:
    """True when `km.lang_regconfig(label)` is NULL — the trigger's ELSE-branch class.

    Mirrors the SQL map EXACTLY: `km.lang_regconfig` is generated from
    `km.common.lang.REGCONFIG_BY_CODE` (28 codes; `km health`'s `lang.registry_lockstep`
    asserts the two agree), so this reads the same dict rather than a second opinion about it.
    NULL for `und`, `mixed`, `zh`, `fa` and any code with no stemmer on this cluster. `zh` is
    regconfig-NULL too, but the trigger tests `NEW.language = 'zh'` FIRST, so a zh row never
    reaches this branch — callers test for zh before calling.
    """
    from km.common.lang import REGCONFIG_BY_CODE

    return REGCONFIG_BY_CODE.get(label) is None


def expected_t2b_set(rows) -> set[str]:
    """The PRE-REGISTERED differing set: chunk ids whose tsvector MUST change under 0040.

    `rows` is an iterable of `(chunk_id, label, text)`. A row is expected iff

    * its label is `zh` — it takes the new bigram+english branch whatever its characters are; or
    * its label maps to the NULL branch (`und`/`mixed`/unmapped) AND its text carries Han — the
      O-5 leg.

    Everything else is byte-identical by construction, including the m-6 case (`de` + Han).
    """
    expected: set[str] = set()
    for chunk_id, label, text in rows:
        if label == "zh" or (_null_branch(label) and _carries_han(text)):
            expected.add(str(chunk_id))
    return expected


def _carries_arabic_block(text: str) -> bool:
    """True iff `text` carries a code point of `km.common.fa_fold.ARABIC_BLOCKS` — the SAME test
    0065's ELSE branch makes (`t ~ '[\\U00000600-...]'`), not "carries an Arabic letter": an
    Arabic comma fires the leg too, and the leg's 'simple' lexemes of the row's other words then
    differ from the union's."""
    from km.common.fa_fold import ARABIC_BLOCKS

    return any(lo <= ord(c) <= hi for c in text for lo, hi in ARABIC_BLOCKS)


def _strip_bidi_set() -> frozenset[str]:
    """What 0065's km.strip_bidi removes — the generator's set, never a second copy."""
    import importlib.util
    import sys

    name = "fa_gen_fold_sql"
    mod = sys.modules.get(name)
    if mod is None:
        path = Path(__file__).resolve().parents[3] / "scripts" / "fa" / "gen_fa_fold_sql.py"
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod.STRIP_BIDI_SET


def expected_tf5_set(rows) -> set[str]:
    """T-F5's PRE-REGISTERED MUST-differ set: chunk ids whose tsvector MUST change under 0065.

    `rows` is an iterable of `(chunk_id, label, text)` under the LIVE labels. A row MUST differ
    iff

    * its label is `fa` — it takes the new fold+english branch whatever its characters are; or
    * its label took 0040's NULL branch (`und`/`mixed`/`unmapped`; never `zh`, which branches
      first) AND its text carries an Arabic-block code point — the ELSE-branch fa legs.

    A mapped code (`ar` -> arabic, `de`, ...) bearing Arabic gets no fa leg (the m-6 analogue).

    A row carrying a character km.strip_bidi removes is NOT here (review r1 MAJOR): a bidi mark
    changes the tsvector only when the parser glues it into a token, and a whitespace-isolated or
    URL-embedded mark yields byte-identical tsvectors. Such rows are :func:`tf5_mark_rows`, and
    `run` pre-registers each one by MEASUREMENT on the target before the replay.
    """
    expected: set[str] = set()
    for chunk_id, label, text in rows:
        null_0040 = label == "fa" or (label != "zh" and _null_branch(label))
        if label == "fa" or (null_0040 and _carries_arabic_block(text)):
            expected.add(str(chunk_id))
    return expected


def tf5_mark_rows(rows) -> set[str]:
    """Chunk ids outside :func:`expected_tf5_set` whose text carries a character km.strip_bidi
    removes (the bidi marks only: the controls would have joined them under Rule K, which the
    OI-851 census did not adopt - Rule S, recorded 2026-11-11, strips them at typography).

    Each such row MAY differ: `run` measures, on the target and BEFORE the replay, whether
    stripping changes the frozen 0040 tsvector (the mark is GLUED into a token). A glued row is
    then pre-registered must-differ; a not-glued row must stay byte-identical and is reported as
    "mark present, not glued".
    """
    rows = list(rows)
    strip = _strip_bidi_set()
    must = expected_tf5_set(rows)
    return {
        str(chunk_id)
        for chunk_id, _label, text in rows
        if str(chunk_id) not in must and any(c in strip for c in text)
    }


def load_rows_json(path: Path) -> list[tuple[str, str, str]]:
    """Offline rows for the replay: a JSON list of `{chunk_id, label, text}` objects.

    Text-bearing: such a file belongs under a `local-only/` directory when it holds corpus text.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows: list[tuple[str, str, str]] = []
    for i, item in enumerate(data):
        for key in ("chunk_id", "label", "text"):
            if key not in item:
                raise ValueError(f"row {i} lacks {key!r}")
        rows.append((str(item["chunk_id"]), str(item["label"]), str(item["text"])))
    return rows


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "tsv-replay",
        help="E9 B1 T-2 (0039 vs 0040) / Farsi T-F5 (0040 vs 0065): tsvector identity replay",
    )
    p.add_argument("--run", choices=("T-2a", "T-2b", "T-F5"), required=True)
    p.add_argument(
        "--rows-json",
        type=Path,
        default=None,
        help="offline rows ({chunk_id,label,text} list) instead of the live read (T-2a / T-F5)",
    )
    p.add_argument("--canon-dir", type=Path, default=DEFAULT_CANON)
    p.add_argument(
        "--source-dsn",
        default=None,
        help="DSN of the LIVE km to read chunk rows from (default: $KM_DATABASE_URL). Read-only, "
        "one bounded statement.",
    )
    p.add_argument(
        "--target-dsn",
        default=None,
        help="DSN of km_test, where the replay runs (default: $KM_TEST_DATABASE_URL, else "
        "$KM_DATABASE_URL with its database swapped for km_test). REFUSED unless it names km_test.",
    )
    p.add_argument("--limit", type=int, default=20000, help="max live chunk rows (OI-201 bound)")
    p.add_argument("--expected-out", type=Path, default=None)
    p.add_argument("--json-out", type=Path, default=None)
    p.set_defaults(func=run)


def _default_target(source: str) -> str:
    """`$KM_TEST_DATABASE_URL`, else `source` with its DATABASE swapped for `km_test`.

    m-1: the swap is URL surgery, never string arithmetic — slicing `len(path)` characters off
    the end of the DSN mangles any DSN carrying a query string
    (`…/km?sslmode=disable` -> `…/km?sslmode=disa/km_test`).
    """
    env = os.environ.get("KM_TEST_DATABASE_URL")
    if env:
        return env
    parts = urlsplit(source)
    if not parts.path:
        return source
    return parts._replace(path="/km_test").geturl()


def _engine(dsn: str):
    import sqlalchemy as sa

    return sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )


def _load_toml() -> dict:
    from lang_identity import load_km_toml

    return load_km_toml()


def _detect_document(cfg: dict, text: str, active: frozenset[str]):
    """Detect + smooth a WHOLE document's paragraphs under `active`, once.

    Returns `(paragraph spans, doc language, mixed fraction, first-class set)` — everything
    `km.ingest.chunk._span_language` needs to vote a chunk's label, and nothing that depends on
    the chunk. Every threshold is read from the DEPLOYED `km.toml` — `[langdetect]` for the
    confidence bar, the foreign-character bar and the `mixed` fraction, `[languages]` for the
    script share and the smoothing distances — so the replay cannot be a reading about a
    configuration nothing runs. `active` is the ONE value the caller overrides, which is the
    point of the leg.
    """
    from km.ingest.langdetect import label_text, stage_params

    sp = stage_params(cfg)._replace(active=active)
    result = label_text(text, cfg, params=sp)
    spans = [[p.span[0], p.span[1], p.label] for p in result.labels]
    return spans, result.language, sp.mixed_fraction, sp.first_class


class DocLabelMemo:
    """Per-DOCUMENT detection, memoised; per-CHUNK voting (review M-3).

    Paragraph detection + smoothing is a whole-document computation (measured 0.41 s on a 20k
    char canon file, 0.57 s on an 894k one). T-2b's first shape ran it once per LIVE CHUNK with
    the full document text, which is the same answer computed ~7,000 times and a one-to-three
    HOUR leg. The document's labels are memoised on its sha256 (`active` is fixed for the run)
    and only `_span_language` — the cheap plurality vote over the chunk's own span — runs per
    chunk. `detect` is injectable so the memo itself is unit-testable without the model.
    """

    def __init__(self, cfg: dict, active: frozenset[str], detect=None) -> None:
        self._cfg = cfg
        self._active = active
        self._detect = detect or _detect_document
        self._memo: dict[str, tuple] = {}
        self.detections = 0

    def label(self, sha256: str, text: str, start: int, end: int) -> str:
        entry = self._memo.get(sha256)
        if entry is None:
            entry = self._detect(self._cfg, text, self._active)
            self.detections += 1
            self._memo[sha256] = entry
        from km.ingest.chunk import _span_language

        spans, doc_lang, mixed_fraction, first_class = entry
        return _span_language(start, end, spans, doc_lang, mixed_fraction, first_class)


def _migration_applied(dsn: str, version: str) -> bool:
    import sqlalchemy as sa

    with _engine(dsn).connect() as conn:
        return bool(
            conn.execute(
                sa.text("SELECT count(*) FROM km.schema_migrations WHERE version = :v"),
                {"v": version},
            ).scalar_one()
        )


def _live_rows(args, source: str) -> list[tuple[str, str, str]]:
    """The ONE bounded live read + canon slices -> `(chunk_id, label, text)` rows."""
    import sqlalchemy as sa

    with _engine(source).connect() as conn:
        conn.execute(sa.text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
        live = conn.execute(sa.text(_LIVE_ROWS_SQL), {"limit": args.limit}).mappings().all()
    print(f"T2  live rows read     : {len(live)} (limit {args.limit})")

    from km.common.spanmap import read_canon_file

    canon_cache: dict[str, str] = {}

    def canon(sha: str) -> str | None:
        if sha not in canon_cache:
            path = Path(args.canon_dir) / f"{sha}.txt"
            canon_cache[sha] = read_canon_file(path) if path.exists() else ""  # OI-641 verbatim
        return canon_cache[sha] or None

    active = frozenset({"en", "ru", "zh"})
    memo = DocLabelMemo(_load_toml(), active) if args.run == "T-2b" else None
    rows: list[tuple[str, str, str]] = []  # (chunk_id, label, text)
    missing_canon = 0
    for row in live:
        text = canon(row["sha256"])
        if text is None:
            missing_canon += 1
            continue
        body = text[row["char_start"] : row["char_end"]]
        if memo is None:  # T-2a / T-F5: the LIVE label
            label = row["language"]
        else:
            label = memo.label(row["sha256"], text, row["char_start"], row["char_end"])
        rows.append((row["chunk_id"], label, body))
    print(f"T2  rows replayed      : {len(rows)}   (canon missing for {missing_canon})")
    if memo is not None:
        print(
            f"T2  document detections: {memo.detections}   (M-3: once per document, not per chunk)"
        )
    return rows


def run(args) -> int:
    import sqlalchemy as sa

    tf5 = args.run == "T-F5"
    source = args.source_dsn or os.environ.get("KM_DATABASE_URL", "")
    if tf5 and not args.target_dsn:
        # plan r2 A4: T-F5 names its lane DB; the km_test default would be the bare gate DB.
        print("REFUSED: T-F5 needs an explicit --target-dsn (a km_test_<lane> DB with 0065)")
        return 2
    target = args.target_dsn or _default_target(source)
    try:
        require_km_test(target)
    except DsnRefused as exc:
        print(f"REFUSED: {exc}")
        return 2
    if tf5 and not _migration_applied(target, TF5_MIGRATION):
        print(f"REFUSED: {TF5_MIGRATION} is not applied on the target; T-F5 measures it there")
        return 2
    if args.rows_json is not None and args.run == "T-2b":
        print("REFUSED: T-2b recomputes labels from canon; --rows-json carries fixed labels")
        return 2

    if args.rows_json is not None:
        rows = load_rows_json(args.rows_json)
        print(f"T2  rows from json     : {len(rows)}   (offline; no live read)")
    else:
        rows = _live_rows(args, source)

    expected = expected_tf5_set(rows) if tf5 else expected_t2b_set(rows)
    baseline_sql = TSV_0040_SQL if tf5 else _OLD_TSV_SQL
    not_glued: list[str] = []
    if tf5:
        # Review r1 MAJOR: a mark row is pre-registered by MEASUREMENT on the target, before the
        # replay: does stripping the marks change the FROZEN 0040 tsvector (the mark is glued
        # into a token)? Glued -> must differ; not glued -> must stay byte-identical.
        marks = tf5_mark_rows(rows)
        if marks:
            with _engine(target).connect() as conn:
                conn.execute(sa.text("SET LOCAL statement_timeout = '120s'"))
                for chunk_id, label, body in rows:
                    if str(chunk_id) not in marks:
                        continue
                    stripped = conn.execute(
                        sa.text("SELECT km.strip_bidi(:t)"), {"t": body}
                    ).scalar_one()
                    raw_tsv = conn.execute(
                        sa.text(baseline_sql), {"l": label, "t": body}
                    ).scalar_one()
                    stripped_tsv = conn.execute(
                        sa.text(baseline_sql), {"l": label, "t": stripped}
                    ).scalar_one()
                    if raw_tsv != stripped_tsv:
                        expected.add(str(chunk_id))
                    else:
                        not_glued.append(str(chunk_id))
                conn.rollback()
        not_glued.sort()
        print(
            f"T2  mark rows          : {len(marks)}   (glued {len(marks) - len(not_glued)}, "
            f"measured on the target before the replay)"
        )
    if args.expected_out:
        args.expected_out.write_text(
            json.dumps(
                {
                    "run": args.run,
                    "rows": len(rows),
                    "expected": sorted(expected),
                    **({"mark_not_glued": not_glued} if tf5 else {}),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print(f"T2  expected differing : {len(expected)}   (pre-registered BEFORE the replay)")

    differing: list[str] = []
    timings: list[float] = []
    # `connect()`, never `begin()`: nothing here is meant to survive, and the explicit rollback
    # below is the last statement of the session (the TEMP table dies with it either way).
    with _engine(target).connect() as conn:
        conn.execute(sa.text("SET LOCAL statement_timeout = '120s'"))
        conn.execute(sa.text("CREATE TEMP TABLE t (LIKE km.chunks INCLUDING DEFAULTS)"))
        conn.execute(
            sa.text(
                "CREATE TRIGGER t_tsv BEFORE INSERT ON t FOR EACH ROW "
                "EXECUTE FUNCTION km.chunks_tsv_update()"
            )
        )
        for chunk_id, label, body in rows:
            old = conn.execute(sa.text(baseline_sql), {"l": label, "t": body}).scalar_one()
            t0 = time.perf_counter()
            new = conn.execute(
                sa.text(
                    "INSERT INTO t (chunk_id, doc_id, seq, kind, char_start, char_end, text, language) "
                    "VALUES (gen_random_uuid(), gen_random_uuid(), 0, 'text', 0, :n, :t, :l) "
                    "RETURNING tsv::text"
                ),
                {"n": len(body), "t": body, "l": label},
            ).scalar_one()
            timings.append((time.perf_counter() - t0) * 1000)
            if old != new:
                differing.append(chunk_id)
        conn.rollback()

    differing_set = set(differing)
    unexpected = sorted(differing_set - expected)
    missing = sorted(expected - differing_set)
    ok = not unexpected and not missing
    if timings:
        timings.sort()
        p95 = timings[min(len(timings) - 1, int(0.95 * len(timings)))]
        print(f"T2  trigger p95        : {p95:.1f} ms over {len(timings)} inserts")
    print(f"T2  differing          : {len(differing_set)}")
    print(f"T2  unexpected         : {len(unexpected)}   {unexpected[:10]}")
    print(f"T2  expected-not-seen  : {len(missing)}   {missing[:10]}")
    if tf5:
        # Counted, never a FAIL: such a row is identical by measurement, and if it had differed it
        # would be in `unexpected` above.
        print(f"T2  mark present, not glued: {len(not_glued)}   {not_glued[:10]}")
    if args.json_out:
        args.json_out.write_text(
            json.dumps(
                {
                    "run": args.run,
                    "rows": len(rows),
                    "differing": sorted(differing_set),
                    "expected": sorted(expected),
                    "unexpected": unexpected,
                    "expected_not_seen": missing,
                    **({"mark_not_glued": not_glued} if tf5 else {}),
                    "verdict": "PASS" if ok else "FAIL",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    print(
        f"VERDICT: {args.run} PASS — differing set == pre-registered expected set"
        if ok
        else f"VERDICT: {args.run} FAIL — see the unexpected / expected-not-seen lists above"
    )
    return 0 if ok else 1
