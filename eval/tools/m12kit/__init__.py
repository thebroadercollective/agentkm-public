"""M12 LABEL KIT (XB2-S3A; PREREG-xc2-r4 R7 (i); CARD-XPROMPT 7.1; controller D-1497).

The kit that stages, collects, consolidates and scores the M12 name / common-noun label round of the extraction-prompt
test, and the three S3-time pieces the PREREG homes here: L3-H's NO HEADROOM interval, L3-C's canary T_nn print, and
the first label wave's own refusal (the kit door). It imports the PINNED xprompt tools (m12, verdict, c3c4, synth) and
moves none of them. Nothing here calls a model, dispatches an agent or writes a database; the readers are the
controller's subagent dispatches. Text and ids live under a run root's local-only/ only (LANE.09).

Modules (OWNS in CONTRACT-S3A.txt): common (shared helpers), units / render / prompt / size (B1), collect / trigger /
consolidate / plants / meter (B2), pins / score / headroom / canary / door / gates / cli (B3).
"""
