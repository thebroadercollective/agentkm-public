# kmeval key-fact authoring rubric, v1 (waves W-X1 and W-X2)

You write the GOLD for the kmeval extraction suite. A candidate extraction model reads the same chunk and stores
structured claims. A judge then checks, for each of your key facts, whether the candidate captured it. Your list is
the bar: the facts a competent production extraction of this chunk MUST capture.

Two authors work on every chunk independently and blind. A third pass reconciles the two lists. Work alone, from the
chunk text only.

## 1. The unit

Each line of your render file is one JSON object, one UNIT:

- `unit_id`: an opaque id. Copy it exactly into your record.
- `language`: the chunk's language (`en`, `ru` or `zh`).
- `section`: the document's section path, as context only. Never anchor a fact in it.
- `kind`: `text` or `table`.
- `text`: the chunk text. Every anchor comes from here.

The text is a JSON string. A line break inside it appears as `\n`, a quote as `\"`. Your record is JSON too, so
copying a span with the same escapes reproduces it exactly.

## 2. What a KEY FACT is

A key fact is one **atomic, salient** statement that the chunk itself asserts:

- **atomic**: one entity, one attribute, one value. A sentence that states a height and a year gives two facts.
- **salient**: something a reader of a knowledge base would want stored, such as a quantity, a date, a specification,
  a definition, a causal or structural relation, a requirement, a version or a named property. It is not every
  sentence. Leave out:
  - rhetorical framing and transitions;
  - examples that only illustrate a point already made;
  - generic truisms;
  - content repeated within the chunk (record it once);
  - statements about the document itself ("this section describes ...").
- **asserted by the chunk**: it is stated in the text, not inferred from world knowledge or from the section path.

Typical counts:

- 2–8 facts for an ordinary content chunk.
- Up to 12 for a dense table or specification list. Choose the most important rows; never more than 16.
- 0 for navigation, boilerplate, a table of contents, a reference list, pure code, or a heading or fragment with no
  assertion. Mark these `empty` (§5).

## 3. The fields of a fact

| field | rule |
|---|---|
| `entity` | The thing the fact is about, **as written in the chunk**: a name, a term or a noun phrase. If the chunk refers to it only by a pronoun, use the nearest explicit name in the chunk. |
| `attribute` | The property or relation, as a short phrase **in the chunk's language**: the source's own term when it has one, otherwise a short neutral label in that language. |
| `value` | The value **verbatim as written** (`value_raw`), including units, signs and qualifiers that belong to it ("about 2 m", "не менее 0,5 МПа", "约 30%"). Never convert, normalise or translate it. It MUST occur verbatim inside the anchor. |
| `polarity` | `affirms`, or `negates` when the chunk states that the attribute does NOT hold ("is not", "never", "не", "不", "没有"). A negated fact keeps its value as written; do not encode the negation twice. |
| `scope` | The conditions under which the fact holds, as `{"<key>": "<as written>"}`. Use the keys `time`, `place`, `condition`, `method`, `population`, `version` and `source`. Use `{}` when the fact is unconditional. Do not invent scope that the chunk does not state. |
| `anchor` | A **verbatim, contiguous** span of `text` that supports the fact and contains the value. It must occur **exactly once** in `text`. Copy it character for character: same case, spacing, punctuation, digits and escapes. If a short span repeats, extend it until it is unique. Prefer a span inside one line, and keep it as short as stays unique and supportive (a clause or table row, not a paragraph). |
| `anchor_start`, `anchor_end` | The chunk-local character offsets of the anchor (`text[anchor_start:anchor_end] == anchor`). Count as well as you can; a code validator recomputes them from the unique anchor. |
| `table_borne` | `true` when the fact is read from a table: a `kind: table` unit, or a table embedded in a text unit (rows or cells). Otherwise `false`. |

**Language rule.** `entity`, `attribute`, `value` and scope values are written in the chunk's own language and script,
exactly as the source writes them. Never translate. A Russian chunk gives Russian fields, a Chinese chunk Chinese
fields. A Latin-script term inside a ru or zh chunk (a product name, a unit, a formula) stays as written.

## 4. Output: one JSON object per unit, one per line, in render order

A content chunk:

```json
{"unit_id": "<copied>", "empty": false, "facts": [
  {"entity": "Lake Example", "attribute": "maximum depth", "value": "41 m", "polarity": "affirms",
   "scope": {"time": "in 2010"}, "anchor": "In 2010 the maximum depth of Lake Example was 41 m",
   "anchor_start": 0, "anchor_end": 50, "table_borne": false}
]}
```

(The example is synthetic and not from your shard.)

- Every key is required as shown, and no other key is allowed.
- `facts` holds 1–16 items when `empty` is false.

## 5. Empty-expected chunks

When the chunk asserts nothing worth storing, write:

```json
{"unit_id": "<copied>", "empty": true, "empty_reason": "<class>", "facts": []}
```

`empty_reason` is one of:

- `navigation`: menus, link lists, breadcrumbs, "next/previous".
- `boilerplate`: copyright, licence, cookie or legal notices, edit/print widgets.
- `bibliography`: reference lists, citations, "see also".
- `toc`: a table of contents or an index.
- `code_only`: source code or a command listing with no prose assertion.
- `no_factual_content`: a heading, a caption stub, a fragment or a rhetorical passage with no salient assertion.

A chunk that mixes boilerplate with even one salient fact is NOT empty. List that fact.

## 6. Refusals

Use a refusal only when you cannot read the unit at all:

```json
{"unit_id": "<copied>", "refusal": "<class>"}
```

`refusal` is one of:

- `unreadable`: encoding garbage, mojibake, or a text too garbled to read.
- `other`: anything else. Use it sparingly; it is counted.

Never refuse because a chunk is hard, technical or long.

## 7. Checklist before you write each record

1. Each fact is one entity, one attribute and one value, and the chunk asserts it.
2. The value occurs verbatim inside the anchor.
3. The anchor is copied exactly and occurs once in `text`.
4. The fields are in the chunk's language, untranslated.
5. Every unit gets exactly one record, and the record has exactly the schema above.
