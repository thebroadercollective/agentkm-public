# prompts/

Versioned, in-repo model prompts. Each is a plain Markdown file with a version suffix so
`extractor_version`/`composer_version`/etc. on stored rows resolve to an exact prompt.

Do not hand-edit a published version; add a new one. One directory per kind of call.

- `extractor/` — claim and relation extraction. The live claims prompt is a `unit-*.md` file chosen by km.toml
  `[extraction.unit_indexed].prompt_variant`; the numbered `v{N}.md` files are the earlier form and the rollback path. Read
  `extractor/README.md`.
- `relation_check/` — whether a passage states each relation extracted from it (`km.claims.relation_check`; switched by
  km.toml `[extraction].relation_check`, on as "hold").
- `composer/`, `conversation/`, `retrieval/` — the prompted roles of the registry `km.common.prompts` (`ROLE_DIRS`; km.toml
  `[prompts.<role>]`).
- **Which prompt a role uses follows the STATED model** (R-147-264): `[prompts.<role>.by_model]` maps the model the owner
  stated to a prompt id, otherwise the role's `default`. The recipe for a new model is `docs/model-mapping.md` section 6.
