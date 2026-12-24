"""The census code the label-free scorer reuses BY SHA (TASKPLAN-XB2 XB2-C, m5; DESIGN-XPROMPT 10.4 M4, M8).

The files beside this loader are BYTE COPIES of tools that live outside git (the P4 census of session 146), stored as
DATA (``*.py.txt``) so that ruff and pyright never read them and no shared lint file is edited (the tool index's
``fold_cardpin.py.txt`` is the precedent). Nothing here re-types or edits them:

* ``p4lib.py.txt`` = ``/home/user/km-runs/s146/p4/tools/p4lib.py`` (sha256 81a5da55..., pinned by DESIGN 10.4 M4): the
  surface tests (pronoun, lower_generic, heading, doc_title, numeric_date, long_gt8, short_le3) and the coarse type map.
* ``p04b_quote_diag.py.txt`` = ``/home/user/km-runs/s146/p4/tools/p04b_quote_diag.py`` (sha256 74985688...): ``classify``,
  the census's quote breakdown (M8's breakdown, printed only).
* ``docnouns.txt``: the nouns the frozen prompt names for the document being read (H3d's population; its own header
  names the prompt lines).

THE SHA DOOR: every file's bytes must hash to BOTH its line in ``SHA256SUMS`` and the value pinned in :data:`PINNED`;
a moved byte refuses (:class:`CensusDoorError`). The bytes hashed are the bytes executed or parsed (one read). A module
is BUILT from its bytes (``compile`` + ``exec`` into a fresh module object that is never put in ``sys.modules``); only
its functions are used and its ``main()`` never runs (its ``__name__`` is not ``"__main__"``). The P4 DB helper that
``p04b`` imports at module level (``from p4db import ro``) is replaced, for the duration of the build only, by a shim
whose ``ro`` REFUSES any connection: the census copy can never reach a store.

``s30_relations.py`` (P6's classifier, M8's "share only a model can fix") is NOT copied: it inserts a run directory's
frozen ``src`` snapshot at the head of ``sys.path`` at import and needs ``s10_subject`` with it, so it does not import
without its store context (TASKPLAN-XB2 CD-3: the P6 split is a ledger line, it carries no act).
"""

from __future__ import annotations

import hashlib
import sys
import types
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import Any, NoReturn

HERE = Path(__file__).resolve().parent
SUMS_FILE = "SHA256SUMS"

#: The sha256 each data file must carry (p4lib's is DESIGN-XPROMPT 10.4 M4's pin; the other two are this lane's).
PINNED: Mapping[str, str] = {
    "p4lib.py.txt": "81a5da5576b3170ec0cd3b0548d5edaa3193827dbb8d7e3af9ba7912c931c687",
    "p04b_quote_diag.py.txt": "74985688fb229b39a2919c327b86e2ba3a7a4432e555c56b3849ee769d81b7cb",
    "docnouns.txt": "1e63ab0e9f3a4014c6adb03e1c6b29fa96902f83ce6f9cd1980918f2c482cfe8",
}


class CensusDoorError(RuntimeError):
    """A census byte moved, a pin is missing, or the copy tried to reach a store."""


def _sums(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (root / SUMS_FILE).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        if not name or len(digest) != 64:
            raise CensusDoorError(f"{SUMS_FILE}: malformed line {line!r}")
        out[name.strip()] = digest
    return out


def verified_bytes(name: str, root: Path = HERE, pinned: Mapping[str, str] = PINNED) -> bytes:
    """The bytes of census file ``name`` after the sha door: equal to SHA256SUMS AND to :data:`PINNED`, else refuse."""
    want = pinned.get(name)
    if want is None:
        raise CensusDoorError(f"{name}: no pinned sha256")
    data = (root / name).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    listed = _sums(root).get(name)
    if listed != want:
        raise CensusDoorError(f"{name}: SHA256SUMS lists {listed!r}, the pin is {want}")
    if got != want:
        raise CensusDoorError(f"{name}: sha256 {got} differs from the pin {want}")
    return data


def _refuse_connect(*_a: Any, **_k: Any) -> NoReturn:
    raise CensusDoorError(
        "the census copy never connects to a store (p4db / p6db are refusing shims)"
    )


def _refusing_db_module(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__dict__["ro"] = _refuse_connect
    mod.__dict__["show"] = _refuse_connect
    mod.__dict__["scan"] = _refuse_connect
    return mod


def _exec_module(
    data: bytes, filename: str, modname: str, shims: Mapping[str, types.ModuleType]
) -> types.ModuleType:
    """A fresh module object built from ``data`` (never put in ``sys.modules``); ``shims`` are visible in
    ``sys.modules`` during the build ONLY (the previous entries are restored, an absent one removed)."""
    mod = types.ModuleType(f"xprompt.census.{modname}")
    mod.__file__ = filename
    code = compile(data, filename, "exec", dont_inherit=True)
    saved = {k: sys.modules.get(k) for k in shims}
    try:
        sys.modules.update(shims)
        exec(code, mod.__dict__)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return mod


def _db_shims() -> dict[str, types.ModuleType]:
    return {"p4db": _refusing_db_module("p4db"), "p6db": _refusing_db_module("p6db")}


def build_module(
    filename: str,
    modname: str,
    root: Path = HERE,
    pinned: Mapping[str, str] = PINNED,
) -> types.ModuleType:
    """A module built from the door-checked bytes of census file ``filename`` (the P4 / P6 DB helpers are the
    refusing shims during the build)."""
    data = verified_bytes(filename, root, pinned)
    return _exec_module(data, str(root / filename), modname, _db_shims())


def build_from_path(path: Path, modname: str, expected_sha256: str) -> types.ModuleType:
    """A module built from a census file OUTSIDE this directory (the original, for the equality check), refused
    unless its bytes hash to ``expected_sha256``."""
    data = Path(path).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != expected_sha256:
        raise CensusDoorError(
            f"{Path(path).name}: sha256 {got} differs from the pin {expected_sha256}"
        )
    return _exec_module(data, str(path), modname, _db_shims())


@cache
def p4lib() -> types.ModuleType:
    """The P4 census library (surface_flags, coarse_class, norm, t_lower, ...)."""
    return build_module("p4lib.py.txt", "p4lib")


@cache
def p04b() -> types.ModuleType:
    """The P4 quote diagnosis (``classify``; its ``main`` would refuse: ``ro`` is the refusing shim)."""
    return build_module("p04b_quote_diag.py.txt", "p04b_quote_diag")


def quote_classify() -> Callable[..., str]:
    """``p04b.classify(q, own, own_n, others, others_n)``."""
    return p04b().classify


def quote_norm() -> Callable[[str], str]:
    """``p04b.nrm``: the normalisation ``classify`` expects for its ``own_n`` / ``others_n`` arguments."""
    return p04b().nrm


@cache
def docnouns() -> Mapping[str, frozenset[str]]:
    """language -> the document nouns, each through ``p4lib().norm`` (compare ``p4lib().norm(surface)``)."""
    text = verified_bytes("docnouns.txt").decode("utf-8")
    out: dict[str, set[str]] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        lang, sep, noun = line.partition("\t")
        if not sep or not noun.strip():
            raise CensusDoorError(f"docnouns.txt: malformed line {line!r}")
        out.setdefault(lang.strip(), set()).add(p4lib().norm(noun.strip()))
    return {k: frozenset(v) for k, v in out.items()}


def provenance() -> dict[str, str]:
    """name -> sha256 of every census file (after the door), for the scorer's output header."""
    return {name: hashlib.sha256(verified_bytes(name)).hexdigest() for name in sorted(PINNED)}
