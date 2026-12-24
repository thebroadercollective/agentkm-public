"""OI-334 side (A) — the dots-route TeX -> glyph normaliser N1b, behind a km.toml-only lever (code default OFF).

WHY. The km-ocr-dots layout prompt asks for formulas "as LaTeX" (``km.ingest.ocr`` layout prompt), so a dots-route page's
canon carries ``P(A) \\ge 0`` while the extractor quotes the RENDERED form ``P(A) ≥ 0`` and the quote cannot be grounded.
Owner ruling R-122-12 put the fix "at the dots-OCR source"; the offline demonstrated-effect leg of record (plan
``eval/reports/session-126/plans/oi334/PLAN.txt`` Row 2, tag ``prereg-oi334-side-a-v1``) PASSED on the held-out half
with the rule in ``eval/tools/oi334/n1b_rule.py``. THIS module is that rule for production, behaviour-identical: the same
closed tables, the same substitution order, the same line scope (``tests/unit/ingest/test_tex_glyph.py`` pins table
equality and output equality against the rule of record, and reads the rule file's sha from the PREREG pins).

WHAT IT DOES. N1 (:func:`render_line`) renders ONE line through a closed LaTeX -> Unicode/plain table; an unknown
command is LEFT AS IS, never guessed. N1b (:func:`normalize_tex_lines`) applies N1 ONLY to lines carrying a v1 TeX token
(``km.ingest.formula_density.TEX_TOKEN_RE``); every other line is byte-identical and the line count is preserved.

APPLIED EXACTLY ONCE — NOT IDEMPOTENT (branch review MINOR-2, the controller's Row 3 note). On real text a second
application can change a line again (a ``\\frac`` nested past the bounded three-pass loop), so N(N(x)) == N(x) is FALSE
for this table and is never pinned. The guarantee is "applied exactly once" by a PER-PAGE MARKER:
:func:`apply_to_pagetext` writes :data:`RULE_SHA256` to ``PageText.tex_glyph_rule`` on every page it changed and REFUSES
to touch a page that already carries a marker (any rule). A page it did NOT change is a fixed point (N(x) == x implies
N(N(x)) == N(x)), so it needs no marker. The live OCR path always starts from a fresh model reading (no marker); the
Row 4 offline rewrite (R-126-10 option (a)) goes through the same function, so re-running it cannot double-apply.

TWO RULES (OI-631). The tables and :func:`render_line` above the v2 banner are the v1 rule of record, FROZEN (its sha is the
marker on every page the session-128 Row 4 re-mint rewrote). v2 (:func:`render_line_v2`) is a wider, census-derived rule
with its OWN sha; :data:`RULES` registers both, :func:`rule_by_sha` resolves any stored marker back to its rule, and the
km.toml-only ``[ocr].dots_tex_glyph_rule`` (absent => v1) selects which one the lever applies.

SCOPE. The dots route only (``PageText.hybrid_route == "dots"``) — the ruling's words. km-ocr incumbent pages, the
picture-reroute dots record and native-parse pages are out of scope and untouched.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from km.ingest.formula_density import TEX_TOKEN_RE
from km.ingest.pagetext import PageText, normalize_pagetext

#: km.toml-only lever (``ocr.`` is not an admin-editable prefix). Code default OFF; switching it on is an ordinary
#: reviewed commit + full gate + restart + marker (lane rule 10).
LEVER: Final = "dots_tex_glyph_normalize"

#: The only route this normaliser touches.
DOTS_ROUTE: Final = "dots"

#: The ``documents.meta`` key of the per-document rollup the OCR commit writes.
META_KEY: Final = "ocr_tex_glyph_pages"

# ------------------------------------------------------------------------------------------- the closed tables (N1b)
CMD: Final[dict[str, str]] = {
    # relations / operators
    "le": "≤",
    "leq": "≤",
    "ge": "≥",
    "geq": "≥",
    "ne": "≠",
    "neq": "≠",
    "in": "∈",
    "notin": "∉",
    "subseteq": "⊆",
    "subset": "⊂",
    "supseteq": "⊇",
    "cap": "∩",
    "cup": "∪",
    "setminus": "∖",
    "emptyset": "∅",
    "infty": "∞",
    "to": "→",
    "rightarrow": "→",
    "leftarrow": "←",
    "implies": "⟹",
    "iff": "⟺",
    "forall": "∀",
    "exists": "∃",
    "partial": "∂",
    "int": "∫",
    "iint": "∬",
    "sum": "∑",
    "prod": "∏",
    "sim": "∼",
    "approx": "≈",
    "triangleq": "≜",
    "times": "×",
    "cdot": "·",
    "pm": "±",
    "succeq": "⪰",
    "preceq": "⪯",
    "langle": "⟨",
    "rangle": "⟩",
    "propto": "∝",
    "nabla": "∇",
    "mid": "|",
    "dots": "...",
    "ldots": "...",
    "cdots": "...",
    "vdots": "⋮",
    "ddots": "⋱",
    # greek
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "tau": "τ",
    "phi": "φ",
    "varphi": "φ",
    "chi": "χ",
    "psi": "ψ",
    "omega": "ω",
    "Gamma": "Γ",
    "Delta": "Δ",
    "Theta": "Θ",
    "Lambda": "Λ",
    "Xi": "Ξ",
    "Pi": "Π",
    "Sigma": "Σ",
    "Phi": "Φ",
    "Psi": "Ψ",
    "Omega": "Ω",
    # function names render as their name
    "lim": "lim",
    "min": "min",
    "max": "max",
    "exp": "exp",
    "log": "log",
    "ln": "ln",
    "sin": "sin",
    "cos": "cos",
    "det": "det",
    "tr": "tr",
    "Pr": "Pr",
    "arg": "arg",
    "sup": "sup",
    "inf": "inf",
    # spacing / sizing: delete
    "left": "",
    "right": "",
    "quad": " ",
    "qquad": " ",
    "big": "",
    "Big": "",
    "bigg": "",
    "Bigg": "",
}
BB: Final[dict[str, str]] = {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "E": "𝔼", "P": "ℙ"}
SUP: Final[dict[str, str]] = {
    "0": "⁰",
    "1": "¹",
    "2": "²",
    "3": "³",
    "4": "⁴",
    "5": "⁵",
    "6": "⁶",
    "7": "⁷",
    "8": "⁸",
    "9": "⁹",
    "n": "ⁿ",
    "T": "ᵀ",
}
_ARG: Final = r"\{([^{}]*)\}"

#: The rule's patterns, in APPLICATION ORDER (part of the rule's identity below).
_ENV_RE: Final = re.compile(r"\\(?:begin|end)\{[^{}]*\}")
_TAG_RE: Final = re.compile(r"\\tag\{[^{}]*\}")
_BB_RE: Final = re.compile(r"\\mathbb" + _ARG)
_STYLE_RE: Final = re.compile(
    r"\\(?:mathcal|mathrm|mathbf|mathit|text|operatorname|boldsymbol)" + _ARG
)
_FRAC_RE: Final = re.compile(r"\\[dt]?frac" + _ARG + _ARG)
_FRAC_PASSES: Final = 3  # nested fractions, BOUNDED — the reason the rule is not idempotent
_SQRT_RE: Final = re.compile(r"\\sqrt" + _ARG)
_BINOM_RE: Final = re.compile(r"\\binom" + _ARG + _ARG)
_SUP_RE: Final = re.compile(r"\^\{?([0-9nT])\}?(?![0-9A-Za-z{])")
_CMD_RE: Final = re.compile(r"\\([A-Za-z]+)")
_LITERAL_REPLACEMENTS: Final[tuple[tuple[str, str], ...]] = (
    ("\\\\", " "),
    ("\\,", " "),
    ("\\;", " "),
    ("\\!", ""),
    ("\\{", "{"),
    ("\\}", "}"),
)
_AMP_RE: Final = re.compile(r"(?<=\S)&(?=\s*[=≤≥<>])")
_WS_RE: Final = re.compile(r"[ \t]+")


def render_line(text: str) -> str:
    """N1 on one string — the rule of record's ``n1``, unchanged order. N1b applies it to TeX-bearing lines only."""
    t = _ENV_RE.sub("", text)
    t = _TAG_RE.sub("", t)
    t = _BB_RE.sub(lambda m: BB.get(m.group(1), m.group(1)), t)
    t = _STYLE_RE.sub(r"\1", t)
    for _ in range(_FRAC_PASSES):
        t = _FRAC_RE.sub(r"\1/\2", t)
    t = _SQRT_RE.sub(r"√\1", t)
    t = _BINOM_RE.sub(r"(\1 choose \2)", t)
    t = _SUP_RE.sub(lambda m: SUP[m.group(1)], t)
    t = _CMD_RE.sub(lambda m: CMD.get(m.group(1), m.group(0)), t)
    for old, new in _LITERAL_REPLACEMENTS:
        t = t.replace(old, new)
    t = _AMP_RE.sub("", t).replace(" & ", " ")
    return _WS_RE.sub(" ", t)


