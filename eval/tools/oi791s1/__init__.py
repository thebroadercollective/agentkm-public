"""The S1 run kit of OI-791 (a): the passage read of CARD-OI791A-S1 (eval/reports/session-145/lanes/s145-oi791/).

STANDARD tier. The card is the registration; this package only carries it out. Nothing here calls a model, dispatches an
agent or writes a database: it stages files for the controller's dispatches and reads what comes back.

  pins     the card's pinned files (sha256), the by-path loaders, the local-only door
  sets     the final set builder and the item audit (card sections 3, 4; stage 2)
  gates    the four stage-2 gates: item audit, carry rule, volume gate, simulation gate
  stagekit one staging primitive for every dispatch (render, prompt file, output path, manifests for the transcript audit)
  labels   the label round: two blind reads of every pair, planted passages, third reads, re-issues
  fold     the fold that writes s1_rule's rows, the canary lines, the scoring ledger
  author   the DOC and SUBJ authoring kits and the pack freeze
  seedq    the DOC seed-quality filter (card r4): passages classed and duplicates collapsed BEFORE a seed is built
  meter    the spend stop rule (billed tokens from agent transcripts, the measured multiple m, the projection)

`python -m oi791s1 <step> ...` (eval/tools on the path). Text-bearing files live only under a `local-only/` directory.

THE RUN ORDER (card section 6; every step prints counts, shas and paths only). R = the run root. It must sit under
a checkout's eval/reports/ tree, where git ignores local-only/ (the round-12 seeds step refuses anywhere else), and
in a checkout that outlives the round: the prompt paths the agents are given point into it, so never a lane
worktree that will be removed (LANE.09):
  stage 1  pins; verify-installed (the three forks in agents/, installed by the controller)
  stage 2  doc-seeds, subj-seeds                      the pinned seed orders (read-only reads, once)
           doc-stage / subj-stage --count 6 --canary  the AUTHOR CANARY; per shard: audit-mark, the dispatch (the
                                                      prompt file path), audit; then doc-accept / subj-accept and
                                                      `meter` (m_author measured; STOP is the rule's, not a habit)
           doc-stage / subj-stage --count N           the main authoring, in seed order, until 130 and 40 are accepted
           void --shard S --ruling R --reason T       an author shard whose audit is not clean (D-1014): its output moved
                                                      under local-only/voided/, recorded in void/; never read, not pending;
                                                      still billed; stage the next seeds to replace it
           nc-select; pack-freeze --scope planned     PACK FREEZE: commit pack-manifest-planned.json
           the two captures of local-only/pack-planned.jsonl (eval/tools/d3cap/live.py pool; the same through the
             lane's probes/k_capture.py), then arm-reads on today's capture
           sets                                       SET MANIFEST: commit set-manifest.json, set-volumes.json,
                                                      set-audit.txt
           gates --sets <planned> --sim-out <fresh>   the FOUR gates (the simulation takes 10 to 15 minutes); commit
                                                      gates.txt, carry.out, the simulation's c4-sim.out and the
                                                      c4-sim.volumes.sha256 beside it; a volume STOP the
                                                      controller accepts: re-run with --accept-volume RULING:PAIRS
                                                      (that gate only, on exactly those pairs)
  stage 3  the PREREG tag on main (card sha, rule file, this kit's sha, the rubric, both manifests, both seed orders)
  stage 4  stage-reads --select canary [--budget-kb N] (the canary at SHARD PARITY, labels.canary_select: the first
           6 + 6 extended to whole shards of the main read's size; a second canary at --budget-kb reads other
           questions; refused unless a gates.txt among the --sets directories names exactly
           their manifests and reads PASS; every reader stage record names those manifests' sha256); dispatches;
           status / stage-owed until nothing is owed; canary;
           meter --sets <planned>                     (m_reader measured; the readers' remaining text is counted from
                                                      the frozen sets in the kit's own rendered bytes; refused unless
                                                      --sets holds every manifest a staged reader wave of the scope
                                                      names, every such pair and items of every metered scope)
  stage 5  stage-reads --select all; dispatches; status / stage-owed (re-issues and third reads) until nothing is
           owed; score --mode first                   THE FIRST SCORING (written once; the ledger is scorings.json)
           a kit_ok guard (a lane under the planted floor; `status` counts them): its REPAIR is asked first, it is
           outside the approval: stage-owed --rescue, the dispatch, `meter --scope repair` with its own approval,
           then score --mode after-repair, which replaces the scoring that read NO READING (instrument)
  stage 6  a block the owner takes: doc-stage / subj-stage --scope <block>, pack-freeze --scope <block>, its captures,
           arm-reads and sets in its own directory; gates --sets <planned> <every block gated before> <block> (a
           block is gated on the CUMULATIVE volumes; the item audit runs on every directory given; a block that
           passed is recorded in the planned directory, gated-<scope>.sha256, committed with its gates.txt; every
           later gate must be given it); its reads, staged with the same --sets as its passing gate; then
           score --mode after-blocks over every set directory: the one re-scoring. `meter --scope <block> --sets ...` with that block's own approval.
  Run `meter` only after every dispatch of the step has ended. A transcript directory that does not hold the round's
  transcripts REFUSES the meter (no figure is printed on missing transcripts).
  The planned approval is the card's (r4: --approved 100000000 --ruling R-145-23). Every planned-scope `meter` of a run
  root other than the r3 one adds the card's METER-CARRY line (the r3 author canary's billed tokens) to billed so far,
  read from the pinned card, never typed (meter.py, THE CARRY).
"""
