"""Document display titles taken from the document itself (W11-5; owner ruling R-147-10 option A).

DESIGN-TITLES r3.1 (/home/user/km-runs/s147/titles/DESIGN-TITLES-r3.1.txt). Part 1 is the ingest step; Part 2 the display
(owner R-147-197: shown to everyone, one lever off again):

* :mod:`km.titles.levers` — the CLOSED vocabulary of formats, sources and fields, and the lazy validation of
  km.toml ``[titles]`` (a refused value never stops a process: ingest fails OPEN);
* :mod:`km.titles.text` — the normalisation and the shape test (the reviewed Python port of the W11-5 count);
* :mod:`km.titles.file_title` — the per-format readers of the file's own title field, run by the parse stage's
  prepare; the raw value is stored in ``documents.meta.file_title``;
* :mod:`km.titles.pick` — the deterministic cascade over the stored inputs and its fail-open, savepointed write of
  the four ``documents.display_title*`` columns (migration 0078), run by the chunk stage and by ``km titles repick``;
* :mod:`km.titles.repick` — the re-pick over stored inputs (corpus plane), dry run by default;
* :mod:`km.titles.overlay` — THE ONE DISPLAY READ: what the API routes add beside a document's file name.

DISPLAY ONLY: nothing here writes ``documents.title`` or ``meta.title``, and no model reader, prompt or persisted
answer text reads these values (tests/unit/titles/test_static_pin.py and the sentinel tests hold that). Only the
modules named in that pin may name the columns or import this package.
"""
