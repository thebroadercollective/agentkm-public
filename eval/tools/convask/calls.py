"""The capture's model-client stack (DESIGN-OI1165 lane A; CARD-B1-EXT 3.3, F8): an alias guard and a call recorder
around the cache-busted production client.

``GuardedClient`` wraps the client a turn is handed (``_NoCacheLLM(LLMClient(...))`` live; a fake in tests). Every
call method the ask path uses is checked BEFORE it is sent: the alias it would reach (the ``model`` argument, or the
client's own default for that method: ``embed_text_model(config)`` for a text embed, ``km-rerank`` for a rerank,
``km-generate`` for a generation) must be in the leg's allowed list (the card's section 3.3: km-generate, km-rerank and
the two retrieval embeds), and km-verify / km-decide are refused whatever the list says. A refused call raises
:class:`AliasRefused` and never reaches the gateway; the leg's ledger is read again after the leg (freeze rule F8), so
a call that went round this guard (a method it does not know) is still caught.

The recorder keeps, per client (one client per unit), every call's method, alias, message count, the sha256 of the
canonical JSON of its messages and the names of its keyword arguments (never their values: no text in records). The
FIRST streamed generation of a unit is the answer writer's request (on the served path ``_conv_generate`` is the only
streaming caller and the regeneration is not streamed): its messages are kept for the local-only side, and with
``stop_at_writer`` the call raises :class:`PrepassStop` after recording, so the exposure prepass pays no writer call.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: CARD-B1-EXT 3.3: the aliases a first turn crosses (the canary's own ledger fixes the list for the leg).
ALLOWED_ALIASES: tuple[str, ...] = (
    "km-generate",
    "km-rerank",
    "km-embed-text-retrieval",
    "km-embed-visual-retrieval",
)
#: Refused whatever the allowed list says: km-verify is reserved for kmeval (R-141-19; F8 "km-verify above all") and no
#: step of a turn calls km-decide (DESIGN-OI1165 F8; tc_fa_8's guard).
REFUSED_ALWAYS: frozenset[str] = frozenset({"km-verify", "km-decide"})

#: The call methods the ask / turn path uses, with the alias each reaches when no ``model`` is passed.
_DEFAULT_ALIAS: dict[str, str | None] = {
    "generate": "km-generate",
    "generate_verbose": "km-generate",
    "generate_stream": "km-generate",
    "rerank": "km-rerank",
    "rerank_identity": "km-rerank",
    "embed_texts": None,  # the phase-resolved text embed: embed_text_model(config)
    "embed_visual_image": None,
}


#: m-3: model-call methods of the client that the guard does not resolve to an alias: refused outright.
UNGUARDED_CALLS: frozenset[str] = frozenset(
    {
        "decide",
        "decide_or_fallback",
        "embed_visual_images",
        "solo_embed",
        "ocr_page",
        "probe_embedding_endpoint",
    }
)


class AliasRefused(RuntimeError):
    """A call would reach an alias outside the leg's list (or km-verify / km-decide): never sent."""


class PrepassStop(RuntimeError):
    """Raised at the answer writer's call in the exposure prepass, after the request was recorded."""


def canonical_sha(obj: Any) -> str:
    """sha256 of canonical JSON (sorted keys, no whitespace, UTF-8): order of keys and whitespace never matter."""
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass
class CallRecord:
    method: str
    alias: str
    n_messages: int | None
    messages_sha256: str | None
    kwarg_names: list[str]
    t_ms: float
    writer: bool = False

    def as_record(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "alias": self.alias,
            "n_messages": self.n_messages,
            "messages_sha256": self.messages_sha256,
            "kwarg_names": self.kwarg_names,
            "t_ms": round(self.t_ms, 1),
            "writer": self.writer,
        }


