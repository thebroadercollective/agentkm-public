"""The excerpt tool (session 142, corpus rebalance plan step M0.8; rulings R-142-25 D1, R-142-30,
R-142-31): a document over the 60-pe cap enters the corpus as an EXCERPT that records its parent.

Modules: `model` (constants, the record), `sizing` (pe arithmetic and the seeded range rule),
`meter` (the project's chunk token count, read dry), `pdfcut`, `textcut`, `htmlcut`, `fragment`
(the manifest fragment row), `verify` (re-derive an excerpt from its record), `cli`.
Launcher: `python eval/tools/excerpt_tool.py --help`."""

from .model import CAP_PE, EXCERPT_KEY, RANGE_RULE, TOKENS_PER_PE, TOOL, TOOL_VERSION

__all__ = ["CAP_PE", "EXCERPT_KEY", "RANGE_RULE", "TOKENS_PER_PE", "TOOL", "TOOL_VERSION"]
