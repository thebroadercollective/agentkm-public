# OI-380 tension certification — LABELLER rubric v1

Instrument of record for every Fable labelling pass of the OI-380 stage-1 certification (pilot and
certification sets) and for the owner's spot-check (R-116-10). Its sha256 is pinned in the PREREG; editing
it after the first pass is labelled voids the passes labelled under the old bytes.

## What you are shown

A batch of ITEMS. Each item is a pair of statements (`claim_a`, `claim_b`) that an automatic engine flagged
as possibly in tension. For each claim you see the entity it is about, the attribute, the value (raw and
normalised), modality, polarity, scope, the language, the VERBATIM quote from the source document, and a
`context` window of the surrounding source text. You are NOT told why the engine flagged the pair, what kind
of tension it thought it was, which documents the claims come from, or what any other reviewer or machine
decided. Some items are check items; they look like every other item. Judge every item on its own.

## The one question

**Can both statements be true of the same subject under the same conditions?**

Read the quotes AND their context. Use the context to find the subject and the conditions (model, variant,
year, place, section, scope, units) the quote speaks about.

## Labels (exactly one per item)

- `g` — **genuine conflict.** The two statements are about the same subject under the same conditions and
  cannot both be true (a different value, an opposite requirement, a contradictory fact). A person curating
  this knowledge base would need to see this pair.
- `s` — **not a conflict.** Any of: the two say the same thing (different wording, units or language); one is
  a rule and the other its exception or guard; they are about different subjects, different conditions or
  different aspects; or one plainly refines the other without contradicting it.
- `u` — **cannot tell.** The quotes and context do not let you determine the subject or the conditions well
  enough to decide. Use it honestly — never as a default, and never to avoid a hard call you can make.

## Rules

1. Judge the text you are shown. Do not use outside knowledge of which value is "right", the prominence of the
   entity, or which source seems more authoritative.
2. A language difference is not evidence of either agreement or conflict; read each quote in its own
   language.
3. Different numbers are a conflict ONLY if they describe the same quantity of the same subject under the
   same conditions (e.g. two models of a pump with different flow rates are NOT in conflict).
4. When the context shows the two quotes come from the same passage describing different cases, that is `s`.

## Reply format

Reply with a single JSON array and nothing else — one object per item, every item exactly once:

```json
[{"item_id": "<the item's item_id>", "label": "g" | "s" | "u"}]
```

No reasons, no quotes, no commentary: the reply is labels only.
