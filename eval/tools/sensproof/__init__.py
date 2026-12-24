"""sensproof: the reusable two-direction sensitivity proof (owner R-147-13, R-147-29; rule card docs/runbooks/rules/sens.md).

Modules: ``line`` (the proof line: format, parse, re-check; stdlib only, shared with scripts/w9/test_card_lint.py),
``core`` (Wilson bound, results, the PROVEN rule), ``spec`` (the PROOF spec, TOML), ``engine`` (the seeded draw loop
through the kit's adapter), ``builtin`` (two built-in adapters), ``exact`` (exact-binomial sizing), ``cli``.
"""
