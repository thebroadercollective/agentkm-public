"""Pins, identity reads and the freeze rule's store reads for B1's capture (CARD-B1-EXT r1 section 11 PR-1 .. PR-5,
4.2, 4.3 F3 / F4 / F6; REVIEW-B1-EXT-r1 m-A, X-3, m-B, N-1). Zero model cost except the two embed checks of F3, which
make embed calls only (a handful of requests on the leg's own retrieval embed aliases) and run inside the leg's window.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.pins pr1 --dump F --dump-sha S --manifest NAME=ROOT:MANIFEST:SHA ...
    ... pr2 --pin <sha>                 the pin: resolves, contained in origin/main, km.toml / uv.lock sha256, and
                                        "runs the pin" (m-A) on THIS checkout
    ... pr3 [--copy-to DIR]             the host-local files the pin does not hold (models/, the embed sentinel pins)
    ... pr4                             the paths record: file readers in the turn's packages (by grep, counts)
    ... pr5                             the serve's identity through the gateway (never a background probe, PLANE.18)
    ... pgvector --db <clone>           N-1: the host's pgvector package, the extension, the library default and the
                                        effective iterative-scan setting of a retrieval session

"RUNS THE PIN" (m-A, BINDING): the tree of src, km.toml, prompts, migrations, deploy and uv.lock is EQUAL to the pin's
(``git diff <pin> -- <those>`` empty, the working tree included), with lane A's eval/tools files on top; run.json records
the pin AND the tool's commit; F4 compares the tree equality and the tool commit across legs.

F3 (b) (X-3): n chunks of the capture copy re-embedded through the leg's text alias with the ingest stage's own input
builder (``km.ingest.embed.build_embed_inputs``), cosine against the stored ``km.chunks.embedding`` printed. Its n and
pass floor are REQUIRED arguments (fixed by record before the rehearsal, never defaulted here). LIMIT (m-B): text model
only; the stored visual vectors are image embeddings of files in the unkept pages tree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from convask.calls import canonical_sha

#: CARD-B1-EXT 3.2 / PR-2: the pin, fixed and never re-named.
CARD_PIN = "27a8fa8d167ee424051005f71fd03e468c399124"
#: X-3 (REVIEW-B1-EXT-r1), fixed by record in D-1988: F3 (b)'s n, floor and seed, and F3 (a)'s reference floor. A LIVE
#: leg runs these values and no others (REVIEW-CAPTURE-fold m-R1); only a rehearsal may pass its own.
STORE_CHECK_N = 32
STORE_CHECK_FLOOR = 0.999
STORE_CHECK_SEED = "b1cap-k0"
REFERENCE_FLOOR = 0.999
#: m-A: the paths whose tree must equal the pin's.
PIN_PATHS: tuple[str, ...] = ("src", "km.toml", "prompts", "migrations", "deploy", "uv.lock")
#: The capture tool's own files (its commit is recorded beside the pin).
TOOL_PATHS: tuple[str, ...] = ("eval/tools/convask",)

#: PR-3: the host-local files the pin does not hold, with the sha256 the card records (read 2026-12-11).
HOST_LOCAL_FILES: dict[str, str] = {
    "models/lid.176.bin": "7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e",
    "models/bge-m3-tokenizer.json": "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08",
    "models/qwen3-reranker-tokenizer.json": "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4",
    "src/km/common/data/embed_sentinel_km-embed-text-retrieval.json": (
        "2c9c84df32e654590865679ac75c45598ab5067b222e2b5cf602ea0ebe243b58"
    ),
    "src/km/common/data/embed_sentinel_km-embed-visual-retrieval.json": (
        "9f15ee70b252f0b6a59ff75141daac57ed62dafd340fad6a25262c5f17f1bea6"
    ),
    "src/km/common/data/embed_sentinel_km-embed-text-ingestion.json": (
        "ced7bc2e803bd1fa141f0517ffcd698a998931b0f450779e0614df5f81ffc5b8"
    ),
    "src/km/common/data/embed_sentinel_km-embed-visual-ingestion.json": (
        "a405743c9b5577f081e7544b52aa05c1799057a4b1e61a89ec6699e0428188c2"
    ),
}

#: F6 / T-A4: the tables a first turn writes (DESIGN-OI1165 F9 + the review's 3.3: six by read; the write census test
#: registers the list on the lane DB).
REGISTERED_WRITES: tuple[str, ...] = (
    "km.answers",
    "km.audit_log",
    "km.conversation_sources",
    "km.conversations",
    "km.degradations",
    "km.retrieval_traces",
)

#: F6: the tables retrieval reads, digested by ids and text hashes (never a vector column: MIG.06's cost class).
RETRIEVAL_READ_DIGESTS: dict[str, str] = {
    "km.chunks": "SELECT count(*), md5(string_agg(chunk_id::text || ':' || md5(text) || ':' || retrievable::text, ','"
    " ORDER BY chunk_id)) FROM km.chunks",
    "km.documents": "SELECT count(*), md5(string_agg(doc_id::text || ':' || status, ',' ORDER BY doc_id))"
    " FROM km.documents",
    "km.entities": "SELECT count(*), md5(string_agg(entity_id::text || ':' || status || ':' ||"
    " coalesce(merged_into::text, ''), ',' ORDER BY entity_id)) FROM km.entities",
    "km.entity_aliases": "SELECT count(*), md5(string_agg(entity_id::text || ':' || md5(alias), ','"
    " ORDER BY entity_id, alias)) FROM km.entity_aliases",
    "km.pages": "SELECT count(*), md5(string_agg(page_id::text || ':' || current_rev::text, ',' ORDER BY page_id))"
    " FROM km.pages",
    "km.claims": "SELECT count(*), md5(string_agg(claim_id::text || ':' || coalesce(superseded_by::text, ''), ','"
    " ORDER BY claim_id)) FROM km.claims",
    "km.tensions": "SELECT count(*), md5(string_agg(tension_id::text || ':' || status || ':' || visibility, ','"
    " ORDER BY tension_id)) FROM km.tensions",
    "km.config": "SELECT count(*), md5(string_agg(key || ':' || md5(value::text), ',' ORDER BY key)) FROM km.config",
}


def sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _git_env() -> dict[str, str]:
    """REVIEW-CAPTURE-fold2 m-F2: the process environment WITHOUT any GIT_* variable (GIT_DIR / GIT_WORK_TREE /
    GIT_INDEX_FILE would make ``git -C <repo>`` read ANOTHER tree or index than the checkout the leg imports)."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(repo: Path, *args: str) -> tuple[int, str]:
    p = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=_git_env(),
    )
    return p.returncode, p.stdout.strip()


