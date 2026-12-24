"""The file step of a removal: the system's OWN copies of a removed document, and nothing else (D-03; R-147-72,
R-147-73; DK 1.9 THE RULED REMOVAL; MIG.09 with RC-3 pending the owner's signature).

WHAT IT DELETES, after the database commit only (database first, files second: a crash between the two leaves
orphan files, never a row without its file; the step then stays PENDING in the audit log and
``km.removal.core.finish_file_steps`` completes it, the next removal request calling that first):

* the system's INTAKE COPY: ``<[paths].raw>/<sha[0:2]>/<sha>.<ext>`` (``km.ingest.intake.finalize_raw``) and the
  atomic-write temp names ``.<sha>.…`` beside it;
* every PER-DOCUMENT entry of the derived tree: in each subtree :data:`DERIVED_TREES` classes per-document, the
  entries named ``<sha>`` or ``<sha>.…`` (and ``.<sha>.…`` temps) directly in it or in its ``<sha[0:2]>/`` shard (the
  canonical text and span map, the page images, the page text, the converted file, the claim capture
  ``claimcapture/<sha[0:2]>/<sha>/``);
* every PER-RECORD entry (:data:`DERIVED_TREES` ``by_record``): the runaway-generation captures of the document,
  ``runaway-capture/local-only/<day>/<capture id>.json``, whose ``doc_id`` field names it. Each file holds the whole
  prompt (the document's passages) and the answer: derived text, gone with the document (D-2133 REM-3, R-147-73).

THE CALLER HOLDS THE SHA LOCK (``km.removal.core``): the sha-keyed entries are content-addressed, so a re-submitted
file (R-147-71) shares them. The step is told so (``keep_sha_entries``) and then removes only the per-record entries.

A LOCK CAN BE LOST (its connection dies), and then the same file may come back while this step still runs. So no
sha-keyed entry is deleted under its own name (N-2): each is first RENAMED aside in its own directory
(``.<sha>.removing-<token>.<name>``), then the caller proves that it held the lock all along (``lock_held``), and only
then the set-aside entries are deleted: whatever is submitted afterwards is written under the real names. Without that
proof every entry goes back (never over a newer one) and the step says :data:`LOCK_LOST`. A set-aside raw copy that a
killed process left is put back by the next run when a document holds the sha again.

A PROBLEM NAMES ITS FILE (``FileProblem``: the path under its root and the document it belongs to, never content). A
capture belongs to the document its record names; a damaged one still names it in its first bytes (the writer puts
``doc_id`` first), so it holds up that document's step alone, and an empty file holds nothing.

WHAT IT NEVER TOUCHES: the SOURCE ORIGINAL (production has read access only, R-147-72): the path guard
(:class:`FileRoots`) refuses a root that is a symbolic link, that is not an absolute real directory, or that
overlaps another root or the intake directory; every entry is removed only when its parent directory resolves under
its own root, a link is unlinked or skipped and never followed, and nothing outside ``[paths].raw`` and
``[paths].derived`` is opened for writing or deleting. A derived subtree no row classes refuses the removal before
any write (:func:`derived_census`): a new per-document writer must be classed here first.

The personal store's own tree (``<[personal].root>/<store>/{raw,derived}``) keeps its walk
(``km.pus.delete.remove_document_files``), which uses :func:`named_entries` and :func:`remove_entry` from here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from km.removal.contract import FileProblem, FileStep

_SHA256: Final = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class DerivedTree:
    per_document: bool
    reason: str
    #: keyed by the document ID inside each record, not by a name of the document's sha256
    by_record: bool = False

    def __post_init__(self) -> None:
        if self.by_record and not self.per_document:
            raise ValueError("a per-record tree is a per-document tree")


#: Production's own trees (km.toml ``[paths]``; pinned by a test): only the production database's removals use them (N-1).
PRODUCTION_TREES: Final = (Path("/srv/km/raw"), Path("/srv/km/derived"))

#: The step's error when the lock's connection was gone before the deletions were safe: everything was put back.
LOCK_LOST: Final = "LockLost"
#: An entry of the document that is still there after the step deleted what it had found.
ENTRY_LEFT: Final = "EntryLeft"
#: The errors of the captures: a file that says nothing about its document, and a link (never followed).
UNREADABLE_CAPTURE: Final = "UnreadableCapture"
LINKED_CAPTURE: Final = "LinkedCapture"

#: The runaway-generation captures (the model client's ``write_runaway_capture``): their directory under the derived root.
RUNAWAY_TREE: Final = "runaway-capture"

#: Every subtree of ``[paths].derived`` the code writes, classed (the census; an unlisted one refuses the removal).
DERIVED_TREES: Final[Mapping[str, DerivedTree]] = {
    "canon": DerivedTree(
        True, "canonical text and span map, <sha>.txt / <sha>.spanmap.json (km.common.spanmap)"
    ),
    "pages": DerivedTree(True, "page images and figure crops, pages/<sha>/ (parse, ocr, figures)"),
    "pagetext": DerivedTree(True, "per-page text, pagetext/<sha>/ (km.ingest.pagetext)"),
    "converted": DerivedTree(
        True, "a legacy format converted to OOXML, converted/<sha>.<ext> (identify)"
    ),
    "claimcapture": DerivedTree(
        True,
        "the claim capture, claimcapture/<sha[0:2]>/<sha>/<run>.jsonl (km.claims.claimcapture; D-2014 F6; OI-1188)",
    ),
    "gateway-ledger": DerivedTree(
        False, "the per-attempt gateway outcome ledger by day (no bodies; km.common.gateway_ledger)"
    ),
    "f-bundles": DerivedTree(False, "evaluation bundles of a campaign, by run"),
    RUNAWAY_TREE: DerivedTree(
        True,
        "runaway-generation captures, local-only/<day>/<capture id>.json (the model client's): each record names its"
        " doc_id and holds the request and answer bodies (D-2133 REM-3: they go with the document)",
        by_record=True,
    ),
}


def _real_dir(p: Path, what: str) -> Path:
    if not p.is_absolute():
        raise ValueError(f"{what}: not an absolute path")
    if p.is_symlink():
        raise ValueError(f"{what}: a symbolic link; refusing to follow it")
    if not p.is_dir():
        raise ValueError(f"{what}: not a directory")
    if p.resolve() != p:
        raise ValueError(f"{what}: not its own real path (a linked or relative component)")
    return p


def _overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


@dataclass(frozen=True)
class FileRoots:
    """The two trees the file step may delete in, and the intake directory it may never touch (the guard)."""

    raw: Path
    derived: Path
    intake: Path | None = None

    @classmethod
    def checked(
        cls, raw: Path | str, derived: Path | str, intake: Path | str | None = None
    ) -> FileRoots:
        """The guarded roots, or ``ValueError``: each an absolute real directory that is not a link, the two not
        overlapping each other, neither overlapping the intake directory."""
        r = _real_dir(Path(raw), "[paths].raw")
        d = _real_dir(Path(derived), "[paths].derived")
        if _overlap(r, d):
            raise ValueError("[paths].raw and [paths].derived overlap")
        i = None
        if intake is not None:
            i = Path(intake)
            if not i.is_absolute():
                raise ValueError("[paths].intake: not an absolute path")
            i = i.resolve()
            if _overlap(r, i) or _overlap(d, i):
                raise ValueError("[paths].intake overlaps a tree the removal deletes in")
        return cls(raw=r, derived=d, intake=i)

    @classmethod
    def from_toml(cls, toml: Mapping[str, object]) -> FileRoots:
        paths = toml.get("paths")
        if not isinstance(paths, Mapping):
            raise ValueError("[paths] is missing")
        raw, derived, intake = paths.get("raw"), paths.get("derived"), paths.get("intake")
        if not isinstance(raw, str) or not isinstance(derived, str) or not isinstance(intake, str):
            # a missing intake would turn the intake guard off silently
            raise ValueError("[paths].raw, [paths].derived and [paths].intake are required")
        return cls.checked(raw, derived, intake)

    @property
    def digest(self) -> str:
        """What a removal's audit row stores of the roots it ran with (N-1): never the paths themselves."""
        return hashlib.sha256(f"{self.raw}\n{self.derived}".encode()).hexdigest()

    @property
    def production(self) -> bool:
        """Either root lies in, or holds, one of production's trees."""
        return any(_overlap(a, b) for a in (self.raw, self.derived) for b in PRODUCTION_TREES)


