"""OI-793 instrument: recall per extraction pass of the production prompt, at the production pass cap.

Registry row OI-793 holds a lead from another instrument: on list-shaped text the production extractor prompt may
suppress recall on the extraction model, or the model may simply be under-extracting inside a two-pass cap that
production does not have (production runs up to ``[extraction].passes_max`` passes). This package reads the second
explanation directly. It runs the PRODUCTION extraction path as a library (``km.claims.extract.prepare_extract``,
changing none of it) over a frozen pack of real chunks that carry anchored gold key facts, and scores, without a
model, how many of those facts are covered after each pass.

Modules (each states its own contract):

* ``pack``      the pack reader and the zero-cost pack audit (anchors, counts, chunk classes);
* ``match``     the deterministic cover rule and the one-assertion-one-fact matching;
* ``capture``   the recording client wrapper, the production-path call for one unit, the text-free capture;
* ``score``     per-pass matched recall per chunk, pooled, by chunk class;
* ``verdict``   the bar, the whole verdict rule, the cluster bootstrap behind P(same verdict);
* ``arms``      a planted known-worse: a class of fact dropped from real outputs;
* ``drive``     the fan-out driver with the stop rule (identity, canary, call ceiling);
* ``calibrate`` the zero-cost calibration on stored real outputs (references, bar, card evidence lines);
* ``cost``      the computed cost of the reading (units, calls, tokens, wall time);
* ``cli``       the runline.

Nothing here writes a database. Only ``drive`` (through the client the CLI builds) reaches the model plane, and only
on the owner's GO. Text-bearing outputs go under a ``local-only/`` directory; every tracked output is text-free.
"""
