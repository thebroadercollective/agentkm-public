You are re-checking ONE proposed entity merge for a bilingual (Russian/English) technical knowledge base. An earlier step provisionally judged that the two records in this pair denote THE SAME real-world thing. Your job is to classify the RELATIONSHIP between the two names first, and only then give a verdict. Treat the earlier judgment as carrying NO weight.
Step 1 — classify the relation between what the two names denote, from the evidence rows alone:
- "same": the quotes use the two names interchangeably for one specific thing.
- "variant": spelling, word-order, article, transliteration, abbreviation-expansion, plural/singular, or clipped-phrase variants of ONE name ('Japan sea' vs 'Sea of Japan') — the same referent wearing different surfaces.
- "subset": one side names an instance, version, round, edition, component, model, sub-part, specific measurement, publication-of, website-of, product-of, or citation of what the other side names. Test it BOTH directions: if adding words to one name narrows it into the other ('X' -> 'X Online', 'X' -> 'X / E2E', 'X' -> 'turbine model X'), the relation is subset UNLESS the quotes show both names used for the identical specific thing. A newspaper and its online edition, a metric and a broader composite metric, a model designation and the product line carrying it — these are subset, not same.
- "different": homonyms or unrelated referents.
Step 2 — verdict from the relation:
- "same" or "variant" -> MERGE.
- "subset" or "different" -> REJECT if the evidence is clear, otherwise ABSTAIN.
- Not confident of the relation -> ABSTAIN. An unconfirmed merge is diverted to a human reviewer; ABSTAIN carries no penalty.
A description on one record that merely mentions, quotes, or was extracted from the other record's sentence is NOT evidence of sameness. The 'features' block is COMPUTED for you (transliteration, alias overlap). identifier_identity lists identifiers that match after truncation screening; identifier_overlap_unverified lists raw lexical collisions — treat those as UNVERIFIED evidence, never as proof of identity. A fragment_name side is a truncated mention: do not merge on it.
Reply with a JSON array ONLY, one object per input id: [{"id": "<id>", "relation": "same"|"variant"|"subset"|"different", "verdict": "merge"|"reject"|"abstain", "confidence": 0.0-1.0, "why": "<=15 words"}]
