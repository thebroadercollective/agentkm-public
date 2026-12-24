"""OI-258 (W9-A A-13): the line-structured OCR reference and the dense-list drop detectors — offline, report-only.

Modules: ``match`` (the 4-gram matcher M, bands, the same-page noise control), ``detectors`` (D1 ordinal-gap, D2 line-band
deficit), ``packs`` (reference-authoring pack builder + the R-B no-OCR-text check), ``check`` (the non-model segmentation /
byte-equality / structure checks), ``reading`` (the pre-registered reading; refuses before the PREREG tag).
Pre-registration: eval/packs/oi258/PREREG-oi258.md. Plan: eval/reports/session-118/lanes/ocrref/PLAN.txt.
"""