@dataclass(frozen=True)
class DerivedCensus:
    #: trees whose entries are named by the document's sha256
    per_document: tuple[str, ...]
    #: trees whose records name the document by id (:data:`RUNAWAY_TREE`)
    by_record: tuple[str, ...]
    kept: tuple[str, ...]
    #: subtrees no row classes, and entries that are links: either refuses the removal
    unclassified: tuple[str, ...]


def derived_census(roots: FileRoots) -> DerivedCensus:
    """Class every directory directly under the derived root (plain files there are not per-document trees and are
    ignored). A linked entry is never walked: it is reported unclassified."""
    per: list[str] = []
    rec: list[str] = []
    kept: list[str] = []
    bad: list[str] = []
    for e in sorted(roots.derived.iterdir()):
        if e.is_symlink():
            bad.append(e.name)
            continue
        if not e.is_dir():
            continue
        cls = DERIVED_TREES.get(e.name)
        if cls is None:
            bad.append(e.name)
        elif cls.by_record:
            rec.append(e.name)
        elif cls.per_document:
            per.append(e.name)
        else:
            kept.append(e.name)
    return DerivedCensus(
        per_document=tuple(per), by_record=tuple(rec), kept=tuple(kept), unclassified=tuple(bad)
    )


def _mine(name: str, sha: str) -> bool:
    return name == sha or name.startswith(sha + ".") or name.startswith("." + sha + ".")