def index_flagged(repo: Path, paths: Sequence[str]) -> list[str]:
    """m-F2: index entries under ``paths`` flagged assume-unchanged (``git ls-files -v``: a lower-case tag) or
    skip-worktree (tag ``S``): either hides a working-tree edit from ``git diff`` / ``git status``."""
    rc, out = _git(repo, "ls-files", "-v", "--", *paths)
    if rc != 0:
        return ["<git ls-files -v failed>"]
    flagged = []
    for line in out.splitlines():
        tag, _, path = line.partition(" ")
        if tag and (tag.islower() or tag == "S"):
            flagged.append(path)
    return sorted(flagged)


# ------------------------------------------------------------------------------------------------ PR-2 / m-A


def pin_tree(repo: Path, pin: str, paths: Sequence[str] = PIN_PATHS) -> dict[str, Any]:
    """m-A: is this checkout's tree (working tree included) under ``paths`` equal to ``pin``'s? Plus the tool's commit."""
    rc, full = _git(repo, "rev-parse", "--verify", f"{pin}^{{commit}}")
    if rc != 0:
        return {
            "pin": pin,
            "resolves": False,
            "equal": False,
            "paths": list(paths),
            "differ": ["<pin unresolved>"],
        }
    rc_d, differ = _git(repo, "diff", "--name-only", full, "--", *paths)
    rc_u, untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "--", *paths)
    files = sorted(
        {*(differ.splitlines() if differ else []), *(untracked.splitlines() if untracked else [])}
    )
    _rc, head = _git(repo, "rev-parse", "HEAD")
    _rc, tool = _git(repo, "log", "-1", "--format=%H", "--", *TOOL_PATHS)
    _rc, dirty = _git(repo, "status", "--porcelain", "--", *TOOL_PATHS)
    flagged = index_flagged(repo, paths)
    flagged_tool = index_flagged(repo, TOOL_PATHS)
    return {
        "pin": full,
        "resolves": True,
        "paths": list(paths),
        "equal": rc_d == 0 and rc_u == 0 and not files and not flagged,
        "differ": files,
        "index_flagged": flagged,
        "head": head,
        "tool_commit": tool or None,
        "tool_dirty": bool(dirty) or bool(flagged_tool),
        "tool_index_flagged": flagged_tool,
    }


def pin_record(repo: Path, pin: str, *, main_ref: str = "origin/main") -> dict[str, Any]:
    """PR-2: the pin resolves, is contained in ``main_ref``, and its km.toml / uv.lock sha256."""
    rc, full = _git(repo, "rev-parse", "--verify", f"{pin}^{{commit}}")
    out: dict[str, Any] = {"pin": pin, "resolves": rc == 0, "commit": full if rc == 0 else None}
    if rc != 0:
        return out
    anc = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", full, main_ref],
        capture_output=True,
        check=False,
        env=_git_env(),
    )
    out["contained_in"] = {main_ref: anc.returncode == 0}
    for f in ("km.toml", "uv.lock"):
        p = subprocess.run(
            ["git", "-C", str(repo), "show", f"{full}:{f}"],
            capture_output=True,
            check=False,
            env=_git_env(),
        )
        out[f"{f}_sha256"] = hashlib.sha256(p.stdout).hexdigest() if p.returncode == 0 else None
    return out


