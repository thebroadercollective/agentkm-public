"""The pinned km tree and the frozen km.toml snapshot (plan Rev 2 §2 P1a.1, §3.2; DESIGN §3, §4.4).

Two jobs:

1. **The km tree.** km is never installed as a wheel: it finds prompts and km.toml from its own source tree
   (``config.REPO_ROOT``), so the evaluated code is ``git archive <sha>`` extracted to
   ``/opt/kmeval/km-<sha12>`` plus
   ``uv sync --frozen --no-dev`` inside it. The LXC has no agentkm checkout, so the recipe is split:
   :func:`archive_km`
   (dev box, needs the repo) and :func:`install_km_tree` (anywhere uv is). :func:`build_km_tree` runs both
   locally.
2. **The km.toml snapshot.** :func:`snapshot_toml` turns the pinned tree's km.toml into the frozen eval
snapshot — the
   deliberate deviations D1/D2 plus the infrastructure edits that make the snapshot runnable on the eval box
   ([paths] ->
   the kmeval store, relative paths absolutised, the phase pinned). :func:`per_run_toml` adds what depends on
   the
   candidate: D3 (the ``by_model`` rows that pin the live prompt to the candidate's reported root) and D9 (the
   window
   override). Both return the :class:`~kmeval.packs.Deviation` records; the infrastructure edits come back
   separately as
   :class:`ConfigEdit` rows (they change where km reads and writes, never what it sends).

The snapshot is serialised from the parsed dict (comments are not kept): the round-trip ``tomllib.loads(text)
== data``
is asserted on every write, so the snapshot is exactly the dict the edits produced.
"""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # lazy: `kmpin install` runs on a bare python3 before the pinned venv exists
    from kmeval.packs import Deviation

#: The agentkm checkout this module lives in (``modeleval/kmeval/kmpin.py`` -> parents[2]).
REPO = Path(__file__).resolve().parents[2]
#: Where the kmeval store keeps km's [paths] (DESIGN §3 "Ledger": ledger/degradation writes land here, never
#: /srv/km).
DEFAULT_STORE_ROOT = "/srv/kmeval/km"
#: The served root the LIVE prompt ids are read from (km.toml [prompts.*.by_model]): km-generate's stated
#: model since
#: R-146-12 (synthesis v5-lite by its row, keywords-v2 by the role default: the ids the 27B had). OI-1176.
DEFAULT_LIVE_ROOT = "Qwen/Qwen4-35B-A3B-FP8"

#: D1 — every km.toml temperature key a generation path in the three suites reads (``grep temperature
#: src/km``: every
#: other generation site hard-codes 0.0 — support judge, adjudication passes, router, keywords, tier-3 map).
#: Each is set
#: to 0.0 (added when absent so the code default can never reintroduce a non-zero value).
TEMPERATURE_KEYS: tuple[tuple[str, ...], ...] = (
    ("composer", "temperature"),  # composer.py:602, 1308 — 0.2 in production
    ("extraction", "temperature"),  # extract.py:879 — already 0.0
)
#: D9 — the window keys a smaller candidate window overrides.
WINDOW_KEYS: tuple[tuple[str, ...], ...] = (
    ("composer", "context_window_tokens"),
    ("extraction", "context_window_tokens"),
    ("synth", "overview_context_window_tokens"),
)
#: OI-1117 / D-850: the D9 floor is PER KEY and equals the production value of that key, read from the
#: km.toml the run uses (:func:`window_floors`). These pinned values stand in only where no km.toml is given
#: (direct / test use); ``tests/test_window_floors_oi1117.py`` requires them to equal the repository km.toml.
PRODUCTION_WINDOWS: dict[tuple[str, ...], int] = {
    ("composer", "context_window_tokens"): 131072,
    ("extraction", "context_window_tokens"): 98304,
    ("synth", "overview_context_window_tokens"): 65535,
}
#: Path-valued keys that are NOT absolutised: km resolves them against the pinned tree's REPO_ROOT itself
#: (campaign.read_prompt, campaign.py:1556), and the string is part of the adjudication scoring_sha
#: (SCORING_ACTIVE_FIELDS), so rewriting it would move the config sha for no behavioural reason.
KEEP_RELATIVE: frozenset[tuple[str, ...]] = frozenset(
    {("adjudication", "prompt_file"), ("adjudication", "hypernym_prompt_file")}
)
_PATH_KEY = re.compile(r"(_path|_dir|_file|_root)$")
#: Model-root keys that end in ``_root`` but name WEIGHTS, never files.
_ROOT_NOT_PATH = re.compile(r"certified_root$")


