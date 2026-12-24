"""Lane L9b's package (PLAN-K3 r1 L9b; DESIGN-KG r1.6 1.11, 2.2, MG-10; PLAN-W11DEL r1 AL-9.1): the rebuild driver
(:mod:`.driver`: the order rule, --record and replay), the replay log (:mod:`.log`, MG-10's rows and the replay source),
the client seam and the job rule (:mod:`.jobs`), the decision-log export and import (:mod:`.decisions`), the digests
(:mod:`.digest`), the identity read (:mod:`.identity`), the process's active rebuild for lane L2's hooks (:mod:`.session`)
and the removal rule of km.graph_replay_log (:mod:`.removal`). The command line is scripts/k3/rebuild.py."""