# ------------------------------------------------------------------------------------------------ "executes the pin"


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def executes_the_pin(
    repo: Path,
    *,
    pin: str,
    toml_arg: Path | None,
    environ: Mapping[str, str],
    km_file: Path | None,
    repo_root: Path,
    card_pin: str = CARD_PIN,
) -> dict[str, Any]:
    """REVIEW-CAPTURE-fold MAJOR-2: does the leg EXECUTE the checkout "runs the pin" reads? The ``km`` package imported
    (``km_file``) must lie under ``repo/src`` (a PYTHONPATH without the worktree's src falls through to the shared venv's
    editable install of ANOTHER checkout); km's ``REPO_ROOT`` must be ``repo``; the km.toml the leg loads (``--toml``,
    else ``KM_TOML``, else ``REPO_ROOT/km.toml``, as ``load_config`` resolves it) must be ``repo/km.toml`` by path and by
    sha256, and an exported ``KM_TOML`` (read by every other ``load_config`` of the process) must name it too; and
    ``pin`` must resolve to the card's pin (a constant). Pure over its inputs apart from one ``git rev-parse``."""
    repo = Path(repo).resolve()
    want = repo / "km.toml"
    env_toml = environ.get("KM_TOML") or None
    loaded = (
        Path(toml_arg) if toml_arg is not None else Path(env_toml or (Path(repo_root) / "km.toml"))
    )
    rc, full = _git(repo, "rev-parse", "--verify", f"{pin}^{{commit}}")
    loaded_sha = sha256_file(loaded)
    repo_sha = sha256_file(want)
    return {
        "repo": str(repo),
        "km_file": None if km_file is None else str(Path(km_file).resolve()),
        "km_under_repo_src": km_file is not None and _under(Path(km_file), repo / "src"),
        "repo_root": str(Path(repo_root).resolve()),
        "repo_root_is_repo": Path(repo_root).resolve() == repo,
        "toml_arg": None if toml_arg is None else str(toml_arg),
        "km_toml_env": env_toml,
        "km_toml_env_ok": env_toml is None or Path(env_toml).resolve() == want.resolve(),
        "toml_loaded": str(loaded.resolve()),
        "toml_is_repo": loaded.resolve() == want.resolve(),
        "toml_loaded_sha256": loaded_sha,
        "toml_repo_sha256": repo_sha,
        "toml_sha_equal": loaded_sha is not None and loaded_sha == repo_sha,
        "pin_arg": pin,
        "pin_resolved": full if rc == 0 else None,
        "card_pin": card_pin,
        "pin_is_card_pin": rc == 0 and full == card_pin,
    }


