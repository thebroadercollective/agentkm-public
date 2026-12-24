"""The per-subprocess identity listener (plan Rev 2 §3.1, §13 NEW-m4).

km reads a served model's identity in two hops (serving.py): the gateway's ``GET /model/info`` names each
alias's engine
``api_base`` and served name, then that engine's ``GET <api_base>/models`` names the weights ``root`` (and
``max_model_len``). ``serving.http_get_json`` uses module-level ``httpx.get`` (serving.py:81), so no client
transport
sees it: the worker points ``KM_LLM_BASE_URL`` at this listener (``<listener>/v1``), and it answers for EVERY
alias the
snapshot can emit with the candidate's reported root. Chat never comes here — the client's CaptureTransport
takes it;
a POST that does arrive is a capture bypass, counted in :attr:`IdentityServer.bypass` and answered 502.

**The stated model (R-147-264).** km no longer reads a served model off the engine for any behaviour: the
prompt registry and the adjudication door take the model behind an endpoint from the endpoint -> model
record (``km.common.modelmap.stated``; ``KM_MODEL_MAP``). The listener alone therefore leaves every
identity unstated, which composes with the role's DEFAULT prompt and refuses adjudication.
:func:`write_model_map` writes the run's own record, naming the candidate for every alias;
:func:`unstated_aliases` reads it back through km. The listener still answers the gateway's per-alias
timeouts and routes.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ALIASES = ("km-extract-1", "km-extract-2", "km-generate", "km-adjudication")
SERVED_NAME = "kmeval-candidate"
#: = ``km.common.modelmap.ENV_PATH`` / ``SCHEMA`` (literals: the record is written before km is imported; a
#: test holds them equal).
MODEL_MAP_ENV = "KM_MODEL_MAP"
MODEL_MAP_SCHEMA = "serve-model-map-v1"


def write_model_map(
    path: Path, root: str, max_model_len: int | None, aliases: tuple[str, ...] = ALIASES
) -> Path:
    """The run's endpoint -> model record: every alias states the candidate ``root``."""
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry = {
        "model": root,
        "served_name": SERVED_NAME,
        "max_model_len": max_model_len,
        "basis": "stated",
        "verify": "none",
        "at": at,
        "source": "kmeval: the candidate of this run",
        "written_by": "kmeval.runner.worker",
        "engine": None,
    }
    doc = {"schema": MODEL_MAP_SCHEMA, "updated_at": at, "endpoints": {a: dict(entry) for a in aliases}}
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return path


def unstated_aliases(cfg: Any, root: str, aliases: tuple[str, ...] = ALIASES) -> dict[str, str]:
    """``{alias: why}`` for every alias of this km tree's endpoint set that km does NOT read as ``root``."""
    from km.common import modelmap

    known = set(modelmap.endpoint_set(cfg))
    out: dict[str, str] = {}
    for a in aliases:
        if a in known and (b := modelmap.stated(a, config=cfg)).model != root:
            out[a] = f"{b.status}: {b.reason or b.model}"
    return out


class IdentityServer:
    def __init__(
        self,
        root: str,
        *,
        max_model_len: int | None = 65535,
        aliases: tuple[str, ...] = ALIASES,
    ) -> None:
        self.root = root
        self.max_model_len = max_model_len
        self.aliases = aliases
        self.gets: list[str] = []
        self.bypass: list[str] = []
        self._srv: ThreadingHTTPServer | None = None
        self.base_url = ""

    def model_info(self) -> dict[str, Any]:
        params: dict[str, Any] = {"api_base": f"{self.base_url}/engine/v1", "model": f"openai/{SERVED_NAME}"}
        # No per-alias timeout: km then uses its generating fallback (1900 s), lenient by design.
        return {"data": [{"model_name": a, "litellm_params": dict(params)} for a in self.aliases]}

    def models(self) -> dict[str, Any]:
        row: dict[str, Any] = {"id": SERVED_NAME, "object": "model", "root": self.root}
        if self.max_model_len is not None:
            row["max_model_len"] = self.max_model_len
        return {"object": "list", "data": [row]}

    def start(self) -> str:
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send(self, code: int, obj: Any) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                outer.gets.append(path)
                if path == "/model/info":
                    self._send(200, outer.model_info())
                elif path.endswith("/models"):
                    self._send(200, outer.models())
                else:
                    self._send(404, {"error": "kmeval identity listener: unknown path"})

            def do_POST(self) -> None:  # noqa: N802
                outer.bypass.append(self.path)
                n = int(self.headers.get("content-length") or 0)
                if n:
                    self.rfile.read(n)
                self._send(
                    502, {"error": "kmeval identity listener: chat must go through the capture transport"}
                )

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self.base_url

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