def normalize_tex_lines(text: str) -> tuple[str, int]:
    """N1b: rewrite ONLY lines carrying a v1 TeX token. Returns ``(text, n_lines_changed)``; every other line is
    byte-identical and the line count (``split("\\n")``) is preserved. Apply ONCE — see the module docstring."""
    out: list[str] = []
    changed = 0
    for ln in text.split("\n"):
        new = render_line(ln) if TEX_TOKEN_RE.search(ln) else ln
        if new != ln:
            changed += 1
        out.append(new)
    return "\n".join(out), changed


def _rule_spec() -> dict[str, object]:
    """Everything that decides N1b's output, as data. Its sha is the per-page marker value."""
    return {
        "rule": "oi334-n1b",
        "scope_token_re": TEX_TOKEN_RE.pattern,
        "patterns_in_order": [
            _ENV_RE.pattern,
            _TAG_RE.pattern,
            _BB_RE.pattern,
            _STYLE_RE.pattern,
            [_FRAC_RE.pattern, _FRAC_PASSES],
            _SQRT_RE.pattern,
            _BINOM_RE.pattern,
            _SUP_RE.pattern,
            _CMD_RE.pattern,
            [list(p) for p in _LITERAL_REPLACEMENTS],
            _AMP_RE.pattern,
            " & ",
            _WS_RE.pattern,
        ],
        "CMD": CMD,
        "BB": BB,
        "SUP": SUP,
    }


