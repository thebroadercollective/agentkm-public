"""One-shot seeded dev/holdout split of the burned 270-item adjudication gold (§1).

The s40b pre-registered stopping rule burned ``gold-2026-08`` for CERTIFICATION — which is
exactly what frees it to be a DEVELOPMENT set. But a development set that is also the only
validation set memorizes its own answers: the candidate loop will fit floors, thresholds
and prompts against it, and enough variants will eventually fit any six errors (test-loop
design §5, failure mode 1).

So the gold is split ONCE, with a recorded seed, into:

* ``gold-2026-08-dev`` (216 items) — everything the loop may score freely;
* ``gold-2026-08-holdout`` (54 items) — scored at most once per finalist, only through the
  loop's ``--finalist`` path, which appends to a ledger. This tool writes ``holdout.keys``,
  the file that guard reads.

Both outputs are the SAME format as the input (``items.jsonl`` + ``verdicts.jsonl``), so
``adjudication_calibrate.py`` runs on either unchanged. A dev manifest in the gold-draw
format (evidence snapshots included) is written alongside so ``--offline-packs`` and the
replay tool operate on dev only.

Stratification is by ``(human verdict × containment/URI signal × producer stratum)``: the
boundary class behind both calibration FAILs must be represented in BOTH halves, and it is
deterministically detectable, so there is no excuse for leaving its presence to chance.

Usage::

    python eval/tools/adjudication_gold_split.py            # defaults below
    python eval/tools/adjudication_gold_split.py --force    # re-draw (frozen after use!)
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from candidate_floors import is_uri_literal

from km.claims.adjudication.features import normalize_name

#: The seed is part of the record, not a knob: re-running with a different seed after
#: seeing a number would re-draw the holdout around the answer.
DEFAULT_SEED = "s41-holdout-v1"
DEFAULT_GOLD = Path("eval/gold/resolution/adjudication/gold-2026-08")
DEFAULT_DEV = Path("eval/gold/resolution/adjudication/gold-2026-08-dev")
DEFAULT_HOLDOUT = Path("eval/gold/resolution/adjudication/gold-2026-08-holdout")
DEFAULT_SOURCE_MANIFEST = Path("eval/reports/session-39/adjudication-gold/manifest.jsonl")
DEFAULT_DEV_MANIFEST = Path("eval/reports/session-41/gold-split/dev-manifest.jsonl")
DEFAULT_REPORT = Path("eval/reports/session-41/gold-split")
DEFAULT_HOLDOUT_N = 54
#: The certification draw's ``--exclude`` file. SEEDED HERE with all 270 gold pair_keys,
#: not accumulated candidate by candidate: the whole gold — dev AND holdout — is burned for
#: certification by the s40b stopping rule, so the exclude file should say so from the
#: moment the split exists, rather than depending on every future scoring path remembering
#: to append. The loop still appends what it scores, as belt and braces.
DEFAULT_SCORED_KEYS = Path("eval/reports/session-41/candidate-loop/scored-keys.txt")

#: The name of the guard file the candidate loop reads. Content: one pair_key per line.
HOLDOUT_KEYS_FILENAME = "holdout.keys"


@dataclass(frozen=True)
class Row:
    """One gold pair: its item record, its verdict record, and its split key."""

    pair_key: str
    item: dict
    verdict: dict

    @property
    def stratum(self) -> str:
        return str(self.item.get("stratum") or "")

    @property
    def human(self) -> str:
        return str(self.verdict.get("verdict") or "")

    @property
    def left_name(self) -> str:
        return str((self.item.get("left") or {}).get("canonical_name") or "")

    @property
    def right_name(self) -> str:
        return str((self.item.get("right") or {}).get("canonical_name") or "")


def containment_signal(left_name: str, right_name: str) -> bool:
    """The boundary marker: lexical containment OR a URI/name asymmetry.

    Broader than the M1 candidate floor on purpose — this is a STRATIFICATION signal, not a
    decision rule. It must cover the whole class the split needs represented, not only the
    narrow slice a particular floor fires on.

    Measured on gold-2026-08: **73 of 270** pairs, against the design's 58/270. The
    difference is deliberate and is the both-directions token containment plus normalized
    substring containment; the design's figure came from a narrower proper-subset probe.
    Over-inclusion is the safe direction for a split (it can only spread the boundary class
    more evenly); under-inclusion would leave the class concentrated in one half by luck.
    """
    ln, rn = normalize_name(left_name), normalize_name(right_name)
    if not ln or not rn or ln == rn:
        return is_uri_literal(left_name) != is_uri_literal(right_name)
    lt, rt = set(ln.split(" ")), set(rn.split(" "))
    if lt < rt or rt < lt:
        return True
    if ln in rn or rn in ln:
        return True
    return is_uri_literal(left_name) != is_uri_literal(right_name)


def split_key(row: Row) -> tuple[str, str, str]:
    return (
        row.human,
        "signal" if containment_signal(row.left_name, row.right_name) else "plain",
        row.stratum,
    )


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def load_rows(gold_dir: Path) -> list[Row]:
    items = {r["pair_key"]: r for r in _jsonl(gold_dir / "items.jsonl") if not r.get("_header")}
    out: list[Row] = []
    for v in _jsonl(gold_dir / "verdicts.jsonl"):
        if v.get("_header"):
            continue
        key = str(v["pair_key"])
        if key not in items:
            raise ValueError(f"verdict {key} has no item row in {gold_dir}")
        out.append(Row(pair_key=key, item=items[key], verdict=v))
    return out


def _rank(seed: str, pair_key: str) -> str:
    return hashlib.md5(f"{seed}|{pair_key}".encode()).hexdigest()  # noqa: S324 - not a credential


def draw_holdout(rows: list[Row], *, seed: str, holdout_n: int) -> list[Row]:
    """Stratified seeded draw. Deterministic in ``(seed, pair_keys)`` alone.

    Per-bucket quota is the proportional share; the remainder is allocated by largest
    fractional part, ties broken by the bucket key, so the total lands EXACTLY on
    ``holdout_n`` without any bucket being emptied by rounding luck.
    """
    if holdout_n > len(rows):
        raise ValueError(f"holdout_n {holdout_n} exceeds the {len(rows)} gold rows")
    buckets: dict[tuple[str, str, str], list[Row]] = defaultdict(list)
    for r in rows:
        buckets[split_key(r)].append(r)
    frac = holdout_n / len(rows)

    quotas: dict[tuple[str, str, str], int] = {}
    remainders: list[tuple[float, tuple[str, str, str]]] = []
    for key, members in buckets.items():
        exact = len(members) * frac
        quotas[key] = int(exact)
        remainders.append((exact - int(exact), key))
    short = holdout_n - sum(quotas.values())
    for _, key in sorted(remainders, key=lambda t: (-t[0], t[1]))[:short]:
        quotas[key] = min(quotas[key] + 1, len(buckets[key]))
    # A bucket capped at its size can leave the draw short; top up deterministically.
    while sum(quotas.values()) < holdout_n:
        for key in sorted(buckets, key=lambda k: (-len(buckets[k]), k)):
            if quotas[key] < len(buckets[key]):
                quotas[key] += 1
                if sum(quotas.values()) == holdout_n:
                    break

    picked: list[Row] = []
    for key in sorted(buckets):
        members = sorted(buckets[key], key=lambda r: _rank(seed, r.pair_key))
        picked.extend(members[: quotas[key]])
    return picked


def write_gold_dir(out_dir: Path, rows: list[Row], *, header: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "items.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r.item, ensure_ascii=False, sort_keys=True) + "\n")
    with (out_dir / "verdicts.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r.verdict, ensure_ascii=False, sort_keys=True) + "\n")
    (out_dir / "SPLIT.json").write_text(
        json.dumps(header, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )


def write_holdout_keys(out_dir: Path, rows: list[Row]) -> Path:
    path = out_dir / HOLDOUT_KEYS_FILENAME
    path.write_text(
        "".join(f"{key}\n" for key in sorted(r.pair_key for r in rows)), encoding="utf-8"
    )
    return path


def write_dev_manifest(
    path: Path, dev: list[Row], *, source_manifest: Path | None, header: dict
) -> int:
    """A gold-draw-format manifest for the dev half — ``packs_from_manifest`` consumable.

    Rows come from the ORIGINAL draw manifest when it is available (it carries the pack
    pointers and the producer fields the campaign reads) and fall back to the gold export's
    own snapshots, which carry the same ``left``/``right`` evidence. Either way every row
    has a snapshot: a row without one makes ``packs_from_manifest`` raise, which is the
    correct fail-loud posture (a silently short manifest would score fewer pairs and look
    like agreement).
    """
    by_key: dict[str, dict] = {}
    if source_manifest and source_manifest.exists():
        for row in _jsonl(source_manifest):
            if row.get("_header"):
                continue
            by_key[str(row.get("pair_key"))] = row
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({"_header": header}, ensure_ascii=False, sort_keys=True) + "\n")
        for r in dev:
            row = dict(by_key.get(r.pair_key) or {})
            if not row.get("left") or not row.get("right"):
                row = dict(r.item)
            row.setdefault("pair_key", r.pair_key)
            row.pop("_non_durable", None)
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            written += 1
    return written


def seed_scored_keys(path: Path, rows: list[Row]) -> int:
    """Seed the certification ``--exclude`` file with EVERY gold pair_key.

    Not an accumulation: the s40b stopping rule burned the whole 270-item gold, dev and
    holdout alike, so no certification draw may ever include any of them again. Seeding at
    split time removes the dependency on each future scoring path remembering to append —
    the ``--finalist`` holdout path did not, which is how 54 certification-poisoned keys
    would otherwise have been drawable as "fresh" gold.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = set(path.read_text(encoding="utf-8").split()) if path.exists() else set()
    keys = sorted(existing | {r.pair_key for r in rows})
    path.write_text("".join(f"{k}\n" for k in keys), encoding="utf-8")
    return len(keys)


