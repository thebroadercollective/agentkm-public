"""The size measure for unpaged text: the project's own chunk token count, read dry.

WHAT IS COUNTED, AND WHY. The corpus baseline counts an unpaged document as the sum of its stored
chunk token counts divided by 800 (R-142-25 D1; the baseline read `km.chunks.token_count`). A
chunk's stored count is `km.common.config.count_tokens(chunk text, BGE-M3 tokenizer)`, set by
`km.ingest.chunk.chunk_document` on every `ChunkDraft`. So the count of record here is the SAME
quantity for a file that is not ingested yet: the production parser for the format
(`km.ingest.parse.PARSERS`), then `km.ingest.normalize.build_canonical`, then `chunk_document`
with the live `km.toml`, and the sum of `ChunkDraft.token_count`. It includes what the stored
number includes: the 15% overlap between adjacent chunks and the two special tokens per chunk.

A plain `count_tokens` of the text would under-count that by about a sixth (measured: 1.17 on
synthetic prose), which is why it is used only as the ESTIMATE that picks a range, never as the
number the cap is enforced on.

WHAT THE DRY COUNT CANNOT SEE. Stages that need a model do not run: no figure transcription text
(html images carried in the file), no language labels per paragraph (they move no chunk boundary
except through the sentence splitter's language rules) and no front-matter spans (a front-matter
edge is a hard chunk boundary, so the stored count can differ by a few overlap windows).

No database, no model plane, no write outside the scratch directory."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import tomllib
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .model import ExcerptRefused, Measurement

#: excerpt format -> (PARSERS key, identify's sniffed format)
_ROUTES = {
    "txt": ("text", "txt"),
    "md": ("text", "md"),
    "html": ("html", "html"),
    "htm": ("html", "html"),
}


class ProjectMeter:
    """`estimate` = BGE-M3 `count_tokens` less the special tokens; `measure` = the dry chunk count."""

    name = "km.ingest.chunk.chunk_document/dry: sum(ChunkDraft.token_count), BGE-M3 count_tokens"

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        scratch: Path,
        source_type: str = "other",
        language: str = "en",
    ) -> None:
        from km.common.config import count_tokens, get_tokenizer
        from km.common.rerank_profiles import TOKENIZER_QWEN3_RERANKER, tokenizer_path
        from km.ingest.chunk import cap_counter_for

        self._cfg = cfg
        self._scratch = Path(scratch)
        self.source_type = source_type
        self.language = language
        self._tok = get_tokenizer(cfg)
        self._cap_count = cap_counter_for(cfg)
        self._count = count_tokens
        self._specials = count_tokens("", self._tok)
        chunk = cfg.get("chunk") or {}
        chunk_cfg = json.dumps(chunk, sort_keys=True, default=str)
        tok_path = Path(str(chunk.get("tokenizer_path", "")))
        if not tok_path.is_absolute():
            from km.common.config import REPO_ROOT

            tok_path = REPO_ROOT / tok_path
        h = hashlib.sha256()
        h.update(chunk_cfg.encode())
        h.update(hashlib.sha256(tok_path.read_bytes()).digest())
        if self._cap_count is not None:
            # `[chunk].cap_tokenizer` names a SECOND tokenizer (the reranker's), whose file sits
            # outside the `[chunk]` table: the chunker's cap is counted with it, so it is hashed
            cap_path = tokenizer_path(cfg, TOKENIZER_QWEN3_RERANKER)
            h.update(b"cap-tokenizer:")
            h.update(hashlib.sha256(Path(str(cap_path)).read_bytes()).digest())
        self._config_digest = h.hexdigest()

    @property
    def fingerprint(self) -> str:
        """sha256 over the `[chunk]` table, the BGE-M3 tokenizer file, the cap tokenizer file
        when one is configured, and the source type and declared language the count runs under:
        a record made under any other of these is visibly not comparable (`verify` compares)."""
        h = hashlib.sha256(self._config_digest.encode())
        h.update(f"\x1f{self.source_type}\x1f{self.language}".encode())
        return h.hexdigest()

    def with_document(self, *, source_type: str | None, language: str | None) -> ProjectMeter:
        """The same meter for a document of another source type / declared language."""
        clone = object.__new__(ProjectMeter)
        clone.__dict__.update(self.__dict__)
        clone.source_type = source_type or self.source_type
        clone.language = language or self.language
        return clone

    def estimate(self, text: str) -> int:
        if not text.strip():
            return 0
        return max(0, self._count(text, self._tok) - self._specials)

    def measure(self, data: bytes, fmt: str) -> Measurement:
        from km.ingest.chunk import ChunkTooLong, chunk_document
        from km.ingest.normalize import build_canonical
        from km.ingest.parse import PARSERS, DocInfo, is_plain_text_source

        try:
            parser_key, sniffed = _ROUTES[fmt]
        except KeyError:
            raise ExcerptRefused("bad-format", f"no dry measure for format {fmt!r}") from None
        sha = hashlib.sha256(data).hexdigest()
        work = self._scratch / f"measure-{uuid.uuid4().hex}"
        derived = work / "derived"
        derived.mkdir(parents=True)
        path = work / f"{sha}.{fmt}"
        try:
            path.write_bytes(data)
            meta = {"identified_format": sniffed}
            doc = DocInfo(uuid.uuid4(), sha, fmt, self.source_type, meta, path.name)
            parsed = PARSERS[parser_key](path, doc, derived, self._cfg, lambda: None)
            canonical, _spanmap, figures = build_canonical(parsed.pagetexts, sha256=sha)
            try:
                drafts = chunk_document(
                    canonical,
                    doc_language=self.language,
                    paragraph_langs=[],
                    figures=figures,
                    quoted_spans=[],
                    source_type=self.source_type,
                    tokenizer=self._tok,
                    cfg=self._cfg,
                    plain_text=is_plain_text_source(fmt, meta),
                    cap_count=self._cap_count,
                )
            except ChunkTooLong as exc:
                detail = {k: v for k, v in exc.detail.items() if k != "text"}
                raise ExcerptRefused(
                    "unmeasurable", f"the chunker refuses this text (ChunkTooLong): {detail}"
                ) from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        lines = tuple(
            s for s in (ln.strip() for ln in canonical.splitlines()) if s and not _is_marker(s)
        )
        return Measurement(
            chunk_tokens=sum(d.token_count for d in drafts),
            chunks=len(drafts),
            encoding=parsed.encoding,
            lines=lines,
        )


def load_cfg(toml_path: Path | None = None) -> dict[str, Any]:
    """`km.toml` as a dict (default: the file of the checkout this package sits in)."""
    path = toml_path or Path(__file__).resolve().parents[3] / "km.toml"
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


@contextmanager
def project_meter(
    toml_path: Path | None = None, *, scratch_dir: Path | None = None
) -> Iterator[ProjectMeter]:
    """A `ProjectMeter` under `km.toml`, with a scratch directory that is removed afterwards
    (`verify` and the manifest gate body use it when no meter is handed in)."""
    scratch = Path(tempfile.mkdtemp(prefix="excerpt-meter-", dir=scratch_dir))
    try:
        yield ProjectMeter(load_cfg(toml_path), scratch=scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _is_marker(line: str) -> bool:
    """A figure placeholder names the FILE's own sha256 and a dropped-graphic marker carries the
    graphic's ordinal within the FILE (`km.ingest.figures`), so both differ between a parent and
    its excerpt by construction; the build check compares text lines only."""
    return line.endswith("]]") and line.startswith(("[[FIGURE ", "[[GRAPHIC-DROPPED "))


def lines_subsequence(part: tuple[str, ...], whole: tuple[str, ...]) -> bool:
    """True when `part`'s lines occur in `whole` in the same order (the build check: the
    production parser reads the excerpt as lines of the parent, none cut short)."""
    it = iter(whole)
    return all(any(line == other for other in it) for line in part)