def executes_the_pin_reading(
    repo: Path, *, pin: str, toml_arg: Path | None, environ: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """:func:`executes_the_pin` over THIS process: the ``km`` package actually imported and its REPO_ROOT."""
    import km
    from km.common import config as kc

    km_file = getattr(km, "__file__", None)
    return executes_the_pin(
        repo,
        pin=pin,
        toml_arg=toml_arg,
        environ=os.environ if environ is None else environ,
        km_file=None if km_file is None else Path(km_file),
        repo_root=kc.REPO_ROOT,
    )


# ------------------------------------------------------------------------------------------------ PR-1


def verify_manifest(root: Path, manifest: Path) -> dict[str, Any]:
    """``sha256sum -c`` of ``manifest`` from ``root``: rc, lines checked, lines failed (no file content read here)."""
    p = subprocess.run(
        ["sha256sum", "--quiet", "-c", str(manifest.resolve())],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    lines = sum(1 for x in manifest.read_text(encoding="utf-8").splitlines() if x.strip())
    failed = sum(
        1 for x in p.stdout.splitlines() if x.rstrip().endswith(("FAILED", "FAILED open or read"))
    )
    return {
        "manifest": str(manifest),
        "manifest_sha256": sha256_file(manifest),
        "rc": p.returncode,
        "files": lines,
        "failed": failed,
    }


def verify_keep(
    *,
    dump: Path,
    dump_sha: str,
    manifests: Sequence[tuple[str, Path, Path, str]],
    clone: str | None = None,
    clone_present: Callable[[str], bool] | None = None,
    identity_record: Path | None = None,
    identity_sha: str | None = None,
) -> dict[str, Any]:
    """PR-1: the kept dump by sha256, each kept tree by ``sha256sum -c`` of its manifest (with the manifest's own
    sha256 against the recorded one), the K0 clone's presence and its identity record's sha256."""
    got = sha256_file(dump)
    out: dict[str, Any] = {
        "dump": {
            "path": str(dump),
            "sha256": got,
            "expected": dump_sha,
            "equal": got == dump_sha,
            "bytes": dump.stat().st_size if dump.exists() else None,
        },
        "trees": {},
    }
    ok = got == dump_sha
    for name, root, manifest, msha in manifests:
        r = verify_manifest(root, manifest)
        r["expected_manifest_sha256"] = msha
        r["ok"] = r["rc"] == 0 and r["failed"] == 0 and r["manifest_sha256"] == msha
        out["trees"][name] = r
        ok = ok and r["ok"]
    if clone is not None and clone_present is not None:
        present = clone_present(clone)
        out["clone"] = {"name": clone, "present": present}
        ok = ok and present
    if identity_record is not None:
        isha = sha256_file(identity_record)
        out["identity_record"] = {
            "path": str(identity_record),
            "sha256": isha,
            "expected": identity_sha,
            "equal": isha == identity_sha,
        }
        ok = ok and isha == identity_sha
    out["ok"] = ok
    return out


# ------------------------------------------------------------------------------------------------ PR-3 / F4


def host_local(repo: Path, expected: Mapping[str, str] = HOST_LOCAL_FILES) -> dict[str, Any]:
    """PR-3 / F4: the sha256 of each host-local file (models/ and the four embed sentinel pins) against the card's."""
    files = {}
    for rel, want in sorted(expected.items()):
        got = sha256_file(repo / rel)
        files[rel] = {"sha256": got, "expected": want, "equal": got == want}
    return {"files": files, "ok": all(f["equal"] for f in files.values())}


def copy_host_local(
    repo: Path, dest: Path, expected: Mapping[str, str] = HOST_LOCAL_FILES
) -> dict[str, Any]:
    """PR-3's copy: each file copied under ``dest`` (its relative path kept) and verified by sha256 after the copy."""
    out = {}
    for rel, want in sorted(expected.items()):
        src = repo / rel
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        got = sha256_file(dst)
        out[rel] = {"copied_sha256": got, "expected": want, "equal": got == want}
    return {"dest": str(dest), "files": out, "ok": all(f["equal"] for f in out.values())}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_versions(uv_lock: Path) -> dict[str, str]:
    import tomllib

    data = tomllib.loads(uv_lock.read_text(encoding="utf-8"))
    return {
        _norm(p["name"]): str(p.get("version")) for p in data.get("package", []) if p.get("version")
    }


def installed_versions() -> dict[str, str]:
    from importlib import metadata

    out: dict[str, str] = {}
    for d in metadata.distributions():
        name = d.metadata["Name"]
        if name:
            out[_norm(name)] = str(d.version)
    return out


def env_digest(uv_lock: Path, installed: Mapping[str, str] | None = None) -> dict[str, Any]:
    """F4: the installed environment's digest and every package whose installed version differs from the lock's."""
    inst = dict(installed if installed is not None else installed_versions())
    lock = lock_versions(uv_lock)
    differ = sorted(
        {
            n: {"installed": inst[n], "lock": v}
            for n, v in lock.items()
            if n in inst and inst[n] != v
        }.items()
    )
    missing = sorted(n for n in lock if n not in inst)
    return {
        "installed_sha256": canonical_sha(sorted(inst.items())),
        "uv_lock_sha256": sha256_file(uv_lock),
        "differ": [{"name": n, **v} for n, v in differ],
        "not_installed": len(missing),
        "equal": not differ,
    }


# ------------------------------------------------------------------------------------------------ PR-4


_READ_PAT = re.compile(
    r"\bopen\(|\.read_text\(|\.read_bytes\(|\.open\(|cfg\.paths|config\.paths|derived_dir|\[\"paths\"\]|\.paths\["
)


def paths_readers(
    repo: Path, packages: Sequence[str] = ("src/km/retrieval", "src/km/conversation")
) -> dict[str, Any]:
    """PR-4's zero-cost read: every line in the turn's packages that opens a file or reads [paths] (file:line only;
    the stated basis is REVIEW-B1-EXT-r0 1.3, the showing is the paths canary T-A8)."""
    hits: list[str] = []
    for pkg in packages:
        for py in sorted((repo / pkg).rglob("*.py")):
            for i, line in enumerate(py.read_text(encoding="utf-8").splitlines(), start=1):
                if _READ_PAT.search(line) and not line.lstrip().startswith("#"):
                    hits.append(f"{py.relative_to(repo)}:{i}")
    return {"packages": list(packages), "reader_lines": hits, "n": len(hits)}


# ------------------------------------------------------------------------------------------------ PR-5 / F3


#: m-4: the litellm_params keys dropped from the settings digest: credentials only. A broad "token" match dropped
#: ``max_tokens`` (a per-alias change F3 must see); a key is a secret when it IS one of these names or ends in one.
_SECRET = re.compile(
    r"^token$|(?:^|_)(?:api_key|key|secret|secret_access_key|access_key_id|session_token|access_token"
    r"|refresh_token|bearer_token|auth_token|ad_token|password|credentials?|authorization|client_secret)$",
    re.IGNORECASE,
)


#: m-R4: segment words that mark a credential once a key is normalised (lower case, every non-alphanumeric run "_").
_SECRET_WORDS = frozenset(
    {"auth", "authorization", "password", "passwd", "credential", "credentials", "bearer", "cookie"}
)


def _is_secret(key: str) -> bool:
    """A credential-named key, matched AFTER normalising the name (lower case, every non-alphanumeric run to "_", so
    ``X-Api-Key``, ``Proxy-Authorization`` and ``apikey`` are caught: REVIEW-CAPTURE-fold m-R4): the listed names; any
    segment containing ``key`` or ``secret``; any segment that is or ends in ``token`` (fail closed, m-4), except a
    price (``*_cost_per_token``). A plural count (``max_tokens``, ``budget_tokens``) and ``tokenizer`` are settings."""
    k = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    if _SECRET.search(k):
        return True
    if k.endswith("cost_per_token"):
        return False
    for seg in k.split("_"):
        if "key" in seg or "secret" in seg or seg in _SECRET_WORDS or seg.endswith("token"):
            return True
    return False


def _scrub(v: Any) -> Any:
    """Credential-named keys dropped at every depth (an ``extra_headers`` table can carry an Authorization header)."""
    if isinstance(v, dict):
        return {str(k): _scrub(x) for k, x in sorted(v.items()) if not _is_secret(str(k))}
    if isinstance(v, list):
        return [_scrub(x) for x in v]
    return v


def gateway_settings(body: Any, aliases: Iterable[str]) -> dict[str, Any]:
    """Per alias: its gateway rows' ``litellm_params`` minus secret-like keys, and their canonical sha256 (PR-5, F3)."""
    rows = (body or {}).get("data") if isinstance(body, dict) else body
    want = set(aliases)
    out: dict[str, list[dict[str, Any]]] = {a: [] for a in sorted(want)}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("model_name") not in want:
            continue
        params = row.get("litellm_params") if isinstance(row.get("litellm_params"), dict) else {}
        out[str(row["model_name"])].append(_scrub(params))
    return {a: {"rows": v, "sha256": canonical_sha(v)} for a, v in out.items()}


def serve_identity(
    aliases: Sequence[str],
    *,
    base_url: str | None,
    api_key: str | None,
    reader: Callable[[str], dict[str, Any] | None] | None = None,
    model_info: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """PR-5: every alias's engine-reported identity (root, served name, build, window, quantization and prefix-caching
    fields as the engine reports them; PLANE.07) and the gateway's alias map and per-alias settings digest. A read at
    the point of use only (PLANE.18): never call this from a background loop."""
    from km.common.serving import _fetch_model_info, _routes_from_model_info, engine_serve_identity

    read = reader or (lambda a: engine_serve_identity(a, base_url=base_url, api_key=api_key))
    body = (
        model_info()
        if model_info is not None
        else _fetch_model_info(str(base_url), api_key, None, 8.0)
    )
    routes = _routes_from_model_info(body)
    return {
        "read_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "identity": {a: read(a) for a in aliases},
        "routes": {a: (None if a not in routes else routes[a]._asdict()) for a in aliases},
        "gateway_settings": gateway_settings(body, aliases),
    }


def _cos(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if not na or not nb:
        return float("nan")
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


def embed_reference_check(
    client: Any,
    alias: str,
    *,
    pin_file: Path,
    expected_sha: str,
    floor: float,
    dimensions: int | None = None,
) -> dict[str, Any]:
    """F3 (a): ONE reference probe of ``alias`` (``probe_embedding_endpoint(use_reference=True)``, the `km embed-probe`
    read) against the pin file kept under PR-3. A missing or changed pin file is a miss (C2b would be SKIPPED silently
    on a missing pin). The head sentinel's cosine against the pinned vector is printed whatever the verdict.
    ``dimensions`` is the MRL width the pin was written at, passed exactly as `km embed-probe` passes it
    (cli/main.py _model_and_dims: None for the text family, visual_dim(cfg) for the visual one; D-2018)."""
    sha = sha256_file(pin_file)
    out: dict[str, Any] = {
        "alias": alias,
        "pin_file": str(pin_file),
        "pin_sha256": sha,
        "expected": expected_sha,
        "floor": floor,
    }
    if sha != expected_sha:
        return {**out, "ok": False, "reason": "pin file missing or not the kept one"}
    pinned = json.loads(pin_file.read_text(encoding="utf-8")).get("vector") or []
    heads: list[list[float]] = []
    inner = client._post_embeddings

    def recording(inputs: Any, model: Any, dimensions: Any, start: Any) -> Any:
        vecs = inner(inputs, model, dimensions, start)
        if vecs:
            heads.append(list(vecs[0]))
        return vecs

    client._post_embeddings = recording
    try:
        failures, dim = client.probe_embedding_endpoint(
            model=alias, dimensions=dimensions, use_reference=True
        )
    finally:
        client._post_embeddings = inner
    cos = _cos(heads[0], pinned) if heads and len(heads[0]) == len(pinned) else float("nan")
    ok = not failures and not math.isnan(cos) and cos >= floor
    return {
        **out,
        "dim": dim,
        "requested_dimensions": dimensions,
        "failures": failures,
        "head_cos": None if math.isnan(cos) else round(cos, 6),
        "ok": ok,
    }


_STORE_SAMPLE_SQL = (
    "SELECT c.chunk_id, c.doc_id FROM km.chunks c"
    " WHERE c.retrievable AND c.embedding IS NOT NULL AND c.kind IN ('text', 'table')"
    " AND (CAST(:docs AS uuid[]) IS NULL OR c.doc_id = ANY(CAST(:docs AS uuid[])))"
    " ORDER BY md5(c.chunk_id::text || :seed), c.chunk_id LIMIT :n"
)


def embed_store_check(
    conn: Any,
    embed: Callable[[list[str]], list[list[float]]],
    *,
    n: int,
    floor: float,
    seed: str,
    alias: str,
    docs: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """F3 (b) (X-3): ``n`` text / table chunks of the copy, drawn deterministically by ``seed``, re-embedded through
    ``embed`` (the leg's text alias) from the ingest stage's own input builder over each chunk's document, cosine
    against the stored ``km.chunks.embedding``. PASS iff all ``n`` were read and the minimum cosine >= ``floor``.
    ``n`` and ``floor`` have no default: they are fixed by record before the rehearsal. ``docs`` narrows the draw to
    those documents (a test's own seeded rows); the leg draws from the whole copy."""
    from sqlalchemy import text

    from km.ingest.embed import stored_embed_inputs

    if n < 1 or not (0.0 < floor <= 1.0):
        raise ValueError("embed_store_check needs n >= 1 and a floor in (0, 1]")
    picked = conn.execute(
        text(_STORE_SAMPLE_SQL),
        {"seed": seed, "n": n, "docs": None if docs is None else list(docs)},
    ).all()
    by_doc: dict[Any, list[Any]] = {}
    for r in picked:
        by_doc.setdefault(r.doc_id, []).append(r.chunk_id)
    inputs: list[tuple[Any, str]] = []
    for doc_id, ids in by_doc.items():
        # what the stored vectors were made from, the document's own search header included (OI-1156)
        built = stored_embed_inputs(conn, doc_id)
        inputs.extend((cid, built[cid]) for cid in ids if cid in built)
    stored: dict[Any, list[float]] = {}
    if inputs:
        rows = conn.execute(
            text("SELECT chunk_id, embedding::text AS v FROM km.chunks WHERE chunk_id = ANY(:ids)"),
            {"ids": [c for c, _ in inputs]},
        ).all()
        stored = {r.chunk_id: [float(x) for x in r.v.strip("[]").split(",")] for r in rows}
    vecs = embed([t for _, t in inputs]) if inputs else []
    cos = [
        {"chunk_id": str(cid), "cos": round(_cos(v, stored[cid]), 6)}
        for (cid, _t), v in zip(inputs, vecs, strict=True)
        if cid in stored
    ]
    vals = [c["cos"] for c in cos]
    mn = min(vals) if vals else None
    ok = len(cos) == n and mn is not None and mn >= floor
    return {
        "alias": alias,
        "n": n,
        "floor": floor,
        "seed": seed,
        "read": len(cos),
        "min_cos": mn,
        "cosines": cos,
        "ok": ok,
    }


# ------------------------------------------------------------------------------------------------ N-1


def pgvector_record(
    conn: Any,
    *,
    cfg_toml: Mapping[str, Any] | None = None,
    package: Callable[[], str | None] | None = None,
) -> dict[str, Any]:
    """N-1: the host's pgvector package version, the extension's SQL version, the library's default of
    ``hnsw.iterative_scan`` (read after a vector cast loads the library) and, given the leg's config, the value a
    retrieval session applies (``set_retrieval_session``)."""
    from sqlalchemy import text

    def dpkg() -> str | None:
        p = subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}", "postgresql-17-pgvector"],
            capture_output=True,
            text=True,
            check=False,
        )
        return p.stdout.strip() or None if p.returncode == 0 else None

    out: dict[str, Any] = {"package_version": (package or dpkg)()}
    out["extversion"] = conn.execute(
        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    ).scalar()
    conn.execute(text("SELECT '[1]'::vector"))
    row = conn.execute(
        text(
            "SELECT boot_val, reset_val, setting FROM pg_settings WHERE name = 'hnsw.iterative_scan'"
        )
    ).first()
    out["iterative_scan_library_default"] = None if row is None else row.boot_val
    out["iterative_scan_server_default"] = None if row is None else row.reset_val
    if cfg_toml is not None:
        from km.retrieval.hybrid import set_retrieval_session

        with conn.begin_nested():
            set_retrieval_session(conn, dict(cfg_toml))
            out["iterative_scan_effective"] = conn.execute(
                text("SELECT current_setting('hnsw.iterative_scan', true)")
            ).scalar()
    return out


# ------------------------------------------------------------------------------------------------ F6 / store reads


def database_comment(conn: Any, db: str) -> str | None:
    from sqlalchemy import text

    return conn.execute(
        text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = :d"),
        {"d": db},
    ).scalar()


def read_trace_row(engine: Any, trace_id: Any) -> dict[str, Any] | None:
    """The stored trace's router, stages, selected and turn_context (read back after the turn committed)."""
    from sqlalchemy import text

    with engine.connect() as c:
        row = (
            c.execute(
                text(
                    "SELECT router, stages, selected, turn_context FROM km.retrieval_traces WHERE trace_id = :t"
                ),
                {"t": trace_id},
            )
            .mappings()
            .first()
        )
    return None if row is None else dict(row)


def table_counters(conn: Any) -> dict[str, list[int]]:
    """F6: per km table, the tuple counters (inserted, updated, deleted) from pg_stat_user_tables."""
    from sqlalchemy import text

    conn.execute(text("SELECT pg_stat_clear_snapshot()"))
    rows = conn.execute(
        text(
            "SELECT schemaname || '.' || relname AS tbl, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables"
            " WHERE schemaname = 'km' ORDER BY 1"
        )
    ).all()
    return {str(r.tbl): [int(r.n_tup_ins), int(r.n_tup_upd), int(r.n_tup_del)] for r in rows}


#: PostgreSQL's PGSTAT_IDLE_INTERVAL (10 s): a backend that ended a transaction within PGSTAT_MIN_INTERVAL (1 s) of its
#: last flush DEFERS its table counters until it has been idle this long. Two reads closer together than this can agree
#: while such a flush is still pending, and the counters then move inside the leg (gate-4: km.sessions / km.stores,
#: written by earlier tests' pooled connections, read as F6 writes; shown in capture-scratch/proofs/stats-flush.out).
PGSTAT_IDLE_INTERVAL_S = 10.0


def stable_table_counters(
    engine: Any, *, tries: int = 6, pause_s: float = PGSTAT_IDLE_INTERVAL_S + 1.0
) -> dict[str, list[int]]:
    """Counters read until two reads ``pause_s`` apart agree; the default pause exceeds PostgreSQL's idle flush
    interval, so a deferred flush from another backend lands before the reading is taken (F6)."""
    engine.dispose()
    last: dict[str, list[int]] | None = None
    for _ in range(tries):
        with engine.connect() as c:
            now = table_counters(c)
        if now == last:
            return now
        last = now
        time.sleep(pause_s)
    return last or {}


def retrieval_digest(
    conn: Any, digests: Mapping[str, str] = RETRIEVAL_READ_DIGESTS
) -> dict[str, list[Any]]:
    from sqlalchemy import text

    out: dict[str, list[Any]] = {}
    for table, sql in sorted(digests.items()):
        n, md = conn.execute(text(sql)).one()
        out[table] = [int(n), md]
    return out


def census_problems(
    before: Mapping[str, Sequence[int]],
    after: Mapping[str, Sequence[int]],
    *,
    registered: Iterable[str] = REGISTERED_WRITES,
    digest_before: Mapping[str, Any] | None = None,
    digest_after: Mapping[str, Any] | None = None,
) -> list[str]:
    """F6: a table outside the registered write list whose counters moved, or a retrieval-read digest that changed."""
    reg = set(registered)
    problems = []
    for t in sorted(set(before) | set(after)):
        b = list(before.get(t) or (0, 0, 0))
        a = list(after.get(t) or (0, 0, 0))
        if a != b and t not in reg:
            problems.append(f"F6 {t} changed outside the registered write list ({b} -> {a})")
    if digest_before is not None or digest_after is not None:
        for t in sorted(set(digest_before or {}) | set(digest_after or {})):
            if (digest_before or {}).get(t) != (digest_after or {}).get(t):
                problems.append(f"F6 retrieval-read digest of {t} changed")
    return problems


# ------------------------------------------------------------------------------------------------ run.json block


def _read_only_pgvector(engine: Any, cfg_toml: Mapping[str, Any] | None) -> dict[str, Any]:
    """N-1 inside a READ ONLY transaction (MIG.12 / m-6), with the database it was read on."""
    from sqlalchemy import text

    with engine.connect() as c:
        c.execute(text("SET TRANSACTION READ ONLY"))
        db = c.execute(text("SELECT current_database()")).scalar()
        out = pgvector_record(c, cfg_toml=cfg_toml)
        c.rollback()
    return {**out, "database": db}


def leg_pins(
    repo: Path, pin: str, engine: Any, cfg: Any, *, keep: Sequence[str] = ()
) -> dict[str, Any]:
    """The run.json pins of one leg (4.2, F4): the pin and "runs the pin", the tool commit, km.toml / uv.lock sha256,
    the host-local files, the environment against uv.lock, N-1, the tree hashes, each conversation role's resolved
    prompt, the named kept manifests' sha256."""
    from km.conversation.turn import ROLE_CONV, ROLE_CONV_POINT, ROLE_CONV_RESHAPE
    from km.retrieval.composer import resolved_prompt_for

    prompts = {}
    for role in (ROLE_CONV_POINT, ROLE_CONV, ROLE_CONV_RESHAPE):
        rp = resolved_prompt_for(cfg, role)
        prompts[role] = {"id": rp.id, "sha256": rp.prompt_sha256, "source": rp.source}
    trees = {}
    for p in ("src/km", "prompts", "schemas"):
        _rc, h = _git(repo, "rev-parse", f"HEAD:{p}")
        trees[p] = h or None
    pgv = _read_only_pgvector(engine, cfg.toml)
    kept = {}
    for item in keep:
        name, _, path = item.partition("=")
        kept[name] = sha256_file(Path(path))
    return {
        "pin": pin_record(repo, pin),
        "pin_tree": pin_tree(repo, pin),
        "km_toml_sha256": sha256_file(repo / "km.toml"),
        "uv_lock_sha256": sha256_file(repo / "uv.lock"),
        "tree_hashes": trees,
        "host_local": host_local(repo),
        "environment": env_digest(repo / "uv.lock"),
        "pgvector": pgv,
        "conversation_prompts": prompts,
        "kept_manifests": kept,
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CARD-B1-EXT PR-1 .. PR-5 and N-1 as zero-cost reads")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("pr1")
    p1.add_argument("--dump", type=Path, required=True)
    p1.add_argument("--dump-sha", required=True)
    p1.add_argument("--manifest", action="append", default=[], help="name=ROOT:MANIFEST:SHA256")
    p1.add_argument("--clone")
    p1.add_argument("--identity-record", type=Path)
    p1.add_argument("--identity-sha")
    p2 = sub.add_parser("pr2")
    p2.add_argument("--pin", default=CARD_PIN)
    p3 = sub.add_parser("pr3")
    p3.add_argument("--copy-to", type=Path)
    sub.add_parser("pr4")
    p5 = sub.add_parser("pr5")
    p5.add_argument(
        "--aliases",
        default="km-generate,km-rerank,km-embed-text-retrieval,km-embed-visual-retrieval",
    )
    pg = sub.add_parser("pgvector")
    pg.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    repo = Path(__file__).resolve().parents[3]
    if a.cmd == "pr1":
        manifests = []
        for m in a.manifest:
            name, _, rest = m.partition("=")
            root, manifest, sha = rest.split(":")
            manifests.append((name, Path(root), Path(manifest), sha))
        present = None
        if a.clone:

            def present(name: str) -> bool:
                p = subprocess.run(
                    [
                        "sudo",
                        "-n",
                        "-u",
                        "postgres",
                        "psql",
                        "-XAtqc",
                        f"select count(*) from pg_database where datname='{name}'",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                return p.stdout.strip() == "1"

            if not re.fullmatch(r"[a-z0-9_]+", a.clone):
                raise SystemExit("clone name refused")
        out = verify_keep(
            dump=a.dump,
            dump_sha=a.dump_sha,
            manifests=manifests,
            clone=a.clone,
            clone_present=present,
            identity_record=a.identity_record,
            identity_sha=a.identity_sha,
        )
    elif a.cmd == "pr2":
        out = {**pin_record(repo, a.pin), "runs_the_pin": pin_tree(repo, a.pin)}
    elif a.cmd == "pr3":
        out = host_local(repo)
        if a.copy_to:
            out["copy"] = copy_host_local(repo, a.copy_to)
    elif a.cmd == "pr4":
        out = paths_readers(repo)
    elif a.cmd == "pr5":  # pragma: no cover - a live gateway read only (no test reaches a gateway)
        from km.common.config import load_config

        cfg = load_config()
        out = serve_identity(
            [x for x in a.aliases.split(",") if x],
            base_url=cfg.llm_base_url,
            api_key=cfg.llm_api_key,
        )
    else:
        from convask.driver import clone_dsn
        from km.common.config import driver_dsn, load_config
        from km.common.db import make_engine

        os.environ["KM_DATABASE_URL"] = clone_dsn(os.environ.get("KM_DATABASE_URL") or "", a.db)
        # OI-570: the DSN comes from the process environment only (never the /etc/km/env fallback); naming km itself
        # is a declared read (N-1 reads the server, the same for every database)
        driver_dsn(allow_production=True)
        cfg = load_config()
        eng = make_engine(cfg, role="api")
        try:
            out = _read_only_pgvector(eng, cfg.toml)
        finally:
            eng.dispose()
    print(json.dumps(out, indent=1, sort_keys=True, default=str))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
