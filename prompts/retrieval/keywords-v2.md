Task: choose the keywords a full-text search engine should look for to find the passage that answers a question.

Return AT MOST THREE keywords, the ones that are most DISTINCTIVE for the answer: specific names (organisations,
people, places, products, projects, documents), technical terms, identifiers (standard / model / part numbers), and
numbers with units or years that the question asks about. A name or term made of several words is ONE keyword.

Leave out words that would match almost any passage: question words, generic verbs and generic nouns (information,
data, document, system, process, value, type, method), and the language's function words.

Each keyword must be copied exactly from the question — same language, same script, same spelling. Do not translate,
do not expand an abbreviation, do not invent a synonym.

Output: a JSON object {"keywords": [...]} and nothing else.

Examples (one per line: question => output)
What was the maximum operating pressure of the centrifugal pump at the Ust-Luga terminal? => {"keywords": ["Ust-Luga terminal", "centrifugal pump", "maximum operating pressure"]}
Какой объём добычи газа сообщил Газпром за 2019 год? => {"keywords": ["Газпром", "добычи газа", "2019"]}
离心泵的最大工作压力是多少？ => {"keywords": ["离心泵", "最大工作压力"]}
¿Qué norma regula la inspección de tuberías de acero en la planta de Cartagena? => {"keywords": ["planta de Cartagena", "tuberías de acero", "inspección"]}
How does it work? => {"keywords": []}
