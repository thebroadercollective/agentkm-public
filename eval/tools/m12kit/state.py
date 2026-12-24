"""M12 KIT run state (B3; CONTRACT-S3A section 4.6): ``<run>/local-only/state.json``, the waves staged, the fixed n,
the holds and the stop. The only file of the kit that carries a clock (``staged_at``); nothing scored reads it.

  {"schema": "xp-m12kit-state/1", "waves": [{"wave", "kind", "slot", "shards": [...], "staged_at"}],
   "n": {lang: int} | null, "holds": [...], "stopped": null | "<why>"}

Every mutator returns a NEW state (the caller saves it once its door passed: a refusal writes nothing). Counts only.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from m12kit import common as K

SCHEMA = "xp-m12kit-state/1"
KINDS = ("canary", "main", "third", "reissue")
SLOTS = (1, 2, 3)
#: the holds canary-check records (G6's owner question; A-5's known-answer STOP; A-21's unreadable T_nn): a record
#: for the reader; size and stage-main re-derive the canary's state from its FILES, never from the holds alone (F-M1)
HOLD_OQ_L3 = "OQ-L3"
HOLD_KNOWN_ANSWERS = "KNOWN-ANSWERS"
HOLD_UNREADABLE = "CANARY-UNREADABLE"


def path(run_root: Path) -> Path:
    return Path(run_root) / "local-only" / "state.json"


def empty() -> dict[str, Any]:
    return {"schema": SCHEMA, "waves": [], "n": None, "holds": [], "stopped": None}


def load(run_root: Path) -> dict[str, Any]:
    """The run's state (an absent file: the empty state). A file of another schema or shape refuses."""
    p = path(run_root)
    if not p.is_file():
        return empty()
    st = K.read_json(p)
    if not isinstance(st, dict) or st.get("schema") != SCHEMA:
        raise K.Refused(f"state.json: schema is not {SCHEMA!r}")
    missing = sorted({"waves", "n", "holds", "stopped"} - set(st))
    if missing:
        raise K.Refused(f"state.json: keys missing {missing}")
    return st


def save(run_root: Path, st: Mapping[str, Any]) -> str:
    K.local_only(run_root)
    return K.write_json(path(run_root), dict(st))


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def next_wave(st: Mapping[str, Any]) -> int:
    return 1 + max((int(w["wave"]) for w in st.get("waves") or []), default=0)


def waves(
    st: Mapping[str, Any], kind: str | None = None, slot: int | None = None
) -> list[dict[str, Any]]:
    return [
        dict(w)
        for w in st.get("waves") or []
        if (kind is None or w["kind"] == kind) and (slot is None or int(w["slot"]) == slot)
    ]


def shards(st: Mapping[str, Any], kind: str | None = None, slot: int | None = None) -> list[str]:
    return [s for w in waves(st, kind, slot) for s in w["shards"]]


def with_wave(
    st: Mapping[str, Any],
    *,
    wave: int,
    kind: str,
    slot: int,
    shard_ids: Sequence[str],
    staged_at: str | None = None,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise K.Refused(f"state: wave kind {kind!r} is not one of {KINDS}")
    if slot not in SLOTS:
        raise K.Refused(f"state: slot {slot!r} is not one of {SLOTS}")
    if wave != next_wave(st):
        raise K.Refused(f"state: wave {wave} is not the next wave {next_wave(st)}")
    if not shard_ids:
        raise K.Refused("state: a wave of no shard")
    taken = set(shards(st))
    dup = sorted(set(shard_ids) & taken)
    if dup or len(set(shard_ids)) != len(shard_ids):
        raise K.Refused(f"state: {len(dup) or 'a'} shard id(s) staged twice")
    out = copy.deepcopy(dict(st))
    out["waves"].append(
        {
            "wave": wave,
            "kind": kind,
            "slot": slot,
            "shards": list(shard_ids),
            "staged_at": staged_at or now(),
        }
    )
    return out


def with_n(st: Mapping[str, Any], n: Mapping[str, int]) -> dict[str, Any]:
    """G7: n is fixed ONCE (a second fix refuses, whatever its value)."""
    if st.get("n") is not None:
        raise K.Refused("G7 SIZE: n is already fixed (fixed once, after the canary)")
    if not n or any(int(v) < 1 for v in n.values()):
        raise K.Refused("G7 SIZE: an n of no language or under 1")
    out = copy.deepcopy(dict(st))
    out["n"] = {str(k): int(v) for k, v in sorted(n.items())}
    return out


def with_hold(st: Mapping[str, Any], hold: str) -> dict[str, Any]:
    out = copy.deepcopy(dict(st))
    if hold not in out["holds"]:
        out["holds"].append(hold)
    return out


def without_hold(st: Mapping[str, Any], hold: str) -> dict[str, Any]:
    out = copy.deepcopy(dict(st))
    out["holds"] = [h for h in out["holds"] if h != hold]
    return out


def with_stop(st: Mapping[str, Any], why: str) -> dict[str, Any]:
    out = copy.deepcopy(dict(st))
    if out.get("stopped") is None:
        out["stopped"] = why
    return out


def refuse_if_stopped(st: Mapping[str, Any]) -> None:
    if st.get("stopped"):
        raise K.Refused(f"the round is stopped ({st['stopped']}): every later stage verb refuses")


def summary_lines(st: Mapping[str, Any]) -> list[str]:
    """Counts and words only."""
    out = [
        f"M12KIT STATE: waves {len(st.get('waves') or [])} shards {len(shards(st))} n "
        f"{'not fixed' if st.get('n') is None else ' '.join(f'{k} {v}' for k, v in sorted(st['n'].items()))} holds "
        f"{','.join(st.get('holds') or []) or 'none'} stopped {'yes' if st.get('stopped') else 'no'}"
    ]
    for w in st.get("waves") or []:
        out.append(
            f"M12KIT STATE wave {int(w['wave']):03d}: {w['kind']} slot {w['slot']} shards {len(w['shards'])}"
        )
    return out
