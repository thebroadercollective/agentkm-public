"""LINKPERF stage 1's instruments (owner R-147-295; DESIGN-LINKPERF r2.1 sections 5 and 8). REPORT-ONLY: no verdict, no gate
row, no threshold that acts (R-147-286, R-146-46); every figure is a reading for the owner's decision.

``frame``   FROM A COPY, READ ONLY: a fixed sample of this run's decided link pairs (strata by cell: random, the pairs whose
            two looks disagreed, the pairs whose looks crossed 0.90), their packs built by the deployed code, and the
            requests today's plane and the candidate asking would send for them, captured through the plane itself with a
            recorder that answers what production answered (so the swap and containment re-asks are in the stream).
            Corpus text: written ONLY under a ``local-only`` directory (LANE.09).
``replay``  T-1, THE ENGINE TEST, NO DATABASE: the captured requests replayed through the gateway against km-extract-1 at
            a sweep of requests in flight (throughput by level, where it stops rising), designed mixes for what prompt,
            cached prompt and reply work cost, and the second-look probe (both looks, the second after the first, by
            cell: action flips and 0.90 crossings), run once with prefix caching on and once off (the OWNER re-serves;
            the tool only measures), and the comparison of the two against a tolerance fixed beforehand.
``paired``  Q-1, ON A COPY: the candidate asking decides the frame's pairs; today's verdict is the frame's record. Per pair
            and by cell x class x old verdict: merges lost, merges gained, new standing DIFFERENTs, the shift of stated
            confidence; the pair records (ids, no text) are what LINKQ's kit renders for its reader.
``timed``   T-2, THE TIMED PROOF: an arm's record (wall from first link start to last link commit, fill, the largest
            job's share, tokens by kind, by format and language), the A/A check, the ratio with its interval by resampling
            documents, the store diff of wholes, the html preparation's zero counts and pair-mix check, and the scratch
            copy's own acts (the candidate sha lit, stale running rows requeued) refused on any database that is not a
            scratch copy.

Run as ``PYTHONPATH=$PWD/src:$PWD/eval/tools python -m linkperf.cli <subcommand>``."""