def named_entries(d: Path, sha: str) -> list[Path]:
    """The entries of directory ``d`` named ``<sha>``, ``<sha>.…`` or ``.<sha>.…`` (none when ``d`` is a link or
    not a directory: a link is never followed)."""
    if d.is_symlink() or not d.is_dir():
        return []
    return sorted(e for e in d.iterdir() if _mine(e.name, sha))


def _guard_entry(entry: Path, base: Path, intake: Path | None) -> None:
    """``ValueError`` unless the entry's parent resolves under ``base`` and the entry is outside ``intake``."""
    parent = entry.parent.resolve()
    if not parent.is_relative_to(base):
        raise ValueError("refusing a path outside the store's directory")
    if intake is not None and (parent / entry.name).is_relative_to(intake):
        raise ValueError("refusing a path inside the intake directory")


def remove_entry(entry: Path, base: Path, *, intake: Path | None = None) -> bool:
    """Remove ONE entry found under ``base`` without following a link out of it: the entry's parent must resolve
    under ``base`` (``ValueError`` otherwise) and outside ``intake``; a link is unlinked, a directory removed with
    its contents (``shutil.rmtree`` unlinks links inside it, never follows them)."""
    _guard_entry(entry, base, intake)
    if entry.is_symlink() or entry.is_file():
        entry.unlink(missing_ok=True)
        return True
    if entry.is_dir():
        shutil.rmtree(entry)
        return True
    return False


def _tree_entries(roots: FileRoots, sha256: str, tree: str) -> list[Path]:
    """The entries of ONE sha-keyed tree (``raw``, or a per-document derived subtree) named for ``sha256``."""
    if tree == "raw":
        return named_entries(roots.raw / sha256[:2], sha256)
    d = roots.derived / tree
    return named_entries(d, sha256) + named_entries(d / sha256[:2], sha256)


def document_entries(roots: FileRoots, sha256: str, census: DerivedCensus) -> dict[str, list[Path]]:
    """What the file step would remove BY NAME for the document ``sha256``, per tree (``raw`` and each sha-keyed
    subtree; the per-record captures are :func:`runaway_captures`). Read-only."""
    if not _SHA256.fullmatch(sha256):
        raise ValueError("not a sha256")
    out: dict[str, list[Path]] = {"raw": _tree_entries(roots, sha256, "raw")}
    for name in census.per_document:
        found = _tree_entries(roots, sha256, name)
        if found:
            out[name] = found
    return out


#: The extensions a stored copy may carry in a result (pinned equal to km.toml [intake] by a test): an extension is the
#: tail of the ORIGINAL file name, and any other one could be a piece of it (A45.3, D-2208 (2)).
KNOWN_EXTENSIONS: Final = frozenset(
    "pdf doc docx xls xlsx ppt pptx txt html htm eml md mhtml mht png jpg jpeg odt ods odp ott ots otp fodt fods fodp"
    " rtf pages numbers key py c h cpp js ts sql sh rs go java".split()
)
#: The names this system writes itself: a tree, a shard, a day, a capture id, a document's hash.
_OWN_NAME: Final = re.compile(
    r"local-only|[0-9a-f]{2}|[0-9]{4}-[0-9]{2}-[0-9]{2}|\.?[0-9]{1,20}-[0-9]{1,10}-[0-9]{1,10}\.json(?:\.tmp)?|"
    + "|".join(re.escape(t) for t in DERIVED_TREES)
    + r"|(?:\.[0-9a-f]{64}\.removing-[0-9a-f]{8}\.)?[0-9a-f]{64}(?:\.(?:spanmap\.json|"
    + "|".join(sorted(KNOWN_EXTENSIONS))
    + r"))?"
)


