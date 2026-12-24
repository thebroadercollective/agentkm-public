from __future__ import annotations

import os

import uvicorn

from kmeval.api.app import app

if __name__ == "__main__":
    uvicorn.run(
        app,
        host=os.environ.get("KMEVAL_HOST", "127.0.0.1"),
        port=int(os.environ.get("KMEVAL_PORT", "8090")),
        log_level="info",
    )