def rule_sha256() -> str:
    """sha256 over the canonical JSON of :func:`_rule_spec` (sorted keys, ASCII escapes)."""
    blob = json.dumps(_rule_spec(), sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("ascii")).hexdigest()


#: The marker value written on every page this rule changed. A table or pattern edit moves it.
RULE_SHA256: Final = rule_sha256()


# ============================================================================== N1b v2 (OI-631) — a NEW rule, v1 untouched
# v1 above is FROZEN: the session-126 leg of record, the session-128 clone confirmation and the Row 4 page markers name its
# sha, and ``tests/unit/ingest/test_tex_glyph.py`` pins it to the rule of record. v2 is a separate rule with its own sha.
#
# WHAT v2 ADDS, and why each entry is there (session 129, lane OI631; counts in eval/reports/session-129/oi631/probes/):
#  * commands v1 left unrendered on the 22 Row-4 documents' dots pages (census p01, ranked by residual count), in TWO tiers
#    (review r1 MAJOR-2): (i) census AND p03 — the extractor's quotes carry the RENDERED glyph (>= 1 rendered quote, 0 literal
#    TeX): oplus, otimes, wedge, vee/lor, neg, equiv, parallel, mod/bmod (+ pmod), perp/prec/succ/simeq, ell, hat — leaving
#    them as TeX is what made those quotes fail on the four documents the v1 clone reading read worse on (OI-631);
#    (ii) census ONLY — p03 holds no quote of them in either form (n = 0): gg, ll, lfloor, rfloor, lceil, rceil, displaystyle
#    (and lg, a census singleton); they enter on the census plus tier (i)'s uniform "never literal TeX" behaviour;
#  * ``\pmod{x}`` -> ``(mod x)`` and ``\hat{x}`` -> NFC(x + U+0302) (precomposed where Unicode has it, e.g. U+0177 —
#    review r1 MINOR-2: the extract locator has no NFC rung, and a model writes the precomposed letter);
#  * ONE brace level inside an argument of ``\frac`` / ``\sqrt`` / the style commands (the census's residual ``\frac``,
#    ``\sqrt``, ``\mathit``: an argument holding ``x_{ij}`` or ``y^{2}``).
# NOT added, by the data: subscripts and multi-character superscripts — the model quotes them VERBATIM about as often as
# rendered (p03), so rendering them in canon would fail the verbatim quotes; commands the census never showed.
CMD_V2_ADD: Final[dict[str, str]] = {
    "oplus": "⊕",
    "otimes": "⊗",
    "wedge": "∧",
    "vee": "∨",
    "lor": "∨",
    "neg": "¬",
    "equiv": "≡",
    "parallel": "∥",
    "gg": "≫",
    "ll": "≪",
    "ell": "ℓ",
    "lfloor": "⌊",
    "rfloor": "⌋",
    "lceil": "⌈",
    "rceil": "⌉",
    "perp": "⊥",
    "prec": "≺",
    "succ": "≻",
    "simeq": "≃",
    "lg": "lg",
    "mod": "mod",
    "bmod": "mod",
    "displaystyle": "",
}
CMD_V2: Final[dict[str, str]] = {**CMD, **CMD_V2_ADD}
#: An argument with at most ONE nested brace group (``{x_{ij}}``); v1's ``_ARG`` takes none.
_ARG_V2: Final = r"\{((?:[^{}]|\{[^{}]*\})*)\}"
_STYLE_RE_V2: Final = re.compile(
    r"\\(?:mathcal|mathrm|mathbf|mathit|text|operatorname|boldsymbol)" + _ARG_V2
)
_PMOD_RE_V2: Final = re.compile(r"\\pmod" + _ARG)
_HAT_RE_V2: Final = re.compile(r"\\hat" + _ARG)
_FRAC_RE_V2: Final = re.compile(r"\\[dt]?frac" + _ARG_V2 + _ARG_V2)
_FRAC_PASSES_V2: Final = 3
_SQRT_RE_V2: Final = re.compile(r"\\sqrt" + _ARG_V2)