@dataclass
class CallLog:
    """One unit's calls (thread-safe: the keyword job and tier 3's map calls run on worker threads)."""

    calls: list[CallRecord] = field(default_factory=list)
    refused: list[dict[str, str]] = field(default_factory=list)
    writer_messages: list[dict[str, Any]] | None = None
    writer_kwargs: dict[str, Any] | None = None
    #: every model attempt of the unit's client stack, in completion order, as the innermost client's ``_stream_chat``
    #: (kind "stream") or ``_chat`` (kind "chat") returned it: alias, finish reason and text length only (the
    #: D-IMPL-13 empty-``length`` retry is a second attempt; the keyword job's copy of the client books here too)
    attempts: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, rec: CallRecord) -> None:
        with self._lock:
            self.calls.append(rec)

    def refuse(self, method: str, alias: str) -> None:
        with self._lock:
            self.refused.append({"method": method, "alias": alias})

    def attempt(
        self,
        kind: str,
        model: Any,
        finish_reason: str | None,
        chars: int | None,
        error_class: str | None = None,
    ) -> None:
        with self._lock:
            self.attempts.append(
                {
                    "seq": len(self.attempts),
                    "kind": kind,
                    "model": None if model is None else str(model),
                    "finish_reason": finish_reason,
                    "chars": chars,
                    "error_class": error_class,
                }
            )

    def writer_attempts(self) -> list[dict[str, Any]]:
        """The answer writer's attempts: from its first streamed attempt on, on the writer's alias (the streamed draft,
        and the NON-streamed regeneration that ships when the draft fails its checks, REVIEW-CAPTURE-fold m-R3). Every
        other call of a first turn (router, keyword draw, tier 3) completes before the draft."""
        with self._lock:
            first = next((i for i, a in enumerate(self.attempts) if a["kind"] == "stream"), None)
            if first is None:
                return []
            model = self.attempts[first]["model"]
            return [dict(a) for a in self.attempts[first:] if a["model"] == model]

    def writer_finish(self) -> str | None:
        """The finish reason of what SHIPS: the writer's LAST successful attempt (the regeneration's when there is
        one, else the streamed draft's); None when nothing streamed."""
        done = [a for a in self.writer_attempts() if a.get("error_class") is None]
        return None if not done else done[-1].get("finish_reason")

    def writer_finish_source(self) -> str | None:
        done = [a for a in self.writer_attempts() if a.get("error_class") is None]
        if not done:
            return None
        return "regeneration" if done[-1]["kind"] == "chat" else "draft"

    def aliases(self) -> list[str]:
        return sorted({c.alias for c in self.calls})

    def as_record(self) -> dict[str, Any]:
        with self._lock:
            return {
                "calls": [c.as_record() for c in self.calls],
                "refused": list(self.refused),
                "attempts": [dict(a) for a in self.attempts],
                "writer_request_sha256": (
                    None if self.writer_messages is None else canonical_sha(self.writer_messages)
                ),
            }


def _scalar_kwargs(kw: Mapping[str, Any]) -> dict[str, Any]:
    """The writer call's keyword arguments that shape the wire body (callables dropped)."""
    return {k: v for k, v in sorted(kw.items()) if not callable(v)}


