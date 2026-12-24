"""G-779 support CHECKER (OI-779; lane s145-oi779; card eval/reports/session-145/lanes/s145-oi779/CARD-OI779-G779.txt).

THE INTERFACE (the card reads exactly this):

    check(question, sentence, blocks) -> "ok" | "mark" | "error"

``blocks`` is EVERY block the sentence cites, whole: ``[{"id": int, "title": str, "text": str}, ...]``. ``ok`` = the
checker finds the sentence supported by its cited blocks; ``mark`` = it does not; ``error`` = no verdict (a reply
outside the closed answer, an empty answer, a request error left after the client's own retries). An error is an
UNMARKED sentence for the rule (production falls open) and is counted by its class.

A checker is a CONFIGURATION (:class:`Config`): a judge prompt (a file of this directory, by id), whether the serve
thinks (``enable_thinking`` is STATED on every call, PLANE.16), whether the non-model NUMBER TEST runs in front, and
the model alias, reached by its stable name through the gateway only (PLANE.05, PLANE.10; the shared client
self-admits every call, PLANE.06). Temperature is 0 and the response cache is busted on every call (EVAL.18). The
configuration's sha256 (:func:`config_sha256`) covers the prompt file's bytes, this file's bytes and every
parameter: it is what a freeze file pins.

The reply is ONE closed word, parsed strictly (:func:`parse_reply`): ``SUPPORTED`` -> ok, ``UNSUPPORTED`` -> mark,
anything else -> error. No string pattern is forced on the engine (PLANE.17) and nothing needs a model to reproduce
text (EVAL.12).

THE NUMBER TEST (:func:`number_test`; owner R-145-29 names it): every number of the sentence, outside its citation
markers, must occur in a block the sentence cites, after normalising digit grouping, the decimal sign and the digit
script. One-digit integers are not tested (sources spell them out). It is non-model and deterministic.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

KIT_DIR = Path(__file__).resolve().parent
VERDICTS = ("ok", "mark", "error")
WORD_OK = "SUPPORTED"
WORD_MARK = "UNSUPPORTED"
PROMPTS = ("judge-v1", "judge-v2")
PURPOSE = "g779-checker"
#: output budgets: the closed word alone, or the serve's thinking budget plus the word (the reply is never doubled:
#: an empty ``length`` answer is an error of class LLMEmptyAnswer, counted)
MAX_TOKENS_PLAIN = 16
MAX_TOKENS_THINKING = 4096

_MARK = re.compile(r"\[(\d+)\]")
_CLAIM_MARK = re.compile(r"\[\[[a-z]+:[0-9a-f-]{8,}\]\]")
#: a number token: digits, optionally grouped by , . or a no-break / thin space, with an optional decimal part.
#: A plain space is never grouping here ("in 2019 240 people" is two numbers); both sides are cut the same way.
_NUM = re.compile(r"\d+(?:[.,\u00a0\u202f\u2009]\d{3})*(?:[.,]\d+)?")
_NUM_SPACED = re.compile(r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?")


@dataclass(frozen=True)
class Config:
    """One checker configuration. ``name`` is a label only; the sha covers everything else."""

    name: str
    prompt: (
        str | None
    )  # a judge prompt id of this directory, or None for a number-test-only checker
    thinking: bool = False
    number_test: bool = False
    alias: str = "km-generate"
    temperature: float = 0.0

    def __post_init__(self) -> None:
        if self.prompt is not None and self.prompt not in PROMPTS:
            raise ValueError(f"g779: unknown judge prompt {self.prompt!r}")
        if self.prompt is None and not self.number_test:
            raise ValueError("g779: a configuration with neither a judge nor the number test")
        if self.temperature != 0.0:
            raise ValueError("g779: the checker runs at temperature 0")

    @property
    def max_tokens(self) -> int:
        return MAX_TOKENS_THINKING if self.thinking else MAX_TOKENS_PLAIN


def prompt_path(prompt_id: str) -> Path:
    return KIT_DIR / f"{prompt_id}.md"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def config_sha256(cfg: Config) -> str:
    """The sha a freeze pins: the configuration's parameters (not its name), the judge prompt's bytes and this
    file's bytes (the parser, the renderer and the number test)."""
    body = {k: v for k, v in asdict(cfg).items() if k != "name"}
    body["max_tokens"] = cfg.max_tokens
    body["prompt_sha256"] = None if cfg.prompt is None else sha256_file(prompt_path(cfg.prompt))
    body["checker_sha256"] = sha256_file(Path(__file__).resolve())
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def parse_reply(reply: str | None) -> str:
    """The closed answer, strictly: the reply with its outer whitespace removed IS one of the two words."""
    if reply is None:
        return "error"
    s = reply.strip()
    if s == WORD_OK:
        return "ok"
    if s == WORD_MARK:
        return "mark"
    return "error"


def reply_class(reply: str | None) -> str:
    """What kind of reply it was (counts only; the verdict is :func:`parse_reply`'s)."""
    if reply is None:
        return "none"
    s = reply.strip()
    if s in (WORD_OK, WORD_MARK):
        return "exact"
    if not s:
        return "empty"
    if s.casefold().strip(" \t\r\n\"'`*.,;:!?") in (WORD_OK.casefold(), WORD_MARK.casefold()):
        return "word_inexact"
    return "other"


