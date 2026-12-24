# kmeval key-fact reconcile rubric, v1 (wave W-X3)

Two authors, A and B, wrote key-fact lists for each chunk independently and blind. They followed the key-fact rubric
appended below. You merge their two lists into the FINAL gold list for each chunk. The appended rubric defines what a
key fact is and every field rule. Your merged facts must satisfy it exactly.

## 1. The unit

Each line of your render file is one JSON object:

- `unit_id`, `language`, `section`, `kind` and `text`, as in the authoring rubric.
- `author_a` and `author_b`. Each is one of:
  - `{"empty": false, "facts": [...]}`: each fact carries a `label` (`A1`, `A2`, … or `B1`, `B2`, …);
  - `{"empty": true, "empty_reason": "<class>"}`;
  - `{"missing": true}`: that author's record failed validation or was refused.

## 2. Merge rule

1. **Both found it.** When an A fact and a B fact state the same entity, attribute, value and polarity, keep ONE fact.
   - `sources` lists both labels; `basis` is `both`.
   - Use the better-formed fields of the two. The anchor must still be verbatim and unique.
2. **Only one found it.** KEEP it only if the anchor really supports it and it is salient under the rubric; `basis` is
   `a_only` or `b_only`. Otherwise reject it with a reason.
3. **Fixable.** When a fact is right in substance but mis-structured, keep one corrected fact with `basis`
   `merged_edit`. Examples: not atomic, wrong polarity, scope missing, value not verbatim, the anchor needs extending to
   be unique. Its `sources` lists the labels it came from.
4. **Duplicates.** Normalise duplicates within and across the lists to one fact, and reject the extra labels with
   `duplicate`.
5. **Missed by both.** Add a fact that both authors missed (`basis` `added`, `sources` `[]`) only when it is clearly
   salient and would be a plain miss in a production extraction. It is counted.
6. **Empty-expected.**
   - If both authors marked the chunk empty, CONFIRM it (`empty: true` with the better `empty_reason`), unless the text
     clearly asserts a salient fact. In that case REJECT the empty marking and list the facts (`basis` `added`).
   - If only one author marked it empty, decide from the text, using the rubric's §5. A chunk with even one salient
     fact is not empty.

**Accounting.** Every author label appears exactly once: in the `sources` of one kept fact, or in `rejected`. The only
exception is a non-atomic fact split into several kept facts, which may list its label in each.

`rejected[].reason` is one of:

- `not_salient`
- `unsupported` (the anchor or the chunk does not state it)
- `duplicate`
- `not_atomic` (when it was not repaired by a split)
- `anchor_invalid` (and it was not fixable)
- `wrong_value`

## 3. Output: one JSON object per unit, one per line, in render order

```json
{"unit_id": "<copied>", "empty": false,
 "facts": [{"entity": "...", "attribute": "...", "value": "...", "polarity": "affirms", "scope": {},
            "anchor": "...", "anchor_start": 0, "anchor_end": 0, "table_borne": false,
            "sources": ["A1", "B2"], "basis": "both"}],
 "rejected": [{"source": "A3", "reason": "not_salient"}]}
```

An empty chunk:

```json
{"unit_id": "<copied>", "empty": true, "empty_reason": "<class>", "facts": [], "rejected": [...]}
```

- No other keys are allowed.
- A refusal (`{"unit_id": ..., "refusal": "unreadable" | "other"}`) is only for an unreadable unit.
- The fact fields follow the appended rubric's §3: verbatim, untranslated, the value inside a unique anchor.

---

# Appendix: the key-fact authoring rubric
