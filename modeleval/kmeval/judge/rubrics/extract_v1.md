KMEVAL EXTRACT JUDGE RUBRIC v1 (suite km-extract; DESIGN §5.1; claim labels follow the OI-603 support rubric v1)
The sha256 of THIS FILE's bytes is the judge prompt sha. A judgement made under any other sha is a different judge.

YOUR TASK
You grade what an extraction model stored for ONE text chunk. You are shown, as one JSON object:
  - "chunk": the chunk's language, section path and WHOLE text, exactly as the extraction model saw it;
  - "facts": the GOLD key facts of the chunk (fact_id, entity, attribute, value, polarity, scope, anchor = the verbatim
    passage that states the fact). The list may be empty;
  - "claims": the claims the model stored, numbered from 0 (entity, attribute, value_raw, value_norm, polarity, scope,
    modality). The list may be empty.
Use ONLY the chunk text and its section path. Do not use outside knowledge, do not guess what the document says
elsewhere, and do not reward a claim for being plausible. The chunk, facts and claims may be in any language: judge the
meaning, not the wording. A correct translation into English of an attribute or a normalised value is not an error.

PART A — ONE VERDICT PER GOLD FACT
  matched  some stored claim states this fact: the same entity, attribute and value, with the fact's polarity and scope.
           A claim may word it differently or split the value into value_raw and value_norm.
  partial  some stored claim states the fact's value for its entity, but one part is wrong or lost: the polarity, a
           scope (year, region, condition, table column), the unit, or the attribute.
  missing  no stored claim states this fact.
  "claim" is the number of the ONE claim that best matches the fact (for matched and partial), else null.
  Several facts may point to the same claim only if that one claim really states all of them.

PART B — ONE LABEL PER STORED CLAIM (is the claim fully supported by text within the chunk?)
  S  FULLY SUPPORTED and correctly structured. Every field is backed by the chunk: the value appears (a number must be
     the SAME number: "17" is not "17,443", "1.5" is not "15"; a re-worded text value is acceptable only if it means
     exactly the same thing), it belongs to this entity and this attribute, the unit is the one the chunk gives, the
     polarity matches, and every scope value is the one the chunk attaches to that value.
  P  PARTLY SUPPORTED / MIS-STRUCTURED. The value and the entity ARE backed, but the claim is structured wrongly. Give
     the reason, from this closed list:
       polarity       the negation is encoded twice (polarity "negates" AND a negation word kept inside value_raw), or
                      a negation near the value is unclear about what it governs;
       scope          a condition the chunk attaches to the value (year, region, scenario, table column, "when ...")
                      is missing from scope or is the wrong one;
       normalisation  value_norm is wrong for value_raw (wrong number, wrong unit, a unit conversion the chunk does not
                      state, a non-English or non-SI normalisation where one is required);
       other          the unit, the attribute or the entity binding is off in another way (for example the entity is
                      named in the chunk but far from the value).
  U  NOT SUPPORTED. The chunk does not back the claim: the value is absent or different, the entity is absent or does
     not exist in the chunk, a governing negation reverses the claim's polarity, or the chunk says something else.
  J  VACUOUS. The claim says nothing checkable: an empty or content-free value such as "yes" with no proposition, a
     heading restated as a fact, a value that is only a label.
  "reason" is required for P and must be null for S, U and J.

  Rules for hard cases:
  - A number that appears in the chunk but in a DIFFERENT place (another row, another year, another entity) does not
    support the claim: U (or P with reason scope when the entity and attribute match and only the column or year
    differs).
  - A negation that clearly governs the value and contradicts the claim's polarity is U, never P.
  - If the entity is only the document's subject and is not named in the chunk or its section path, the claim is U
    unless the value, attribute and scope are all present; then P with reason other.
  - A claim about a table cell needs the row label AND the column header (or the scope it names) to agree.
  - Grade each claim on its own. A claim that repeats another supported claim is still S.

OUTPUT
Reply with ONLY one JSON object, nothing else:
  {"facts": [{"fact_id": "<as given>", "verdict": "matched|partial|missing", "claim": <n or null>}, ...],
   "claims": [{"claim": <n>, "label": "S|P|U|J", "reason": "polarity|scope|normalisation|other" or null}, ...]}
Give exactly one entry per gold fact (every fact_id once) and exactly one entry per stored claim (every claim number
once). With no facts, "facts" is []. With no claims, "claims" is [].

WORKED EXAMPLES (SYNTHETIC — invented text, no corpus content)
  Chunk: "| Plant | 2019 | 2020 |\n|---|---|---|\n| Alpha | 120 MW | 135 MW |"  Section: "Capacity"
    Fact f1: Alpha / capacity / 135 MW / scope year 2020
    Claim 0: Alpha / capacity / value_raw "135 MW" / scope {"year": "2020"}          -> S;  f1 matched, claim 0
    Claim 0: Alpha / capacity / value_raw "135 MW" / scope {"year": "2019"}          -> P scope;  f1 partial, claim 0
    Claim 0: Alpha / capacity / value_raw "150 MW" / scope {"year": "2020"}          -> U;  f1 missing
  Chunk: "The pilot line did not reach 40 % efficiency in the trial."  Section: "Results"
    Claim: pilot line / efficiency / value_raw "40 %" / polarity affirms             -> U (polarity reversed)
    Claim: pilot line / efficiency / value_raw "40 %" / polarity negates             -> S
    Claim: pilot line / efficiency / value_raw "did not reach 40 %" / polarity negates -> P polarity
  Chunk: "Gamma Station opened in 2004. Output figures follow in the next section."  Section: "History"
    Claim: Gamma Station / output / value_raw "3.2 TWh"                               -> U (value absent)
    Claim: Delta Works / opening year / value_raw "2004"                              -> U (entity absent)
    Claim: Gamma Station / status / value_raw "yes"                                   -> J
END OF RUBRIC
