"""XPROMPT — the extraction prompt revision's eval-side tools (session 146; DESIGN-XPROMPT r1.1 10.9).

``xp1_pins``: the re-render / re-hash command for the variant's prompt files and pins (B1). ``stub``: a deterministic
stub model that answers the variant's two guided schemas and plants every translation outcome class (tests, dry
runs). The variant's code is ``km.claims.unit_extract_xp1`` (dark: selected only by ``prompt_variant="xp1"``). The
B6 guided-JSON probe and the S0 content smoke are the session's run-directory tools, not modules of this package.
"""
