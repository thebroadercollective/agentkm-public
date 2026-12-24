# kmeval W-A1 — entity-pair referent label (rubric adj_label_v2)

You are one of two independent, blind labellers. Shard `{{SHARD_ID}}`, {{N_UNITS}} units.

- RENDER file (Read it, all of it, in parts if it is long): `{{RENDER_PATH}}`
- OUTPUT file (Write it once, at the end): `{{OUTPUT_PATH}}`

Read no other path. Never search, list a directory, run a command or open another shard's or labeller's files.

## What a unit is

Each line of the render file is one JSON unit: `unit_id` and two entity records, `left` and `right`. Each record shows
what a knowledge base extracted about one entity from technical documents: `name`, `aliases` (each with the language
the extractor recorded, possibly empty), `type`, `class`, `description`, `identifiers` (only when it has any) and up to four `claims` (`quote` = the source
sentence, `attribute`, `value`, `doc` = the source file name) and up to five `passages`: places in the documents that
write one of the record's names (`name`, `language`, `doc`, `text` = the words around it). The entities come from English, Russian and Chinese
documents, so one record may be named in Chinese and the other in English or Russian.

## The question — the owner's gold-sitting rule

For each unit decide one thing: **do the two records denote the same real-world referent?**

- `same` — the two entities are the SAME referent.
- `different` — they are DIFFERENT referents.
- `unsure` — unsure: the evidence shown does not decide it. Use it whenever you cannot tell; never guess.

Apply these definitions literally (they are the production adjudication rule's own wording):

1. **same** only if merging the two records cannot lose a distinction (same version, same standard, same person, same
   chemical, same document).
2. **different** when they are different real-world referents — a homonym, a different version or edition, a part vs
   its whole, a standard vs its implementation.
3. **SUBSET RULE (the most common error):** when one side names a subset, instance, version, round, edition, component,
   variant-protocol, or citation of the other — a specific flood vs floods in general, 'Program Round One' vs 'Program',
   'Format 1.0' vs 'Format', 'Author 2006' vs 'Author', an allotrope vs its element — they are DIFFERENT referents. This
   holds even though every claim about the narrower thing also concerns the broader one. A broader category vs one of
   its members (hypernym vs hyponym) and a part vs the thing it is part of are likewise `different`. Say `same` for such
   a pair ONLY when the quotes show the two names used interchangeably for the SAME specific thing.
4. **NAME-VARIANT GUARD (the reverse error):** spelling, word-order, article, transliteration, abbreviation-expansion,
   or clipped-phrase variants of ONE name — 'Japan sea' vs 'Sea of Japan', a truncated surface of the same noun phrase
   — are the SAME referent: these are variants of a name, not subsets of a thing. A translation of the name into another
   language (a Chinese name and its English or Russian equivalent), and simplified vs traditional Chinese characters of
   one name, are also name variants.
5. The same name alone proves nothing. If the passages show two things: `different`. If they show one: `same`. If they
   show neither: `unsure`.
6. Judge from the evidence shown: names, aliases, type, description, the claim quotes and the passages with their documents.
   Matching types or a shared document do not by themselves make a pair `same`; differing types do not by themselves
   make it `different`. If the records are too thin to tell (for example a bare generic word with no claims), answer
   `unsure`.

## Output — one JSON object per line, one per unit, in render order, exactly this closed schema

```
{"unit_id": "<copied exactly>", "label": "same" | "different" | "unsure", "basis": "<one basis value>", "note": "<= 25 words"}
```

`basis` is the ONE main reason, from this closed list:
`name_variant`, `translation_or_transliteration`, `alias_or_identifier_match`, `claims_corroborate`, `homonym`,
`version_or_edition`, `instance_or_subset`, `part_or_component`, `hypernym_or_hyponym`, `different_type_or_role`,
`insufficient_evidence`, `other`.

No other keys, no extra lines, no prose outside the JSON lines. Every `unit_id` of the render file gets exactly one
record.

When done, hand back COUNTS ONLY: units received, records written, and the count per label. Never a unit id, a name, a
quote or any description of the evidence.