def render_line_v2(text: str) -> str:
    """N1 v2 on one string: v1's order, with the v2 patterns slotted in (pmod after the style step; nested args; hat AFTER the
    command table, so ``\\hat{\\beta}`` composes on the rendered beta — NFC before the table would glue the circumflex onto
    the command's last letter, ``\\betâ``)."""
    t = _ENV_RE.sub("", text)
    t = _TAG_RE.sub("", t)
    t = _BB_RE.sub(lambda m: BB.get(m.group(1), m.group(1)), t)
    t = _STYLE_RE_V2.sub(r"\1", t)
    t = _PMOD_RE_V2.sub(r"(mod \1)", t)
    for _ in range(_FRAC_PASSES_V2):
        t = _FRAC_RE_V2.sub(r"\1/\2", t)
    t = _SQRT_RE_V2.sub(r"√\1", t)
    t = _BINOM_RE.sub(r"(\1 choose \2)", t)
    t = _SUP_RE.sub(lambda m: SUP[m.group(1)], t)
    t = _CMD_RE.sub(lambda m: CMD_V2.get(m.group(1), m.group(0)), t)
    t = _HAT_RE_V2.sub(lambda m: unicodedata.normalize("NFC", m.group(1) + "\u0302"), t)
    for old, new in _LITERAL_REPLACEMENTS:
        t = t.replace(old, new)
    t = _AMP_RE.sub("", t).replace(" & ", " ")
    return _WS_RE.sub(" ", t)


def normalize_tex_lines_v2(text: str) -> tuple[str, int]:
    """N1b v2: the same line scope and line-count contract as :func:`normalize_tex_lines`. Apply ONCE (not idempotent)."""
    out: list[str] = []
    changed = 0
    for ln in text.split("\n"):
        new = render_line_v2(ln) if TEX_TOKEN_RE.search(ln) else ln
        if new != ln:
            changed += 1
        out.append(new)
    return "\n".join(out), changed


def _rule_spec_v2() -> dict[str, object]:
    """Everything that decides N1b v2's output, as data (the v1 spec's shape, its own rule name)."""
    return {
        "rule": "oi631-n1b-v2",
        "scope_token_re": TEX_TOKEN_RE.pattern,
        "patterns_in_order": [
            _ENV_RE.pattern,
            _TAG_RE.pattern,
            _BB_RE.pattern,
            _STYLE_RE_V2.pattern,
            [_PMOD_RE_V2.pattern, "(mod \\1)"],
            [_FRAC_RE_V2.pattern, _FRAC_PASSES_V2],
            _SQRT_RE_V2.pattern,
            _BINOM_RE.pattern,
            _SUP_RE.pattern,
            _CMD_RE.pattern,
            [_HAT_RE_V2.pattern, "NFC(\\1\u0302)"],
            [list(p) for p in _LITERAL_REPLACEMENTS],
            _AMP_RE.pattern,
            " & ",
            _WS_RE.pattern,
        ],
        "CMD": CMD_V2,
        "BB": BB,
        "SUP": SUP,
    }


def rule_sha256_v2() -> str:
    """sha256 over the canonical JSON of :func:`_rule_spec_v2` — the same canonicalisation as v1's."""
    blob = json.dumps(_rule_spec_v2(), sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("ascii")).hexdigest()


RULE_SHA256_V2: Final = rule_sha256_v2()


# ============================================================================== the rule registry + the km.toml selector
@dataclass(frozen=True)
class TexGlyphRule:
    """One registered N1b rule: its spec name, the sha written as the per-page marker, and its two entry points."""

    name: str
    sha256: str
    render_line: Callable[[str], str]
    normalize: Callable[[str], tuple[str, int]]


