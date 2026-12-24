"""Per-endpoint, MODEL-SPECIFIC prompts — the registry (W8-2 session 90 lane R).

Owner request (2026-09-15): *"even if we adopt Qwen 3.8-27B we or our customers may need to use
Qwen 3.6 in the km-generate role at some point in the future. There will also certainly be
additional models that we approve for use in various roles. Given that plan, add support for
per-endpoint, model-specific prompts so that multiple configurations can be supported going
forward."*

The shape that answers it:

* a ROLE names a prompted call site (``composer`` = the synthesis path, ``composer_point`` = the
  point path). Roles are a CLOSED set in code — a section naming an unknown role is a refusal,
  never a silently ignored table;
* every role has a DEFAULT prompt id, and an optional ``by_model`` table keyed by the WEIGHTS
  ROOT as the owner states it (``Qwen/Qwen3.8-27B-FP8``);
* which model is behind the endpoint is the OWNER'S STATEMENT of the serve (owner R-147-264: "the
  model and the prompts should be chosen based on that information. That is never something the
  system should have to figure out on its own"), read from the one endpoint -> model record
  (``km.common.modelmap.stated``; written by ``km models state`` only). NO engine and NO gateway
  is read for it (R-147-263: an engine host may be unreachable, e.g. behind a tunnel). Until lane
  s147-stated it was read off the engine; that is history.

Everything about the resolution is RECORDED on the answer (``post_check['prompt']``: role, id,
path, sha256, model_root, source, read_utc) and in the NFR-7 stamp
(``answers.composer_version`` = ``composer-<id>[+reasoning]``), because a prompt that varies by
serve is worthless as an explanation unless each row says which one it got.

**Fail-safe.** Any state that does not identify exactly one approved model resolves to the
role's DEFAULT and says so in ``source``:

======================  ====================================================================
``by_model``            the served root is a ``by_model`` key -> that prompt
``default``            one root stated, not listed (or no ``by_model`` table at all)
``identity-unread``    the record states no model for the alias (no entry, no record)
``identity-ambiguous``  more than one root came back from an injected reader -- selects nothing
======================  ====================================================================

**The statement is read per resolve** from the record, which ``km.common.modelmap`` re-parses only
when the file moved (one ``os.stat``): a re-statement reaches a running process at its next resolve,
with no HTTP round trip on the ``/ask`` path. ``cache_clear()`` is the test seam. An unstated
alias WARNs once per (role, alias) here, and ``km.retrieval.ask`` turns it into a throttled
``retrieval.prompt_identity_unread`` ledger row — visible on ``km status``, not only in a field
inside a stored ``post_check``.

NFR-1: no network read at all (R-147-263).
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from km.common import modelmap
from km.common.config import REPO_ROOT

log = logging.getLogger(__name__)

#: The CLOSED set of prompted roles this registry governs, mapped to their prompt DIRECTORY.
#: ``composer`` (synthesis, ``compose_answer_v2``) and ``composer_point`` (the point path,
#: ``compose_answer``) deliberately read the SAME directory: they are two call sites of one
#: composer, their prompts have always lived side by side under ``prompts/composer/``, and a
#: second directory would make ``prompts/composer/v5.md`` unreachable from the point path for
#: no reason. They are separate ROLES because they are separately selectable — the point path
#: may stay on v1 while synthesis moves to v5, which is exactly today's shipped state.
ROLE_DIRS: dict[str, str] = {
    "composer": "composer",
    "composer_point": "composer",
    # session 113 lane L-KW (R-113-3): the LLM-keyword leg's extraction and (LLMK+x) translation prompts
    "retrieval_keywords": "retrieval",
    "retrieval_keyword_translate": "retrieval",
    # session 113 lane L-BR row 3 (R-113-4): the cross-script bridge's LLM confirm (km.retrieval.kg_confirm; a reading
    # instrument, not wired into /ask — R-113-7)
    "kg_bridge_confirm": "retrieval",
    # session 136 lane g3 (R-110-12 tier 3, OI-517 / S117-Q023; DARK): the map call of the tier-3 map-reduce
    # (km.retrieval.tier3), USED per ask only when [retrieval.redesign] tier3_mode = "map_reduce"
    "composer_map": "composer",
    # session 141 P0.4 (R-141-1, conversational Ask; DARK behind [conversation].enabled): the follow-up interpreter
    # (km.conversation.interpret) and the conversation composer variants (DESIGN.md §6.2 / §6.4 / §6.8). The files are
    # PLACEHOLDERS until lanes INTERP / COMPOSE fill them; no call site reads them while the lever is off.
    "conv_interpret": "conversation",
    # R-141-26: the conversation title, written by one short call in parallel with the first turn (km.conversation.title)
    "conv_title": "conversation",
    "conv_point": "composer",
    "conv": "composer",
    "conv_reshape": "composer",
    "consolidate": "composer",
    "consolidate_outline": "composer",
    "consolidate_section": "composer",
}

#: The code default per role — what resolves when km.toml says nothing at all. These are the
#: ids the two call sites loaded BEFORE this registry existed (``prompts/composer/v4.md`` on the
#: synthesis path, ``prompts/composer/v1.md`` on the point path), so an absent ``[prompts]``
#: section is byte-for-byte the pre-registry behaviour.
ROLE_DEFAULT_IDS: dict[str, str] = {
    "composer": "v4",
    "composer_point": "v1",
    "retrieval_keywords": "keywords-v2",
    "retrieval_keyword_translate": "keywords-translate-v1",
    "kg_bridge_confirm": "bridge-confirm-v3",  # the DEV-SELECTOR pick, eval/reports/session-113/lanes/br/run/dev/dev_confirm.json
    "composer_map": "map-v1",  # session 136 lane g3; read LIVE since R-136-99 turned tier 3 on (tier3_mode = "map_reduce")
    # session 141 P0.4: the FINAL stems (a prompt id is its file stem), so lanes only fill the files [P2-N7]
    "conv_interpret": "interpret-v2",  # R-141-21 (+ topic_switch); interpret-v1.md stays on disk as a record
    "conv_title": "title-v1",  # R-141-26
    "conv_point": "conv-point-v1",
    "conv": "conv-v1",
    "conv_reshape": "conv-reshape-v1",
    "consolidate": "consolidate-v1",
    "consolidate_outline": "consolidate-outline-v1",
    "consolidate_section": "consolidate-section-v1",
}

#: ``post_check['prompt']['source']`` — the four resolution outcomes (see the module docstring).
SOURCE_BY_MODEL = "by_model"
SOURCE_DEFAULT = "default"
SOURCE_IDENTITY_UNREAD = "identity-unread"
SOURCE_IDENTITY_AMBIGUOUS = "identity-ambiguous"


@dataclass(frozen=True)
class PromptAddendum:
    """An ADDENDUM appended to a resolved prompt (session 145 lane s145-oi779, OI-779, R-145-29).

    Today only ``[composer].citation_hold`` makes one (``km.retrieval.composer.resolved_prompt_for``).
    Coordinates only: the addendum's text is folded into :attr:`ResolvedPrompt.text`, never stamped.
    ``sha256`` is over the FILE bytes, like :attr:`ResolvedPrompt.prompt_sha256`, so it compares
    directly with ``sha256sum``.
    """

    id: str
    path: str  # repo-relative
    sha256: str

    def as_stamp(self) -> dict[str, str]:
        return {"id": self.id, "path": self.path, "sha256": self.sha256}


@dataclass(frozen=True)
class ResolvedPrompt:
    """One resolution: WHICH prompt this call site will use, and WHY.

    ``prompt_sha256`` is the sha256 of the prompt FILE as it sits on disk (so it compares
    directly against ``sha256sum prompts/composer/v4.md``), while ``text`` is the stripped
    content the system message carries — the same ``.strip()`` the pre-registry loaders applied.
    """

    role: str
    id: str
    path: Path
    prompt_sha256: str
    model_root: str | None
    source: str
    read_utc: str
    text: str
    #: Session 145 (OI-779, R-145-29): the ``[composer].citation_hold`` addendum folded into
    #: ``text``, or None (the lever off). ``path`` / ``prompt_sha256`` stay the BASE file's.
    addendum: PromptAddendum | None = None

    @property
    def repo_relative_path(self) -> str:
        """The path as a repo-relative string — what goes on the answer row.

        Absolute paths on a stored row are host trivia; ``prompts/composer/v4.md`` is a
        coordinate anyone can resolve in the repository the sha was computed from.
        """
        try:
            return str(self.path.relative_to(REPO_ROOT))
        except ValueError:  # a prompt outside the repo (tests) — record what we have
            return str(self.path)

    def as_stamp(self) -> dict[str, Any]:
        """The ``post_check['prompt']`` shape. Counts and coordinates only — never the text.

        ``addendum`` is present ONLY when one was appended, so a lever-off stamp is byte-identical
        to the pre-addendum shape.
        """
        stamp: dict[str, Any] = {
            "role": self.role,
            "id": self.id,
            "path": self.repo_relative_path,
            "prompt_sha256": self.prompt_sha256,
            "model_root": self.model_root,
            "source": self.source,
            "read_utc": self.read_utc,
        }
        if self.addendum is not None:
            stamp["addendum"] = self.addendum.as_stamp()
        return stamp

    @property
    def version_stamp(self) -> str:
        """The NFR-7 base stamp for this prompt: ``composer-v4``, ``composer-v5``, ..."""
        return f"composer-{self.id}"


class PromptConfigError(ValueError):
    """A ``[prompts]`` key is unknown, ill-typed or points at a file that is not there.

    A ``ValueError`` on purpose (and named in the message, key first): this is resolved at
    ``km-api`` boot by ``_composer_lever_boot_check``, and a mis-typed prompt selection must
    stop the service there rather than silently ship the default prompt on every answer while
    the operator believes a model-specific one is in force.
    """


def prompt_dir(role: str) -> Path:
    if role not in ROLE_DIRS:
        raise PromptConfigError(
            f"unknown prompt role {role!r} (config key prompts.{role}); the roles this registry "
            f"governs are {sorted(ROLE_DIRS)} — a role is added in code (ROLE_DIRS + "
            "ROLE_DEFAULT_IDS) beside the call site that reads it, never by writing a section"
        )
    return REPO_ROOT / "prompts" / ROLE_DIRS[role]


def prompt_path(role: str, prompt_id: str) -> Path:
    """``prompts/<dir>/<id>.md``. The id is a FILE STEM, never a path."""
    return prompt_dir(role) / f"{prompt_id}.md"


def _check_id(role: str, key: str, value: Any) -> str:
    """One id: a non-empty plain stem naming a file that exists. Refuses, naming ``key``."""
    if not isinstance(value, str) or not value.strip():
        raise PromptConfigError(
            f"{key} is not a non-empty string: {value!r}. A prompt id is the FILE STEM under "
            f'prompts/{ROLE_DIRS.get(role, role)}/ (e.g. "v4" for v4.md)'
        )
    if value != value.strip() or "/" in value or "\\" in value or value.startswith("."):
        raise PromptConfigError(
            f"{key} is not a plain file stem: {value!r}. A prompt id may not carry a path "
            "separator, leading dot or surrounding whitespace — prompts are versioned IN the "
            "repository and the registry never reads outside prompts/"
        )
    path = prompt_path(role, value)
    if not path.is_file():
        raise PromptConfigError(
            f"{key} names a prompt that does not exist: {value!r} -> {path}. Add the prompt "
            "file in the SAME commit as the key — a missing prompt must fail at boot, never at "
            "the first /ask"
        )
    return value


#: Session 145 (OI-779, R-145-29): an addendum id is a file stem under the role's prompt directory
#: that STARTS with this prefix, so a lever value can never name a whole base prompt (``"v5"``).
ADDENDUM_PREFIX = "hold-"


def check_addendum_id(role: str, key: str, value: Any) -> str:
    """One addendum id: a plain ``hold-`` stem naming an existing ``prompts/<dir>/<id>.md``.

    Refuses, naming ``key``. The same plain-stem discipline as :func:`_check_id`, plus the prefix,
    checked BEFORE the file-exists check: a value naming a real base prompt (``"v5"``) must refuse,
    never be appended to the base it would duplicate.
    """
    where = f"prompts/{ROLE_DIRS.get(role, role)}/"
    if not isinstance(value, str) or not value.strip():
        raise PromptConfigError(
            f'{key} is not a non-empty string: {value!r}. Write "off" or an addendum id — the FILE '
            f'STEM of a {where}{ADDENDUM_PREFIX}*.md file (e.g. "{ADDENDUM_PREFIX}a")'
        )
    if value != value.strip() or "/" in value or "\\" in value or value.startswith("."):
        raise PromptConfigError(
            f"{key} is not a plain file stem: {value!r}. An addendum id may not carry a path "
            "separator, leading dot or surrounding whitespace — addenda are versioned IN the "
            "repository and never read outside prompts/"
        )
    if not value.startswith(ADDENDUM_PREFIX):
        raise PromptConfigError(
            f'{key} is not an addendum id: {value!r}. Write "off" or a stem starting with '
            f"{ADDENDUM_PREFIX!r} that names {where}<id>.md"
        )
    path = prompt_path(role, value)
    if not path.is_file():
        raise PromptConfigError(
            f"{key} names an addendum that does not exist: {value!r} -> {path}. Add the file in "
            "the SAME commit as the key — a missing addendum must fail at boot, never at the "
            "first /ask"
        )
    return value


def with_addendum(base: ResolvedPrompt, addendum_id: str) -> ResolvedPrompt:
    """``base`` with an addendum appended: text = base text + blank line + the addendum's text.

    ``id`` becomes ``<base id>+<addendum id>`` (so :attr:`ResolvedPrompt.version_stamp` reads
    ``composer-v5-lite+hold-a``); ``path`` / ``prompt_sha256`` stay the BASE file's, and the
    addendum's own coordinates ride in :attr:`ResolvedPrompt.addendum`. ``addendum_id`` must
    already be validated by :func:`check_addendum_id`.
    """
    path = prompt_path(base.role, addendum_id)
    text, sha = read_prompt_file(str(path))
    try:
        rel = str(path.relative_to(REPO_ROOT))
    except ValueError:  # pragma: no cover - prompt_path is always under REPO_ROOT
        rel = str(path)
    return replace(
        base,
        id=f"{base.id}+{addendum_id}",
        text=f"{base.text}\n\n{text}",
        addendum=PromptAddendum(id=addendum_id, path=rel, sha256=sha),
    )


def role_config(cfg: Any, role: str) -> tuple[str, dict[str, str]]:
    """``(default_id, by_model)`` for one role, VALIDATED. Refuses with the key it read.

    Read straight off ``cfg.toml`` and never from ``km.config``: ``prompts.`` is km.toml-only
    (``ADMIN_EDITABLE_EXCLUDE``), because an admin PUT that swapped the composer's prompt would
    move the answer contract itself — the citation dialect the deterministic post-checks enforce
    — with no commit, no review and no restart.
    """
    if role not in ROLE_DIRS:
        raise PromptConfigError(
            f"unknown prompt role {role!r} (config key prompts.{role}); known roles: "
            f"{sorted(ROLE_DIRS)}"
        )
    toml = getattr(cfg, "toml", cfg) or {}
    prompts = toml.get("prompts", {})
    if not isinstance(prompts, dict):
        raise PromptConfigError(f"prompts is not a table: {prompts!r} (config key prompts)")
    for name in prompts:
        if name not in ROLE_DIRS:
            raise PromptConfigError(
                f"unknown prompt role section [prompts.{name}]: the roles this registry governs "
                f"are {sorted(ROLE_DIRS)} (config key prompts.{name}). A section nobody reads "
                "would look like configuration and do nothing"
            )
    section = prompts.get(role, {})
    if not isinstance(section, dict):
        raise PromptConfigError(
            f"prompts.{role} is not a table: {section!r} (config key prompts.{role})"
        )
    default_id = (
        _check_id(role, f"prompts.{role}.default", section["default"])
        if "default" in section
        else ROLE_DEFAULT_IDS[role]
    )
    raw_by_model = section.get("by_model", {})
    if not isinstance(raw_by_model, dict):
        raise PromptConfigError(
            f"prompts.{role}.by_model is not a table: {raw_by_model!r} (config key "
            f"prompts.{role}.by_model). It maps a WEIGHTS ROOT to a prompt id, e.g. "
            '"Qwen/Qwen3.8-27B-FP8" = "v4"'
        )
    by_model: dict[str, str] = {}
    for root, value in raw_by_model.items():
        if not str(root).strip():
            raise PromptConfigError(
                f"prompts.{role}.by_model carries an EMPTY model key (config key "
                f"prompts.{role}.by_model). The key is the stated root of the endpoint, exactly as "
                "`km models show` prints it (`km models state` records it) — an empty one can never match"
            )
        if str(root) != str(root).strip():
            # r1 fold 4. The key is matched against the stated root EXACTLY, so a padded key
            # can never match anything: the answer resolves `default` with the true root
            # recorded, which is indistinguishable from a legitimately unlisted model. That is
            # the one typo class we CAN catch without a network read, so it refuses at boot.
            raise PromptConfigError(
                f"prompts.{role}.by_model key {root!r} carries surrounding whitespace (config "
                f"key prompts.{role}.by_model). Keys are compared byte for byte against the "
                "stated root (`km models show`), so a padded key silently never matches"
            )
        by_model[str(root)] = _check_id(role, f"prompts.{role}.by_model.{root}", value)
    return default_id, by_model


def validate_prompts_config(cfg: Any) -> None:
    """Resolve EVERY role's configuration once, for the boot check. Raises on the first fault.

    Same posture as the composer's lever boot check it is wired into: a ``[prompts]`` section
    that names a missing file, an unknown role or a non-table ``by_model`` must stop ``km-api``
    at start-up. The alternative — discovering it when the first question is asked — ships the
    default prompt under a stamp nobody is watching.
    """
    for role in ROLE_DIRS:
        role_config(cfg, role)


# --------------------------------------------------------------------------- the stated model


#: Aliases already warned about, so the log line is one per alias per process, not one per ask.
_WARNED: set[tuple[str, str]] = set()


def _cached_served_roots(cfg: Any, alias: str) -> tuple[str, ...]:
    """The STATED weights root for ``alias`` — ``(root,)``, or ``()`` when the record states none.

    Owner R-147-264: the model behind an endpoint is the owner's statement, recorded with the serve
    (``km.common.modelmap.stated``: the record's entry, never a live read, whatever
    ``[models].engine_reads`` says). R-147-263: no engine host and no gateway is read here — the
    engine may sit behind a tunnel this host cannot reach. The record is stat-cached by the map
    module, so this costs one ``os.stat`` per resolve and a re-statement is seen at once.

    The NAME is kept from the engine-read era because it is the suite's seam (tests/conftest.py
    stubs it to ``()``, the fail-safe default; a case that wants a served root patches it).
    """
    model = modelmap.stated(alias, config=cfg).model
    return (model,) if model else ()


def cache_clear() -> None:
    """Drop the warned-once set AND the prompt-text cache (tests). The stated model itself is not
    cached here (the map module stat-caches its record)."""
    _WARNED.clear()
    read_prompt_file.cache_clear()


@cache
def read_prompt_file(path: str) -> tuple[str, str]:
    """``(stripped text, sha256 of the file bytes)`` — read once per path per process.

    Replaces the composer's two ``@lru_cache(maxsize=1)`` loaders; the sha is over the FILE, so
    it compares directly with ``sha256sum``.
    """
    raw = Path(path).read_bytes()
    return raw.decode("utf-8").strip(), hashlib.sha256(raw).hexdigest()


def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def gateway_coordinates(cfg: Any) -> tuple[str, str]:
    """``(base_url, api_key)`` for the identity read — the SAME source the LLM client uses.

    ``km.common.llm`` builds its client from ``cfg.llm_base_url`` / ``cfg.llm_api_key``, which
    ``load_config`` resolves env-first and then from the parsed ``/etc/km/env``. The registry
    must ask the same gateway the prompt will actually be sent to, so it reads the same fields;
    the environment is the fallback only for a caller that hands in a bare toml dict (which
    carries no gateway of its own).
    """
    base_url = getattr(cfg, "llm_base_url", None) or os.environ.get("KM_LLM_BASE_URL") or ""
    api_key = getattr(cfg, "llm_api_key", None) or os.environ.get("KM_LLM_API_KEY") or ""
    return str(base_url), str(api_key)


def resolve_prompt(
    cfg: Any,
    role: str,
    alias: str,
    *,
    reader: Callable[[str], list[str]] | None = None,
) -> ResolvedPrompt:
    """WHICH prompt ``role`` uses on the endpoint ``alias`` right now, and why.

    ``alias`` is a LiteLLM stable name — for the composer, ``generate_model(cfg)``, which is
    phase-resolved (``km-generate`` in retrieval, ``km-extract-1`` during ingestion), so the
    same registry follows the claim plane onto the extraction engine without a second switch.

    ``reader`` is the injection seam: a callable ``alias -> [weights roots]``. Tests pass one;
    production passes None and the registry takes the OWNER'S STATEMENT of the serve
    (:func:`_cached_served_roots` -> ``km.common.modelmap.stated``; R-147-264). No engine, no
    gateway and no network is read (R-147-263), so the same km.toml and record give the same
    prompt however the process was started.

    **With no ``by_model`` table for the role there is nothing an identity could select, so the
    record is not even consulted.**

    Never raises on a plane fault: an unstated (or, from an injected reader, ambiguous) identity
    resolves to the default and SAYS SO in ``source`` (and WARNs once per alias — the caller
    turns it into a ledger row).
    It raises only on a mis-CONFIGURED role (``PromptConfigError``), which is a fault in the
    repository, not in the serve.
    """
    default_id, by_model = role_config(cfg, role)
    model_root: str | None = None
    source = SOURCE_DEFAULT
    prompt_id = default_id

    if by_model:
        if reader is not None:
            roots = [str(r) for r in reader(alias) or []]
        else:
            roots = list(_cached_served_roots(cfg, alias))
        if len(roots) == 1:
            model_root = roots[0]
            if model_root in by_model:
                prompt_id, source = by_model[model_root], SOURCE_BY_MODEL
        elif len(roots) > 1:
            # Two engines answering for one alias: the identity names no single approved model,
            # so it selects nothing. Recorded, never guessed.
            source = SOURCE_IDENTITY_AMBIGUOUS
        else:
            source = SOURCE_IDENTITY_UNREAD
        if source in (SOURCE_IDENTITY_UNREAD, SOURCE_IDENTITY_AMBIGUOUS):
            # ONE line per (role, alias) per process. The state persists — every answer composes
            # with the default prompt while it holds — and a field inside a stored post_check is
            # not discoverable in real time (owner value: silent degradations must be loud). The
            # durable half is the caller's: km.retrieval.ask writes the ledger row.
            if (role, alias) not in _WARNED:
                _WARNED.add((role, alias))
                log.warning(
                    "prompt identity %s for alias %r (role %r): composing with the DEFAULT "
                    "prompt %r. State the model behind the alias (km models state), the "
                    "owner's statement of the serve (R-147-264).",
                    source,
                    alias,
                    role,
                    prompt_id,
                )

    path = prompt_path(role, prompt_id)
    text, sha = read_prompt_file(str(path))
    return ResolvedPrompt(
        role=role,
        id=prompt_id,
        path=path,
        prompt_sha256=sha,
        model_root=model_root,
        source=source,
        read_utc=_now_utc(),
        text=text,
    )