def render_unit(question: str, sentence: str, blocks: Sequence[Mapping[str, Any]]) -> str:
    """The user message: the question as CONTEXT ONLY, the sentence, every cited block whole (the readers' own unit;
    the layout of scripts/d3/r7_lib.py:render_unit without its unit id)."""
    q = re.sub(r"\s+", " ", question or "").strip() or "(none)"
    lines = [
        f"QUESTION (context only, never evidence): {q}",
        "",
        f"SENTENCE: {sentence.strip()}",
        "",
    ]
    for b in blocks:
        title = re.sub(r"\s+", " ", str(b.get("title") or "")).strip()
        head = f"PASSAGE [{int(b['id'])}]" + (f" ({title})" if title else "")
        lines += [head + ":", str(b["text"]).strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def _ascii_digits(text: str) -> str:
    """Every decimal digit of any script as its ASCII digit (NFKC first: full-width forms fold too)."""
    out = []
    for ch in unicodedata.normalize("NFKC", text):
        if ch.isdigit() and not ("0" <= ch <= "9"):
            try:
                out.append(str(unicodedata.digit(ch)))
                continue
            except ValueError:
                pass
        out.append(ch)
    return "".join(out)


def _forms(token: str) -> set[str]:
    """The canonical readings of one number token. Grouping and the decimal sign differ by language, so:
    reading 1, every separator is grouping (digits only); reading 2, the LAST separator is the decimal sign, when
    it is the token's only separator ("1.240" = 1240 or 1.24) or differs from the ones before it ("1.240,5").
    A decimal reading drops its trailing zeros."""
    t = re.sub(r"[\u00a0\u202f\u2009]", "", token)
    seps = [c for c in t if c in ".,"]
    forms = {re.sub(r"[.,]", "", t).lstrip("0") or "0"}
    if seps and (len(seps) == 1 or seps[-1] not in seps[:-1]):
        last = max(t.rfind("."), t.rfind(","))
        whole = re.sub(r"[.,]", "", t[:last]).lstrip("0") or "0"
        frac = t[last + 1 :].rstrip("0")
        forms.add(whole + ("." + frac if frac else ""))
    return forms


def numbers(text: str, *, spaced: bool = False) -> list[set[str]]:
    """One set of canonical readings per number token of ``text`` (citation and claim markers masked first).
    ``spaced`` (the BLOCK side only) also reads digit groups joined by a plain space as one number ("1 900"), which
    can only ADD readings a sentence number may match: it never causes a mark."""
    masked = _CLAIM_MARK.sub(" ", _MARK.sub(" ", _ascii_digits(text)))
    out = [_forms(m.group(0)) for m in _NUM.finditer(masked)]
    if spaced:
        out += [_forms(m.group(0).replace(" ", "\u00a0")) for m in _NUM_SPACED.finditer(masked)]
    return out


def number_test(sentence: str, blocks: Sequence[Mapping[str, Any]]) -> bool:
    """True = MARK: the sentence holds a number (two digits or more, or with a decimal part) that occurs in no
    cited block under any reading."""
    have: set[str] = set()
    for b in blocks:
        for f in numbers(str(b.get("text") or ""), spaced=True):
            have |= f
    for f in numbers(sentence):
        if all(len(x) < 2 for x in f):
            continue  # a one-digit integer: sources often spell it out
        if not (f & have):
            return True
    return False


#: ``generate(messages, *, model, max_tokens, temperature, extra_body, max_retry_tokens) -> str`` (the shared
#: client's method; the tests stand a function in here, D-807)
Generate = Callable[..., str]


def judge_once(
    cfg: Config,
    generate: Generate,
    question: str,
    sentence: str,
    blocks: Sequence[Mapping[str, Any]],
) -> tuple[str, str, str | None]:
    """One judge call: ``(verdict, reply class, error class)``. Never raises: a failed call is ``error``."""
    from km.common.llm import thinking_kwargs

    assert cfg.prompt is not None
    messages = [
        {"role": "system", "content": prompt_path(cfg.prompt).read_text(encoding="utf-8").strip()},
        {"role": "user", "content": render_unit(question, sentence, blocks)},
    ]
    try:
        reply = generate(
            messages,
            model=cfg.alias,
            max_tokens=cfg.max_tokens,
            temperature=cfg.temperature,
            extra_body={"cache": {"no-cache": True}, **thinking_kwargs(cfg.thinking)},
            max_retry_tokens=cfg.max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 — a failed call is a counted error, never a verdict
        return "error", "none", type(exc).__name__
    v = parse_reply(reply)
    return v, reply_class(reply), ("reply_not_closed" if v == "error" else None)


def make_checker(
    cfg: Config, generate: Generate | None
) -> Callable[[str, str, Sequence[Mapping[str, Any]]], str]:
    """``check(question, sentence, blocks) -> ok | mark | error`` for one configuration."""

    def check(question: str, sentence: str, blocks: Sequence[Mapping[str, Any]]) -> str:
        if cfg.number_test and number_test(sentence, blocks):
            return "mark"
        if cfg.prompt is None:
            return "ok"
        if generate is None:
            raise ValueError("g779: a judge configuration needs a client")
        return judge_once(cfg, generate, question, sentence, blocks)[0]

    return check