#: Every rule a page marker may name. A marker is resolved back to its rule by :func:`rule_by_sha` — a rule is NEVER removed
#: or edited in place (a table edit is a new key with a new sha), so every stored page stays reproducible.
RULES: Final[dict[str, TexGlyphRule]] = {
    "v1": TexGlyphRule("oi334-n1b", RULE_SHA256, render_line, normalize_tex_lines),
    "v2": TexGlyphRule("oi631-n1b-v2", RULE_SHA256_V2, render_line_v2, normalize_tex_lines_v2),
}

#: km.toml-only selector (``ocr.`` is not admin-editable): which registered rule the lever applies. ABSENT => v1, i.e. the
#: behaviour every earlier reading measured. Switching to v2 is the OI-631 owner-ruled act (with the lever), never a default.
RULE_KEY: Final = "dots_tex_glyph_rule"
DEFAULT_RULE: Final = "v1"


def rule_selected(toml: dict) -> TexGlyphRule:
    """``[ocr].dots_tex_glyph_rule`` -> the registered rule. Absent => v1. Anything but a registered key RAISES."""
    raw = (toml.get("ocr") or {}).get(RULE_KEY, DEFAULT_RULE)
    if not isinstance(raw, str) or raw not in RULES:
        raise ValueError(f"[ocr].{RULE_KEY} must be one of {sorted(RULES)}, got {raw!r}")
    return RULES[raw]


def rule_by_sha(sha256: str) -> TexGlyphRule | None:
    """The registered rule whose marker value is ``sha256``; None for an unknown marker."""
    return next((r for r in RULES.values() if r.sha256 == sha256), None)


def lever_enabled(toml: dict) -> bool:
    """``[ocr].dots_tex_glyph_normalize`` -> bool. Absent => False. A non-boolean RAISES (``"true"`` is truthy — the
    OI-438 lesson — so a string is never read as on)."""
    raw = (toml.get("ocr") or {}).get(LEVER, False)
    if not isinstance(raw, bool):
        raise ValueError(f"[ocr].{LEVER} must be a TOML boolean (true/false), got {raw!r}")
    return raw


def apply_to_pagetext(pt: PageText, rule: TexGlyphRule | None = None) -> PageText:
    """Apply N1b (``rule``; None => the v1 rule of record) to a dots-route page EXACTLY ONCE, AFTER typography; return ``pt``
    itself when nothing applies. The marker written is ``rule.sha256``; a page carrying ANY marker is refused, whichever rule
    is asked for (OI-631: a v1-marked page is never re-rendered by v2 in place — v2 starts from the original page text).

    ORDER. The returned markdown is ``N1b(T(markdown))`` where ``T`` is the typography choke point
    (``pagetext.normalize_pagetext``) — the order the offline leg of record measured (it applied N1b to canon, which
    ``write_pagetext`` had already passed through ``T``). The two do NOT commute in general: a soft hyphen ending a
    line makes ``T`` JOIN that line to the next, which can glue a command to the following word (``\\le`` + U+00AD +
    newline + ``foo`` -> ``\\lefoo``) or move a TeX token across N1b's line scope. T-then-N1b is a FIDELITY choice,
    not a quality one: it is the measured order, and in that soft-hyphen case it yields the WORSE text (the glued
    ``\\lefoo`` stays unrendered where N1b-then-T would have rendered ``≤``) — a known miss class for Row 4's reading
    to size. N1b's output adds no codepoint ``T`` touches, so the later ``T`` inside ``write_pagetext`` is a no-op.

    Untouched (identity): a page off the dots route; a page that already carries a ``tex_glyph_rule`` marker (any
    rule — the once-guard); an empty page; a page N1b leaves unchanged after ``T`` (a fixed point, so no marker) —
    that page is returned PRE-typography (the original ``pt``), and ``T`` is applied again by ``write_pagetext``, so a
    caller must write through ``write_pagetext`` and never bypass it (plan r2 MINOR-4).
    A page carrying ``quoted_spans`` RAISES when either step would change ``markdown``: the offsets would shift
    silently (invariant 1). Unreachable on the dots route today (the OCR path never sets spans).
    """
    if pt.hybrid_route != DOTS_ROUTE or pt.tex_glyph_rule is not None or not pt.markdown:
        return pt
    rule = RULES[DEFAULT_RULE] if rule is None else rule
    typo = normalize_pagetext(pt)
    new, n_lines = rule.normalize(typo.markdown)
    if new == typo.markdown:
        return pt
    if typo.quoted_spans:
        raise ValueError(
            f"tex glyph normalisation changed markdown while quoted_spans is non-empty (page {pt.page}): "
            "spans would shift silently"
        )
    return typo.model_copy(
        update={"markdown": new, "tex_glyph_rule": rule.sha256, "tex_glyph_lines": n_lines}
    )
