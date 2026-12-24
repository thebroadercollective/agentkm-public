"""The OI-1148 removal test card's tools (lane DEL-8, session 147; card: eval/reports/session-147/w11del/CARD-OI1148-r1.txt).

Deterministic reads of a store before and after a document removal, a re-ingest in place or a version act, and the
card's whole verdict rule over them. No model call. ``snapshot`` and ``check`` only read (one REPEATABLE READ, READ
ONLY transaction). ``plant-check`` plants in one transaction that is always rolled back and refuses any database that
is not a lane or clone one. ``proof`` seeds the card's synthetic store COMMITTED on a lane database that holds no
document, has it removed by the product's own removal core, and removes it again (w11del.realcore). Counts only: no
id and no text is printed.
"""

PASS = "PASS"
FAIL = "FAIL"
NOREAD = "NO-READING"
WAIT = "WAITING"