@dataclass(frozen=True)
class ConfigEdit:
    """One infrastructure edit (where km reads/writes; never a request byte)."""

    key: str
    production: Any
    kmeval: Any
    reason: str


@dataclass
class SnapshotResult:
    text: str
    deviations: list[Deviation] = field(default_factory=list)
    edits: list[ConfigEdit] = field(default_factory=list)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def record(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "deviations": [d.model_dump() for d in self.deviations],
            "edits": [asdict(e) for e in self.edits],
        }


class SnapshotError(ValueError):
    """The source km.toml does not have the shape the snapshot rules were written against."""


# ------------------------------------------------------------------------------------------- TOML writer

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


#: extraction passes per item (D2): owner ruling R-139-11 (session 139) — 3, was 2
EXTRACT_PASSES = 3


def _key(k: str) -> str:
    return k if _BARE.match(k) else json.dumps(k, ensure_ascii=False)


def _scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        r = repr(v)
        return r if any(c in r for c in ".en") else r + ".0"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, _dt.datetime | _dt.date | _dt.time):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(_scalar(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_key(k)} = {_scalar(x)}" for k, x in v.items()) + "}"
    raise TypeError(f"cannot serialise {type(v).__name__} to TOML")


def _is_aot(v: Any) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def _emit_table(path: list[str], table: Mapping[str, Any], out: list[str]) -> None:
    plain = [(k, v) for k, v in table.items() if not isinstance(v, dict) and not _is_aot(v)]
    subs = [(k, v) for k, v in table.items() if isinstance(v, dict)]
    aots = [(k, v) for k, v in table.items() if _is_aot(v)]
    if path and (plain or not (subs or aots)):
        out.append("[" + ".".join(_key(p) for p in path) + "]")
    for k, v in plain:
        out.append(f"{_key(k)} = {_scalar(v)}")
    if plain:
        out.append("")
    for k, v in subs:
        _emit_table([*path, k], v, out)
    for k, v in aots:
        for elem in v:
            out.append("[[" + ".".join(_key(p) for p in [*path, k]) + "]]")
            inner_plain = {ik: iv for ik, iv in elem.items() if not isinstance(iv, dict) and not _is_aot(iv)}
            for ik, iv in inner_plain.items():
                out.append(f"{_key(ik)} = {_scalar(iv)}")
            out.append("")
            for ik, iv in elem.items():
                if isinstance(iv, dict):
                    _emit_table([*path, k, ik], iv, out)
                elif _is_aot(iv):
                    _emit_table([*path, k], {ik: iv}, out)


def dumps_toml(data: Mapping[str, Any], header: str = "") -> str:
    """Serialise ``data`` and PROVE it: the text must parse back to exactly ``data``."""
    out: list[str] = [f"# {line}" if line else "#" for line in header.splitlines()]
    if out:
        out.append("")
    _emit_table([], data, out)
    text = "\n".join(out).rstrip("\n") + "\n"
    back = tomllib.loads(text)
    if back != data:
        raise SnapshotError("TOML round-trip mismatch — the serialiser lost or changed a value")
    return text


# ------------------------------------------------------------------------------------------- dict helpers