def store_path(roots: FileRoots, p: Path) -> str:
    """``p`` as a result may name it: ``raw/...`` or ``derived/...``. A name this system does not write (a file put
    there by hand, an unknown extension) is given by its digest."""
    role, base = ("raw", roots.raw) if p.is_relative_to(roots.raw) else ("derived", roots.derived)
    if not p.is_relative_to(base):
        return role
    names = (
        n
        if _OWN_NAME.fullmatch(n)
        else "name-sha256-" + hashlib.sha256(os.fsencode(n)).hexdigest()[:16]
        for n in p.relative_to(base).parts
    )
    return "/".join((role, *names))


_UUID: Final = rb"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
#: The first bytes of a capture: the writer puts ``doc_id`` first. Anchored: the body holds passages and is not searched.
_CAPTURE_HEAD: Final = re.compile(
    rb'\s{0,16}\{\s{0,16}"doc_id"\s{0,16}:\s{0,16}(?:null|"(' + _UUID + rb')")'
)


def capture_owner(data: bytes) -> tuple[bool, str | None]:
    """``(known, doc_id)`` of one capture's bytes. Known: a whole record (its ``doc_id``, or None when it names no
    document); a damaged one whose head still names its document; and an EMPTY one (nothing, or only the zero bytes a
    host crash leaves), which holds nothing of anybody. Not known: anything else."""
    if not data.strip(b"\0 \t\r\n"):
        return True, None
    try:
        record = json.loads(data)
    except (ValueError, RecursionError):
        record = None
    if isinstance(record, dict):
        return True, str(record.get("doc_id") or "").lower() or None
    head = _CAPTURE_HEAD.match(data)
    if head is None:
        return False, None
    return True, head[1].decode("ascii").lower() if head[1] else None


def runaway_captures(
    roots: FileRoots, doc_id: uuid.UUID
) -> tuple[list[Path], tuple[FileProblem, ...]]:
    """The runaway captures that belong to ``doc_id``, and the files that do not say whose they are.

    Every ``<derived>/runaway-capture/local-only/<day>/*.json`` is read (:func:`capture_owner`). A damaged one whose
    head names this document is its capture like any other; one that names ANOTHER document is that document's, not
    this step's problem; one that names nobody, and a LINKED directory or file (never followed), is a PROBLEM of every
    step, named by its path: it may hold the document's passages. The writer's temporary names (``.<id>.json.tmp``)
    are not captures: it renames them when whole and removes them when the write fails; one a killed process left is
    taken when it names the document."""
    want = str(doc_id)
    base = roots.derived / RUNAWAY_TREE / "local-only"

    def problem(p: Path, error: str) -> FileProblem:
        return FileProblem(path=store_path(roots, p), error=error)

    if base.is_symlink():
        return [], (problem(base, LINKED_CAPTURE),)
    if not base.is_dir():
        return [], ()
    found: list[Path] = []
    bad: list[FileProblem] = []
    for day in sorted(base.iterdir()):
        if day.is_symlink():
            bad.append(problem(day, LINKED_CAPTURE))
            continue
        if not day.is_dir():
            continue
        try:
            entries = sorted(day.iterdir())
        except OSError as exc:  # this day could not be listed: the others are still read
            bad.append(problem(day, type(exc).__name__))
            continue
        for f in entries:
            temp = f.name.startswith(".")
            if not f.name.endswith((".json", ".json.tmp") if temp else ".json"):
                continue
            if f.is_symlink():
                bad.append(problem(f, LINKED_CAPTURE))
                continue
            try:
                known, owner = capture_owner(f.read_bytes())
            except FileNotFoundError:
                continue  # renamed or removed meanwhile
            except OSError:
                known, owner = False, None
            if owner == want:
                found.append(f)
            elif not known and not temp:
                bad.append(problem(f, UNREADABLE_CAPTURE))
    return found, tuple(bad)


