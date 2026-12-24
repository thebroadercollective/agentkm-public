"""W11-DEL: the document-removal routine (owner rulings R-145-87, R-145-88, R-147-56 .. R-147-58, R-147-70 .. R-147-74,
R-147-77, R-147-79, R-147-80; PLAN-W11DEL r1 under controller decision D-2132, D-2133).

One core, table-driven, with two policies (SHARED, PERSONAL). Every table of both schemas has ONE row in the table
registry (:mod:`km.removal.census`) with its class and, for a table a removal acts on, the dotted path of its RULE,
its phase and its ordinal. A rule is one function per table in the package of the lane that writes the table; it
takes the caller's connection, the immutable :class:`~km.removal.contract.RemovalScope` and the policy, and returns
counts and ids only (:mod:`km.removal.contract`, the protocol of PLAN-W11DEL r1 section 3, P-1 .. P-9).

Modules:

* :mod:`km.removal.contract` -- the protocol's types and W11-DEL's own records (results, audit, levers);
* :mod:`km.removal.census` -- the table registry and its checks;
* ``core``, ``rules_shared``, ``rules_personal``, ``files``, ``preview`` -- lane DEL-1 (the engine, today's tables'
  rules, the file step, the preview).

Importing this package imports nothing else (no database, no configuration read).
"""