class GuardedClient:
    """The alias guard + recorder (see the module docstring). Everything else delegates to the inner client."""

    def __init__(
        self,
        inner: Any,
        *,
        allowed: Iterable[str] = ALLOWED_ALIASES,
        log: CallLog | None = None,
        stop_at_writer: bool = False,
        text_embed_alias: Callable[[], str] | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._inner = inner
        self._allowed = frozenset(allowed) - REFUSED_ALWAYS
        self.log = log if log is not None else CallLog()
        self._stop_at_writer = stop_at_writer
        self._text_embed_alias = text_embed_alias
        self._clock = clock
        self._writer_seen = False
        self._wlock = threading.Lock()

    # ---------------------------------------------------------------- resolution
    def _default_text_embed(self) -> str:
        if self._text_embed_alias is not None:
            return self._text_embed_alias()
        from km.common.config import embed_text_model

        return embed_text_model(self._inner.config)

    def alias_for(self, method: str, kw: Mapping[str, Any]) -> str:
        model = kw.get("model")
        if model:
            return str(model)
        default = _DEFAULT_ALIAS.get(method)
        if default is not None:
            return default
        if method == "embed_texts":
            return self._default_text_embed()
        return f"<unresolved:{method}>"

    def _check(self, method: str, kw: Mapping[str, Any]) -> str:
        alias = self.alias_for(method, kw)
        if alias in REFUSED_ALWAYS or alias not in self._allowed:
            self.log.refuse(method, alias)
            raise AliasRefused(
                f"{method} would reach {alias!r}, outside the leg's alias list {sorted(self._allowed)}"
            )
        return alias

    def _call(
        self,
        method: str,
        args: Sequence[Any],
        kw: dict[str, Any],
        messages: list[dict[str, Any]] | None,
    ) -> Any:
        alias = self._check(method, kw)
        writer = False
        if method == "generate_stream":
            with self._wlock:
                writer = not self._writer_seen
                self._writer_seen = True
        if writer and messages is not None:
            self.log.writer_messages = [dict(m) for m in messages]
            self.log.writer_kwargs = _scalar_kwargs(kw)
        t0 = self._clock()
        rec = CallRecord(
            method=method,
            alias=alias,
            n_messages=None if messages is None else len(messages),
            messages_sha256=None if messages is None else canonical_sha(messages),
            kwarg_names=sorted(kw),
            t_ms=0.0,
            writer=writer,
        )
        if writer and self._stop_at_writer:
            self.log.add(rec)
            raise PrepassStop("the exposure prepass stops at the answer writer's call")
        try:
            return getattr(self._inner, method)(*args, **kw)
        finally:
            rec.t_ms = (self._clock() - t0) * 1000.0
            self.log.add(rec)

    # ---------------------------------------------------------------- the guarded methods
    def generate(self, messages: list[dict[str, Any]], **kw: Any) -> Any:
        return self._call("generate", (messages,), kw, messages)

    def generate_verbose(self, messages: list[dict[str, Any]], **kw: Any) -> Any:
        return self._call("generate_verbose", (messages,), kw, messages)

    def generate_stream(self, messages: list[dict[str, Any]], **kw: Any) -> Any:
        return self._call("generate_stream", (messages,), kw, messages)

    def embed_texts(self, texts: list[str], **kw: Any) -> Any:
        return self._call("embed_texts", (texts,), kw, None)

    def embed_visual_image(self, *args: Any, **kw: Any) -> Any:
        return self._call("embed_visual_image", args, kw, None)

    def rerank(self, query: str, documents: list[str], **kw: Any) -> Any:
        return self._call("rerank", (query, documents), kw, None)

    def rerank_identity(self, *args: Any, **kw: Any) -> Any:
        if args and "model" not in kw:
            kw = {**kw, "model": args[0]}
            args = ()
        return self._call("rerank_identity", args, kw, None)

    def __getattr__(self, name: str) -> Any:
        # m-3: a model-call method this guard does not resolve is refused, never passed through (no turn step calls
        # one at the pin; the ledger re-read at freeze, F8, still backs this)
        if name in UNGUARDED_CALLS:
            self.log.refuse(name, f"<unguarded:{name}>")
            raise AliasRefused(f"{name} is a model call the capture's alias guard does not resolve")
        return getattr(self._inner, name)


_HOOKED: dict[type, type] = {}
_HOOK_LOCK = threading.Lock()


def _hooked_class(base: type) -> type:
    """A subclass of the client's class whose ``_stream_chat`` and ``_chat`` call the base method unchanged and book
    each attempt into the instance's ``_b1cap_log`` (ONE subclass per base class)."""
    with _HOOK_LOCK:
        got = _HOOKED.get(base)
        if got is not None:
            return got

        class Hooked(base):  # type: ignore[misc, valid-type]
            def _stream_chat(self, *args: Any, **kw: Any) -> Any:
                log = self.__dict__.get("_b1cap_log")
                try:
                    text, finish = super()._stream_chat(*args, **kw)
                except BaseException as exc:
                    if log is not None:
                        log.attempt("stream", kw.get("model"), None, None, type(exc).__name__)
                    raise
                if log is not None:
                    log.attempt("stream", kw.get("model"), finish, len(text or ""))
                return text, finish

            def _chat(self, *args: Any, **kw: Any) -> Any:
                log = self.__dict__.get("_b1cap_log")
                try:
                    choice = super()._chat(*args, **kw)
                except BaseException as exc:
                    if log is not None:
                        log.attempt("chat", kw.get("model"), None, None, type(exc).__name__)
                    raise
                if log is not None:
                    content = ((choice or {}).get("message") or {}).get("content") or ""
                    fr = (choice or {}).get("finish_reason")
                    log.attempt(
                        "chat", kw.get("model"), None if fr is None else str(fr), len(content)
                    )
                return choice

        Hooked.__name__ = base.__name__
        Hooked.__qualname__ = base.__qualname__
        _HOOKED[base] = Hooked
        return Hooked


def hook_finish(client: Any, log: CallLog) -> bool:
    """Book every model attempt's finish reason and text length into ``log``: the innermost client's class is swapped
    for a subclass whose ``_stream_chat`` / ``_chat`` call the base methods with the same arguments and return their
    values (no wire change, shown by test). A CLASS hook, not an instance attribute, so the keyword job's shallow copy
    of the client (``keyword_llm._no_retry_client``) runs ITS OWN methods with its own retry ladder and still books
    here. Covers the streamed draft (G-4a) and the non-streamed regeneration that ships when the draft fails its
    checks (REVIEW-CAPTURE-fold m-R3). False when the client has neither method (a test fake)."""
    base = type(client)
    if not (
        callable(getattr(base, "_stream_chat", None)) and callable(getattr(base, "_chat", None))
    ):
        return False
    client.__class__ = _hooked_class(base)
    client._b1cap_log = log
    return True


def ledger_alias_problems(rows: Iterable[Mapping[str, Any]], allowed: Iterable[str]) -> list[str]:
    """F8 over a leg's gateway-ledger rows: every alias outside ``allowed`` (km-verify / km-decide always)."""
    ok = frozenset(allowed) - REFUSED_ALWAYS
    bad: dict[str, int] = {}
    for r in rows:
        alias = str(r.get("model") or r.get("alias") or "")
        if alias not in ok:
            bad[alias] = bad.get(alias, 0) + 1
    return [f"F8 ledger alias {a!r} outside the list ({n} rows)" for a, n in sorted(bad.items())]
