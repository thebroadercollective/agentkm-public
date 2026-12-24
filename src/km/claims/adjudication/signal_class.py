"""The 1c signal classifier — the certification draw's own predicate, in src.

This is a VERBATIM port of `eval/tools/candidate_floors.name_blanket_containment` and the
two helpers it reads. Three consumers need it and only one of them may import from
`eval/`:

* the F7 hypernym stage's GATE — which confident merges get the third-pass question
  (`adjudication_slice_run.py:548-551` passes exactly this call);
* rule 1c's signal/nonsignal split — the EXACT call
  `eval/tools/adjudication_cert_draw.py:183-187` used to classify the 44 seeds whose 0-FM
  reading is the 1c carry-in, and which the attempt-2 gold manifest journals per row;
* W2's per-decision `signal_class` audit field and its 1c pool filter.

`eval/tools/candidate_floors.py` is NOT edited: its sha `7b5f10d1fca3493f` is the
attempt-2 predicate pin. `tests/unit/claims/test_adjudication_signal_class.py` compares
`inspect.getsource` of every function here against the eval original, so the port cannot
drift out from under the pin.

NOT a floor. Measured 4:1 adverse as a demoter (session-43 decision packet §2): it SELECTS
which merges get asked a second question. The question decides; the gate only scopes.
"""

from __future__ import annotations

import re

from km.claims.adjudication.features import normalize_name

#: "signal" / "nonsignal" — the strings the attempt-2 gold manifest journals per row and
#: W2's 1c pool filters on. One spelling, here.
SIGNAL = "signal"
NONSIGNAL = "nonsignal"


def _tokens(name: str) -> list[str]:
    return [t for t in normalize_name(name).split(" ") if t]


# --------------------------------------------------------------------------- URI literals
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", flags=re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"^(?:https?://)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}(?:/\S*)?$",
    flags=re.IGNORECASE,
)


def is_uri_literal(name: str) -> bool:
    """True when the SURFACE is a machine identifier rather than a human name.

    Deliberately computed on the RAW surface, not on ``normalize_name`` output:
    normalization strips exactly the punctuation (``:``, ``//``, ``.``) that makes a URN,
    a URL or a bare domain recognizable. «urn:ietf:params:oauth:token-type:jwt» and
    «kuka-robotics.com» are both literals; «OAuth URI» and «KUKA Robotics Corp» are not.
    """
    s = (name or "").strip()
    if not s or " " in s:
        # A URI literal never contains a space; "OAuth URI" mentions one, it is not one.
        return False
    if s.lower().startswith(("urn:", "http://", "https://", "doi:", "isbn:")):
        return True
    if _DOMAIN_RE.match(s):
        return True
    # Any other scheme-prefixed literal (mailto:, ftp:, tag:) — but not "Ratio 3:4".
    return bool(_SCHEME_RE.match(s)) and "/" in s


def name_blanket_containment(left_name: str, right_name: str) -> bool:
    """Blanket token-subset (either direction) ∪ URI-literal asymmetry, names only.

    NOT a floor (measured 4:1 adverse as a demoter — session-43 decision packet §2).
    This is the F7 hypernym verifier's GATE: it selects which confident merges get the
    second-pass hypernym question; the QUESTION decides, the gate only scopes.
    """
    lt, rt = set(_tokens(left_name)), set(_tokens(right_name))
    fires = bool(lt) and bool(rt) and (lt < rt or rt < lt)
    return fires or (is_uri_literal(left_name) != is_uri_literal(right_name))


def is_signal(left_name: str, right_name: str) -> bool:
    """The 1c classifier, spelled as what it means. Alias of the predicate above.

    Rule 1a is the SIGNAL class and rule 1b/1c the NONSIGNAL class (D-IMPL-195); the split
    is this predicate and nothing else, which is why it is an alias rather than a second
    implementation.
    """
    return name_blanket_containment(left_name, right_name)


def signal_class(left_name: str, right_name: str) -> str:
    """``"signal"`` / ``"nonsignal"`` — the audit-field spelling (W2 §3.1)."""
    return SIGNAL if is_signal(left_name, right_name) else NONSIGNAL


__all__ = [
    "NONSIGNAL",
    "SIGNAL",
    "is_signal",
    "is_uri_literal",
    "name_blanket_containment",
    "signal_class",
]