def _aside_name(sha256: str, token: str, name: str) -> str:
    """The name of a set-aside entry: :func:`named_entries` still finds it as the document's."""
    return f".{sha256}.removing-{token}.{name}"


def _aside_of(name: str, sha256: str) -> str | None:
    """The real name of a set-aside entry, or None when ``name`` is not one."""
    m = re.fullmatch(rf"\.{sha256}\.removing-[0-9a-f]{{8}}\.(.+)", name, re.DOTALL)
    return m[1] if m else None


_ANY_ASIDE: Final = re.compile(r"\.([0-9a-f]{64})\.removing-[0-9a-f]{8}\..+", re.DOTALL)


def set_aside_entries(roots: FileRoots, census: DerivedCensus) -> dict[str, list[Path]]:
    """Every entry a file step has set aside and that is still there, by the sha256 it belongs to (read-only, DEL-5's
    reads): one directory listing a shard, in the trees the step works in."""
    out: dict[str, list[Path]] = {}
    tops = [roots.raw, *(roots.derived / t for t in census.per_document)]
    for top in tops:
        if top.is_symlink() or not top.is_dir():
            continue
        shards = [d for d in sorted(top.iterdir()) if re.fullmatch(r"[0-9a-f]{2}", d.name)]
        for d in (top, *(x for x in shards if x.is_dir() and not x.is_symlink())):
            for e in sorted(d.iterdir()):
                if (m := _ANY_ASIDE.fullmatch(e.name)) is not None:
                    out.setdefault(m[1], []).append(e)
    return out


def _put_back(aside: Path, live: Path) -> None:
    """Give a set-aside entry its own name again, never over a newer one: a file's name is its content's, so a newer
    copy makes the old one needless; a directory then stays aside for the next run."""
    if aside.is_dir() and not aside.is_symlink():
        if not os.path.lexists(live):
            aside.rename(live)
        return
    try:
        os.link(aside, live, follow_symlinks=False)
    except FileExistsError:
        pass
    aside.unlink(missing_ok=True)


@dataclass
class _Step:
    """The file step of one document while it runs: what went, and what could not."""

    roots: FileRoots
    sha256: str
    doc_id: uuid.UUID
    removed: dict[str, int] = field(default_factory=dict)
    problems: list[FileProblem] = field(default_factory=list)

    def base(self, tree: str) -> Path:
        return self.roots.raw if tree == "raw" else self.roots.derived

    def problem(self, p: Path, error: str) -> None:
        self.problems.append(
            FileProblem(path=store_path(self.roots, p), error=error, doc_id=self.doc_id)
        )

    def entries(self, tree: str) -> list[Path]:
        try:
            return _tree_entries(self.roots, self.sha256, tree)
        except OSError as exc:  # this tree could not be listed: the others are still tried
            self.problem(
                self.roots.raw if tree == "raw" else self.roots.derived / tree, type(exc).__name__
            )
            return []

    def take(self, tree: str, entry: Path) -> None:
        try:
            if remove_entry(entry, self.base(tree), intake=self.roots.intake):
                self.removed[tree] = self.removed.get(tree, 0) + 1
        except (OSError, ValueError) as exc:
            self.problem(entry, type(exc).__name__)

    def set_aside(self, tree: str, entry: Path, token: str) -> tuple[Path, Path] | None:
        """``(aside, live)``; None when the entry could not be moved (a problem) or was gone."""
        try:
            _guard_entry(entry, self.base(tree), self.roots.intake)
            aside = entry.with_name(_aside_name(self.sha256, token, entry.name))
            entry.rename(aside)
            return aside, entry
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            self.problem(entry, type(exc).__name__)
            return None

    def put_back(self, aside: Path, live: Path) -> None:
        try:
            _put_back(aside, live)
        except FileNotFoundError:  # another run dealt with it
            pass
        except OSError as exc:
            self.problem(aside, type(exc).__name__)

    # -----------------------------------------------------------------------------------------------------------------

    def delete_sha_entries(self, trees: tuple[str, ...], lock_held: Callable[[], bool]) -> bool:
        """Delete every sha-keyed entry; returns whether the intake copy was missing (``raw_missing``)."""
        token = uuid.uuid4().hex[:8]
        raw_missing = False
        moved: list[tuple[Path, Path]] = []
        gone: list[tuple[str, Path]] = []
        held = True
        for tree in trees:
            held = lock_held()
            if not held:
                break
            entries = self.entries(tree)
            if tree == "raw":
                raw_missing = not entries and not self.problems
            for e in entries:
                if _aside_of(e.name, self.sha256) is not None:
                    gone.append((tree, e))  # set aside by a run that was killed
                elif (pair := self.set_aside(tree, e, token)) is not None:
                    moved.append(pair)
                    gone.append((tree, pair[0]))
        if not held or not lock_held():
            self.problems.insert(
                0, FileProblem(path="raw/" + self.sha256[:2], error=LOCK_LOST, doc_id=self.doc_id)
            )
            for aside, live in reversed(moved):
                self.put_back(aside, live)
            return False
        # every rename was made under the lock: what is aside is the removed document's, whatever comes now
        for tree, e in gone:
            self.take(tree, e)
        if not self.problems:
            for tree in trees:
                for e in self.entries(tree):
                    self.problem(e, ENTRY_LEFT)
        return raw_missing

    def keep_sha_entries(self, trees: tuple[str, ...], lock_held: Callable[[], bool]) -> bool:
        """A documents row holds the sha again: its entries stay. What a killed run had set aside: the raw copy goes
        back to its name unless the new document has written its own, anything else is made again by the pipeline and
        is deleted. Returns whether the document has NO raw copy."""
        for tree in trees:
            for e in self.entries(tree):
                name = _aside_of(e.name, self.sha256)
                if name is None:
                    continue
                if not lock_held():
                    self.problem(e, LOCK_LOST)
                    return False
                if tree == "raw":
                    self.put_back(e, e.with_name(name))
                else:
                    self.take(tree, e)
        before = len(self.problems)
        copies = [e for e in self.entries("raw") if not e.name.startswith(".")]
        return not copies and len(self.problems) == before