def summarize(dev: list[Row], holdout: list[Row]) -> dict[str, Any]:
    def _counts(rows: list[Row]) -> dict[str, Any]:
        return {
            "n": len(rows),
            "by_verdict": dict(Counter(r.human for r in rows)),
            "by_signal": dict(
                Counter(
                    "signal" if containment_signal(r.left_name, r.right_name) else "plain"
                    for r in rows
                )
            ),
            "by_stratum": dict(Counter(r.stratum for r in rows)),
        }

    keys = sorted({split_key(r) for r in dev} | {split_key(r) for r in holdout})
    dev_by = Counter(split_key(r) for r in dev)
    hold_by = Counter(split_key(r) for r in holdout)
    return {
        "dev": _counts(dev),
        "holdout": _counts(holdout),
        "by_split_key": [
            {
                "verdict": k[0],
                "signal": k[1],
                "stratum": k[2],
                "dev": dev_by[k],
                "holdout": hold_by[k],
            }
            for k in keys
        ],
    }


def render_report(summary: dict[str, Any], *, seed: str) -> str:
    signal_total = sum(summary[half]["by_signal"].get("signal", 0) for half in ("dev", "holdout"))
    total = summary["dev"]["n"] + summary["holdout"]["n"]
    lines = [
        "# adjudication gold split — dev / holdout",
        "",
        f"- seed: `{seed}` (recorded; a re-draw after seeing a number is a new seed and a",
        "  new record, never a quiet replacement)",
        f"- dev: **{summary['dev']['n']}**  ·  holdout: **{summary['holdout']['n']}**",
        "- stratified by (human verdict x containment/URI signal x producer stratum)",
        "",
        "The holdout is scored at most ONCE per finalist, through the candidate loop's",
        "`--finalist` path, which appends to `holdout-ledger.jsonl`. The default path",
        "filters `holdout.keys` out of every manifest it builds.",
        "",
        f"**On the `signal` marker** ({signal_total} of {total} pairs here, against the",
        "design's measured 58/270): this marker is deliberately BROADER than any candidate",
        "floor. It is a STRATIFICATION signal, not a decision rule — token containment in",
        "either direction, normalized substring containment, or a URI/name asymmetry — so",
        "the whole boundary class is represented in both halves rather than only the slice",
        "one particular floor happens to fire on. Floor fire-rates are reported by the",
        "candidate loop and are much narrower (M1 fires on 1 dev pair, not 59).",
        "",
        "| verdict | signal | stratum | dev | holdout |",
        "|---|---|---|---:|---:|",
    ]
    for row in summary["by_split_key"]:
        lines.append(
            f"| {row['verdict']} | {row['signal']} | {row['stratum']} | {row['dev']} | "
            f"{row['holdout']} |"
        )
    for half in ("dev", "holdout"):
        s = summary[half]
        lines += [
            "",
            f"## {half} totals",
            "",
            "```json",
            json.dumps(
                {k: v for k, v in s.items() if k != "n"},
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            ),
            "```",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    ap.add_argument("--seed", default=DEFAULT_SEED)
    ap.add_argument("--holdout-n", type=int, default=DEFAULT_HOLDOUT_N)
    ap.add_argument("--dev-out", type=Path, default=DEFAULT_DEV)
    ap.add_argument("--holdout-out", type=Path, default=DEFAULT_HOLDOUT)
    ap.add_argument("--source-manifest", type=Path, default=DEFAULT_SOURCE_MANIFEST)
    ap.add_argument("--dev-manifest", type=Path, default=DEFAULT_DEV_MANIFEST)
    ap.add_argument("--report-out", type=Path, default=DEFAULT_REPORT)
    ap.add_argument("--scored-keys", type=Path, default=DEFAULT_SCORED_KEYS)
    ap.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing split — the split FREEZES after the first candidate is "
        "scored, so this is a deliberate, recordable act",
    )
    args = ap.parse_args(argv)

    existing = args.dev_out / "items.jsonl"
    if existing.exists() and not args.force:
        print(f"REFUSING: {existing} already exists — the split is frozen. Use --force to re-draw.")
        return 2

    rows = load_rows(args.gold)
    holdout = draw_holdout(rows, seed=args.seed, holdout_n=args.holdout_n)
    holdout_keys = {r.pair_key for r in holdout}
    dev = [r for r in rows if r.pair_key not in holdout_keys]

    header = {
        "_split": "adjudication gold-2026-08",
        "seed": args.seed,
        "source_gold": str(args.gold),
        "total": len(rows),
        "dev": len(dev),
        "holdout": len(holdout),
    }
    write_gold_dir(args.dev_out, dev, header={**header, "half": "dev"})
    write_gold_dir(args.holdout_out, holdout, header={**header, "half": "holdout"})
    keys_path = write_holdout_keys(args.holdout_out, holdout)
    n_excluded = seed_scored_keys(args.scored_keys, rows)
    n_manifest = write_dev_manifest(
        args.dev_manifest,
        dev,
        source_manifest=args.source_manifest,
        header={**header, "half": "dev"},
    )

    summary = summarize(dev, holdout)
    args.report_out.mkdir(parents=True, exist_ok=True)
    (args.report_out / "split.md").write_text(
        render_report(summary, seed=args.seed), encoding="utf-8"
    )
    (args.report_out / "split.json").write_text(
        json.dumps({**header, **summary}, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    print(
        f"split {len(rows)} -> dev {len(dev)} / holdout {len(holdout)} (seed {args.seed})\n"
        f"  dev gold      {args.dev_out}\n"
        f"  holdout gold  {args.holdout_out}\n"
        f"  holdout keys  {keys_path}\n"
        f"  dev manifest  {args.dev_manifest} ({n_manifest} rows)\n"
        f"  scored keys   {args.scored_keys} ({n_excluded} certification-excluded keys)\n"
        f"  report        {args.report_out}/split.md"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