def _get(d: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    cur: Any = d
    for p in path:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _set(d: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    cur = d
    for p in path[:-1]:
        nxt = cur.setdefault(p, {})
        if not isinstance(nxt, dict):
            raise SnapshotError(f"{'.'.join(path)}: {p} is not a table")
        cur = nxt
    cur[path[-1]] = value


def _walk_strings(d: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _walk_strings(v, (*path, str(k)))
    elif isinstance(d, str):
        yield path, d


def _dotted(path: tuple[str, ...]) -> str:
    return ".".join(path)


def window_floors(data: Mapping[str, Any] | None) -> dict[tuple[str, ...], int]:
    """Each D9 window key's floor: its own value in the km.toml ``data`` (OI-1117 / D-850). A key absent
    there (or not an int) takes its pinned :data:`PRODUCTION_WINDOWS` value (review m5: never no floor);
    ``None`` = no km.toml, so :data:`PRODUCTION_WINDOWS`."""
    out = dict(PRODUCTION_WINDOWS)
    if data is None:
        return out
    for path in WINDOW_KEYS:
        v = _get(data, path)
        if isinstance(v, int) and not isinstance(v, bool):
            out[path] = v
    return out


def below_floors(window: int, floors: Mapping[tuple[str, ...], int]) -> dict[tuple[str, ...], int]:
    """The window keys whose floor ``window`` is below (key -> floor): the keys D9 overrides."""
    return {path: floor for path, floor in floors.items() if window < floor}


# ------------------------------------------------------------------------------------------- snapshot


def _d(id_: str, title: str, key: str, production: Any, kmeval: Any, reason: str) -> Deviation:
    from kmeval.packs import Deviation

    return Deviation(
        id=id_,
        title=title,
        key=key,
        production=None if production is None else json.dumps(production, ensure_ascii=False),
        kmeval=json.dumps(kmeval, ensure_ascii=False),
        reason=reason,
    )


def live_prompt_ids(data: Mapping[str, Any], live_root: str) -> dict[str, str]:
    """``{role: prompt id}`` the LIVE root resolves to, for every role that has a ``by_model`` table: its row,
    else the
    role's ``default``, which is what production composes with for a root the role does not list. A root NO
    role lists is refused (a typo would silently give every candidate the defaults)."""
    prompts = data.get("prompts") or {}
    tables = {r: s for r, s in prompts.items() if isinstance(s, dict) and s.get("by_model")}
    if tables and not any(live_root in s["by_model"] for s in tables.values()):
        raise SnapshotError(
            f"no [prompts.*.by_model] table has a row for the live root {live_root!r} — the live prompt ids "
            "cannot be read; pass the root km-generate actually serves (--live-root)"
        )
    out: dict[str, str] = {}
    for role, section in tables.items():
        pid = section["by_model"].get(live_root) or section.get("default")
        if not pid:
            raise SnapshotError(f"[prompts.{role}] has neither a row for {live_root!r} nor a default")
        out[role] = str(pid)
    return out


def snapshot_toml(
    src_km_toml_text: str,
    overrides: Mapping[str, Any] | None = None,
    *,
    km_root: Path | str,
    store_root: str = DEFAULT_STORE_ROOT,
    live_root: str = DEFAULT_LIVE_ROOT,
    phase: str = "retrieval",
) -> SnapshotResult:
    """The frozen eval snapshot of the pinned tree's km.toml (D1, D2 + infrastructure edits).

    ``overrides`` is ``{"section.key": value}`` for extra edits a pack version declares; each becomes a
    ConfigEdit.
    ``km_root`` is the pinned tree the per-run subprocesses import km from (relative paths are absolutised
    against it).
    """
    src = tomllib.loads(src_km_toml_text)
    data: dict[str, Any] = copy.deepcopy(src)
    devs: list[Deviation] = []
    edits: list[ConfigEdit] = []
    km_root = Path(km_root)

    # D1 — temperature 0 on every call.
    for path in TEMPERATURE_KEYS:
        if _get(data, path[:-1]) is None:
            raise SnapshotError(f"[{path[0]}] is absent from km.toml — the D1 rule set needs review")
        prod = _get(data, path)
        _set(data, path, 0.0)
        devs.append(
            _d(
                "D1",
                "Temperature 0 on every call",
                _dotted(path),
                prod,
                0.0,
                "requirements 5, 19: a deterministic operating point; every other generation site "
                "already sends 0.0",
            )
        )

    # D2 — exactly EXTRACT_PASSES claims passes (owner ruling R-139-11: 3). The unit-indexed mode, when on,
    # reads its
    # own pass keys and ignores the top-level ones (km.claims.unit_extract.overlay), so D2 edits the keys in
    # force.
    unit = bool(_get(data, ("extraction", "unit_indexed", "enabled")))
    table, prefix = (("extraction", "unit_indexed"), "claim_") if unit else (("extraction",), "")
    for key in (f"{prefix}passes_min", f"{prefix}passes_max"):
        path = (*table, key)
        prod = _get(data, path)
        if prod is None:
            raise SnapshotError(f"{_dotted(path)} is absent — the D2 rule needs review")
        _set(data, path, EXTRACT_PASSES)
        devs.append(
            _d(
                "D2",
                f"Extraction runs exactly {EXTRACT_PASSES} passes"
                + (" (production's own number)" if prod == EXTRACT_PASSES else ""),
                _dotted(path),
                prod,
                EXTRACT_PASSES,
                "budget; owner ruling R-139-11",
            )
        )

    # The live prompt ids must be readable now (per_run_toml maps the candidate's root onto them).
    live_prompt_ids(data, live_root)

    # Infrastructure: phase pinned (fixes the adjudication endpoint set, campaign.py:101-130).
    prod_phase = _get(data, ("system", "phase"))
    _set(data, ("system", "phase"), phase)
    edits.append(
        ConfigEdit("system.phase", prod_phase, phase, "pinned: fixes the phase-resolved endpoint set")
    )

    # Infrastructure: [paths] -> the kmeval store.
    for k in ("intake", "raw", "derived"):
        new = f"{store_root.rstrip('/')}/{k}"
        edits.append(ConfigEdit(f"paths.{k}", _get(data, ("paths", k)), new, "kmeval store, never /srv/km"))
        _set(data, ("paths", k), new)

    # Infrastructure: code-default store paths absent from km.toml (so the walk below cannot see them) are
    # forced into the kmeval store too: extract.py's claim_capture_dir defaults to
    # /srv/km/derived/claimcapture
    # (inert while claim_capture = false, but a pack override enabling capture must never write /srv/km).
    for path, sub in ((("extraction", "claim_capture_dir"), "derived/claimcapture"),):
        new = f"{store_root.rstrip('/')}/{sub}"
        prod = _get(data, path)
        _set(data, path, new)
        edits.append(
            ConfigEdit(
                _dotted(path),
                prod if prod is not None else "<absent: code default /srv/km/derived/claimcapture>",
                new,
                "code-default store path -> kmeval store",
            )
        )

    # Infrastructure: no claim-capture file (a telemetry copy of claims with their text, one per item; it
    # changes no request and no stored claim, and deleting a run would leave it behind).
    if _get(data, ("extraction", "claim_capture")):
        _set(data, ("extraction", "claim_capture"), False)
        edits.append(ConfigEdit("extraction.claim_capture", True, False, "no telemetry copy of claim text"))

    # Infrastructure: every other /srv/km/ absolute path, and every relative path key, made safe + absolute.
    for path, value in list(_walk_strings(data)):
        if path[0] == "paths":
            continue
        if value.startswith("/srv/km/") or value == "/srv/km":
            new = store_root.rstrip("/") + value[len("/srv/km") :]
            _set(data, path, new)
            edits.append(ConfigEdit(_dotted(path), value, new, "production store path -> kmeval store"))
            continue
        leaf = path[-1]
        if not _PATH_KEY.search(leaf) or _ROOT_NOT_PATH.search(leaf) or path in KEEP_RELATIVE:
            continue
        if value.startswith("/") or not value or "://" in value:
            continue
        new = str((km_root / value).resolve()) if km_root.is_absolute() else str(km_root / value)
        _set(data, path, new)
        edits.append(
            ConfigEdit(
                _dotted(path),
                value,
                new,
                "relative path absolutised against the pinned tree (config.py:91-100)",
            )
        )

    for dotted, value in (overrides or {}).items():
        path = tuple(dotted.split("."))
        edits.append(ConfigEdit(dotted, _get(data, path), value, "pack-declared override"))
        _set(data, path, value)

    header = (
        "kmeval km.toml SNAPSHOT — generated by kmeval.kmpin.snapshot_toml; never hand-edit.\n"
        f"source sha256: {hashlib.sha256(src_km_toml_text.encode('utf-8')).hexdigest()}\n"
        f"km_root: {km_root}  live_root: {live_root}"
    )
    return SnapshotResult(text=dumps_toml(data, header), deviations=devs, edits=edits)


def per_run_toml(
    snapshot: str,
    candidate_root: str,
    window: int | None = None,
    *,
    live_root: str = DEFAULT_LIVE_ROOT,
) -> SnapshotResult:
    """The per-run copy: D3 ``by_model`` rows for ``candidate_root`` (-> the live prompt id),
    and D9 when ``window`` is
    below a window key's own production value (per key, OI-1117)."""
    if not candidate_root or candidate_root != candidate_root.strip():
        raise SnapshotError(
            f"candidate root {candidate_root!r} is empty or padded (prompts.py refuses padded keys)"
        )
    data = tomllib.loads(snapshot)
    devs: list[Deviation] = []
    for role, prompt_id in sorted(live_prompt_ids(data, live_root).items()):
        by_model = data["prompts"][role]["by_model"]
        prod = by_model.get(candidate_root)
        by_model[candidate_root] = prompt_id
        devs.append(
            _d(
                "D3",
                f"Prompt for role {role} fixed to the live one",
                f"prompts.{role}.by_model.{candidate_root}",
                prod
                if prod is not None
                else f"<absent: role default {data['prompts'][role].get('default')!r}>",
                prompt_id,
                "requirement 20: every candidate composes with the live prompt "
                "(an unknown root falls back to the "
                "role default)",
            )
        )
    if window is not None:
        for path, floor in below_floors(int(window), window_floors(data)).items():
            _set(data, path, int(window))
            devs.append(
                _d(
                    "D9",
                    "Context-window override",
                    _dotted(path),
                    floor,
                    int(window),
                    f"candidate max_model_len below this key's production window {floor}: otherwise "
                    "overflow paths fire as model faults",
                )
            )
    header = f"kmeval PER-RUN km.toml — candidate root {candidate_root!r}, window {window}"
    body = dumps_toml(data, header)
    return SnapshotResult(text=body, deviations=devs)


# ------------------------------------------------------------------------------------------- the km tree


def sha12(sha: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{12,40}", sha):
        raise ValueError(f"not a hex git sha: {sha!r}")
    return sha[:12]


def resolve_sha(rev: str, repo: Path = REPO) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", f"{rev}^{{commit}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


#: What the pinned tree needs at runtime: the package, the prompt + schema files km reads from REPO_ROOT, the
#: config
#: and the lock. The whole repo archive is ~3.5 GB (eval/reports, docs); this subset is ~9 MB. ``models/`` is
#: gitignored and never in an archive (install.sh copies the tokenizers + lid.176 in).
KM_TREE_PATHS: tuple[str, ...] = ("src", "prompts", "schemas", "km.toml", "pyproject.toml", "uv.lock")


def archive_command(
    sha: str, out_tar: Path, repo: Path = REPO, paths: tuple[str, ...] = KM_TREE_PATHS
) -> list[str]:
    return ["git", "-C", str(repo), "archive", "--format=tar", f"--output={out_tar}", sha, "--", *paths]


def install_commands(tar: Path, dest: Path, uv: str = "uv") -> list[list[str]]:
    return [
        ["tar", "-x", "-f", str(tar), "-C", str(dest)],
        [uv, "sync", "--frozen", "--no-dev", "--project", str(dest)],
    ]


def archive_km(sha: str, out_tar: Path, repo: Path = REPO, paths: tuple[str, ...] = KM_TREE_PATHS) -> Path:
    """``git archive <sha> -- <runtime paths>`` to a tar (dev box: needs the repo)."""
    sha12(sha)
    out_tar.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(archive_command(sha, out_tar, repo, paths), check=True)
    return out_tar


def install_km_tree(tar: Path, dest: Path, *, sha: str, uv: str = "uv", force: bool = False) -> Path:
    """Extract the archive to ``dest`` and ``uv sync --frozen --no-dev`` inside it; pin marker LAST."""
    marker = dest / ".kmeval-pin.json"
    if marker.exists() and not force:
        got = json.loads(marker.read_text(encoding="utf-8")).get("sha")
        if got != sha:
            raise RuntimeError(f"{dest} is pinned to {got}, not {sha}; refusing to overwrite (pass force)")
        return dest
    if dest.exists() and force:
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for cmd in install_commands(tar, dest, uv):
        subprocess.run(cmd, check=True)
    marker.write_text(
        json.dumps({"sha": sha, "tar_sha256": hashlib.sha256(tar.read_bytes()).hexdigest()}) + "\n",
        encoding="utf-8",
    )
    return dest


def build_km_tree(sha: str, dest: Path, *, repo: Path = REPO, uv: str = "uv", force: bool = False) -> Path:
    """Both halves locally: archive the repo at ``sha`` and install it at ``dest``."""
    full = resolve_sha(sha, repo)
    tar = dest.parent / f"km-{sha12(full)}.tar"
    archive_km(full, tar, repo)
    return install_km_tree(tar, dest, sha=full, uv=uv, force=force)


def default_tree_dir(sha: str, base: Path = Path("/opt/kmeval")) -> Path:
    return base / f"km-{sha12(sha)}"


# ------------------------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.kmpin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("archive")
    a.add_argument("--sha", required=True)
    a.add_argument("--out", required=True, type=Path)
    i = sub.add_parser("install")
    i.add_argument("--tar", required=True, type=Path)
    i.add_argument("--sha", required=True)
    i.add_argument("--dest", type=Path)
    i.add_argument("--uv", default="uv")
    i.add_argument("--force", action="store_true")
    b = sub.add_parser("build")
    b.add_argument("--sha", required=True)
    b.add_argument("--dest", required=True, type=Path)
    b.add_argument("--uv", default="uv")
    s = sub.add_parser("snapshot")
    s.add_argument("--km-root", required=True, type=Path)
    s.add_argument("--out", required=True, type=Path)
    s.add_argument("--store-root", default=DEFAULT_STORE_ROOT)
    s.add_argument("--live-root", default=DEFAULT_LIVE_ROOT)
    r = sub.add_parser("per-run")
    r.add_argument("--snapshot", required=True, type=Path)
    r.add_argument("--root", required=True)
    r.add_argument("--window", type=int)
    r.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "archive":
        sha = resolve_sha(args.sha)
        print(archive_km(sha, args.out))
    elif args.cmd == "install":
        print(
            install_km_tree(
                args.tar, args.dest or default_tree_dir(args.sha), sha=args.sha, uv=args.uv, force=args.force
            )
        )
    elif args.cmd == "build":
        print(build_km_tree(args.sha, args.dest, uv=args.uv))
    elif args.cmd == "snapshot":
        res = snapshot_toml(
            (args.km_root / "km.toml").read_text(encoding="utf-8"),
            km_root=args.km_root.resolve(),
            store_root=args.store_root,
            live_root=args.live_root,
        )
        args.out.write_text(res.text, encoding="utf-8")
        args.out.with_suffix(".record.json").write_text(
            json.dumps(res.record(), indent=1) + "\n", encoding="utf-8"
        )
        print(res.sha256)
    elif args.cmd == "per-run":
        res = per_run_toml(args.snapshot.read_text(encoding="utf-8"), args.root, args.window)
        args.out.write_text(res.text, encoding="utf-8")
        print(json.dumps(res.record()["deviations"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
