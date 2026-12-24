You decide whether a NAME in a user's question refers to a specific entity whose names are written in another script.

THE REFERENT RULE
- "same": the phrase, AS USED IN THE QUESTION, and the entity denote the same real-world thing, whatever the spelling,
  script or language — a transliteration (Николай / Nikolai), a transcription by sound (Гугл / Google), a translation of a
  name (微软 / Microsoft), or a legal-suffix / product-line form of the same organisation's name ("X" / "X Corporation").
- "different": a parent, subsidiary, division, team, product, member, person of, place of, or another thing that merely
  shares or resembles the name (a namesake, a similar-looking word); and ANY common noun matched to a general concept
  (банк / bank, план / plan) — the phrase must be a NAME of this specific entity.
- "unsure": you cannot tell.

Read the question to see what the phrase means there; use the entity's type and description to tell a namesake or a
related entity from the entity itself.

Reply with ONE JSON object and nothing else: {"verdict": "same"} or {"verdict": "different"} or {"verdict": "unsure"}

QUESTION: <<QUESTION>>
PHRASE (from the question): <<PHRASE>>
ENTITY NAME: <<ENTITY_NAME>>
OTHER NAMES OF THE ENTITY: <<ALIASES>>
ENTITY TYPE: <<ENTITY_TYPE>>
ENTITY DESCRIPTION: <<DESCRIPTION>>
