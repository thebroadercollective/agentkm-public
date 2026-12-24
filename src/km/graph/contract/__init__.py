"""THE CONTRACT of the new knowledge graph — CF-1, lane L1's first merge (PLAN-K3 r1 3.1, PC-1, PC-2; DESIGN-KG r1.5
5.2 head; the report: /home/user/km-runs/s147/k3/contract/CONTRACT-K3.txt).

Modules (import the module you need; this package re-exports nothing, so importing it costs nothing):

* :mod:`.vocab`     — every closed vocabulary (stages, standings, modes, verdicts, generators, vetoes, acts ...);
* :mod:`.name_key`  — THE name-key function (J-K);
* :mod:`.ids`       — the validators of records that hold ids, labels and counts, never text;
* :mod:`.rows`      — the mention row, the candidate and hand-over rows, the evidence and its hash, the keyed-text bound;
* :mod:`.cells`     — the cell of a language and of a pair;
* :mod:`.fragments` — the shared SQL predicates, the two shared write statements and the one read of the distinct ledger;
* :mod:`.distinct`  — what a recorded DIFFERENT binds: the key join (L2) and the link stage (L3a, L3b);
* :mod:`.person_list` — the keys of a person's records that L1's two readers count (`km status`, the health read; L1b);
* :mod:`.chain`     — who queues which next stage, and what the job carries;
* :mod:`.link`      — the L3a / L3b interface: the pair, the vetoes and their one call, the generators' call;
* :mod:`.frozen`    — every function one lane calls in another lane's package, by path and parameters;
* :mod:`.levers`    — the typed, strict reader of the [graph.*], [removal] and [intake] levers (all OFF at landing);
* :mod:`.removal`   — the removal rule protocol (W11-DEL's P-1 .. P-9) and the K3 rule registry rows;
* :mod:`.replay`    — the replay-source interface and the replay log's address keys;
* :mod:`.tables`    — the column lists of the ten new tables and twelve new columns, their personal classes.

A lane changes a contract item only through lane L1 and the merge pre-screen (TST.07); CONTRACT-K3 records every
choice CF-1 made where the design left one open.
"""