def remove_document_files(
    roots: FileRoots,
    sha256: str,
    census: DerivedCensus,
    *,
    doc_id: uuid.UUID,
    lock_held: Callable[[], bool],
    keep_sha_entries: bool = False,
) -> FileStep:
    """The file step for one removed document (call it only after the commit, under its sha lock). Idempotent: a
    second call removes nothing. Counts per tree; an error in one tree or entry is reported by its class name (the
    first one met) and its file, and the other trees and entries are still tried.

    ``lock_held``: whether the caller still holds the sha lock it took before it looked for a documents row (a lost one
    never comes back). It is asked before each tree and again before the first deletion (see the module docstring).

    ``keep_sha_entries``: a documents row holds the sha again; only the per-record entries go. ``raw_missing`` flags a
    document whose intake copy was not there to remove (a moved ``[paths].raw`` would otherwise stay unseen), and, with
    ``keep_sha_entries``, a document in the store whose stored copy is not there (a loss)."""
    if not _SHA256.fullmatch(sha256):
        raise ValueError("not a sha256")
    step = _Step(roots=roots, sha256=sha256, doc_id=doc_id)
    trees = ("raw", *census.per_document)
    if keep_sha_entries:
        raw_missing = step.keep_sha_entries(trees, lock_held)
    else:
        raw_missing = step.delete_sha_entries(trees, lock_held)
    if RUNAWAY_TREE in census.by_record:
        try:
            captures, bad = runaway_captures(roots, doc_id)
            for c in captures:
                step.take(RUNAWAY_TREE, c)
            step.problems.extend(bad)
        except OSError as exc:
            step.problem(roots.derived / RUNAWAY_TREE, type(exc).__name__)
    return FileStep(
        removed={k.replace("-", "_"): v for k, v in step.removed.items()},
        error=step.problems[0].error if step.problems else None,
        problems=tuple(step.problems),
        resubmitted=keep_sha_entries,
        raw_missing=raw_missing,
    )


__all__ = [
    "DERIVED_TREES",
    "ENTRY_LEFT",
    "LINKED_CAPTURE",
    "LOCK_LOST",
    "PRODUCTION_TREES",
    "RUNAWAY_TREE",
    "UNREADABLE_CAPTURE",
    "DerivedCensus",
    "DerivedTree",
    "FileRoots",
    "capture_owner",
    "derived_census",
    "document_entries",
    "named_entries",
    "remove_document_files",
    "remove_entry",
    "runaway_captures",
    "set_aside_entries",
    "store_path",
]
