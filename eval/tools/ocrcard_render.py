"""OCRCARD — the judge-input RENDERER (session 130, lane OCRCARD). Pure. Shared by the frame (p01: the deduplicated
claim count of a page), the claim sample (p06) and, at build, the batch writer. A claim is shown to the judge as a fixed
template over its STRUCTURED fields, each NFC-normalised, whitespace-collapsed (NBSP / tabs / newlines included) and stripped
of markdown emphasis markers; the ``quote`` (OCR text, the thing under suspicion) is never shown.
"""

from __future__ import annotations

import re
import unicodedata

_WS = re.compile(r"\s+")
_MD = re.compile(r"(\*\*|__|`+)")
DIGIT = re.compile(r"\d")
NBSP = " "


def norm(s: object) -> str:
    t = unicodedata.normalize("NFC", "" if s is None else str(s))
    t = _MD.sub("", t)
    return _WS.sub(" ", t.replace(NBSP, " ")).strip()


def render(c: dict) -> str:
    scope = c.get("scope") or {}
    sc = (
        "; ".join(f"{norm(k)}={norm(v)}" for k, v in sorted(scope.items()))
        if isinstance(scope, dict)
        else norm(scope)
    )
    return (
        f"ENTITY: {norm(c['entity_surface'])} | ATTRIBUTE: {norm(c['attribute_surface'])} | VALUE: {norm(c['value_raw'])}"
        f" | POLARITY: {norm(c['polarity'])} | MODALITY: {norm(c['modality'])} | SCOPE: {sc or '-'}"
    )


def variants(c: dict) -> list[dict]:
    """Irrelevant-formatting variants of one claim (the C1 IRRELEVANT-PAIRS family)."""
    out = []
    for f in ("entity_surface", "attribute_surface", "value_raw"):
        v = str(c[f])
        out.append({**c, f: "  " + v.replace(" ", NBSP + " ") + "\t"})
        out.append({**c, f: f"**{v}**"})
        out.append({**c, f: f"`{v}`"})
        out.append({**c, f: unicodedata.normalize("NFD", v)})
        out.append({**c, f: v.replace(" ", "\n")})
    return out
