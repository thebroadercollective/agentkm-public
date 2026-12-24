"""The property-key matching kit (OI-1120; PLAN-ATTRNAMES-BUILD-r1.1, step 2; lane s145-attrkey).

A RECORD-ONLY evaluation tool: it reads a clone of the store, records every signal once per (row, candidate key),
replays each candidate linking method over that table with no further model call, draws the pairs a label round
reads, and scores the labels. It links nothing, mints nothing and writes nothing to any database.

Modules: schema (the records that cross a lane boundary), rule (the confirmation rule's numbers, derived once),
sim (the rule's arithmetic), guards and methods (the replay), sampler (the draws), scorer (fit, check, verdicts),
extract (the only SQL), legs (the model legs on an injected plane), bind (the one module that reaches a model
client), cli.
"""
