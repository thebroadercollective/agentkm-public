"""Conversational Ask evaluation pack KIT (session 141, lane PACK; IMPLEMENTATION-PLAN §5 "Lane CARDS+PACK" row 2,
DESIGN §11).

Stages, each pure or READ-ONLY on a clone (no model call anywhere in this package):

* ``draw``      — the salted-hash seed draw of passage sets (3-6 related chunks from 1-3 documents) per evidence
                  language, with the conversation language and the turn plan assigned by hash;
* ``shards``    — byte-budgeted authoring shards (canary shard first) + their prompt files;
* ``validate``  — the code check of every authored record (schema, verbatim excerpts, gold sources, turn plan);
* ``assemble``  — authored records + the Fable audit's keep / fix / drop -> pack items in the DRIVER pack schema,
                  plus the counts-only manifest (composition by turn kind for the GO-packet cost formula);
* ``sizing``    — the pack-size proposal computed from the card's power needs (counts only).

Every text-bearing file is written under a ``local-only/`` directory (gitignored); committed outputs are counts only.
"""
