"""OI-334 side (A) — the CANDIDATE normaliser N1b of record for the offline demonstrated-effect leg (plan oi334 r2, Row 2).

This file IS the rule the PREREG pins by sha256 (``eval/packs/oi334/PREREG-oi334-side-a-v1.md``, PINS ``n1b_rule_sha256``).
It is the planning draft ``eval/reports/session-126/plans/oi334/probes/n1_draft.py`` (byte-identical since 92af9c66b)
re-laid out for ruff/pyright with NO semantic change: the same closed tables, the same substitution order, the same
line scope. ``tests/unit/eval_tools/test_oi334_side_a.py`` pins output equality with the draft on synthetic strings and the
leg's self-check reproduces the draft's design-half readings (p04/p07/p13) by key.

N1 (``n1``) = a closed LaTeX -> Unicode/plain rendering table applied to ONE line; an unknown command is LEFT AS IS (never
guessed). N1b (``n1_scoped``) = N1 applied ONLY to lines carrying a v1 TeX token (``km.ingest.formula_density.
TEX_TOKEN_RE``, the production formula_line_share token set — its pattern is pinned by sha in the PREREG too); every other
line is returned byte-identical and the line count is preserved. ``naive`` = the KNOWN-WORSE arm Nnaive (strip every
backslash and brace, no rendering). NOT production code: Row 3 builds the production normaliser after a PASS.
"""

from __future__ import annotations

import re

from km.ingest.formula_density import TEX_TOKEN_RE

CMD: dict[str, str] = {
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
BB: dict[str, str] = {"R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "E": "𝔼", "P": "ℙ"}
SUP: dict[str, str] = {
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
_ARG = r"\{([^{}]*)\}"


def n1(text: str) -> str:
    """N1 on one string (the draft's ``n1``, unchanged order). Applied by N1b to TeX-bearing lines only."""
    t = text
    t = re.sub(r"\\(?:begin|end)\{[^{}]*\}", "", t)
    t = re.sub(r"\\tag\{[^{}]*\}", "", t)
    t = re.sub(r"\\mathbb" + _ARG, lambda m: BB.get(m.group(1), m.group(1)), t)
    t = re.sub(r"\\(?:mathcal|mathrm|mathbf|mathit|text|operatorname|boldsymbol)" + _ARG, r"\1", t)
    for _ in range(3):  # nested fractions, bounded
        t = re.sub(r"\\[dt]?frac" + _ARG + _ARG, r"\1/\2", t)
    t = re.sub(r"\\sqrt" + _ARG, r"√\1", t)
    t = re.sub(r"\\binom" + _ARG + _ARG, r"(\1 choose \2)", t)
    t = re.sub(r"\^\{?([0-9nT])\}?(?![0-9A-Za-z{])", lambda m: SUP[m.group(1)], t)
    t = re.sub(r"\\([A-Za-z]+)", lambda m: CMD.get(m.group(1), m.group(0)), t)
    t = (
        t.replace("\\\\", " ")
        .replace("\\,", " ")
        .replace("\\;", " ")
        .replace("\\!", "")
        .replace("\\{", "{")
        .replace("\\}", "}")
    )
    t = re.sub(r"(?<=\S)&(?=\s*[=≤≥<>])", "", t).replace(" & ", " ")
    return re.sub(r"[ \t]+", " ", t)


def naive(text: str) -> str:
    """Nnaive — the KNOWN-WORSE arm: strip every backslash and brace (no rendering)."""
    return re.sub(r"[ \t]+", " ", re.sub(r"[\\{}]", "", text))


def n1_scoped(text: str) -> str:
    """N1b — rewrite ONLY lines that carry a v1 TeX token; every other line byte-identical; line count preserved."""
    return "\n".join(n1(ln) if TEX_TOKEN_RE.search(ln) else ln for ln in text.split("\n"))
